import re

with open('server.py', 'r', encoding='utf-8') as f:
    content = f.read()

# 找到 async def stream_qwen_response 函数并替换
# 使用正则匹配整个函数体（从 def 到下一个同级 def 或 class 或文件结束）
pattern = r'(async def stream_qwen_response\(messages: list\):.*?)(?=\n\S*def |\n\S*class |\n\S*@|$)'
match = re.search(pattern, content, re.DOTALL)
if match:
    old_func = match.group(1)
    print(f"找到原函数，长度: {len(old_func)}")
    
    new_func = '''async def stream_qwen_response(messages: list):
    """
    流式请求通义千问，yield SSE 格式的数据块
    """
    print(f"[DEBUG] === stream_qwen_response 被调用，消息数: {len(messages)} ===")
    completion_id = generate_chat_completion_id()
    created = int(time.time())
    payload = build_qwen_payload(messages, stream=True)
    headers = qwen_headers()

    total_content = ""

    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0)) as client:
        try:
            async with client.stream(
                "POST",
                config.QWEN_API_URL,
                headers=headers,
                json=payload,
            ) as resp:
                if resp.status_code != 200:
                    error_body = await resp.aread()
                    yield _error_sse(
                        completion_id, created,
                        f"通义千问返回 HTTP {resp.status_code}: {error_body.decode()}"
                    )
                    return

                # 调试：直接读取完整响应体并写入文件
                raw_text = await resp.text()
                with open("C:/temp/qwen_raw_response.txt", "w", encoding="utf-8") as f:
                    f.write(raw_text)
                print(f"[DEBUG] 已写入原始响应到 C:/temp/qwen_raw_response.txt，长度: {len(raw_text)}")

                # 尝试解析 JSON
                try:
                    data = json.loads(raw_text)
                    print(f"[DEBUG] 响应是 JSON，keys: {list(data.keys())}")
                    content = _extract_content(data)
                    if content:
                        total_content += content
                        yield _content_sse(completion_id, created, content)
                    else:
                        print(f"[DEBUG] _extract_content 未提取到内容，尝试从 data.data.messages 提取")
                        if "data" in data and "messages" in data["data"]:
                            msgs = data["data"]["messages"]
                            for msg in msgs:
                                msg_content = msg.get("content", "")
                                if msg_content:
                                    total_content += msg_content
                                    yield _content_sse(completion_id, created, msg_content)
                                    break
                except json.JSONDecodeError:
                    print(f"[DEBUG] 响应不是 JSON，尝试按 SSE 行解析")
                    buffer = ""
                    for chunk in raw_text.splitlines(keepends=True):
                        buffer += chunk
                        while "\n" in buffer:
                            line, buffer = buffer.split("\n", 1)
                            line = line.strip()
                            if not line:
                                continue
                            if line.startswith("data:"):
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    yield _final_sse(completion_id, created)
                                    return
                                try:
                                    data = json.loads(data_str)
                                    content = _extract_content(data)
                                    if content:
                                        total_content += content
                                        yield _content_sse(completion_id, created, content)
                                except json.JSONDecodeError:
                                    pass

                # 如果循环结束没有收到 [DONE]
                yield _final_sse(completion_id, created)
                return

        except httpx.ReadTimeout:
            yield _error_sse(completion_id, created, "请求超时")

    # 如果循环结束没有收到 [DONE]
    yield _final_sse(completion_id, created)
'''
    
    new_content = content.replace(old_func, new_func)
    with open('server.py', 'w', encoding='utf-8') as f:
        f.write(new_content)
    print("✅ server.py 已更新，stream_qwen_response 函数已替换")
else:
    print("❌ 未找到 stream_qwen_response 函数")
