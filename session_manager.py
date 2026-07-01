# session_manager.py - 增强版会话管理器
# 从 server_pure_v3.py 的 ConversationManager 升级
# 支持过期清理、容量限制、历史记录

import hashlib
import time
import uuid
import logging
from typing import Dict, List, Optional

logger = logging.getLogger("qwen2api.session")


class SessionManager:
    """
    内存会话管理器，支持过期清理和容量限制
    参考 ds2api 的 chathistory/store.go 设计
    """
    def __init__(self, max_sessions: int = 1000, ttl_seconds: int = 7200):
        self._sessions: Dict[str, Dict] = {}
        self._max_sessions = max_sessions
        self._ttl = ttl_seconds
        self._cleaned_count = 0

    def _make_session_key(self, messages: List[Dict], model: str) -> str:
        """生成会话 key，基于用户消息和模型"""
        key_parts = []
        for msg in messages[:4]:
            content = msg.get("content", "")
            role = msg.get("role", "")
            if isinstance(content, list):
                content = ' '.join(
                    item.get('text', '') for item in content
                    if isinstance(item, dict) and item.get('type') == 'text'
                )
            key_parts.append(f"{role}:{content[:200]}")
        key_str = f"{model}|{'||'.join(key_parts)}"
        return hashlib.md5(key_str.encode()).hexdigest()

    def get_session(self, messages: List[Dict], model: str) -> Dict:
        """获取或创建会话"""
        self._cleanup_expired()
        session_key = self._make_session_key(messages, model)

        if session_key in self._sessions:
            session = self._sessions[session_key]
            session["last_used"] = time.time()
            return session

        # 创建新会话
        session = {
            "session_id": str(uuid.uuid4()).replace("-", ""),
            "topic_id": str(uuid.uuid4()).replace("-", "")[:32],
            "created_at": time.time(),
            "last_used": time.time(),
            "history": [],  # 存储历史消息
        }

        # 容量限制：淘汰最旧会话
        if len(self._sessions) >= self._max_sessions:
            oldest_key = min(self._sessions, key=lambda k: self._sessions[k]["last_used"])
            old_session = self._sessions.pop(oldest_key)
            logger.debug(f"[SessionManager] 淘汰最旧会话: {oldest_key}, 创建于 {old_session.get('created_at', 0)}")

        self._sessions[session_key] = session
        logger.debug(f"[SessionManager] 创建新会话: {session['session_id']}, 当前总数: {len(self._sessions)}")
        return session

    def update_history(self, session_key: str, new_messages: List[Dict]):
        """更新会话历史"""
        if session_key in self._sessions:
            self._sessions[session_key]["history"].extend(new_messages)
            self._sessions[session_key]["last_used"] = time.time()

    def get_history(self, session_key: str) -> List[Dict]:
        """获取会话历史"""
        if session_key in self._sessions:
            return self._sessions[session_key].get("history", [])
        return []

    def _cleanup_expired(self):
        """清理过期会话"""
        now = time.time()
        expired = [
            k for k, v in self._sessions.items()
            if now - v.get("last_used", 0) > self._ttl
        ]
        for k in expired:
            del self._sessions[k]
            self._cleaned_count += 1
        if expired:
            logger.debug(f"[SessionManager] 清理过期会话: {len(expired)} 个")

    def get_stats(self) -> Dict:
        """获取会话统计"""
        return {
            "total": len(self._sessions),
            "max": self._max_sessions,
            "ttl": self._ttl,
            "cleaned_total": self._cleaned_count,
        }

    def clear(self):
        """清空所有会话"""
        count = len(self._sessions)
        self._sessions.clear()
        logger.info(f"[SessionManager] 清空所有会话: {count} 个")
