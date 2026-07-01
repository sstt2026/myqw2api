# message_builder.py - 对话内容构造器
# 从 toolcall.py 提取，独立为单一职责模块
# 参考 ds2api 的 buildMessages 逻辑

from typing import List, Dict, Optional

from toolcall import build_dsml_system_prompt


class MessageBuilder:
    """对话内容构造器，参考 ds2api 的 buildMessages 逻辑"""
    def __init__(self, max_history_tokens: int = 4000):
        self.max_history_tokens = max_history_tokens

    def build(
        self,
        messages: List[Dict],
        tools: Optional[List[Dict]] = None,
        history: Optional[List[Dict]] = None
    ) -> List[Dict]:
        """
        构造最终发送给上游的消息列表
        1. 提取并合并 system 消息
        2. 压缩历史（如果超长）
        3. 注入 DSML 提示词（如果有工具）
        4. 返回完整消息列表
        """
        # 0. 规范化 tool_result 消息（参考 ds2api responses_input_items.go）
        normalized_messages = self._normalize_tool_results(messages)

        # 1. 提取 system
        system_content = self._extract_system(normalized_messages)

        # 2. 压缩历史
        history = history or []
        compressed_history = self._compress_history(history)

        # 3. 注入 DSML
        if tools:
            dsml = build_dsml_system_prompt(tools)
            system_content = self._merge_system(system_content, dsml)

        # 4. 构建最终消息列表
        result = []
        if system_content:
            result.append({"role": "system", "content": system_content})

        # 添加压缩后的历史
        result.extend(compressed_history)

        # 添加当前用户消息（如果尚未包含）
        current_user_msgs = [m for m in normalized_messages if m.get('role') == 'user']
        for msg in current_user_msgs:
            # 避免重复添加
            if not any(r.get('content') == msg.get('content') and r.get('role') == 'user' for r in result):
                result.append(msg)

        return result

    def _extract_system(self, messages: List[Dict]) -> str:
        """提取 system 消息内容"""
        for msg in messages:
            if msg.get('role') == 'system':
                content = msg.get('content', '')
                if isinstance(content, str):
                    return content
                elif isinstance(content, list):
                    return ' '.join(
                        item.get('text', '') for item in content
                        if isinstance(item, dict) and item.get('type') == 'text'
                    )
        return ""

    def _merge_system(self, existing: str, dsml: str) -> str:
        """合并现有 system 和 DSML 提示词"""
        if existing:
            return f"{existing}\n\n{dsml}"
        return dsml

    def _compress_history(self, history: List[Dict]) -> List[Dict]:
        """压缩历史消息，按 token 数智能截断（参考 ds2api 的容量限制）"""
        if not history:
            return []

        # 估算 token 数（按字符数 / 2 粗略估算）
        total_tokens = 0
        truncated = []
        # 从最近的消息开始向前遍历
        for msg in reversed(history):
            content = msg.get("content", "")
            if isinstance(content, str):
                tokens = len(content) // 2
            elif isinstance(content, list):
                tokens = sum(
                    len(item.get("text", "")) // 2
                    for item in content
                    if isinstance(item, dict)
                )
            else:
                tokens = 100  # 未知类型，估算

            if total_tokens + tokens > self.max_history_tokens:
                # 超过限制，跳过此消息
                continue

            total_tokens += tokens
            truncated.insert(0, msg)

        # 如果所有消息都超过限制，至少保留最后一条
        if not truncated and history:
            truncated = [history[-1]]

        return truncated

    def _normalize_tool_results(self, messages: List[Dict]) -> List[Dict]:
        """
        规范化 tool_result 消息（参考 ds2api 的 DSML 格式 + Agent 状态机设计）
        将 tool_result 转换为完整的 DSML 结构，包含 status、exit_code、stdout、stderr
        """
        if not messages:
            return messages

        # 第一步：建立 tool_use_id -> name 映射（从 assistant 消息中提取）
        call_name_by_id: Dict[str, str] = {}
        for msg in messages:
            if msg.get('role') == 'assistant':
                content = msg.get('content', [])
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get('type') == 'tool_use':
                            tid = block.get('id', '')
                            name = block.get('name', '')
                            if tid:
                                call_name_by_id[tid] = name

        # 第二步：规范化消息
        normalized = []
        for msg in messages:
            # 如果消息已经是 tool 角色，转换为完整的 DSML tool_result 结构
            if msg.get('role') == 'tool':
                tool_call_id = msg.get('tool_call_id', '')
                name = msg.get('name', '')
                content = msg.get('content', '')
                # 构造完整的 DSML tool_result（从 tool 消息中提取 status 和 exit_code）
                status = msg.get('status', 'success')
                exit_code = msg.get('exit_code', 0)
                stderr = msg.get('stderr', '')
                dsml_text = self._build_dsml_tool_result(name, tool_call_id, content, status, exit_code, content, stderr)
                normalized.append({
                    "role": "user",
                    "content": dsml_text
                })
                print(f"[DEBUG] _normalize_tool_results: 转换 role:tool -> DSML tool_result")
                continue

            content = msg.get('content', [])
            # 如果 content 不是列表，直接保留
            if not isinstance(content, list):
                normalized.append(msg)
                continue

            # 检查是否包含 tool_result 块
            tool_result_blocks = [b for b in content if isinstance(b, dict) and b.get('type') == 'tool_result']
            if not tool_result_blocks:
                normalized.append(msg)
                continue

            # 将每个 tool_result 块转换为完整的 DSML 结构
            for block in tool_result_blocks:
                tool_use_id = block.get('tool_use_id', '')
                name = block.get('name', '')
                if not name and tool_use_id in call_name_by_id:
                    name = call_name_by_id[tool_use_id]
                content_text = block.get('content', '')
                # 构造完整的 DSML tool_result
                dsml_text = self._build_dsml_tool_result(name, tool_use_id, content_text, "success", 0, "", "")
                normalized.append({
                    "role": "user",
                    "content": dsml_text
                })
                print(f"[DEBUG] _normalize_tool_results: 转换 tool_result -> DSML tool_result (name={name})")

        print(f"[DEBUG] _normalize_tool_results: 规范化后消息数={len(normalized)}")
        return normalized

    def _build_dsml_tool_result(self, name: str, tool_use_id: str, content: str, status: str, exit_code: int, stdout: str, stderr: str) -> str:
        """构建完整的 DSML tool_result 结构"""
        return f"""<|DSML|tool_result>
  <|DSML|tool name="{name}">
    <|DSML|status>{status}</|DSML|status>
    <|DSML|exit_code>{exit_code}</|DSML|exit_code>
    <|DSML|tool_use_id><![CDATA[{tool_use_id}]]></|DSML|tool_use_id>
    <|DSML|stdout><![CDATA[{content}]]></|DSML|stdout>
    <|DSML|stderr><![CDATA[{stderr}]]></|DSML|stderr>
  </|DSML|tool>
</|DSML|tool_result>"""
