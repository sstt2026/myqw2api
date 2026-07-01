import asyncio
import json
import sys
sys.path.insert(0, r"H:\Python plan\qwen2api\qwen2api-main")

from config import QWEN_COOKIES
from server_pure_v2 import baxia, send_chat

async def main():
    # 初始化 Baxia
    print("正在初始化 Baxia...")
    success = await baxia.init()
    if not success:
        print("Baxia 初始化失败")
        return

    print("Baxia 初始化成功")
    print(f"Cookie: {QWEN_COOKIES[:80]}...")
    print()

    # 构造一个简单消息
    messages = [{"role": "user", "content": "你好"}]
    print("发送消息:", messages)
    print()

    # 调用 send_chat（它会打印请求体）
    result = await send_chat(messages, model="Qwen3-Coder", stream=False)
    if "error" in result:
        print("错误:", result["error"])
        return

    resp = result["response"]
    client = result["client"]
    try:
        full_content = ""
        async for line in resp.aiter_lines():
            line = line.strip()
            if not line:
                continue
            # 简单提取内容
            if line.startswith("data:"):
                data_str = line[5:].strip()
                if data_str == "true" or data_str == "[DONE]":
                    continue
                try:
                    data = json.loads(data_str)
                    msgs = data.get("data", {}).get("messages", [])
                    if msgs:
                        full_content = msgs[-1].get("content", "")
                except:
                    pass
        print("最终响应内容:", full_content)
    finally:
        await resp.aclose()
        await client.aclose()

if __name__ == "__main__":
    asyncio.run(main())
