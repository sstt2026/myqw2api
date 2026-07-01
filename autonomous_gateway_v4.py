# autonomous_gateway_v4.py - 统一网关（组件化版，直接调用 Qwen 上游）
# 参考 ds2api 设计，完整实现对话内容构造和实现链路
# 保持 run_stream 方法签名与 v4.x 兼容，server_pure_v3.py 无需改动
#
# 升级说明：
# - UpstreamClient 直接调用 Qwen API（使用 config.py 配置）
# - 复用 upstream_client.py 中的 QwenUpstreamClient
# - 整合 session_manager.py、pipeline.py 等组件

import copy
import hashlib
import logging
import time
import uuid
from typing import AsyncGenerator, List, Dict, Optional, Any

from pipeline import Pipeline
from session_manager import SessionManager
from message_builder import MessageBuilder
from upstream_client import QwenUpstreamClient

logger = logging.getLogger("qwen2api.gateway")


class AutonomousGatewayV4:
    """
    v5.0 组件化网关 - 直接调用 Qwen 上游
    参考 ds2api 设计，完整实现对话内容构造和实现链路
    保持 run_stream 方法签名与 v4.x 兼容
    """
    def __init__(
        self,
        tools: Optional[List[Dict]] = None,
        max_history_tokens: int = 4000,
        max_sessions: int = 1000,
        ttl_seconds: int = 7200,
    ):
        self.tools = tools or []
        self.max_history_tokens = max_history_tokens

        # 组件
        self.session_manager = SessionManager(
            max_sessions=max_sessions,
            ttl_seconds=ttl_seconds
        )
        self.message_builder = MessageBuilder(max_history_tokens)
        self.upstream_client = QwenUpstreamClient()
        self.pipeline = Pipeline(
            session_manager=self.session_manager,
            message_builder=self.message_builder,
            upstream_client=self.upstream_client,
            max_history_tokens=max_history_tokens,
        )

    async def run_stream(
        self,
        messages: List[Dict],
        model: str,
        stream: bool = True,
        tools: Optional[List[Dict]] = None,
        **kwargs,
    ) -> AsyncGenerator[Dict, None]:
        """
        对外流式接口，保持与 v4.x 兼容
        返回格式与 server_pure_v3.py 的流式输出一致
        """
        start_time = time.time()
        final_tools = tools or self.tools

        try:
            # 深拷贝避免修改原始数据
            messages = copy.deepcopy(messages)

            # 执行 Pipeline
            async for chunk in self.pipeline.execute(
                messages=messages,
                model=model,
                stream=stream,
                tools=final_tools,
                **kwargs,
            ):
                if chunk.get("type") == "error":
                    yield self._error_chunk(chunk.get("message", "未知错误"))
                    return

                # 标准化输出格式
                if chunk.get("type") == "content_block_delta":
                    delta_text = chunk.get("delta", {}).get("text", "")
                    thinking_text = chunk.get("thinking", "")
                    if delta_text or thinking_text:
                        combined = delta_text
                        if thinking_text:
                            combined = thinking_text + ("\n" + combined if combined else "")
                        if combined:
                            yield {
                                "type": "content_block_delta",
                                "index": 0,
                                "delta": {"type": "text_delta", "text": combined},
                            }

                elif chunk.get("type") == "message":
                    content_blocks = chunk.get("content", [])
                    for idx, block in enumerate(content_blocks):
                        # content_block_start
                        yield {
                            "type": "content_block_start",
                            "index": idx,
                            "content_block": block,
                        }

                        # content_block_delta（如果是 text 或 thinking 类型）
                        if block.get("type") == "text":
                            text = block.get("text", "")
                            if text:
                                yield {
                                    "type": "content_block_delta",
                                    "index": idx,
                                    "delta": {"type": "text_delta", "text": text},
                                }
                        elif block.get("type") == "thinking":
                            thinking = block.get("thinking", "")
                            if thinking:
                                yield {
                                    "type": "content_block_delta",
                                    "index": idx,
                                    "delta": {"type": "thinking_delta", "thinking": thinking},
                                }
                        # tool_use 类型不需要 delta

                        # content_block_stop
                        yield {
                            "type": "content_block_stop",
                            "index": idx,
                        }

                    # 最后输出 message_delta 和 message_stop
                    stop_reason = chunk.get("stop_reason", "end_turn")
                    usage = chunk.get("usage", {})
                    yield {
                        "type": "message_delta",
                        "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                        "usage": usage,
                    }
                    yield {"type": "message_stop"}

        except Exception as e:
            logger.error(f"[Gateway] run_stream 异常: {e}", exc_info=True)
            yield self._error_chunk(str(e))
        finally:
            elapsed = time.time() - start_time
            logger.info(f"[Gateway] 完成, 耗时: {elapsed:.2f}s")

    def _error_chunk(self, error_msg: str) -> Dict:
        return {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": f"❌ 处理出错: {error_msg}"},
        }

    async def close(self):
        """清理资源"""
        await self.upstream_client.close()


# ============================================================
# 兼容性函数：供 server_pure_v3.py 使用
# ============================================================

_default_gateway = None


def get_default_gateway(
    tools: Optional[List[Dict]] = None,
    max_history_tokens: int = 4000,
) -> AutonomousGatewayV4:
    """获取默认网关实例（单例模式）"""
    global _default_gateway
    if _default_gateway is None:
        _default_gateway = AutonomousGatewayV4(
            tools=tools,
            max_history_tokens=max_history_tokens,
        )
    return _default_gateway
