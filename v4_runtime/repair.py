# v4_runtime/repair.py — 增强版修复器 + Cowork 保护

import re
import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

class Repair:
    """
    修复器 - 增强版
    修复 malformed DSML、markdown 围栏、嵌套 XML 等
    增加 Cowork 保护
    """

    def __init__(self):
        self.cowork_patterns = [
            r'cowork.*?mode',
            r'claude agent sdk',
            r'lightweight linux vm',
            r'application_details',
        ]

    def fix(self, content: str) -> str:
        """
        修复内容
        """
        if not content:
            return content

        # Cowork 保护
        if self._is_cowork(content):
            return content

        # 1. 移除 Markdown 围栏
        content = self._strip_fences(content)

        # 2. 修复嵌套 DSML 标签
        content = self._fix_nested_tags(content)

        # 3. 修复 CDATA 转义
        content = self._fix_cdata(content)

        # 4. 修复未闭合标签
        content = self._fix_unclosed_tags(content)

        return content

    def _strip_fences(self, text: str) -> str:
        """移除 Markdown 围栏"""
        lines = text.splitlines(keepends=True)
        result = []
        in_fence = False
        marker = ""
        for line in lines:
            stripped = line.lstrip()
            if not in_fence:
                if len(stripped) >= 3 and stripped[0] in ('`', '~'):
                    marker = stripped[0] * 3
                    if stripped.startswith(marker):
                        in_fence = True
                        continue
                result.append(line)
            else:
                if stripped.startswith(marker):
                    in_fence = False
                    marker = ""
                    continue
        return ''.join(result)

    def _fix_nested_tags(self, text: str) -> str:
        """修复嵌套 DSML 标签"""
        # 将 </|DSML|tool_calls> 闭合
        text = re.sub(r'</?\|?DSML\|?tool_calls\s*>', '<|DSML|tool_calls>', text)
        text = re.sub(r'</?\|?DSML\|?invoke\s*>', '</|DSML|invoke>', text)
        text = re.sub(r'</?\|?DSML\|?parameter\s*>', '</|DSML|parameter>', text)
        return text

    def _fix_cdata(self, text: str) -> str:
        """修复 CDATA 转义"""
        # 处理 ]]><![CDATA[> 嵌套
        text = re.sub(r'\]\]\]\]><!\[CDATA\[>', ']]]]><![CDATA[>', text)
        text = re.sub(r'\]\]\]><![CDATA\[>', ']]]]><![CDATA[>', text)
        return text

    def _fix_unclosed_tags(self, text: str) -> str:
        """修复未闭合标签"""
        # 简单补全
        open_count = text.count('<|DSML|tool_calls>')
        close_count = text.count('</|DSML|tool_calls>')
        if open_count > close_count:
            text += '</|DSML|tool_calls>'
        return text

    def _is_cowork(self, content: str) -> bool:
        """检测是否为 Cowork 内容"""
        if not content:
            return False
        content_lower = content.lower()
        if "cowork" in content_lower and "mode" in content_lower:
            if any(kw in content_lower for kw in ["claude agent sdk", "lightweight linux vm", "application_details"]):
                return True
        if len(content) > 15000:
            return True
        return False
