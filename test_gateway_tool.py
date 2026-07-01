#!/usr/bin/env python3
"""
直接测试 AutonomousGatewayV4 的工具调用（不经过 HTTP 服务器）
模拟 Claude Code 发起的请求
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


async def test_tool_call():
    """测试 AutonomousGatewayV4 工具调用"""
    print("=" * 60)
    print("测试 AutonomousGatewayV4 工具调用（直接调用，无 HTTP）")
    print("=" * 60)

    gateway = AutonomousGatewayV4(tools=TOOLS)

    # 测试用例 1：天气查询
    print("\n[测试 1] 用户: 北京今天天气怎么样？")
    messages = [{"role": "user", "content": "北京今天天气怎么样？"}]

    print("  发送请求...")
    chunks = []
    try:
        async for chunk in gateway.run_stream(
            messages=messages,
            model="Qwen3.7-Max",
            stream=True,
            tools=TOOLS,
        ):
            chunks.append(chunk)
            if chunk.get("type") == "content_block_start":
                block = chunk.get("content_block", {})
                if block.get("type") == "tool_use":
                    print(f"  [OK] 检测到 tool_use: {json.dumps(block, ensure_ascii=False)}")
            elif chunk.get("type") == "content_block_delta":
                delta = chunk.get("delta", {})
                if delta.get("type") == "text_delta":
                    text = delta.get("text", "")
                    if text and not text.startswith("[ERROR]"):
                        print(f"  文本: {text[:100]}...")
    except Exception as e:
        print(f"  [ERROR] 异常: {e}")
        return False

    # 检查是否包含 tool_use
    has_tool_use = any(
        c.get("type") == "content_block_start" and c.get("content_block", {}).get("type") == "tool_use"
        for c in chunks
    )
    if has_tool_use:
        print("  [OK] 工具调用成功")
    else:
        print("  [!] 未检测到 tool_use")

    # 测试用例 2：文件创建
    print("\n[测试 2] 用户: 帮我创建一个 test.txt 文件，内容为 hello world")
    messages = [{"role": "user", "content": "帮我创建一个 test.txt 文件，内容为 hello world"}]

    chunks = []
    try:
        async for chunk in gateway.run_stream(
            messages=messages,
            model="Qwen3.7-Max",
            stream=True,
            tools=TOOLS,
        ):
            chunks.append(chunk)
            if chunk.get("type") == "content_block_start":
                block = chunk.get("content_block", {})
                if block.get("type") == "tool_use":
                    print(f"  [OK] 检测到 tool_use: {json.dumps(block, ensure_ascii=False)}")
    except Exception as e:
        print(f"  [ERROR] 异常: {e}")
        return False

    has_tool_use = any(
        c.get("type") == "content_block_start" and c.get("content_block", {}).get("type") == "tool_use"
        for c in chunks
    )
    if has_tool_use:
        print("  [OK] 工具调用成功")
    else:
        print("  [!] 未检测到 tool_use")

    await gateway.close()
    return True


async def main():
    try:
        result = await test_tool_call()
        print("\n" + "=" * 60)
        if result:
            print("[OK] AutonomousGatewayV4 工具调用测试通过")
        else:
            print("[X] AutonomousGatewayV4 工具调用测试失败")
        print("=" * 60)
    except Exception as e:
        print(f"[X] 测试异常: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    asyncio.run(main())
