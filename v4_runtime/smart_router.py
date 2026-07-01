# v4_runtime/smart_router.py — 增强版智能路由器 + Cowork 保护
# 新建文件，提供与 llm_router 互补的路由功能

import logging
from typing import List, Dict, Any, Optional

logger = logging.getLogger(__name__)

class SmartRouter:
    """
    智能路由器 - 增强版
    判断是否需要调用工具
    增加 Cowork 保护
    """

    def __init__(self):
        self.tool_keywords = [
            "get_time", "create_html_file", "search_web",
            "read_file", "write_file", "execute_command",
            "edit_file", "list_files", "glob", "grep"
        ]
        self.cowork_patterns = [
            "cowork", "mode", "claude agent sdk",
            "lightweight linux vm", "application_details"
        ]

    def route(self, content: str, tools: List[Dict]) -> str:
        """
        路由决策: "tool" 或 "text"
        """
        if not content:
            return "text"

        # Cowork 保护
        if self._is_cowork(content):
            logger.info("Cowork 内容，路由到 text")
            return "text"

        # 长度保护
        if len(content) > 15000:
            return "text"

        # 检测是否包含 DSML 标签
        if any(tag in content for tag in ["<|DSML|tool_calls>", "<tool_calls>"]):
            return "tool"

        # 检测是否包含工具关键词
        content_lower = content.lower()
        for kw in self.tool_keywords:
            if kw in content_lower:
                return "tool"

        # 如果有工具但内容不包含明显关键词，默认 text
        return "text"

    def _is_cowork(self, content: str) -> bool:
        """检测是否为 Cowork 内容"""
        if not content:
            return False
        content_lower = content.lower()
        if "cowork" in content_lower and "mode" in content_lower:
            if any(kw in content_lower for kw in self.cowork_patterns[2:]):
                return True
        return False
