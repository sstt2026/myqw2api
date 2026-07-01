
import asyncio
import json
import sys
sys.path.insert(0, r"H:\Python plan\qwen2api\qwen2api-main")

# 设置标准输出编码为 UTF-8
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

from server_pure_v2 import baxia, send_chat, parse_dsml, build_dsml_system_prompt

async def test_baxia_init():
    print("[TEST] Baxia 初始化...")
    success = await baxia.init()
    print(f"   [OK] 初始化成功" if success else f"   [FAIL] 失败")
    return success

async def test_basic_chat():
    print("[TEST] 基础聊天（无工具）...")
    result = await send_chat(
        messages=[{"role": "user", "content": "你好"}],
        model="Qwen3.7-Max",
        stream=False
    )
    if "error" in result:
        print(f"   [ERROR] {result['error']}")
        return False
    resp = result["response"]
    client = result["client"]
    full_content = ""
    try:
        async for line in resp.aiter_lines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("data:"):
                data_str = line[5:].strip()
                if data_str in ("true", "[DONE]"):
                    continue
                try:
                    data = json.loads(data_str)
                    msgs = data.get("data", {}).get("messages", [])
                    if msgs:
                        full_content = msgs[-1].get("content", "")
                except:
                    pass
    finally:
        await resp.aclose()
        await client.aclose()
    print(f"   [OK] 响应内容: {full_content[:100]}...")
    return True

async def test_tool_call():
    print("[TEST] 工具调用（DSML）...")
    tools = [{
        "name": "get_weather",
        "description": "获取指定城市的天气",
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名称"}
            },
            "required": ["city"]
        }
    }]

    prompt = build_dsml_system_prompt(tools)
    print(f"   [INFO] DSML 指令长度: {len(prompt)} 字符")

    result = await send_chat(
        messages=[{"role": "user", "content": "北京今天天气怎么样？"}],
        model="Qwen3.7-Max",
        stream=False,
        tools=tools
    )
    if "error" in result:
        print(f"   [ERROR] {result['error']}")
        return False
    resp = result["response"]
    client = result["client"]
    full_content = ""
    try:
        async for line in resp.aiter_lines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("data:"):
                data_str = line[5:].strip()
                if data_str in ("true", "[DONE]"):
                    continue
                try:
                    data = json.loads(data_str)
                    msgs = data.get("data", {}).get("messages", [])
                    if msgs:
                        full_content = msgs[-1].get("content", "")
                except:
                    pass
    finally:
        await resp.aclose()
        await client.aclose()

    tool_uses = parse_dsml(full_content)
    if tool_uses:
        print(f"   [OK] 检测到工具调用: {json.dumps(tool_uses, ensure_ascii=False, indent=2)}")
    else:
        print(f"   [WARN] 未检测到工具调用，原始响应: {full_content[:200]}...")
    return True

async def main():
    print("=" * 50)
    print("开始集成测试")
    print("=" * 50)
    await test_baxia_init()
    await test_basic_chat()
    await test_tool_call()
    print("=" * 50)
    print("测试完成")

if __name__ == "__main__":
    asyncio.run(main())
