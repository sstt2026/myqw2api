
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
from toolcall import build_dsml_system_prompt, parse_tool_calls, dsml_to_anthropic_tool_use, convert_messages_for_qwen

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

# 工具调用功能已迁移至 toolcall.py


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
            stream=stream,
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

def extract_sse_data(line: str) -> dict:
    """从SSE行中提取content、thinking、usage和tool_calls，返回 {'content': str, 'thinking': str, 'usage': dict, 'tool_calls': list}"""
    if not line.startswith("data:"):
        return {"content": "", "thinking": "", "usage": {}, "tool_calls": []}
    data_str = line[5:].strip()
    if data_str in ("true", "[DONE]"):
        return {"content": "", "thinking": "", "usage": {}, "tool_calls": []}
    try:
        data = json.loads(data_str)
        # 调试：打印完整的 data 对象
        logger.info(f"[extract_sse_data] 完整 data: {json.dumps(data, ensure_ascii=False)[:500]}")
        msgs = data.get("data", {}).get("messages", [])
        if msgs:
            logger.info(f"[extract_sse_data] msgs[0] keys: {list(msgs[0].keys()) if msgs else []}")
            logger.info(f"[extract_sse_data] msgs[0] content: {msgs[0].get('content', '')[:200] if msgs else ''}")
        content = msgs[-1].get("content", "") if msgs else ""
        data_obj = data.get("data", {})

        # 提取 tool_calls
        tool_calls = []
        if msgs:
            msg = msgs[-1]
            tool_calls = msg.get("tool_calls", [])
            if tool_calls:
                logger.info(f"[extract_sse_data] 提取到 tool_calls: {json.dumps(tool_calls, ensure_ascii=False)}")
            else:
                # 尝试从 content 中解析工具调用标记
                content_text = msg.get("content", "")
                if content_text and "tool_calls" in content_text:
                    logger.info(f"[extract_sse_data] content 中包含 tool_calls: {content_text[:200]}")

        # ... 其余代码保持不变 ...

        # 优先从 meta_data.multi_load 中提取 think_content
        think_content = ""
        if msgs:
            msg = msgs[-1]
            meta_data = msg.get("meta_data", {})
            # 调试日志：打印 meta_data 的结构
            if meta_data:
                logger.info(f"[extract_sse_data] meta_data keys: {list(meta_data.keys())}")
                multi_load = meta_data.get("multi_load", [])
                logger.info(f"[extract_sse_data] multi_load length: {len(multi_load)}")
                if multi_load:
                    logger.info(f"[extract_sse_data] multi_load sample: {multi_load[:2]}")
            else:
                logger.info("[extract_sse_data] meta_data is empty")
            multi_load = meta_data.get("multi_load", [])
            for item in multi_load:
                if item.get("type") == "multimodal_chat_think":
                    think_content = item.get("content", {}).get("think_content", "")
                    if think_content:
                        logger.info(f"[extract_sse_data] 提取到 think_content: {think_content[:100]}...")
                        break

        reasoning = ""
        cleaned_content = content

        # 如果从 multi_load 提取到了思考内容，直接使用
        if think_content:
            reasoning = think_content
            # 从 content 中移除标记
            cleaned_content = re.sub(r'\[\(multimodal_chat_think_\d+\)\]', '', content).strip()
        else:
            # 否则尝试从 content 中解析标记
            if content:
                # 1. 标准 thinking 标记
                thinking_match = re.search(r'<!--\s*(?:thinking|思考)\s*-->(.*?)<!--\s*/(?:thinking|思考)\s*-->', content, re.DOTALL)
                if thinking_match:
                    reasoning = thinking_match.group(1).strip()
                    cleaned_content = re.sub(r'<!--\s*(?:thinking|思考)\s*-->.*?<!--\s*/(?:thinking|思考)\s*-->', '', content, flags=re.DOTALL).strip()
                else:
                    # 2. Qwen 思考标记：[(multimodal_chat_think_数字)] 后面跟着思考内容
                    end_only_match = re.search(r'\[\(multimodal_chat_think_\d+\)\](.*?)$', content, re.DOTALL)
                    if end_only_match:
                        reasoning = end_only_match.group(1).strip()
                        cleaned_content = re.sub(r'\[\(multimodal_chat_think_\d+\)\]', '', content).strip()
                    else:
                        full_match = re.search(r'\[\(multimodalchatthink_\d+\)\](.*?)\[\(multimodal_chat_think_\d+\)\]', content, re.DOTALL)
                        if full_match:
                            reasoning = full_match.group(1).strip()
                            cleaned_content = re.sub(r'\[\(multimodalchatthink_\d+\)\].*?\[\(multimodal_chat_think_\d+\)\]', '', content, flags=re.DOTALL).strip()
                        else:
                            start_only_match = re.search(r'\[\(multimodalchatthink_\d+\)\](.*?)$', content, re.DOTALL)
                            if start_only_match:
                                reasoning = start_only_match.group(1).strip()
                                cleaned_content = re.sub(r'\[\(multimodalchatthink_\d+\)\]', '', content).strip()

        # 如果从 content 中没有解析到思考内容，再尝试从 reasoning 字段获取
        if not reasoning:
            reasoning = data_obj.get("reasoning", "") or data.get("reasoning", "")
            if not reasoning:
                final_content = content
            else:
                final_content = content
        else:
            final_content = cleaned_content if cleaned_content else content

        content = final_content
        usage = data_obj.get("usage", {}) or data.get("usage", {})
        return {"content": content, "thinking": reasoning, "usage": usage, "tool_calls": tool_calls}
    except Exception as e:
        logger.warning(f"[extract_sse_data] 解析异常: {e}")
        return {"content": "", "thinking": "", "usage": {}, "tool_calls": []}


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
    tools = req_data.get("tools", [])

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
        # 流式分支：使用 extract_sse_data 逐行解析，提取思考内容和最终内容
        result = await send_chat(messages, model, stream=True, tools=tools)
        if "error" in result:
            raise HTTPException(status_code=502, detail=result["error"])
        resp = result["response"]
        http_client = result["client"]

        thinking = ""
        content_buffer = ""
        full_usage = {}
        tool_calls_list = []
        try:
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str in ("true", "[DONE]"):
                    continue
                try:
                    sse_data = extract_sse_data(line)
                    if sse_data.get("thinking") and not thinking:
                        thinking = sse_data["thinking"]
                    if sse_data.get("content"):
                        content_buffer = sse_data["content"]
                    if sse_data.get("usage"):
                        full_usage = sse_data["usage"]
                    if sse_data.get("tool_calls"):
                        tool_calls_list = sse_data["tool_calls"]
                except:
                    pass
                if is_sse_complete(line):
                    break
        finally:
            await resp.aclose()
            await http_client.aclose()

        # 构建 content_blocks
        content_blocks = []
        if thinking:
            content_blocks.append({"type": "thinking", "thinking": thinking})
        if content_buffer:
            content_blocks.append({"type": "text", "text": content_buffer})
        # 添加 tool_calls 支持
        for tc in tool_calls_list:
            content_blocks.append({
                "type": "tool_use",
                "id": tc.get("id", ""),
                "name": tc.get("function", {}).get("name", ""),
                "input": json.loads(tc.get("function", {}).get("arguments", "{}")),
            })
        if not content_blocks:
            content_blocks.append({"type": "text", "text": content_buffer or ""})

        async def stream_events():
            yield {
                "event": "message",
                "data": json.dumps({
                    "id": completion_id,
                    "type": "message",
                    "role": "assistant",
                    "model": model,
                    "content": content_blocks,
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                    "usage": full_usage or {
                        "input_tokens": sum(len(m.get("content", "")) // 2 for m in messages),
                        "output_tokens": len(content_buffer) // 2,
                    },
                }, ensure_ascii=False),
            }

        return EventSourceResponse(stream_events(), headers={"Access-Control-Allow-Origin": "*"})

    else:
        # 非流式分支：使用 extract_sse_data 逐行解析，提取思考内容和最终内容
        thinking = ""
        content_buffer = ""
        full_usage = {}
        tool_calls_list = []
        try:
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str in ("true", "[DONE]"):
                    continue
                try:
                    sse_data = extract_sse_data(line)
                    if sse_data.get("thinking") and not thinking:
                        thinking = sse_data["thinking"]
                    if sse_data.get("content"):
                        content_buffer = sse_data["content"]
                    if sse_data.get("usage"):
                        full_usage = sse_data["usage"]
                    if sse_data.get("tool_calls"):
                        tool_calls_list = sse_data["tool_calls"]
                except:
                    pass
                if is_sse_complete(line):
                    break
        finally:
            await resp.aclose()
            await http_client.aclose()

        # 构建 content_blocks
        content_blocks = []
        if thinking:
            content_blocks.append({"type": "thinking", "thinking": thinking})
        if content_buffer:
            content_blocks.append({"type": "text", "text": content_buffer})
        # 添加 tool_calls 支持
        for tc in tool_calls_list:
            content_blocks.append({
                "type": "tool_use",
                "id": tc.get("id", ""),
                "name": tc.get("function", {}).get("name", ""),
                "input": json.loads(tc.get("function", {}).get("arguments", "{}")),
            })
        if not content_blocks:
            content_blocks.append({"type": "text", "text": content_buffer or ""})

        return JSONResponse({
            "id": completion_id,
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": content_blocks,
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": full_usage or {
                "input_tokens": sum(len(m.get("content", "")) // 2 for m in messages),
                "output_tokens": len(content_buffer) // 2,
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
    logger.info(f"[工具定义] tools: {tools}")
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
        full_thinking = ""
        full_usage = {}
        try:
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                sse_data = extract_sse_data(line)
                if sse_data["content"]:
                    full_content = sse_data["content"]
                if sse_data["thinking"]:
                    full_thinking = sse_data["thinking"]
                if sse_data.get("usage"):
                    full_usage = sse_data["usage"]
                if is_sse_complete(line):
                    break
        finally:
            await resp.aclose()
            await http_client.aclose()

        # 如果已经通过 reasoning 字段提取了思考内容，从 content 中移除思考标记
        if full_thinking:
            full_content = re.sub(r'<!--\s*(?:thinking|思考)\s*-->.*?<!--\s*/(?:thinking|思考)\s*-->', '', full_content, flags=re.DOTALL).strip()

        # 构建内容块
        blocks = []
        if full_thinking:
            blocks.append({"type": "thinking", "thinking": full_thinking})

        tool_names = [t.get("name") for t in tools if t.get("name")]
        content_blocks = dsml_to_anthropic_tool_use(full_content, tool_names)
        blocks.extend(content_blocks)
        logger.info(f"[工具解析] full_content: {full_content[:200]}, full_thinking: {full_thinking[:100]}, blocks: {blocks}")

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
                        "content_block": block,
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
                elif block.get("type") == "thinking":
                    yield {
                        "event": "content_block_delta",
                        "data": json.dumps({
                            "type": "content_block_delta",
                            "index": idx,
                            "delta": {"type": "thinking_delta", "thinking": block.get("thinking", "")},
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
            # 使用从 Qwen 提取的真实 usage
            usage = {
                "output_tokens": full_usage.get("output_tokens", len(full_content) // 2),
                "input_tokens": full_usage.get("input_tokens", 0),
            }
            yield {
                "event": "message_delta",
                "data": json.dumps({
                    "type": "message_delta",
                    "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                    "usage": usage,
                }),
            }
            yield {
                "event": "message_stop",
                "data": json.dumps({"type": "message_stop"}),
            }
        return EventSourceResponse(stream_events(), headers={"Access-Control-Allow-Origin": "*"})

    else:
        full_content = ""
        full_thinking = ""
        full_usage = {}
        first_thinking_raw = ""  # 第一条包含思考标记的原始 content
        last_raw_content = ""    # 最后一条原始 content
        try:
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue

                # 独立解析原始 SSE 数据（不依赖 extract_sse_data 的 content 处理）
                raw_content = ""
                usage = {}
                if line.startswith("data:"):
                    data_str = line[5:].strip()
                    if data_str and data_str not in ("true", "[DONE]"):
                        try:
                            data = json.loads(data_str)
                            msgs = data.get("data", {}).get("messages", [])
                            if msgs:
                                raw_content = msgs[-1].get("content", "")
                            # 提取 usage
                            data_obj = data.get("data", {})
                            usage = data_obj.get("usage", {}) or data.get("usage", {})
                        except:
                            pass

                # 保存最后一条原始 content
                if raw_content:
                    last_raw_content = raw_content
                    # 保存第一条包含思考标记的原始 content
                    if not first_thinking_raw and "[(multimodal_chat_think_" in raw_content:
                        first_thinking_raw = raw_content

                if usage:
                    full_usage = usage

                if is_sse_complete(line):
                    break
        finally:
            await resp.aclose()
            await http_client.aclose()

        # ===== 从原始 content 中提取思考内容（使用基于位置的方法）=====
        if first_thinking_raw:
            # 找到思考标记的位置
            think_marker_match = re.search(r'\[\(multimodal_chat_think_\d+\)\]', first_thinking_raw)
            if think_marker_match:
                marker_end = think_marker_match.end()
                full_thinking = first_thinking_raw[marker_end:].strip()
                # 从 last_raw_content 中移除标记（如果存在）
                if "[(multimodal_chat_think_" in last_raw_content:
                    full_content = re.sub(r'\[\(multimodal_chat_think_\d+\)\]\s*', '', last_raw_content).strip()
                else:
                    full_content = last_raw_content
                logger.info(f"[思考提取] ✅ 从原始 content 提取到 thinking: {full_thinking[:100]}...")

        # 如果 first_thinking_raw 没有提取到，尝试从 last_raw_content 提取
        if not full_thinking and last_raw_content:
            think_marker_match = re.search(r'\[\(multimodal_chat_think_\d+\)\]', last_raw_content)
            if think_marker_match:
                marker_end = think_marker_match.end()
                full_thinking = last_raw_content[marker_end:].strip()
                full_content = re.sub(r'\[\(multimodal_chat_think_\d+\)\]\s*', '', last_raw_content).strip()
            else:
                # 尝试标准 thinking 标记
                thinking_match = re.search(r'<!--\s*(?:thinking|思考)\s*-->(.*?)<!--\s*/(?:thinking|思考)\s*-->', last_raw_content, re.DOTALL)
                if thinking_match:
                    full_thinking = thinking_match.group(1).strip()
                    full_content = re.sub(r'<!--\s*(?:thinking|思考)\s*-->.*?<!--\s*/(?:thinking|思考)\s*-->', '', last_raw_content, flags=re.DOTALL).strip()
                else:
                    full_content = last_raw_content

        # 如果内容为空，给一个默认回复
        if not full_content and not full_thinking:
            full_content = "（收到消息，但未生成回复）"

        # 构建内容块
        blocks = []
        if full_thinking:
            blocks.append({"type": "thinking", "thinking": full_thinking})

        tool_names = [t.get("name") for t in tools if t.get("name")]
        content_blocks = dsml_to_anthropic_tool_use(full_content, tool_names)
        blocks.extend(content_blocks)
        logger.info(f"[工具解析] full_content: {full_content[:200]}, full_thinking: {full_thinking[:100]}, blocks: {blocks}")

        stop_reason = "stop"
        for block in blocks:
            if block.get("type") == "tool_use":
                stop_reason = "tool_use"
                break

        usage = {
            "input_tokens": full_usage.get("input_tokens", sum(len(m.get("content", "")) // 2 for m in messages)),
            "output_tokens": full_usage.get("output_tokens", len(full_content) // 2),
        }

        response_data = {
            "id": f"msg_{uuid.uuid4().hex[:12]}",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": blocks,
            "stop_reason": "end_turn" if stop_reason == "stop" else "tool_use",
            "stop_sequence": None,
            "usage": usage,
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
