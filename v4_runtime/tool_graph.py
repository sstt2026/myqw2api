# v4_runtime/tool_graph.py — 增强版工具依赖图 + Cowork 保护

import logging
from typing import List, Dict, Any, Optional, Set

logger = logging.getLogger(__name__)

class ToolGraph:
    """
    工具依赖图 - 增强版
    支持任务排序、依赖管理
    增加 Cowork 保护
    """

    def __init__(self):
        self.nodes = {}
        self.edges = {}
        self._cowork_flag = False

    def add_node(self, block: Dict[str, Any]) -> str:
        """添加节点"""
        block_id = block.get("id", f"node_{len(self.nodes)}")
        self.nodes[block_id] = block
        self.edges[block_id] = []
        return block_id

    def add_edge(self, from_id: str, to_id: str):
        """添加依赖边"""
        if from_id in self.edges and to_id in self.nodes:
            if to_id not in self.edges[from_id]:
                self.edges[from_id].append(to_id)

    def order(self) -> List[str]:
        """
        拓扑排序
        """
        if self._cowork_flag:
            return list(self.nodes.keys())

        # 简单排序：thinking -> tool_use -> tool_result -> other
        thinking = []
        tool_use = []
        tool_result = []
        other = []

        for node_id, block in self.nodes.items():
            block_type = block.get("type")
            if block_type == "thinking":
                thinking.append(node_id)
            elif block_type == "tool_use":
                tool_use.append(node_id)
            elif block_type == "tool_result":
                tool_result.append(node_id)
            else:
                other.append(node_id)

        return thinking + tool_use + tool_result + other

    def is_cowork(self) -> bool:
        return self._cowork_flag

    def set_cowork(self, flag: bool):
        self._cowork_flag = flag
