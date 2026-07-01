# v4_runtime/executor.py — 增强版执行器 + Cowork 保护

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

class Executor:
    """
    工具执行器 - 增强版
    支持 thinking_block, tool_use, tool_result 等特殊块
    增加 Cowork 保护
    """

    def __init__(self):
        self.registry = {}
        self._registered_tools = set()

    def register(self, name: str, func: callable):
        """注册工具"""
        self.registry[name] = func
        self._registered_tools.add(name)

    def unregister(self, name: str):
        """注销工具"""
        if name in self.registry:
            del self.registry[name]
            self._registered_tools.discard(name)

    async def run(self, block: Dict[str, Any]) -> Dict[str, Any]:
        """
        执行一个块
        """
        block_type = block.get("type")

        # Cowork 保护
        if self._is_cowork_block(block):
            return {"type": "text", "text": block.get("text", "")}

        if block_type == "thinking":
            return await self._run_thinking(block)
        elif block_type == "tool_use":
            return await self._run_tool_use(block)
        elif block_type == "tool_result":
            return await self._run_tool_result(block)
        elif block_type == "text":
            return {"type": "text", "text": block.get("text", "")}
        else:
            logger.warning(f"未知块类型: {block_type}")
            return {"type": "text", "text": str(block)}

    async def _run_thinking(self, block: Dict[str, Any]) -> Dict[str, Any]:
        """处理 thinking 块"""
        return {
            "type": "thinking",
            "thinking": block.get("thinking", "")
        }

    async def _run_tool_use(self, block: Dict[str, Any]) -> Dict[str, Any]:
        """处理 tool_use 块"""
        name = block.get("name", "")
        input_args = block.get("input", {})

        if name not in self.registry:
            logger.warning(f"工具未注册: {name}")
            return {
                "type": "tool_result",
                "tool_call_id": block.get("id", ""),
                "content": f"错误: 工具 '{name}' 未注册",
                "is_error": True
            }

        try:
            func = self.registry[name]
            # 支持异步和同步
            if asyncio.iscoroutinefunction(func):
                result = await func(**input_args)
            else:
                result = func(**input_args)

            return {
                "type": "tool_result",
                "tool_call_id": block.get("id", ""),
                "content": json.dumps(result, ensure_ascii=False) if not isinstance(result, str) else result,
                "is_error": False
            }
        except Exception as e:
            logger.exception(f"工具执行失败: {name}")
            return {
                "type": "tool_result",
                "tool_call_id": block.get("id", ""),
                "content": f"错误: {str(e)}",
                "is_error": True
            }

    async def _run_tool_result(self, block: Dict[str, Any]) -> Dict[str, Any]:
        """处理 tool_result 块（直接透传）"""
        return {
            "type": "tool_result",
            "tool_call_id": block.get("tool_call_id", ""),
            "content": block.get("content", ""),
            "is_error": block.get("is_error", False)
        }

    def _is_cowork_block(self, block: Dict[str, Any]) -> bool:
        """检测是否为 Cowork 块"""
        text = block.get("text", "") or block.get("thinking", "") or block.get("content", "")
        if not text:
            return False
        text_lower = text.lower()
        if "cowork" in text_lower and "mode" in text_lower:
            if any(kw in text_lower for kw in ["claude agent sdk", "lightweight linux vm", "application_details"]):
                return True
        if len(text) > 15000:
            return True
        return False
