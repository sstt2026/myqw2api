# v4_runtime/llm_router.py — 增强版 LLM 路由器 + Cowork 保护

import logging
from typing import List, Dict, Any, Optional

logger = logging.getLogger(__name__)

class LLMRouter:
    """
    LLM 路由器 - 增强版
    判断输出类型：dsml 或 text
    增加 Cowork 保护
    """

    def __init__(self):
        self.cowork_patterns = [
            "cowork", "mode", "claude agent sdk",
            "lightweight linux vm", "application_details"
        ]

    def route(self, output: str) -> str:
        """
        路由决策: "dsml" 或 "text"
        """
        if not output:
            return "text"

        # Cowork 保护
        if self._is_cowork(output):
            logger.info("Cowork 内容，路由到 text")
            return "text"

        # 长度保护
        if len(output) > 15000:
            return "text"

        if "<|DSML|tool_calls>" in output or "<tool_calls>" in output:
            return "dsml"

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
