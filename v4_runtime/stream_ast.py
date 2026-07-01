# v4_runtime/stream_ast.py — 增强版 AST 流式解析 + Cowork 保护

import re
import json
from typing import Dict, Any, Optional, List

class StreamAST:
    """
    流式 AST 解析器 - 增强版
    支持 thinking、tool_use、text 等块
    增加 Cowork 保护
    """

    def __init__(self):
        self.buffer = ""
        self.state = "text"  # text | thinking | tool_use
        self.current_block = None
        self.tool_calls = []

    def feed(self, chunk: str) -> Dict[str, Any]:
        """
        喂入新的文本块，返回解析结果
        """
        if not chunk:
            return {}

        # Cowork 保护
        if self._is_cowork_content(chunk):
            return {"type": "text", "text": chunk}

        self.buffer += chunk

        # 尝试解析 thinking
        thinking = self._extract_thinking()
        if thinking:
            return {"type": "thinking", "text": thinking}

        # 尝试解析 tool_use
        tool = self._extract_tool_use()
        if tool:
            return {"type": "tool_use", **tool}

        # 剩余文本
        if self.buffer:
            return {"type": "text", "text": self.buffer}
        return {}

    def _extract_thinking(self) -> Optional[str]:
        """提取 thinking 内容"""
        pattern = r'<thinking>(.*?)</thinking>'
        match = re.search(pattern, self.buffer, re.DOTALL)
        if match:
            thinking = match.group(1).strip()
            # 移除已提取的部分
            self.buffer = re.sub(pattern, '', self.buffer, flags=re.DOTALL)
            return thinking
        return None

    def _extract_tool_use(self) -> Optional[Dict[str, Any]]:
        """提取 tool_use 内容"""
        # 尝试 DSML
        pattern = r'<\|DSML\|tool_calls\s*>(.*?)</\|DSML\|tool_calls\s*>'
        match = re.search(pattern, self.buffer, re.DOTALL)
        if match:
            block = match.group(1)
            # 解析 invoke
            invoke_pattern = r'<\|DSML\|invoke\s+name\s*=\s*"([^"]+)"\s*>(.*?)</\|DSML\|invoke\s*>'
            invoke_match = re.search(invoke_pattern, block, re.DOTALL)
            if invoke_match:
                name = invoke_match.group(1)
                body = invoke_match.group(2)
                # 提取参数
                param_pattern = r'<\|DSML\|parameter\s+name\s*=\s*"([^"]+)"\s*>(.*?)</\|DSML\|parameter\s*>'
                params = re.findall(param_pattern, body, re.DOTALL)
                args = {}
                for pname, pvalue in params:
                    pvalue = pvalue.strip()
                    # 尝试解析 JSON
                    try:
                        pvalue = json.loads(pvalue)
                    except:
                        pass
                    args[pname] = pvalue
                # 移除已提取的部分
                self.buffer = re.sub(pattern, '', self.buffer, flags=re.DOTALL)
                return {
                    "name": name,
                    "id": f"toolu_{hash(name + str(args)):x}"[:20],
                    "input": args
                }
        return None

    def _is_cowork_content(self, content: str) -> bool:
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

    def reset(self):
        """重置状态"""
        self.buffer = ""
        self.state = "text"
        self.current_block = None
        self.tool_calls = []
