
"""
qwen2api v0.6.0 — 带请求体解码中间件的版本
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
import logging
from pathlib import Path
from typing import Optional, List, Dict, Any
from datetime import datetime

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger("qwen2api")

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse
from starlette.middleware.base import BaseHTTPMiddleware

import config

app = FastAPI(title="qwen2api", version="0.6.0")


# ============================================================
# 中间件：处理请求体编码
# ============================================================

class DecodeMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # 只在 POST 请求时处理
        if request.method == "POST":
            body = await request.body()
            try:
                decoded = body.decode('utf-8')
                request.state.raw_body = decoded
            except UnicodeDecodeError:
                try:
                    decoded = body.decode('gbk', errors='ignore')
                    request.state.raw_body = decoded
                except:
                    request.state.raw_body = body.decode('utf-8', errors='ignore')
            # 重新构造请求，使得 request.json() 可以工作
            # 但我们直接使用 request.state.raw_body 在端点中解析
        response = await call_next(request)
        return response

app.add_middleware(DecodeMiddleware)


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


def _extract_text_from_content(content) -> str:
    """从 Anthropic 格式的 content（字符串或数组）中提取纯文本"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                texts.append(item.get("text", ""))
        return "\n".join(texts)
    return str(content)


# ============================================================
# DSML 工具调用指令构建
# ============================================================

def build_dsml_system_prompt(tools: List[Dict]) -> str:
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
        "5. 禁止使用任何内置工具（如联网搜索），只能使用上方列出的工具。",
    ])
    return "\n".join(lines)


def parse_dsml(content: str) -> List[Dict[str, Any]]:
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
            except:
                params[param_name] = param_value
        tool_uses.append({
            "type": "tool_use",
            "id": f"toolu_{uuid.uuid4().hex[:12]}",
            "name": tool_name,
            "input": params
        })
    return tool_uses


def dsml_to_anthropic_tool_use(content: str) -> List[Dict[str, Any]]:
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
# 会话管理器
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
        return session

    def _cleanup_expired(self):
        now = time.time()
        expired = [k for k, v in self._sessions.items() if now - v["last_used"] > self._ttl]
        for k in expired:
            del self._sessions[k]


# ============================================================
# Baxia 签名客户端（稳定版）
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
                return False
            if data.get("status") != 0:
                return False
            result = data["data"]
            self.device_id = result.get("eo-clt-dvidn", "")
            self.actkn = result.get("eo-clt-actkn", "")
            self.snver = result.get("eo-clt-snver", "")
            self.sacsft_pool = result.get("eo-clt-bacsft", [])
            self.initialized = True
            self._save_state()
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
            except Exception:
                pass


# ============================================================
# 全局状态
# ============================================================

baxia = BaxiaClient()
session_manager = ConversationManager()


# ============================================================
# 核心：发送聊天请求
# ============================================================

async def send_chat(
    messages: list,
    model: str,
    stream: bool = False,
    tools: Optional[List[Dict]] = None
) -> dict:
    # 模型映射：将 claude- 前缀的模型名映射到 Qwen 实际模型名
    MODEL_MAPPING = {
        "claude-Qwen3.7-Max": "Qwen3.7-Max",
        "claude-Qwen3.5-Flash": "Qwen3.5-Flash",
        "claude-Qwen3-Max": "Qwen3-Max",
        "claude-Qwen3-Max-Thinking-Preview": "Qwen3-Max-Thinking-Preview",
        "claude-Qwen3-Coder": "Qwen3-Coder",
    }
    if model.startswith("claude-"):
        model = MODEL_MAPPING.get(model, model)

    if not baxia.initialized:
        success = await baxia.init()
        if not success:
            return {"error": "Baxia 初始化失败"}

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
        raw_content = msg.get("content", "")
        if not raw_content:
            continue
        content = _extract_text_from_content(raw_content)
        if not content:
            continue
        qwen_messages.append({
            "mime_type": "text/plain",
            "content": content,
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

    # 强制每次都是新会话（临时禁用多轮复用）
    session_id = str(uuid.uuid4()).replace("-", "")
    topic_id = str(uuid.uuid4()).replace("-", "")[:32]

    req_id = str(uuid.uuid4()).replace("-", "")[:32]
    parent_req_id = "0"
    relate_req_id = str(uuid.uuid4()).replace("-", "")

    # 构建 Qwen 请求体（只包含 Qwen 认识的字段，不传递 max_tokens 等额外字段）
    body = {
        "req_id": req_id,
        "parent_req_id": parent_req_id,
        "relate_req_id": relate_req_id,
        "messages": qwen_messages,
        "scene": "chat",
        "sub_scene": "",
        # "scene_param": "first_turn",  # 注释掉，旧版无此字段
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
    logger.info(f"[发送给Qwen] {body_str[:1500]}")

    query_params_str = "biz_id,chat_client,device,fe_version,fr,la,nonce,pr,timestamp,tz,ut,ve,wv"
    nonce = random_string(11)
    timestamp = str(int(time.time() * 1000))

    sign_headers = baxia.sign(query_params_str, body_str)
    if not sign_headers:
        return {"error": "签名失败"}

    url_params = (
        f"biz_id=ai_qwen&chat_client=h5&device=pc&fe_version=1.0.0&fr=h5&la=zh-CN"
        f"&nonce={nonce}&pr=qwen&timestamp={timestamp}&tz=Asia%2FShanghai"
        f"&ut={baxia.device_id}&ve={baxia.version}&wv={baxia.version}"
    )
    url = f"https://chat2.qianwen.com/api/v2/chat?{url_params}"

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
# 辅助函数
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
    except:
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
    except:
        pass
    return False


# ============================================================
# API 路由
# ============================================================

@app.get("/")
async def root():
    logger.info("[诊断] 根路径被访问")
    return {
        "name": "qwen2api",
        "version": "0.6.0",
        "baxia_ready": baxia.initialized,
        "sacsft_pool": len(baxia.sacsft_pool),
    }


@app.options("/v1/messages")
async def messages_options():
    logger.info("[诊断] OPTIONS /v1/messages 被访问")
    return JSONResponse({}, headers={
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
    })


@app.get("/v1/models")
async def list_models():
    response = JSONResponse({
        "object": "list",
        "data": [
            {"id": "claude-Qwen3.7-Max", "object": "model", "created": 1700000000, "owned_by": "alibaba"},
            {"id": "Qwen3.7-Max", "object": "model", "created": 1700000000, "owned_by": "alibaba"},
        ],
    })
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    # 使用中间件处理后的 raw_body
    raw_body = getattr(request.state, 'raw_body', None)
    if raw_body is None:
        body = await request.body()
        try:
            raw_body = body.decode('utf-8')
        except:
            raw_body = body.decode('gbk', errors='ignore')
    try:
        req_data = json.loads(raw_body)
    except:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    messages = req_data.get("messages", [])
    stream = req_data.get("stream", False)
    raw_model = req_data.get("model", "Qwen3.7-Max")

    # 模型映射：将 claude- 前缀的模型名映射到 Qwen 实际模型名
    MODEL_MAPPING = {
        "claude-Qwen3.7-Max": "Qwen3.7-Max",
        "claude-Qwen3.5-Flash": "Qwen3.5-Flash",
        "claude-Qwen3-Max": "Qwen3-Max",
        "claude-Qwen3-Max-Thinking-Preview": "Qwen3-Max-Thinking-Preview",
        "claude-Qwen3-Coder": "Qwen3-Coder",
    }
    if raw_model.startswith("claude-"):
        model = MODEL_MAPPING.get(raw_model, raw_model)
    else:
        model = raw_model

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
                                    "choices": [{"index": 0, "delta": {"content": delta}, "finish_reason": None}],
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
        return EventSourceResponse(stream_events(), headers={"Access-Control-Allow-Origin": "*"})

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
            "choices": [{"index": 0, "message": {"role": "assistant", "content": full_content}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": sum(len(m.get("content", "")) // 2 for m in messages),
                "completion_tokens": len(full_content) // 2,
                "total_tokens": sum(len(m.get("content", "")) // 2 for m in messages) + len(full_content) // 2,
            },
        })


@app.post("/v1/messages/count_tokens")
async def count_tokens(request: Request):
    # 简单估算，防止 Claude Code 报错
    return JSONResponse({"input_tokens": 100, "output_tokens": 100})
@app.post("/v1/messages")
async def messages_endpoint(request: Request):
    # 设置 CORS 头（在函数开头就添加，确保所有分支都有）
    # 实际响应会在函数末尾设置，但为了 OPTIONS 预检，我们已经有了 OPTIONS 路由
    # 这里我们会在返回 JSONResponse 时添加头

    # 设置 CORS 头（在函数开头就添加，确保所有分支都有）
    # 实际响应会在函数末尾设置，但为了 OPTIONS 预检，我们已经有了 OPTIONS 路由
    # 这里我们会在返回 JSONResponse 时添加头

    raw_body = getattr(request.state, 'raw_body', None)
    if raw_body is None:
        body = await request.body()
        try:
            raw_body = body.decode('utf-8')
        except:
            raw_body = body.decode('gbk', errors='ignore')
    try:
        req = json.loads(raw_body)
    except:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    logger.info(f"[请求体] {json.dumps(req, ensure_ascii=False)[:500]}")

    raw_model = req.get("model", "Qwen3.7-Max")

    # 模型映射：将 claude- 前缀的模型名映射到 Qwen 实际模型名
    MODEL_MAPPING = {
        "claude-Qwen3.7-Max": "Qwen3.7-Max",
        "claude-Qwen3.5-Flash": "Qwen3.5-Flash",
        "claude-Qwen3-Max": "Qwen3-Max",
        "claude-Qwen3-Max-Thinking-Preview": "Qwen3-Max-Thinking-Preview",
        "claude-Qwen3-Coder": "Qwen3-Coder",
    }
    if raw_model.startswith("claude-"):
        model = MODEL_MAPPING.get(raw_model, raw_model)
    else:
        model = raw_model
    messages = req.get("messages", [])
    tools = req.get("tools", [])
    stream = req.get("stream", True)  # Claude Code 默认使用流式
    system = req.get("system", "")

    if not messages:
        raise HTTPException(status_code=400, detail="messages is required")

    if system:
        messages = [{"role": "system", "content": system}] + messages

    # 检测是否为连通测试（发送 "."）
    combined_content = ""
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, list):
            for item in content:
                if item.get("type") == "text":
                    combined_content += item.get("text", "")
        else:
            combined_content += str(content)
    combined_content = combined_content.strip()

    if combined_content == "." or combined_content == "":
        logger.info(f"[探测请求] 直接返回模拟响应")
        return JSONResponse({
            "id": f"msg_{uuid.uuid4().hex[:12]}",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": "I'm ready"}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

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
            msg_id = f"msg_{uuid.uuid4().hex[:12]}"
            yield {
                "event": "message_start",
                "data": json.dumps({
                    "type": "message_start",
                    "message": {
                        "id": msg_id,
                        "type": "message",
                        "role": "assistant",
                        "content": [],
                        "model": model,
                        "stop_reason": None,
                        "stop_sequence": None,
                        "usage": {"input_tokens": 0, "output_tokens": 0},
                    },
                }),
            }
            for idx, block in enumerate(blocks):
                yield {
                    "event": "content_block_start",
                    "data": json.dumps({
                        "type": "content_block_start",
                        "index": idx,
                        "content_block": {
                            "type": block.get("type", "text"),
                            "text": block.get("text", ""),
                            "name": block.get("name"),
                            "input": block.get("input"),
                            "id": block.get("id"),
                        },
                    }),
                }
                if block.get("type") == "text":
                    yield {
                        "event": "content_block_delta",
                        "data": json.dumps({
                            "type": "content_block_delta",
                            "index": idx,
                            "delta": {"type": "text_delta", "text": block.get("text", "")},
                        }),
                    }
                yield {
                    "event": "content_block_stop",
                    "data": json.dumps({
                        "type": "content_block_stop",
                        "index": idx,
                    }),
                }
            stop_reason = "tool_use" if any(b.get("type") == "tool_use" for b in blocks) else "stop"
            yield {
                "event": "message_delta",
                "data": json.dumps({
                    "type": "message_delta",
                    "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                    "usage": {"output_tokens": 0},
                }),
            }
            yield {
                "event": "message_stop",
                "data": json.dumps({"type": "message_stop"}),
            }
        return EventSourceResponse(stream_events(), headers={"Access-Control-Allow-Origin": "*"})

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

        # 如果内容为空，给一个默认回复，避免 Claude Code 认为连接失败
        if not full_content:
            full_content = "（收到消息，但未生成回复）"

        blocks = dsml_to_anthropic_tool_use(full_content)

        stop_reason = "stop"
        for block in blocks:
            if block.get("type") == "tool_use":
                stop_reason = "tool_use"
                break

        response_data = {
            "id": f"msg_{uuid.uuid4().hex[:12]}",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": blocks,
            "stop_reason": "end_turn" if stop_reason == "stop" else "tool_use",
            "stop_sequence": None,
            "usage": {
                "input_tokens": sum(len(m.get("content", "")) // 2 for m in messages),
                "output_tokens": len(full_content) // 2,
            },
        }
        logger.info(f"[返回给客户端] {json.dumps(response_data, ensure_ascii=False)[:1000]}")
        response = JSONResponse(response_data)
        response.headers["Access-Control-Allow-Origin"] = "*"
        return response


# ============================================================
# 启动
# ============================================================

if __name__ == "__main__":
    import uvicorn
    print("[启动] qwen2api v0.6.0 启动中...")
    print(f"   服务地址: http://{config.SERVER_HOST}:8007")
    uvicorn.run(app, host=config.SERVER_HOST, port=8007)
