#!/usr/bin/env python3
"""
测试完整的工具调用流程：用户提问 → 模型请求工具 → 用户返回工具结果 → 模型生成最终回复
模拟 Claude Code 的多轮工具调用场景
"""

import asyncio
import json
import sys
from autonomous_gateway_v4 import AutonomousGatewayV4

# 工具定义（与 Claude Code 标准格式一致）
TOOLS = [
    {
        "name": "get_weather",
        "description": "获取指定城市的天气信息",
        "input_schema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名称"}
            },
            "required": ["city"]
        }
    },
    {
        "name": "write_file",
        "description": "创建或写入文件",
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "文件名"},
                "content": {"type": "string", "description": "文件内容"}
            },
            "required": ["filename", "content"]
        }
    }
]


async def test_tool_result_flow():
    """测试完整的工具调用流程"""
    print("=" * 60)
    print("测试工具调用完整流程 (用户提问 → 工具请求 → 工具结果 → 最终回复)")
    print("=" * 60)

    gateway = AutonomousGatewayV4(tools=TOOLS)

    # 第一步：用户提问，触发工具调用
    print("\n[步骤1] 用户: 北京今天天气怎么样？")
    initial_messages = [{"role": "user", "content": "北京今天天气怎么样？"}]

    print("  发送请求...")
    chunks = []
    tool_use_block = None

    try:
        async for chunk in gateway.run_stream(
            messages=initial_messages,
            model="Qwen3.7-Max",
            stream=True,
            tools=TOOLS,
        ):
            chunks.append(chunk)
            if chunk.get("type") == "content_block_start":
                block = chunk.get("content_block", {})
                if block.get("type") == "tool_use":
                    tool_use_block = block
                    print(f"  [OK] 检测到 tool_use: {json.dumps(block, ensure_ascii=False)}")
    except Exception as e:
        print(f"  [ERROR] 异常: {e}")
        await gateway.close()
        return False

    if not tool_use_block:
        print("  [X] 未检测到 tool_use，无法继续测试")
        await gateway.close()
        return False

    tool_use_id = tool_use_block.get("id")
    tool_name = tool_use_block.get("name")
    tool_input = tool_use_block.get("input", {})
    print(f"  工具ID: {tool_use_id}")
    print(f"  工具名: {tool_name}")
    print(f"  工具参数: {json.dumps(tool_input, ensure_ascii=False)}")

    # 第二步：模拟执行工具，生成结果
    print("\n[步骤2] 模拟执行工具...")
    # 模拟天气查询结果
    if tool_name == "get_weather":
        tool_result_content = "北京今天晴，气温25°C，微风，空气质量良好。"
    elif tool_name == "write_file":
        tool_result_content = "文件 test.txt 已成功创建，内容为 'hello world'。"
    else:
        tool_result_content = "工具执行成功。"
    print(f"  工具返回: {tool_result_content}")

    # 第三步：构造包含 tool_use 和 tool_result 的完整消息历史
    print("\n[步骤3] 将工具结果返回给模型...")

    # 构造 assistant 消息（包含 tool_use）
    assistant_message = {
        "role": "assistant",
        "content": [
            {
                "type": "tool_use",
                "id": tool_use_id,
                "name": tool_name,
                "input": tool_input
            }
        ]
    }

    # 构造 user 消息（包含 tool_result）
    user_message = {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": tool_use_id,
                "content": tool_result_content
            }
        ]
    }

    # 完整消息序列：原始用户消息 + assistant 工具请求 + 用户工具结果
    full_messages = initial_messages + [assistant_message, user_message]

    print(f"  消息数: {len(full_messages)}")
    print(f"  assistant 消息包含 tool_use: {len(assistant_message['content'])}")
    print(f"  user 消息包含 tool_result: {len(user_message['content'])}")
    print("\n[调试] 规范化前的消息:")
    print(json.dumps(full_messages, ensure_ascii=False, indent=2))

    # 第四步：再次调用模型，期望基于工具结果生成最终回复
    print("\n[步骤4] 等待模型基于工具结果生成最终回复...")
    final_chunks = []
    final_text = ""

    try:
        async for chunk in gateway.run_stream(
            messages=full_messages,
            model="Qwen3.7-Max",
            stream=True,
            tools=TOOLS,
        ):
            final_chunks.append(chunk)
            if chunk.get("type") == "content_block_delta":
                delta = chunk.get("delta", {})
                if delta.get("type") == "text_delta":
                    text = delta.get("text", "")
                    if text:
                        final_text += text
                        print(f"  文本片段: {text[:50]}...")
            elif chunk.get("type") == "content_block_start":
                block = chunk.get("content_block", {})
                if block.get("type") == "text":
                    print("  [OK] 检测到文本块开始")
            elif chunk.get("type") == "message":
                # 最终消息
                content = chunk.get("content", [])
                for block in content:
                    if block.get("type") == "text":
                        full_text = block.get("text", "")
                        if full_text:
                            final_text = full_text
                        print(f"  [OK] 最终回复: {full_text[:200]}...")
    except Exception as e:
        print(f"  [ERROR] 异常: {e}")
        await gateway.close()
        return False

    # 验证最终回复是否包含工具结果相关内容
    print("\n[验证]")
    if final_text:
        print(f"  最终回复长度: {len(final_text)} 字符")
        # 检查是否包含天气或文件相关信息
        if "晴" in final_text or "25" in final_text or "hello world" in final_text:
            print("  [OK] 最终回复包含了工具结果的相关信息")
        else:
            print("  [!] 最终回复可能未正确引用工具结果")
        print(f"  回复预览: {final_text[:300]}...")
    else:
        print("  [X] 未收到最终回复文本")
        await gateway.close()
        return False

    await gateway.close()
    print("\n[OK] tool_result 流程测试完成")
    return True


async def main():
    try:
        result = await test_tool_result_flow()
        print("\n" + "=" * 60)
        if result:
            print("[OK] 工具调用完整流程测试通过")
        else:
            print("[X] 工具调用完整流程测试失败")
        print("=" * 60)
    except Exception as e:
        print(f"[X] 测试异常: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    asyncio.run(main())
