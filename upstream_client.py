# upstream_client.py - Qwen 上游客户端
# 从 server_pure_v3.py 提取核心逻辑，封装为独立组件
# 保持所有数据结构和签名逻辑完全不变

import asyncio
import hashlib
import hmac
import json
import random
import time
import uuid
import base64
import logging
from pathlib import Path
from typing import Optional, List, Dict, Any

import httpx

import config
from toolcall import build_dsml_system_prompt

logger = logging.getLogger("qwen2api.upstream")


# ============================================================
# 工具函数（与 server_pure_v3.py 保持一致）
# ============================================================

def random_string(length=11) -> str:
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    return "".join(random.choice(chars) for _ in range(length))


def hmac_sha256_b64(key: str, message: str) -> str:
    sig = hmac.new(key.encode(), message.encode(), hashlib.sha256).digest()
    return base64.b64encode(sig).decode()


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
# Baxia 签名客户端（与 server_pure_v3.py 完全一致）
# ============================================================

class BaxiaClient:
    """Qwen API 签名客户端 - 从 server_pure_v3.py 提取，保持不变"""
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
                logger.warning(f"Baxia 初始化失败: {e}")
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
            except Exception as e:
                logger.warning(f"Baxia 刷新失败: {e}")


# ============================================================
# Qwen 上游客户端
# ============================================================

class QwenUpstreamClient:
    """
    Qwen 上游客户端 - 封装所有与 Qwen API 的交互
    保持与 server_pure_v3.py 中 send_chat 完全一致的数据结构和逻辑
    """
    def __init__(self):
        self.baxia = BaxiaClient()

    async def send(
        self,
        messages: List[Dict],
        model: str,
        stream: bool = True,
        tools: Optional[List[Dict]] = None,
    ) -> Dict[str, Any]:
        """
        发送请求到 Qwen 上游
        返回值: {"response": httpx.Response, "stream": bool, "client": httpx.AsyncClient}
               或 {"error": str}
        """
        # 模型映射（与 server_pure_v3.py 保持一致）
        MODEL_MAPPING = {
            "claude-Qwen3.7-Max": "Qwen3.7-Max",
            "claude-Qwen3.5-Flash": "Qwen3.5-Flash",
            "claude-Qwen3-Max": "Qwen3-Max",
            "claude-Qwen3-Max-Thinking-Preview": "Qwen3-Max-Thinking-Preview",
            "claude-Qwen3-Max-Thinking": "Qwen3-Max-Thinking",
            "claude-Qwen3-Coder": "Qwen3-Coder",
        }
        if model.startswith("claude-"):
            model = MODEL_MAPPING.get(model, model)

        if not self.baxia.initialized:
            success = await self.baxia.init()
            if not success:
                return {"error": "Baxia 初始化失败"}

        # 构建 Qwen 消息（与 send_chat 完全一致）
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
                "role": role,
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

        # 会话 ID（每次新会话，与 send_chat 一致）
        session_id = str(uuid.uuid4()).replace("-", "")
        topic_id = str(uuid.uuid4()).replace("-", "")[:32]

        req_id = str(uuid.uuid4()).replace("-", "")[:32]
        parent_req_id = "0"
        relate_req_id = str(uuid.uuid4()).replace("-", "")

        # 构建请求体（与 send_chat 完全一致）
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
            "stream": stream,
        }

        body_str = json.dumps(body, ensure_ascii=False)
        logger.info(f"[QwenUpstream] 请求: model={model}, stream={stream}, msg_count={len(qwen_messages)}")
        # 调试：打印实际发送的 messages
        logger.info(f"[QwenUpstream] qwen_messages: {json.dumps(qwen_messages, ensure_ascii=False)[:2000]}")

        query_params_str = "biz_id,chat_client,device,fe_version,fr,la,nonce,pr,timestamp,tz,ut,ve,wv"
        nonce = random_string(11)
        timestamp = str(int(time.time() * 1000))

        sign_headers = self.baxia.sign(query_params_str, body_str)
        if not sign_headers:
            return {"error": "签名失败"}

        url_params = (
            f"biz_id=ai_qwen&chat_client=h5&device=pc&fe_version=1.0.0&fr=h5&la=zh-CN"
            f"&nonce={nonce}&pr=qwen&timestamp={timestamp}&tz=Asia%2FShanghai"
            f"&ut={self.baxia.device_id}&ve={self.baxia.version}&wv={self.baxia.version}"
            f"&stream={str(stream).lower()}"
        )
        url = f"https://chat2.qianwen.com/api/v2/chat?{url_params}"

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream, text/plain, */*",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Origin": "https://www.qianwen.com",
            "Referer": f"https://www.qianwen.com/chat/{session_id}",
            "Cookie": config.QWEN_COOKIES,
            "x-device-id": self.baxia.device_id,
            "x-chat-id": req_id,
            "x-platform": "pc_tongyi",
            "x-csrf-token": "",
            **sign_headers,
        }

        client = httpx.AsyncClient(timeout=httpx.Timeout(120.0), verify=False)
        try:
            resp = await client.send(
                client.build_request("POST", url, headers=headers, content=body_str.encode()),
                stream=stream,
            )
            if resp.status_code != 200:
                error_text = await resp.aread()
                error_str = error_text.decode()[:2000]
                await resp.aclose()
                logger.error(f"Qwen 返回错误 {resp.status_code}: {error_str}")
                return {"error": f"HTTP {resp.status_code}: {error_str}"}
            return {"response": resp, "stream": stream, "client": client}
        except Exception as e:
            await client.aclose()
            logger.error(f"Qwen 请求异常: {e}")
            return {"error": str(e)}

    async def close(self):
        """清理资源"""
        pass


# ============================================================
# 兼容函数：保持与 send_chat 相同的调用方式
# ============================================================

_default_client = None


def get_default_client() -> QwenUpstreamClient:
    global _default_client
    if _default_client is None:
        _default_client = QwenUpstreamClient()
    return _default_client
