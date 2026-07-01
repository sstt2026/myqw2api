
"""
qwen2api — 纯 Python 版本 v2（支持多轮对话 + DSML 工具调用）

基于 server_pure.py 的稳定通信层，整合 ds2api 的 DSML 工具调用实现。

改进点：
  1. 通信层使用 server_pure.py 已验证的签名和请求发送逻辑（无 403 错误）
  2. 支持多轮对话上下文传递（ConversationManager）
  3. 支持 DSML 格式的工具调用（工具定义通过系统消息注入）
  4. 提供 /v1/messages 端点（Anthropic 兼容格式）
  5. 自动解析模型返回的 DSML 标签，转换为 tool_use 块
  6. 手动解析请求体，兼容 UTF-8 和 GBK 编码

用法：
  1. 把 Cookie 填入 config.py 的 QWEN_COOKIES
  2. python server_pure_v2.py
  3. 测试工具调用：curl http://localhost:8002/v1/messages ...
"""

import asyncio
import hashlib
import hmac
import json
import time
import uuid
import random
import base64
import re
import sys
from pathlib import Path
from typing import Optional, List, Dict, Any

# 强制 stdout 使用 UTF-8 编码（解决 Windows GBK 问题）
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

import config

app = FastAPI(title="qwen2api", version="0.5.0")


# ============================================================
# 工具函数
# ============================================================

def random_string(length=11) -> str:
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    return "".join(random.choice(chars) for _ in range(length))


def hmac_sha256_b64(key: str, message: str) -> str:
    sig = hmac.new(key.encode(), message.encode(), hashlib.sha256).digest()
    return base64.b64encode(sig).decode()


def gen_id() -> str:
    return f"chatcmpl-{uuid.uuid4().hex[:12]}"


def estimate_tokens(text: str) -> int:
    """粗略估算 token 数"""
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except Exception:
        cn_chars = sum(1 for c in text if '一' <= c <= '鿿')
        en_chars = len(text) - cn_chars
        return int(cn_chars / 1.5 + en_chars / 4)


# ============================================================
# DSML 工具调用指令构建（移植自 ds2api）
# ============================================================

def build_dsml_system_prompt(tools: List[Dict]) -> str:
    """构建 DSML 格式的工具调用系统指令"""
    if not tools:
        return ""

    lines = [
        "# 工具调用格式",
        "",
        "当需要调用工具时，你必须使用以下 DSML 格式输出：",
        "",
        "<|DSML|tool_calls>",
        "  <|DSML|invoke name=\"工具名称\">",
        "    <|DSML|parameter name=\"参数名\">参数值</|DSML|parameter>",
        "  </|DSML|invoke>",
        "</|DSML|tool_calls>",
        "",
        "## 可用工具",
        "",
    ]

    for tool in tools:
        name = tool.get("name", "")
        desc = tool.get("description", "")
        lines.append(f"- **{name}**: {desc}")
        params = tool.get("parameters", {})
        if params:
            props = params.get("properties", {})
            required = params.get("required", [])
            lines.append("  参数:")
            for pname, pinfo in props.items():
                ptype = pinfo.get("type", "string")
                pdesc = pinfo.get("description", "")
                req_mark = "（必填）" if pname in required else "（可选）"
                lines.append(f"  - `{pname}` ({ptype}) {req_mark}: {pdesc}")
        lines.append("")

    lines.extend([
        "## 重要规则",
        "1. 每次只能调用一个工具。",
        "2. 所有参数值必须是有效的 JSON 格式（字符串用双引号）。",
        "3. 工具调用必须放在 `<|DSML|tool_calls>` 标签内。",
        "4. 不要在工具调用之外附加额外的解释文本。",
        "5. 如果工具执行成功，直接返回结果；如果失败，说明错误原因。",
        "6. 禁止使用任何内置工具（如联网搜索、计算器等），只能使用上方列出的工具。",
        "",
        "## 示例",
        "",
        "用户问：'北京今天天气怎么样？'",
        "",
        "正确输出：",
        "<|DSML|tool_calls>",
        "  <|DSML|invoke name=\"get_weather\">",
        "    <|DSML|parameter name=\"city\">\"北京\"</|DSML|parameter>",
        "  </|DSML|invoke>",
        "</|DSML|tool_calls>",
        "",
        "错误输出（禁止）：",
        "```json",
        '{"tool": "get_weather", "params": {"city": "北京"}}',
        "```",
    ])

    return "\n".join(lines)


def parse_dsml(content: str) -> List[Dict[str, Any]]:
    """解析 DSML 标签，提取工具调用"""
    if not content:
        return []

    pattern = r'<\|DSML\|tool_calls\s*>(.*?)</\|DSML\|tool_calls\s*>'
    match = re.search(pattern, content, re.DOTALL)

    if not match:
        return []

    tool_calls_block = match.group(1)
    tool_uses = []

    invoke_pattern = r'<\|DSML\|invoke\s+name="([^"]+)"\s*>(.*?)</\|DSML\|invoke\s*>'
    for invoke_match in re.finditer(invoke_pattern, tool_calls_block, re.DOTALL):
        tool_name = invoke_match.group(1)
        params_block = invoke_match.group(2)

        param_pattern = r'<\|DSML\|parameter\s+name="([^"]+)"\s*>(.*?)</\|DSML\|parameter\s*>'
        params = {}
        for param_match in re.finditer(param_pattern, params_block, re.DOTALL):
            param_name = param_match.group(1)
            param_value = param_match.group(2).strip()
            try:
                params[param_name] = json.loads(param_value)
            except json.JSONDecodeError:
                params[param_name] = param_value

        tool_uses.append({
            "type": "tool_use",
            "id": f"toolu_{uuid.uuid4().hex[:12]}",
            "name": tool_name,
            "input": params
        })

    return tool_uses


def dsml_to_anthropic_tool_use(content: str) -> List[Dict[str, Any]]:
    """将包含 DSML 的响应内容转换为 Anthropic 格式的 blocks"""
    tool_uses = parse_dsml(content)

    if not tool_uses:
        return [{"type": "text", "text": content}]

    blocks = []
    clean_content = re.sub(r'<\|DSML\|.*?</\|DSML\|>', '', content, flags=re.DOTALL).strip()
    if clean_content:
        blocks.append({"type": "text", "text": clean_content})

    for tool_use in tool_uses:
        blocks.append(tool_use)

    return blocks


# ============================================================
# 会话管理器（多轮对话）
# ============================================================

class ConversationManager:
    def __init__(self):
        self._sessions: dict[str, dict] = {}
        self._max_sessions = 1000
        self._ttl = 3600 * 2

    def _make_session_key(self, messages: list, model: str) -> str:
        key_parts = []
        for msg in messages[:4]:
            content = msg.get("content", "")
            role = msg.get("role", "")
            key_parts.append(f"{role}:{content[:200]}")
        key_str = f"{model}|{'||'.join(key_parts)}"
        return hashlib.md5(key_str.encode()).hexdigest()

    def get_session(self, messages: list, model: str) -> dict:
        self._cleanup_expired()
        session_key = self._make_session_key(messages, model)

        if session_key in self._sessions:
            session = self._sessions[session_key]
            session["last_used"] = time.time()
            print(f"[session] 复用会话: {session_key[:12]}...")
            return session

        session = {
            "session_id": str(uuid.uuid4()).replace("-", ""),
            "topic_id": str(uuid.uuid4()).replace("-", "")[:32],
            "last_used": time.time(),
        }

        if len(self._sessions) >= self._max_sessions:
            oldest_key = min(self._sessions, key=lambda k: self._sessions[k]["last_used"])
            del self._sessions[oldest_key]

        self._sessions[session_key] = session
        print(f"[session] 新建会话: {session_key[:12]}...")
        return session

    def _cleanup_expired(self):
        now = time.time()
        expired = [k for k, v in self._sessions.items() if now - v["last_used"] > self._ttl]
        for k in expired:
            del self._sessions[k]


# ============================================================
# Baxia 签名客户端（稳定版，来自 server_pure.py）
# ============================================================

class BaxiaClient:
    def __init__(self):
        self.device_id = ""
        self.actkn = ""
        self.snver = ""
        self.sacsft_pool = []
        self.kp = ""
        self.version = "2.9.3"
        self.initialized = False
        self._state_file = Path(__file__).parent / "baxia_state.json"
        self._load_state()

    def _load_state(self):
        if self._state_file.exists():
            try:
                data = json.loads(self._state_file.read_text())
                self.device_id = data.get("device_id", "")
                self.actkn = data.get("actkn", "")
                self.snver = data.get("snver", "")
                self.sacsft_pool = data.get("sacsft_pool", [])
                self.kp = data.get("kp", "")
                if self.actkn and self.sacsft_pool:
                    self.initialized = True
                    print(f"[baxia] 从缓存恢复，sacsft 池: {len(self.sacsft_pool)} 个")
            except Exception:
                pass

    def _save_state(self):
        self._state_file.write_text(json.dumps({
            "device_id": self.device_id,
            "actkn": self.actkn,
            "snver": self.snver,
            "sacsft_pool": self.sacsft_pool,
            "kp": self.kp,
        }, indent=2))

    async def init(self) -> bool:
        if self.initialized:
            return True

        cookies = config.QWEN_COOKIES
        if not cookies:
            print("[baxia] 错误: 未配置 Cookie，请在 config.py 中设置 QWEN_COOKIES")
            return False

        self.kp = "tytk_hash:46c239e0849295b9128670c3a659ff1a"
        fingerprint = hashlib.md5(f"{random.random()}{time.time()}".encode()).hexdigest()
        chid = random_string(11)

        body = {
            "screenResolution": "1920x1080",
            "cookieEnabled": True,
            "localStorageEnabled": True,
            "timezoneOffset": -480,
            "fontList": [],
            "pluginList": [],
            "language": ["zh-CN"],
            "unifyRelateGenerate": [],
            "fingerprint": fingerprint,
            "businessScene": "qwen_web",
            "chid": chid,
        }

        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Origin": "https://www.qianwen.com",
            "Referer": "https://www.qianwen.com/",
            "Cookie": cookies,
            "bx-umidtoken": "",
            "eo-clt-sftcnt": "100",
            "clt-acs-caer": "vrad",
            "eo-clt-acs-bx-intss": "2",
        }

        async with httpx.AsyncClient(timeout=30) as client:
            try:
                resp = await client.post(
                    f"https://sec.qianwen.com/security/external/access/register?chid={chid}",
                    headers=headers,
                    json=body,
                )
                data = resp.json()
            except Exception as e:
                print(f"[baxia] 注册请求失败: {e}")
                return False

            if data.get("status") != 0:
                print(f"[baxia] 注册失败: {data}")
                return False

            result = data["data"]
            self.device_id = result.get("eo-clt-dvidn", "")
            self.actkn = result.get("eo-clt-actkn", "")
            self.snver = result.get("eo-clt-snver", "")
            self.sacsft_pool = result.get("eo-clt-bacsft", [])

            self.initialized = True
            self._save_state()
            print(f"[baxia] 注册成功，sacsft 池: {len(self.sacsft_pool)} 个")
            return True

    def sign(self, query_params: str, body: str = "") -> dict:
        if not self.sacsft_pool:
            return {}

        timestamp = str(int(time.time() * 1000))
        sacsft = self.sacsft_pool.pop(0)
        body_key = f"{sacsft}:{timestamp}"

        body_hmac = hmac_sha256_b64(body_key, body) if body else ""
        sign_text = f"{self.device_id}{self.version}{self.kp}{query_params}{body_hmac}"
        sign = hmac_sha256_b64(body_key, sign_text)

        if len(self.sacsft_pool) < 5:
            asyncio.create_task(self._refresh())

        return {
            "clt-acs-sign": sign,
            "clt-acs-reqt": timestamp,
            "clt-acs-request-params": query_params,
            "eo-clt-dvidn": self.device_id,
            "eo-clt-sacsft": sacsft,
            "eo-clt-snver": self.snver,
            "eo-clt-actkn": self.actkn,
            "eo-clt-acs-ve": self.version,
            "clt-acs-caer": "vrad",
            "eo-clt-acs-kp": self.kp,
        }

    async def _refresh(self):
        if not self.actkn:
            return await self.init()

        cookies = config.QWEN_COOKIES
        chid = random_string(11)

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Origin": "https://www.qianwen.com",
            "Referer": "https://www.qianwen.com/",
            "Cookie": cookies,
            "eo-clt-dvidn": self.device_id,
            "eo-clt-actkn": self.actkn,
            "bx-umidtoken": "",
            "eo-clt-sftcnt": "100",
            "clt-acs-caer": "vrad",
            "eo-clt-acs-bx-intss": "2",
        }

        params = {
            "businessScene": "qwen_web",
            "unifyRelateGenerate": "",
            "chid": chid,
        }

        async with httpx.AsyncClient(timeout=30) as client:
            try:
                resp = await client.get(
                    "https://sec.qianwen.com/security/external/access/refresh",
                    headers=headers,
                    params=params,
                )
                data = resp.json()
                if data.get("status") == 0:
                    result = data["data"]
                    self.actkn = result.get("eo-clt-actkn", self.actkn)
                    self.snver = result.get("eo-clt-snver", self.snver)
                    new_pool = result.get("eo-clt-bacsft", [])
                    if new_pool:
                        self.sacsft_pool.extend(new_pool)
                    self._save_state()
                    print(f"[baxia] 刷新成功，sacsft 池: {len(self.sacsft_pool)} 个")
            except Exception as e:
                print(f"[baxia] 刷新失败: {e}")


# ============================================================
# 全局状态
# ============================================================

baxia = BaxiaClient()
session_manager = ConversationManager()


# ============================================================
# 核心：发送聊天请求（稳定通信层 + DSML 支持）
# ============================================================

async def send_chat(
    messages: list,
    model: str,
    stream: bool = False,
    tools: Optional[List[Dict]] = None
) -> dict:
    """
    发送聊天请求到 Qwen，支持工具调用（通过 DSML）。
    """
    if not baxia.initialized:
        success = await baxia.init()
        if not success:
            return {"error": "Baxia 初始化失败，请检查 Cookie"}

    # ----- 消息构造（支持多轮 + DSML）-----
    qwen_messages = []

    if tools:
        system_prompt = build_dsml_system_prompt(tools)
        existing_system = ""
        for msg in messages:
            if msg.get("role") == "system":
                existing_system = msg.get("content", "")
                break
        if existing_system:
            system_prompt = f"{existing_system}\n\n{system_prompt}"

        qwen_messages.append({
            "role": "system",
            "content": system_prompt,
            "mime_type": "text/plain",
            "meta_data": {"ori_query": system_prompt},
            "status": "complete"
        })

    for msg in messages:
        role = msg.get("role", "user")
        if role == "system" and tools:
            continue
        content = msg.get("content", "")
        if not content:
            continue
        qwen_messages.append({
            "role": role,
            "content": content,
            "mime_type": "text/plain",
            "meta_data": {"ori_query": content},
            "status": "complete"
        })

    if not qwen_messages:
        qwen_messages.append({
            "role": "user",
            "content": "你好",
            "mime_type": "text/plain",
            "meta_data": {"ori_query": "你好"},
            "status": "complete"
        })

    session_info = session_manager.get_session(messages, model)
    session_id = session_info["session_id"]
    topic_id = session_info["topic_id"]

    # ----- 构造请求体（稳定版格式）-----
    req_id = str(uuid.uuid4()).replace("-", "")[:32]
    parent_req_id = "0"
    relate_req_id = str(uuid.uuid4()).replace("-", "")

    body = {
        "req_id": req_id,
        "parent_req_id": parent_req_id,
        "relate_req_id": relate_req_id,
        "messages": qwen_messages,
        "scene": "chat",
        "sub_scene": "",
        "scene_param": "",
        "operation_type": "send",
        "session_id": session_id,
        "biz_id": "ai_qwen",
        "topic_id": topic_id,
        "model": model,
        "from": "default",
        "protocol_version": "v2",
        "messages_merge": False,
        "chat_client": "h5",
        "deep_search": "0",
        "ai_tool_scene": "",
    }

    body_str = json.dumps(body, ensure_ascii=False)

    # ----- 签名 -----
    query_params_str = "biz_id,chat_client,device,fe_version,fr,la,nonce,pr,timestamp,tz,ut,ve,wv"
    nonce = random_string(11)
    timestamp = str(int(time.time() * 1000))

    sign_headers = baxia.sign(query_params_str, body_str)
    if not sign_headers:
        return {"error": "签名失败"}

    # ----- 构建 URL（不含 req_id，与 server_pure.py 一致）-----
    url_params = (
        f"biz_id=ai_qwen&chat_client=h5&device=pc&fe_version=1.0.0&fr=h5&la=zh-CN"
        f"&nonce={nonce}&pr=qwen&timestamp={timestamp}&tz=Asia%2FShanghai"
        f"&ut={baxia.device_id}&ve={baxia.version}&wv={baxia.version}"
    )
    url = f"https://chat2.qianwen.com/api/v2/chat?{url_params}"

    # ----- 构建 headers -----
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Origin": "https://www.qianwen.com",
        "Referer": f"https://www.qianwen.com/chat/{session_id}",
        "Cookie": config.QWEN_COOKIES,
        "x-device-id": baxia.device_id,
        "x-chat-id": req_id,
        "x-platform": "pc_tongyi",
        "x-csrf-token": "",
        **sign_headers,
    }

    # ----- 发送请求 -----
    client = httpx.AsyncClient(timeout=httpx.Timeout(120.0))
    try:
        resp = await client.send(
            client.build_request("POST", url, headers=headers, content=body_str.encode()),
            stream=True,
        )
        if resp.status_code != 200:
            error = await resp.aread()
            await resp.aclose()
            return {"error": f"HTTP {resp.status_code}: {error.decode()[:500]}"}

        return {"response": resp, "stream": stream, "client": client}
    except Exception as e:
        await client.aclose()
        return {"error": str(e)}


# ============================================================
# 辅助函数：解析 SSE 流
# ============================================================

def extract_content_from_sse_line(line: str) -> str:
    if not line.startswith("data:"):
        return ""
    data_str = line[5:].strip()
    if data_str in ("true", "[DONE]"):
        return ""
    try:
        data = json.loads(data_str)
        msgs = data.get("data", {}).get("messages", [])
        if msgs:
            return msgs[-1].get("content", "")
    except json.JSONDecodeError:
        pass
    return ""


def is_sse_complete(line: str) -> bool:
    if not line.startswith("data:"):
        return False
    data_str = line[5:].strip()
    if data_str == "true":
        return True
    try:
        data = json.loads(data_str)
        msgs = data.get("data", {}).get("messages", [])
        if msgs:
            return msgs[-1].get("status") == "complete"
    except json.JSONDecodeError:
        pass
    return False


# ============================================================
# API 路由
# ============================================================

@app.get("/")
async def root():
    return {
        "name": "qwen2api",
        "version": "0.5.0",
        "baxia_ready": baxia.initialized,
        "sacsft_pool": len(baxia.sacsft_pool),
        "endpoints": ["/v1/chat/completions", "/v1/messages", "/v1/models"],
    }


@app.get("/v1/models")
async def list_models():
    return {
        "object": "list",
        "data": [
            {"id": "Qwen3.7-Max", "object": "model", "created": 1700000000, "owned_by": "alibaba"},
            {"id": "qwen-max", "object": "model", "created": 1700000000, "owned_by": "alibaba"},
        ],
    }


# ============================================================
# OpenAI 兼容端点
# ============================================================

@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    # 手动解析请求体，支持 UTF-8 和 GBK 编码
    body_bytes = await request.body()
    try:
        body_str = body_bytes.decode('utf-8')
    except UnicodeDecodeError:
        body_str = body_bytes.decode('gbk', errors='ignore')
    body = json.loads(body_str)

    messages = body.get("messages", [])
    stream = body.get("stream", False)
    model = body.get("model", "Qwen3.7-Max")

    if not messages:
        raise HTTPException(status_code=400, detail="messages is required")

    completion_id = gen_id()
    created = int(time.time())

    result = await send_chat(messages, model, stream)
    if "error" in result:
        raise HTTPException(status_code=502, detail=result["error"])

    resp = result["response"]
    http_client = result["client"]

    if stream:
        async def stream_events():
            prev_content = ""
            try:
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    content = extract_content_from_sse_line(line)
                    if content and content != prev_content:
                        delta = content[len(prev_content):]
                        if delta:
                            yield {
                                "event": "message",
                                "data": json.dumps({
                                    "id": completion_id,
                                    "object": "chat.completion.chunk",
                                    "created": created,
                                    "model": model,
                                    "choices": [{
                                        "index": 0,
                                        "delta": {"content": delta},
                                        "finish_reason": None,
                                    }],
                                }, ensure_ascii=False),
                            }
                        prev_content = content
                    if is_sse_complete(line):
                        break
            finally:
                await resp.aclose()
                await http_client.aclose()

            yield {
                "event": "message",
                "data": json.dumps({
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }),
            }

        return EventSourceResponse(stream_events())

    else:
        full_content = ""
        try:
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                content = extract_content_from_sse_line(line)
                if content:
                    full_content = content
                if is_sse_complete(line):
                    break
        finally:
            await resp.aclose()
            await http_client.aclose()

        return JSONResponse({
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": full_content},
                "finish_reason": "stop",
            }],
            "usage": {
                "prompt_tokens": sum(len(m.get("content", "")) // 2 for m in messages),
                "completion_tokens": len(full_content) // 2,
                "total_tokens": sum(len(m.get("content", "")) // 2 for m in messages) + len(full_content) // 2,
            },
        })


# ============================================================
# Anthropic 兼容端点（/v1/messages）- 支持工具调用
# ============================================================

@app.post("/v1/messages")
async def messages_endpoint(request: Request):
    # 手动解析请求体，支持 UTF-8 和 GBK 编码
    body_bytes = await request.body()
    try:
        body_str = body_bytes.decode('utf-8')
    except UnicodeDecodeError:
        body_str = body_bytes.decode('gbk', errors='ignore')
    req = json.loads(body_str)

    model = req.get("model", "Qwen3.7-Max")
    messages = req.get("messages", [])
    tools = req.get("tools", [])
    stream = req.get("stream", False)
    system = req.get("system", "")

    if not messages:
        raise HTTPException(status_code=400, detail="messages is required")

    if system:
        messages = [{"role": "system", "content": system}] + messages

    completion_id = gen_id()
    created = int(time.time())

    result = await send_chat(messages, model, stream, tools=tools)
    if "error" in result:
        raise HTTPException(status_code=502, detail=result["error"])

    resp = result["response"]
    http_client = result["client"]

    if stream:
        full_content = ""
        try:
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                content = extract_content_from_sse_line(line)
                if content:
                    full_content = content
                if is_sse_complete(line):
                    break
        finally:
            await resp.aclose()
            await http_client.aclose()

        blocks = dsml_to_anthropic_tool_use(full_content)

        async def stream_events():
            for block in blocks:
                yield {
                    "event": "message",
                    "data": json.dumps({
                        "id": completion_id,
                        "object": "message",
                        "created": created,
                        "model": model,
                        "content": [block],
                        "stop_reason": "stop" if block.get("type") != "tool_use" else "tool_use",
                    }),
                }

        return EventSourceResponse(stream_events())

    else:
        full_content = ""
        try:
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                content = extract_content_from_sse_line(line)
                if content:
                    full_content = content
                if is_sse_complete(line):
                    break
        finally:
            await resp.aclose()
            await http_client.aclose()

        blocks = dsml_to_anthropic_tool_use(full_content)

        stop_reason = "stop"
        for block in blocks:
            if block.get("type") == "tool_use":
                stop_reason = "tool_use"
                break

        return JSONResponse({
            "id": completion_id,
            "object": "message",
            "created": created,
            "model": model,
            "content": blocks,
            "stop_reason": stop_reason,
            "usage": {
                "input_tokens": sum(len(m.get("content", "")) // 2 for m in messages),
                "output_tokens": len(full_content) // 2,
            },
        })


# ============================================================
# 调试接口
# ============================================================

@app.post("/debug/register")
async def debug_register():
    success = await baxia.init()
    return {
        "success": success,
        "sacsft_count": len(baxia.sacsft_pool),
        "device_id": baxia.device_id[:30] + "..." if baxia.device_id else "",
    }


@app.post("/debug/test_tool")
async def debug_test_tool():
    sample_dsml = """
<|DSML|tool_calls>
  <|DSML|invoke name="get_weather">
    <|DSML|parameter name="city">"北京"</|DSML|parameter>
  </|DSML|invoke>
</|DSML|tool_calls>
"""
    result = parse_dsml(sample_dsml)
    return {
        "input": sample_dsml,
        "parsed": result,
        "blocks": dsml_to_anthropic_tool_use(sample_dsml),
    }


# ============================================================
# 启动
# ============================================================

if __name__ == "__main__":
    import uvicorn
    print(f"[启动] qwen2api v0.5.0 启动中...")
    print(f"   服务地址: http://{config.SERVER_HOST}:{config.SERVER_PORT}")
    print(f"   OpenAI 兼容: /v1/chat/completions")
    print(f"   Anthropic 兼容: /v1/messages (支持工具调用)")
    print(f"   DSML 解析测试: POST /debug/test_tool")
    uvicorn.run(app, host=config.SERVER_HOST, port=config.SERVER_PORT)
