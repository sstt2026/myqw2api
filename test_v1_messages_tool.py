#!/usr/bin/env python3
"""
测试 /v1/messages 端口的工具调用功能
"""

import json
import httpx

BASE = "http://127.0.0.1:8000"

# 定义工具（与 test_integration.py 保持一致）
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "获取指定城市的天气信息",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名称"}
                },
                "required": ["city"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "创建或写入文件",
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "文件名"},
                    "content": {"type": "string", "description": "文件内容"}
                },
                "required": ["filename", "content"]
            }
        }
    }
]


def test_v1_messages_tool_call():
    """测试 /v1/messages 端口的工具调用"""
    print("\n" + "=" * 50)
    print("测试 /v1/messages 端口 - 工具调用")
    print("=" * 50)

    # 1. 测试工具调用（获取天气）
    print("\n[测试1] 询问天气（应返回 tool_use）")
    messages = [{"role": "user", "content": "北京今天天气怎么样？"}]
    payload = {
        "model": "Qwen3.7-Max",
        "messages": messages,
        "tools": TOOLS,
        "stream": False,
    }

    with httpx.Client(timeout=120.0) as client:
        r = client.post(f"{BASE}/v1/messages", json=payload)
        print(f"  状态码: {r.status_code}")

        if r.status_code != 200:
            print(f"  错误: {r.text[:500]}")
            return False

        data = r.json()
        print(f"  响应类型: {data.get('type')}")
        content = data.get("content", [])
        print(f"  content 块数: {len(content)}")

        tool_uses = [block for block in content if block.get("type") == "tool_use"]
        if tool_uses:
            print(f"  ✅ 检测到 tool_use: {json.dumps(tool_uses[0], ensure_ascii=False, indent=2)}")
        else:
            # 检查是否包含文本
            texts = [block.get("text", "") for block in content if block.get("type") == "text"]
            print(f"  ⚠️ 未检测到 tool_use，返回了文本: {texts[0][:100] if texts else '无内容'}")
            return False

    # 2. 测试工具调用（创建文件）
    print("\n[测试2] 创建文件（应返回 tool_use）")
    messages = [{"role": "user", "content": "帮我创建一个名为 test.txt 的文件，内容是 hello world"}]
    payload = {
        "model": "Qwen3.7-Max",
        "messages": messages,
        "tools": TOOLS,
        "stream": False,
    }

    with httpx.Client(timeout=120.0) as client:
        r = client.post(f"{BASE}/v1/messages", json=payload)
        print(f"  状态码: {r.status_code}")

        if r.status_code != 200:
            print(f"  错误: {r.text[:500]}")
            return False

        data = r.json()
        content = data.get("content", [])
        tool_uses = [block for block in content if block.get("type") == "tool_use"]
        if tool_uses:
            print(f"  ✅ 检测到 tool_use: {json.dumps(tool_uses[0], ensure_ascii=False, indent=2)}")
        else:
            texts = [block.get("text", "") for block in content if block.get("type") == "text"]
            print(f"  ⚠️ 未检测到 tool_use，返回了文本: {texts[0][:100] if texts else '无内容'}")
            return False

    return True


def test_v1_messages_plain():
    """测试 /v1/messages 端口的普通对话（无工具）"""
    print("\n" + "=" * 50)
    print("测试 /v1/messages 端口 - 普通对话")
    print("=" * 50)

    messages = [{"role": "user", "content": "你好，请简单介绍一下自己"}]
    payload = {
        "model": "Qwen3.7-Max",
        "messages": messages,
        "stream": False,
    }

    with httpx.Client(timeout=120.0) as client:
        r = client.post(f"{BASE}/v1/messages", json=payload)
        print(f"  状态码: {r.status_code}")

        if r.status_code != 200:
            print(f"  错误: {r.text[:500]}")
            return False

        data = r.json()
        content = data.get("content", [])
        texts = [block.get("text", "") for block in content if block.get("type") == "text"]
        print(f"  回复: {texts[0][:100] if texts else '无内容'}...")
        return True


if __name__ == "__main__":
    print("=" * 50)
    print("/v1/messages 端口工具调用测试")
    print("=" * 50)

    # 先检查服务是否运行
    try:
        r = httpx.get(f"{BASE}/")
        print(f"✅ 服务运行中: {r.json().get('name')}")
    except:
        print("❌ 服务未运行，请先启动: python server_pure_v3.py")
        exit(1)

    # 执行测试
    ok1 = test_v1_messages_plain()
    ok2 = test_v1_messages_tool_call()

    print("\n" + "=" * 50)
    if ok1 and ok2:
        print("✅ 所有 /v1/messages 测试通过！")
    else:
        print("❌ 部分测试失败")
    print("=" * 50)
