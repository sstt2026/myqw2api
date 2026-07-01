# v4_runtime/scheduler.py — 增强版调度器 + Cowork 保护

import asyncio
import logging
from typing import List, Dict, Any, Optional

logger = logging.getLogger(__name__)

class Scheduler:
    """
    任务调度器 - 增强版
    支持并发执行、依赖管理
    增加 Cowork 保护
    """

    def __init__(self):
        self.graph = None
        self.executor = None

    def set_graph(self, graph):
        """设置工具图"""
        self.graph = graph

    def set_executor(self, executor):
        """设置执行器"""
        self.executor = executor

    async def run(self, blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        调度执行块列表
        """
        if not blocks:
            return []

        # Cowork 保护
        if self._is_cowork_blocks(blocks):
            return blocks

        # 按类型分组
        thinking_blocks = [b for b in blocks if b.get("type") == "thinking"]
        tool_blocks = [b for b in blocks if b.get("type") == "tool_use"]
        result_blocks = [b for b in blocks if b.get("type") == "tool_result"]
        text_blocks = [b for b in blocks if b.get("type") == "text"]

        results = []

        # 处理 thinking（并发）
        if thinking_blocks:
            thinking_tasks = [self.executor.run(b) for b in thinking_blocks]
            thinking_results = await asyncio.gather(*thinking_tasks)
            results.extend(thinking_results)

        # 处理 tool_use（并发）
        if tool_blocks and self.executor:
            tool_tasks = [self.executor.run(b) for b in tool_blocks]
            tool_results = await asyncio.gather(*tool_tasks)
            results.extend(tool_results)

        # 处理 result（直接透传）
        if result_blocks:
            for b in result_blocks:
                result = await self.executor.run(b)
                results.append(result)

        # 处理 text
        if text_blocks:
            for b in text_blocks:
                result = await self.executor.run(b)
                results.append(result)

        return results

    def _is_cowork_blocks(self, blocks: List[Dict]) -> bool:
        """检测块列表中是否包含 Cowork 内容"""
        for block in blocks:
            text = block.get("text", "") or block.get("thinking", "") or block.get("content", "")
            if not text:
                continue
            text_lower = text.lower()
            if "cowork" in text_lower and "mode" in text_lower:
                if any(kw in text_lower for kw in ["claude agent sdk", "lightweight linux vm", "application_details"]):
                    return True
            if len(text) > 15000:
                return True
        return False
