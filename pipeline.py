# pipeline.py - 完整处理链路
# 参考 ds2api 的 completionruntime 设计
# 串联：校验 → 构建 → 调用 → 响应 → 保存

import copy
import json
import logging
import re
import time
import uuid
import hashlib
from typing import AsyncGenerator, List, Dict, Optional, Any

from upstream_client import QwenUpstreamClient
from session_manager import SessionManager
from message_builder import MessageBuilder
from toolcall import parse_tool_calls, dsml_to_anthropic_tool_use

logger = logging.getLogger("qwen2api.pipeline")


# ============================================================
# SSE 解析函数（从 server_pure_v3.py 提取，保持完全一致）
# ============================================================

def _extract_sse_data(line: str) -> dict:
    """从SSE行中提取content、thinking、usage和tool_calls"""
    if not line.startswith("data:"):
        return {"content": "", "thinking": "", "usage": {}, "tool_calls": []}
    data_str = line[5:].strip()
    if data_str in ("true", "[DONE]"):
        return {"content": "", "thinking": "", "usage": {}, "tool_calls": []}
    try:
        data = json.loads(data_str)
        msgs = data.get("data", {}).get("messages", [])
        content_parts = []
        for msg in msgs:
            if msg.get("mime_type") == "text/plain" or msg.get("content"):
                msg_content = msg.get("content", "")
                if msg_content:
                    content_parts.append(msg_content)
        content = "".join(content_parts) if content_parts else ""
        data_obj = data.get("data", {})

        tool_calls = []
        if msgs:
            msg = msgs[-1]
            tool_calls = msg.get("tool_calls", [])

        think_content = ""
        if msgs:
            msg = msgs[-1]
            meta_data = msg.get("meta_data", {})
            multi_load = meta_data.get("multi_load", [])
            for item in multi_load:
                if item.get("type") == "multimodal_chat_think":
                    think_content = item.get("content", {}).get("think_content", "")
                    break

        reasoning = ""
        cleaned_content = content

        if think_content:
            reasoning = think_content
            cleaned_content = re.sub(r'\[\(multimodal_chat_think_\d+\)\]', '', content).strip()
        else:
            if content:
                thinking_match = re.search(r'<!--\s*(?:thinking|思考)\s*-->(.*?)<!--\s*/(?:thinking|思考)\s*-->', content, re.DOTALL)
                if thinking_match:
                    reasoning = thinking_match.group(1).strip()
                    cleaned_content = re.sub(r'<!--\s*(?:thinking|思考)\s*-->.*?<!--\s*/(?:thinking|思考)\s*-->', '', content, flags=re.DOTALL).strip()
                else:
                    end_only_match = re.search(r'\[\(multimodal_chat_think_\d+\)\](.*?)$', content, re.DOTALL)
                    if end_only_match:
                        reasoning = end_only_match.group(1).strip()
                        cleaned_content = re.sub(r'\[\(multimodal_chat_think_\d+\)\]', '', content).strip()
                    else:
                        full_match = re.search(r'\[\(multimodalchatthink_\d+\)\](.*?)\[\(multimodal_chat_think_\d+\)\]', content, re.DOTALL)
                        if full_match:
                            reasoning = full_match.group(1).strip()
                            cleaned_content = re.sub(r'\[\(multimodalchatthink_\d+\)\].*?\[\(multimodal_chat_think_\d+\)\]', '', content, flags=re.DOTALL).strip()
                        else:
                            start_only_match = re.search(r'\[\(multimodalchatthink_\d+\)\](.*?)$', content, re.DOTALL)
                            if start_only_match:
                                reasoning = start_only_match.group(1).strip()
                                cleaned_content = re.sub(r'\[\(multimodalchatthink_\d+\)\]', '', content).strip()

        if not reasoning:
            reasoning = data_obj.get("reasoning", "") or data.get("reasoning", "")
            final_content = content
        else:
            final_content = cleaned_content if cleaned_content else content

        if not final_content and reasoning:
            final_content = reasoning
            reasoning = ""

        usage = data_obj.get("usage", {}) or data.get("usage", {})
        return {"content": final_content, "thinking": reasoning, "usage": usage, "tool_calls": tool_calls}
    except Exception as e:
        logger.warning(f"[pipeline] SSE解析异常: {e}")
        return {"content": "", "thinking": "", "usage": {}, "tool_calls": []}


def _is_sse_complete(line: str) -> bool:
    if not line.startswith("data:"):
        return False
    data_str = line[5:].strip()
    if data_str == "true":
        return True
    try:
        data = json.loads(data_str)
        msgs = data.get("data", {}).get("messages", [])
        if msgs:
            return msgs[-1].get("status") == "complete"
    except:
        pass
    return False


# ============================================================
# Pipeline 类
# ============================================================

class Pipeline:
    """
    完整处理链路：校验 → 构建 → 调用 → 响应 → 保存
    参考 ds2api 的 completionruntime 设计
    """
    def __init__(
        self,
        session_manager: Optional[SessionManager] = None,
        message_builder: Optional[MessageBuilder] = None,
        upstream_client: Optional[QwenUpstreamClient] = None,
        max_history_tokens: int = 4000,
    ):
        self.session_manager = session_manager or SessionManager()
        self.message_builder = message_builder or MessageBuilder(max_history_tokens)
        self.upstream_client = upstream_client or QwenUpstreamClient()
        self.max_history_tokens = max_history_tokens

    async def execute(
        self,
        messages: List[Dict],
        model: str,
        stream: bool = True,
        tools: Optional[List[Dict]] = None,
        **kwargs,
    ) -> AsyncGenerator[Dict, None]:
        """
        执行完整处理链路
        1. 校验输入
        2. 获取/创建会话
        3. 构建消息（含 DSML 注入、历史压缩）
        4. 调用上游
        5. 解析响应（SSE 流）
        6. 解析工具调用
        7. 输出标准化响应
        8. 保存会话历史
        """
        start_time = time.time()
        session_key = None

        try:
            # 1. 校验
            if not messages:
                yield {"type": "error", "message": "messages is required"}
                return

            # 2. 获取会话
            session = self.session_manager.get_session(messages, model)
            session_key = self._make_session_key(messages, model)
            logger.info(f"[Pipeline] 会话: session_id={session.get('session_id')}, topic_id={session.get('topic_id')}")

            # 3. 构建消息
            final_messages = self.message_builder.build(
                messages=copy.deepcopy(messages),
                tools=tools,
                history=session.get("history", [])
            )
            logger.info(f"[Pipeline] 构建后消息数: {len(final_messages)}")

            # 4. 调用上游
            result = await self.upstream_client.send(
                messages=final_messages,
                model=model,
                stream=True,  # 始终流式获取，由上层决定透传方式
                tools=tools,
            )

            if "error" in result:
                yield {"type": "error", "message": result["error"]}
                return

            resp = result["response"]
            http_client = result["client"]

            # 5. 解析响应并流式输出
            full_content = ""
            full_thinking = ""
            full_usage = {}

            try:
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str in ("true", "[DONE]"):
                        continue

                    sse_data = _extract_sse_data(line)

                    if sse_data.get("content"):
                        full_content += sse_data["content"]
                    if sse_data.get("thinking"):
                        full_thinking += sse_data["thinking"]
                    if sse_data.get("usage"):
                        full_usage = sse_data["usage"]

                    # 透传原始内容给上层
                    if stream:
                        yield {
                            "type": "content_block_delta",
                            "delta": {"text": sse_data.get("content", "")},
                            "thinking": sse_data.get("thinking", ""),
                            "raw": sse_data,
                        }

                    if _is_sse_complete(line):
                        break
            finally:
                await resp.aclose()
                await http_client.aclose()

            # 6. 解析工具调用
            parsed_calls = parse_tool_calls(full_content)
            # 使用协议转换函数：将 Qwen tool_calls 格式转为 Anthropic tool_use 格式
            from toolcall import tool_calls_to_tool_use
            tool_uses = tool_calls_to_tool_use(parsed_calls)

            # 7. 构建最终响应
            blocks = []
            if full_thinking:
                blocks.append({"type": "thinking", "thinking": full_thinking})
            if tool_uses:
                blocks.extend(tool_uses)
                stop_reason = "tool_use"
            elif full_content:
                blocks.append({"type": "text", "text": full_content})
                stop_reason = "end_turn"
            else:
                blocks.append({"type": "text", "text": "（未收到有效回复）"})
                stop_reason = "end_turn"

            # 7.5 发送 message_delta 事件（参考 ds2api stream_runtime_finalize.go）
            if stream:
                yield {
                    "type": "message_delta",
                    "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                    "usage": {"output_tokens": full_usage.get("output_tokens", 0)},
                }

            # 8. 保存会话历史
            new_history = [
                msg for msg in final_messages
                if msg.get('role') in ('user', 'assistant')
            ]
            if session_key:
                self.session_manager.update_history(session_key, new_history)

            # 9. 输出最终结果
            # ======== 协议校验：确保返回格式符合 Anthropic 规范 ========
            # 检查 tool_use 块是否完整
            for block in blocks:
                if block.get("type") == "tool_use":
                    if not block.get("id"):
                        import uuid
                        block["id"] = f"toolu_{uuid.uuid4().hex[:24]}"
                    if not block.get("type"):
                        block["type"] = "tool_use"
                    if not block.get("name"):
                        block["name"] = "unknown_tool"
                    if "input" not in block:
                        block["input"] = {}

            # 调试：打印返回给 Claude Code 的完整响应
            import json
            print(f"[DEBUG] ========== 返回给 Claude Code 的响应 ==========")
            print(f"[DEBUG] stop_reason: {stop_reason}")
            print(f"[DEBUG] blocks: {json.dumps(blocks, ensure_ascii=False)[:800]}")
            if full_usage:
                print(f"[DEBUG] usage: {full_usage}")
            print(f"[DEBUG] ==============================================")

            yield {
                "type": "message",
                "content": blocks,
                "usage": full_usage,
                "stop_reason": stop_reason,
            }

        except Exception as e:
            logger.error(f"[Pipeline] 执行异常: {e}", exc_info=True)
            yield {"type": "error", "message": str(e)}
        finally:
            elapsed = time.time() - start_time
            logger.info(f"[Pipeline] 完成, 耗时: {elapsed:.2f}s")

    def _make_session_key(self, messages: List[Dict], model: str) -> str:
        """生成会话 key"""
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
