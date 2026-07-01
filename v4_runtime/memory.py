# v4_runtime/memory.py — 增强版状态管理 + Cowork 保护

import logging
from typing import Any, Dict, List, Optional
from collections import defaultdict

logger = logging.getLogger(__name__)

class Memory:
    """
    状态管理 - 增强版
    支持写入、读取、聚合
    增加 Cowork 保护
    """

    def __init__(self):
        self.store = defaultdict(list)
        self._cowork_flag = False

    def write(self, key: str, value: Any):
        """写入数据"""
        # Cowork 保护
        if self._is_cowork_value(value):
            self._cowork_flag = True
            # 标记为 cowok，但不存储
            return
        self.store[key].append(value)

    def read(self, key: str) -> List[Any]:
        """读取数据"""
        return self.store.get(key, [])

    def clear(self, key: Optional[str] = None):
        """清空数据"""
        if key:
            self.store[key] = []
        else:
            self.store.clear()
            self._cowork_flag = False

    def aggregate_thinking(self) -> str:
        """聚合所有 thinking 内容"""
        thinking = self.read("thinking")
        return "\n".join(str(t) for t in thinking)

    def aggregate_tool_results(self) -> List[Dict]:
        """聚合所有 tool_result"""
        return self.read("tool_result")

    def get_all(self) -> Dict[str, List[Any]]:
        """获取所有数据"""
        return dict(self.store)

    def is_cowork(self) -> bool:
        """检测是否处于 Cowork 模式"""
        return self._cowork_flag

    def _is_cowork_value(self, value: Any) -> bool:
        """检测值是否包含 Cowork 内容"""
        if not isinstance(value, (str, dict, list)):
            return False
        text = ""
        if isinstance(value, str):
            text = value
        elif isinstance(value, dict):
            text = value.get("text", "") or value.get("thinking", "") or value.get("content", "")
        elif isinstance(value, list):
            for item in value:
                if self._is_cowork_value(item):
                    return True
        if not text:
            return False
        text_lower = text.lower()
        if "cowork" in text_lower and "mode" in text_lower:
            if any(kw in text_lower for kw in ["claude agent sdk", "lightweight linux vm", "application_details"]):
                return True
        if len(text) > 15000:
            return True
        return False
