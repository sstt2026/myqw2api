import sys

template = r'''# toolcall.py — 完全移植自 ds2api 的工具调用处理模块

import json
import re
import uuid
from typing import List, Dict, Any, Optional, Set

# DSML 常量
DSML_TOOL_CALLS_OPEN = "<|DSML|tool_calls>"
DSML_TOOL_CALLS_CLOSE = "</|DSML|tool_calls>"
DSML_INVOKE_OPEN = "<|DSML|invoke"
DSML_INVOKE_CLOSE = "</|DSML|invoke>"
DSML_PARAMETER_OPEN = "<|DSML|parameter"
DSML_PARAMETER_CLOSE = "</|DSML|parameter>"


# ---------- 辅助函数（用于构建工具示例） ----------
def _wrap_param(name: str, value: str) -> str:
    """返回格式化的参数标签"""
    return f'<|DSML|parameter name="{name}">{value}</|DSML|parameter>'


def _render_dsml_example(tool_name: str, params_str: str) -> str:
    """渲染单个 DSML 工具调用示例"""
    lines = ["<|DSML|tool_calls>"]
    lines.append(f'  <|DSML|invoke name="{tool_name}">')
    for line in params_str.split("\n"):
        lines.append(f"    {line}")
    lines.append("  </|DSML|invoke>")
    lines.append("</|DSML|tool_calls>")
    return "\n".join(lines)


def _render_dsml_example_parallel(calls: List[tuple]) -> str:
    """渲染并行 DSML 工具调用示例"""
    lines = ["<|DSML|tool_calls>"]
    for tool_name, params_str in calls:
        lines.append(f'  <|DSML|invoke name="{tool_name}">')
        for line in params_str.split("\n"):
            lines.append(f"    {line}")
        lines.append("  </|DSML|invoke>")
    lines.append("</|DSML|tool_calls>")
    return "\n".join(lines)


def _get_example_params(tool_name: str) -> str:
    """返回工具的基本示例参数"""
    name = tool_name.strip()
    if name in ("Read", "read_file"):
        return _wrap_param("file_path", "<![CDATA[README.md]__CBRACKET__>")
    if name == "Glob":
        return _wrap_param("pattern", "<![CDATA[**/*.go]__CBRACKET__>") + "\n" + _wrap_param("path", "<![CDATA[.]__CBRACKET__>")
    if name == "list_files":
        return _wrap_param("path", "<![CDATA[.]__CBRACKET__>")
    if name == "search_files":
        return _wrap_param("query", "<![CDATA[tool call parser]__CBRACKET__>")
    if name in ("Bash", "execute_command", "exec_command"):
        return _wrap_param("command", "<![CDATA[pwd]__CBRACKET__>")
    if name in ("Write", "write_to_file"):
        return _wrap_param("file_path", "<![CDATA[notes.txt]__CBRACKET__>") + "\n" + _wrap_param("content", "<![CDATA[Hello world]__CBRACKET__>")
    if name == "Edit":
        return _wrap_param("file_path", "<![CDATA[README.md]__CBRACKET__>") + "\n" + _wrap_param("old_string", "<![CDATA[foo]__CBRACKET__>") + "\n" + _wrap_param("new_string", "<![CDATA[bar]__CBRACKET__>")
    if name == "MultiEdit":
        return _wrap_param("file_path", "<![CDATA[README.md]__CBRACKET__>") + "\n" + '<|DSML|parameter name="edits"><item><old_string><![CDATA[foo]__CBRACKET__></old_string><new_string><![CDATA[bar]__CBRACKET__></new_string></item></|DSML|parameter>'
    # fallback generic
    return _wrap_param("param1", "<![CDATA[value1]__CBRACKET__>") + "\n" + _wrap_param("param2", "<![CDATA[value2]__CBRACKET__>")


def _has_nested_params(tool_name: str) -> bool:
    """检查工具是否需要嵌套参数示例"""
    return tool_name.strip() in ("MultiEdit", "Task", "ask_followup_question")


def _get_nested_example_params(tool_name: str) -> str:
    """返回嵌套参数示例"""
    name = tool_name.strip()
    if name == "MultiEdit":
        return _wrap_param("file_path", "<![CDATA[README.md]__CBRACKET__>") + "\n" + '<|DSML|parameter name="edits"><item><old_string><![CDATA[foo]__CBRACKET__></old_string><new_string><![CDATA[bar]__CBRACKET__></new_string></item></|DSML|parameter>'
    if name == "Task":
        return _wrap_param("description", "<![CDATA[Investigate flaky tests]__CBRACKET__>") + "\n" + _wrap_param("prompt", "<![CDATA[Run targeted tests and summarize failures]__CBRACKET__>")
    if name == "ask_followup_question":
        return _wrap_param("question", "<![CDATA[Which approach do you prefer?]__CBRACKET__>") + "\n" + '<|DSML|parameter name="follow_up"><item><text><![CDATA[Option A]__CBRACKET__></text></item><item><text><![CDATA[Option B]__CBRACKET__></text></item></|DSML|parameter>'
    return ""


def _get_script_example_params(tool_name: str) -> str:
    """返回长脚本示例参数"""
    name = tool_name.strip()
    script_command = """cat > /tmp/test_escape.sh <<'EOF'
#!/bin/bash
echo 'single "double"'
echo "literal dollar: \$HOME"
EOF
bash /tmp/test_escape.sh"""
    script_content = """#!/bin/bash
echo 'single "double"'
echo "literal dollar: $HOME"
"""
    if name in ("Bash", "execute_command"):
        return _wrap_param("command", "<![CDATA[" + script_command + "]__CBRACKET__>") + "\n" + _wrap_param("description", "<![CDATA[Test shell escaping]__CBRACKET__>")
    if name == "exec_command":
        return _wrap_param("cmd", "<![CDATA[" + script_command + "]__CBRACKET__>")
    if name in ("Write", "write_to_file"):
        return _wrap_param("file_path", "<![CDATA[test_escape.sh]__CBRACKET__>") + "\n" + _wrap_param("content", "<![CDATA[" + script_content + "]__CBRACKET__>")
    return ""


# ---------- 核心提示词构建 ----------
def build_dsml_system_prompt(tools: List[Dict]) -> str:
    """
    构建 DSML 工具调用指令，仅当 tools 非空时返回有效内容。
    完全移植自 ds2api 的 BuildToolCallInstructions。
    """
    if not tools:
        return ""

    tool_names = []
    for t in tools:
        if "function" in t and "name" in t["function"]:
            tool_names.append(t["function"]["name"])
        elif "name" in t:
            tool_names.append(t["name"])

    # 去重
    seen = set()
    unique_names = []
    for name in tool_names:
        name = name.strip()
        if name and name not in seen:
            seen.add(name)
            unique_names.append(name)

    if not unique_names:
        return ""

    # 构建提示词（完全参照 ds2api 风格）
    lines = []
    lines.append("TOOL CALL FORMAT — FOLLOW EXACTLY:")
    lines.append("")
    lines.append("<|DSML|tool_calls>")
    lines.append("  <|DSML|invoke name=\"TOOL_NAME_HERE\">")
    lines.append("    <|DSML|parameter name=\"PARAMETER_NAME\"><![CDATA[PARAMETER_VALUE]__CBRACKET__></|DSML|parameter>")
    lines.append("  </|DSML|invoke>")
    lines.append("</|DSML|tool_calls>")
    lines.append("")
    lines.append("RULES:")
    lines.append("1) Use the <|DSML|tool_calls> wrapper format.")
    lines.append("2) Put one or more <|DSML|invoke> entries under a single <|DSML|tool_calls> root.")
    lines.append("3) Put the tool name in the invoke name attribute: <|DSML|invoke name=\"TOOL_NAME\">.")
    lines.append("3a) Tag punctuation alphabet: ASCII < > / = \" plus the halfwidth pipe |.")
    lines.append("4) All string values must use <![CDATA[...]__CBRACKET__>, even short ones. This includes code, scripts, file contents, prompts, paths, names, and queries.")
    lines.append("5) Every top-level argument must be a <|DSML|parameter name=\"ARG_NAME\">...</|DSML|parameter> node.")
    lines.append("6) Objects use nested XML elements inside the parameter body. Arrays may repeat <item> children.")
    lines.append("7) Numbers, booleans, and null stay plain text.")
    lines.append("8) Use only the parameter names in the tool schema. Do not invent fields.")
    lines.append("9) Fill parameters with the actual values required for this call. Do not emit placeholder, blank, or whitespace-only parameters.")
    lines.append("10) If a required parameter value is unknown, ask the user or answer normally instead of outputting an empty tool call.")
    lines.append("11) For shell tools such as Bash / execute_command, the command/script must be inside the command parameter. Never call them with an empty command.")
    lines.append("12) Do NOT wrap XML in markdown fences. Do NOT output explanations, role markers, or internal monologue.")
    lines.append("13) If you call a tool, the first non-whitespace characters of that tool block must be exactly <|DSML|tool_calls>.")
    lines.append("14) Never omit the opening <|DSML|tool_calls> tag, even if you already plan to close with </|DSML|tool_calls>.")
    lines.append("15) Compatibility note: the runtime also accepts the legacy XML tags <tool_calls> / <invoke> / <parameter>, but prefer the DSML-prefixed form above.")
    lines.append("")
    lines.append("PARAMETER SHAPES:")
    lines.append("- string => <|DSML|parameter name=\"x\"><![CDATA[value]__CBRACKET__></|DSML|parameter>")
    lines.append("- object => <|DSML|parameter name=\"x\"><field>...</field></|DSML|parameter>")
    lines.append("- array => <|DSML|parameter name=\"x\"><item>...</item><item>...</item></|DSML|parameter>")
    lines.append("- number/bool/null => <|DSML|parameter name=\"x\">plain_text</|DSML|parameter>")
    lines.append("")
    lines.append("【WRONG — Do NOT do these】:")
    lines.append("")
    lines.append("Wrong 1 — mixed text after XML:")
    lines.append("  <|DSML|tool_calls>...</|DSML|tool_calls> I hope this helps.")
    lines.append("Wrong 2 — Markdown code fences:")
    lines.append("  ```xml")
    lines.append("  <|DSML|tool_calls>...</|DSML|tool_calls>")
    lines.append("  ```")
    lines.append("Wrong 3 — missing opening wrapper:")
    lines.append("  <|DSML|invoke name=\"TOOL_NAME\">...</|DSML|invoke>")
    lines.append("  </|DSML|tool_calls>")
    lines.append("Wrong 4 — empty parameters:")
    lines.append("  <|DSML|tool_calls>")
    lines.append("    <|DSML|invoke name=\"Bash\">")
    lines.append("      <|DSML|parameter name=\"command\"></|DSML|parameter>")
    lines.append("    </|DSML|invoke>")
    lines.append("  </|DSML|tool_calls>")
    lines.append("")
    lines.append("Remember: The ONLY valid way to use tools is the <|DSML|tool_calls>...</|DSML|tool_calls> block at the end of your response.")
    lines.append("")

    # 【正确示例】根据实际工具名称动态生成
    examples = []
    # 示例 A: 单个工具
    if unique_names:
        first = unique_names[0]
        params = _get_example_params(first)
        if params:
            ex_a = _render_dsml_example(first, params)
            examples.append("Example A — Single tool:\n" + ex_a)
    # 示例 B: 并行调用
    if len(unique_names) >= 2:
        first = unique_names[0]
        second = unique_names[1]
        p1 = _get_example_params(first)
        p2 = _get_example_params(second)
        if p1 and p2:
            ex_b = _render_dsml_example_parallel([(first, p1), (second, p2)])
            examples.append("Example B — Two tools in parallel:\n" + ex_b)
    # 示例 C: 嵌套参数
    nested_found = None
    for name in unique_names:
        if _has_nested_params(name):
            nested_found = name
            break
    if nested_found:
        params = _get_nested_example_params(nested_found)
        if params:
            ex_c = _render_dsml_example(nested_found, params)
            examples.append("Example C — Tool with nested XML parameters:\n" + ex_c)
    # 示例 D: 脚本/长内容
    script_found = None
    for name in unique_names:
        if name in ("Bash", "execute_command", "exec_command", "Write", "write_to_file"):
            script_found = name
            break
    if script_found:
        params = _get_script_example_params(script_found)
        if params:
            ex_d = _render_dsml_example(script_found, params)
            examples.append("Example D — Tool with long script using CDATA (RELIABLE FOR CODE/SCRIPTS):\n" + ex_d)

    if examples:
        lines.append("【CORRECT EXAMPLES】:")
        lines.append("")
        lines.extend(examples)
        lines.append("")

    return "\n".join(lines)


# ---------- 解析函数 ----------
def parse_tool_calls(content: str) -> List[Dict[str, Any]]:
    """
    从模型输出中解析 DSML 工具调用。
    返回工具调用列表，每个元素包含 name, arguments。
    """
    if not content:
        return []

    # 先尝试 DSML 格式
    calls = _parse_dsml(content)
    if calls:
        return calls

    # 再尝试 XML 格式（向后兼容）
    calls = _parse_xml(content)
    if calls:
        return calls

    # 再尝试 JSON 格式
    calls = _parse_json(content)
    if calls:
        return calls

    # 最后尝试 key=value 格式
    calls = _parse_textkv(content)
    if calls:
        return calls

    return []


def _parse_dsml(content: str) -> List[Dict[str, Any]]:
    """解析 DSML 格式：<|DSML|tool_calls> ... </|DSML|tool_calls>"""
    # 先做规范化：将 legacy 标签转换为 DSML 前缀
    content = _normalize_dsml_markup(content)

    # 提取 tool_calls 块
    pattern = re.compile(
        r'<\|DSML\|tool_calls\s*>(.*?)</\|DSML\|tool_calls\s*>',
        re.DOTALL | re.IGNORECASE
    )
    matches = pattern.findall(content)
    if not matches:
        return []

    calls = []
    for block in matches:
        # 提取每个 invoke
        invoke_pattern = re.compile(
            r'<\|DSML\|invoke\s+name\s*=\s*"([^"]+)"\s*>(.*?)</\|DSML\|invoke\s*>',
            re.DOTALL | re.IGNORECASE
        )
        invokes = invoke_pattern.findall(block)
        for name, body in invokes:
            # 提取参数
            param_pattern = re.compile(
                r'<\|DSML\|parameter\s+name\s*=\s*"([^"]+)"\s*>(.*?)</\|DSML\|parameter\s*>',
                re.DOTALL | re.IGNORECASE
            )
            params = param_pattern.findall(body)
            args = {}
            for pname, pvalue in params:
                # 移除 CDATA 标记
                pvalue = pvalue.strip()
                if pvalue.startswith('<![CDATA[') and pvalue.endswith(']__CBRACKET__>'):
                    pvalue = pvalue[9:-3]
                args[pname] = pvalue
            # 检查是否有嵌套结构（如 array）
            # 简单处理：如果参数内容包含 <item>，则尝试解析为数组
            for pname, pvalue in params:
                pvalue = pvalue.strip()
                if '<item>' in pvalue:
                    # 尝试解析数组
                    items = re.findall(r'<item>(.*?)</item>', pvalue, re.DOTALL)
                    if items:
                        # 进一步解析每个 item 中的字段
                        arr = []
                        for item in items:
                            # 递归解析子参数
                            sub_params = re.findall(
                                r'<(\w+)>(.*?)</\1>',
                                item,
                                re.DOTALL
                            )
                            if sub_params:
                                obj = {}
                                for k, v in sub_params:
                                    v = v.strip()
                                    if v.startswith('<![CDATA[') and v.endswith(']__CBRACKET__>'):
                                        v = v[9:-3]
                                    obj[k] = v
                                arr.append(obj)
                            else:
                                # 纯文本 item
                                item = item.strip()
                                if item.startswith('<![CDATA[') and item.endswith(']__CBRACKET__>'):
                                    item = item[9:-3]
                                arr.append(item)
                        args[pname] = arr
            calls.append({
                "name": name,
                "arguments": args
            })
    return calls


def _parse_xml(content: str) -> List[Dict[str, Any]]:
    """解析旧版 XML 格式：<tool_calls>...</tool_calls>"""
    pattern = re.compile(
        r'<tool_calls\s*>(.*?)</tool_calls\s*>',
        re.DOTALL | re.IGNORECASE
    )
    matches = pattern.findall(content)
    if not matches:
        return []

    calls = []
    for block in matches:
        invoke_pattern = re.compile(
            r'<invoke\s+name\s*=\s*"([^"]+)"\s*>(.*?)</invoke\s*>',
            re.DOTALL | re.IGNORECASE
        )
        invokes = invoke_pattern.findall(block)
        for name, body in invokes:
            param_pattern = re.compile(
                r'<parameter\s+name\s*=\s*"([^"]+)"\s*>(.*?)</parameter\s*>',
                re.DOTALL | re.IGNORECASE
            )
            params = param_pattern.findall(body)
            args = {}
            for pname, pvalue in params:
                pvalue = pvalue.strip()
                if pvalue.startswith('<![CDATA[') and pvalue.endswith(']__CBRACKET__>'):
                    pvalue = pvalue[9:-3]
                args[pname] = pvalue
            # 处理嵌套数组（简化）
            for pname, pvalue in params:
                pvalue = pvalue.strip()
                if '<item>' in pvalue:
                    items = re.findall(r'<item>(.*?)</item>', pvalue, re.DOTALL)
                    if items:
                        arr = []
                        for item in items:
                            sub_params = re.findall(
                                r'<(\w+)>(.*?)</\1>',
                                item,
                                re.DOTALL
                            )
                            if sub_params:
                                obj = {}
                                for k, v in sub_params:
                                    v = v.strip()
                                    if v.startswith('<![CDATA[') and v.endswith(']__CBRACKET__>'):
                                        v = v[9:-3]
                                    obj[k] = v
                                arr.append(obj)
                            else:
                                item = item.strip()
                                if item.startswith('<![CDATA[') and item.endswith(']__CBRACKET__>'):
                                    item = item[9:-3]
                                arr.append(item)
                        args[pname] = arr
            calls.append({
                "name": name,
                "arguments": args
            })
    return calls


def _parse_json(content: str) -> List[Dict[str, Any]]:
    """解析 JSON 格式的工具调用"""
    # 尝试提取 JSON 数组
    pattern = re.compile(
        r'\[\s*\{.*?\}\s*\]',
        re.DOTALL
    )
    match = pattern.search(content)
    if not match:
        return []
    try:
        data = json.loads(match.group())
        if isinstance(data, list):
            calls = []
            for item in data:
                if "name" in item and "arguments" in item:
                    calls.append({
                        "name": item["name"],
                        "arguments": item["arguments"]
                    })
            return calls
    except:
        pass
    return []


def _parse_textkv(content: str) -> List[Dict[str, Any]]:
    """解析 key=value 格式（简单兜底）"""
    # 尝试匹配 tool_name=xxx 和 arg=xxx
    # 格式: tool_name=write_file path=notes.txt content=Hello
    # 不完善，仅供演示
    return []


def _normalize_dsml_markup(text: str) -> str:
    """将 legacy 标签转换为 DSML 前缀"""
    # 将 <tool_calls> 替换为 <|DSML|tool_calls>
    text = re.sub(r'<tool_calls\s*>', '<|DSML|tool_calls>', text, flags=re.IGNORECASE)
    text = re.sub(r'</tool_calls\s*>', '</|DSML|tool_calls>', text, flags=re.IGNORECASE)
    text = re.sub(r'<invoke\s+name\s*=', '<|DSML|invoke name=', text, flags=re.IGNORECASE)
    text = re.sub(r'</invoke\s*>', '</|DSML|invoke>', text, flags=re.IGNORECASE)
    text = re.sub(r'<parameter\s+name\s*=', '<|DSML|parameter name=', text, flags=re.IGNORECASE)
    text = re.sub(r'</parameter\s*>', '</|DSML|parameter>', text, flags=re.IGNORECASE)
    return text


def _deduplicate_normalize(calls: List[Dict]) -> List[Dict]:
    """去重并规范化工具调用"""
    seen = set()
    unique = []
    for call in calls:
        key = (call.get("name", ""), json.dumps(call.get("arguments", {}), sort_keys=True))
        if key not in seen:
            seen.add(key)
            unique.append(call)
    return unique


def _coerce_tool_input(args: Dict) -> Dict:
    """强制转换参数类型（根据常见 schema）"""
    # 简单实现：将数字字符串转成数字，布尔值转成 bool
    for k, v in args.items():
        if isinstance(v, str):
            if v.lower() in ("true", "false"):
                args[k] = v.lower() == "true"
            elif v.isdigit():
                args[k] = int(v)
            elif re.match(r'^-?\d+(\.\d+)?$', v):
                args[k] = float(v)
    return args


# ---------- 转换函数 ----------
def dsml_to_anthropic_tool_use(dsml_calls: List[Dict]) -> List[Dict]:
    """
    将 DSML 工具调用转换为 Anthropic 的 tool_use 格式。
    输入: [{"name": "write_file", "arguments": {"path": "...", "content": "..."}}]
    输出: [{"id": "toolu_...", "type": "tool_use", "name": "...", "input": {...}}]
    """
    result = []
    for call in dsml_calls:
        # 生成一个唯一 ID
        tool_id = "toolu_" + str(uuid.uuid4()).replace("-", "")[:20]
        result.append({
            "id": tool_id,
            "type": "tool_use",
            "name": call["name"],
            "input": call.get("arguments", {})
        })
    return result


def convert_messages_for_qwen(messages: List[Dict]) -> List[Dict]:
    """
    将 Anthropic 格式的消息转换为 Qwen 格式。
    主要是处理 tool_use 和 tool_result。
    """
    converted = []
    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")
        if role == "assistant":
            # 检查是否有 tool_use
            if isinstance(content, list):
                new_content = []
                for item in content:
                    if item.get("type") == "text":
                        new_content.append(item.get("text", ""))
                    elif item.get("type") == "tool_use":
                        # Qwen 期望工具调用作为 assistant 的 content 的一部分
                        # 但这里我们保留原样，由后面的处理决定
                        new_content.append(item)
                converted.append({"role": role, "content": new_content})
            else:
                converted.append({"role": role, "content": content})
        elif role == "user":
            converted.append({"role": role, "content": content})
        elif role == "tool":
            # 工具结果
            tool_call_id = msg.get("tool_call_id")
            result_content = msg.get("content", "")
            # Qwen 可能期望 tool 消息有 tool_call_id
            converted.append({
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": result_content
            })
        else:
            converted.append(msg)
    return converted
'''

# 将占位符 __CBRACKET__ 替换为 ]]]]><![CDATA[>
content = template.replace('__CBRACKET__', ']]]]><![CDATA[>')

with open('toolcall.py', 'w', encoding='utf-8') as f:
    f.write(content)

print("Generated toolcall.py successfully")