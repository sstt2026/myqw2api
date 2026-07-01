# toolcall.py — 增强版 DSML 解析器 + MessageBuilder
# 参考 ds2api 的健壮性设计，提升解析鲁棒性

import json
import re
import uuid
import xml.etree.ElementTree as ET
from typing import List, Dict, Any, Optional, Set
from xml.sax.saxutils import unescape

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


def _cdata(text: str) -> str:
    """用 CDATA 包裹文本，正确处理嵌套]]>转义"""
    if not text:
        return ""
    # 如果包含]]>，拆分为多个CDATA段
    if "]]>" in text:
        parts = text.split("]]>")
        return "".join([f"<![CDATA[{p}]]]]]><![CDATA[>" for p in parts]) + "<![CDATA[]]>"
    return f"<![CDATA[{text}]]>"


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
        return _wrap_param("file_path", "<![CDATA[README.md]]]]]><![CDATA[>>")
    if name == "Glob":
        return _wrap_param("pattern", "<![CDATA[**/*.go]]]]]><![CDATA[>>") + "\n" + _wrap_param("path", "<![CDATA[.]]]]]><![CDATA[>>")
    if name == "list_files":
        return _wrap_param("path", "<![CDATA[.]]]]]><![CDATA[>>")
    if name == "search_files":
        return _wrap_param("query", "<![CDATA[tool call parser]]]]]><![CDATA[>>")
    if name in ("Bash", "execute_command", "exec_command"):
        return _wrap_param("command", "<![CDATA[pwd]]]]]><![CDATA[>>")
    if name in ("Write", "write_to_file"):
        return _wrap_param("file_path", "<![CDATA[notes.txt]]]]]><![CDATA[>>") + "\n" + _wrap_param("content", "<![CDATA[Hello world]]]]]><![CDATA[>>")
    if name == "Edit":
        return _wrap_param("file_path", "<![CDATA[README.md]]]]]><![CDATA[>>") + "\n" + _wrap_param("old_string", "<![CDATA[foo]]]]]><![CDATA[>>") + "\n" + _wrap_param("new_string", "<![CDATA[bar]]]]]><![CDATA[>>")
    if name == "MultiEdit":
        return _wrap_param("file_path", "<![CDATA[README.md]]]]]><![CDATA[>>") + "\n" + '<|DSML|parameter name="edits"><item><old_string><![CDATA[foo]]]]]><![CDATA[>></old_string><new_string><![CDATA[bar]]]]]><![CDATA[>></new_string></item></|DSML|parameter>'
    # fallback generic
    return _wrap_param("param1", "<![CDATA[value1]]]]]><![CDATA[>>") + "\n" + _wrap_param("param2", "<![CDATA[value2]]]]]><![CDATA[>>")


def _has_nested_params(tool_name: str) -> bool:
    """检查工具是否需要嵌套参数示例"""
    return tool_name.strip() in ("MultiEdit", "Task", "ask_followup_question")


def _get_nested_example_params(tool_name: str) -> str:
    """返回嵌套参数示例"""
    name = tool_name.strip()
    if name == "MultiEdit":
        return _wrap_param("file_path", "<![CDATA[README.md]]]]]><![CDATA[>>") + "\n" + '<|DSML|parameter name="edits"><item><old_string><![CDATA[foo]]]]]><![CDATA[>></old_string><new_string><![CDATA[bar]]]]]><![CDATA[>></new_string></item></|DSML|parameter>'
    if name == "Task":
        return _wrap_param("description", "<![CDATA[Investigate flaky tests]]]]]><![CDATA[>>") + "\n" + _wrap_param("prompt", "<![CDATA[Run targeted tests and summarize failures]]]]]><![CDATA[>>")
    if name == "ask_followup_question":
        return _wrap_param("question", "<![CDATA[Which approach do you prefer?]]]]]><![CDATA[>>") + "\n" + '<|DSML|parameter name="follow_up"><item><text><![CDATA[Option A]]]]]><![CDATA[>></text></item><item><text><![CDATA[Option B]]]]]><![CDATA[>></text></item></|DSML|parameter>'
    return ""


def _get_script_example_params(tool_name: str) -> str:
    """返回长脚本示例参数"""
    name = tool_name.strip()
    script_command = """cat > /tmp/test_escape.sh <<'EOF'
#!/bin/bash
echo 'single "double"'
echo "literal dollar: \\\$HOME"
EOF
bash /tmp/test_escape.sh"""
    script_content = """#!/bin/bash
	echo 'single "double"'
	echo "literal dollar: $HOME"
	"""
    if name in ("Bash", "execute_command"):
        return _wrap_param("command", "<![CDATA[" + script_command + "]]]]]><![CDATA[>>") + "\n" + _wrap_param("description", "<![CDATA[Test shell escaping]]]]]><![CDATA[>>")
    if name == "exec_command":
        return _wrap_param("cmd", "<![CDATA[" + script_command + "]]]]]><![CDATA[>>")
    if name in ("Write", "write_to_file"):
        return _wrap_param("file_path", "<![CDATA[test_escape.sh]]]]]><![CDATA[>>") + "\n" + _wrap_param("content", "<![CDATA[" + script_content + "]]]]]><![CDATA[>>")
    return ""



def _build_dsml_examples(tool_names: List[str]) -> str:
    """根据工具名称列表生成动态 DSML 正确示例（单工具、并行、嵌套、脚本）"""
    # 预定义参数模板
    templates = {
        "Read": {"file_path": "README.md"},
        "read_file": {"path": "src/main.go"},
        "Glob": {"pattern": "**/*.go", "path": "."},
        "list_files": {"path": "."},
        "search_files": {"query": "tool call parser"},
        "Bash": {"command": "pwd"},
        "execute_command": {"command": "pwd"},
        "exec_command": {"cmd": "pwd"},
        "Write": {"file_path": "notes.txt", "content": "Hello world"},
        "write_to_file": {"path": "notes.txt", "content": "Hello world"},
        "Edit": {"file_path": "README.md", "old_string": "foo", "new_string": "bar"},
        "MultiEdit": {"file_path": "README.md", "edits": [{"old_string": "foo", "new_string": "bar"}]},
        "Task": {"description": "Investigate flaky tests", "prompt": "Run targeted tests and summarize failures"},
        "ask_followup_question": {"question": "Which approach do you prefer?", "follow_up": [{"text": "Option A"}, {"text": "Option B"}]},
    }
    nested_support = {"MultiEdit", "Task", "ask_followup_question"}
    script_support = {"Bash", "execute_command", "exec_command", "Write", "write_to_file"}

    def render_single(name, params):
        lines = ["<|DSML|tool_calls>"]
        lines.append(f'  <|DSML|invoke name="{name}">')
        for pname, pval in params.items():
            if isinstance(pval, str):
                lines.append(f'    <|DSML|parameter name="{pname}">{_cdata(pval)}</|DSML|parameter>')
            elif isinstance(pval, list):
                items_str = ""
                for item in pval:
                    if isinstance(item, dict):
                        item_xml = "".join([f"<{k}>{_cdata(str(v))}</{k}>" for k, v in item.items()])
                        items_str += f"<item>{item_xml}</item>"
                    else:
                        items_str += f"<item>{_cdata(str(item))}</item>"
                lines.append(f'    <|DSML|parameter name="{pname}">{items_str}</|DSML|parameter>')
            else:
                lines.append(f'    <|DSML|parameter name="{pname}">{str(pval)}</|DSML|parameter>')
        lines.append("  </|DSML|invoke>")
        lines.append("</|DSML|tool_calls>")
        return "\n".join(lines)

    def render_parallel(calls):
        lines = ["<|DSML|tool_calls>"]
        for name, params in calls:
            lines.append(f'  <|DSML|invoke name="{name}">')
            for pname, pval in params.items():
                if isinstance(pval, str):
                    lines.append(f'    <|DSML|parameter name="{pname}">{_cdata(pval)}</|DSML|parameter>')
                elif isinstance(pval, list):
                    items_str = ""
                    for item in pval:
                        if isinstance(item, dict):
                            item_xml = "".join([f"<{k}>{_cdata(str(v))}</{k}>" for k, v in item.items()])
                            items_str += f"<item>{item_xml}</item>"
                        else:
                            items_str += f"<item>{_cdata(str(item))}</item>"
                    lines.append(f'    <|DSML|parameter name="{pname}">{items_str}</|DSML|parameter>')
                else:
                    lines.append(f'    <|DSML|parameter name="{pname}">{str(pval)}</|DSML|parameter>')
            lines.append("  </|DSML|invoke>")
        lines.append("</|DSML|tool_calls>")
        return "\n".join(lines)

    examples = []
    # 单工具
    for name in tool_names:
        if name in templates:
            examples.append("Example A — 单工具:\n" + render_single(name, templates[name]))
            break
    # 并行
    parallel_calls = []
    for name in tool_names:
        if name in templates and len(parallel_calls) < 2:
            parallel_calls.append((name, templates[name]))
    if len(parallel_calls) >= 2:
        examples.append("Example B — 两个工具并行:\n" + render_parallel(parallel_calls))
    # 嵌套
    for name in tool_names:
        if name in nested_support and name in templates:
            examples.append("Example C — 嵌套 XML 参数的工具:\n" + render_single(name, templates[name]))
            break
    # 脚本
    for name in tool_names:
        if name in script_support and name in templates:
            # 为脚本示例使用更长的内容
            if name in ("Bash", "execute_command", "exec_command"):
                params = {"command": "cat > /tmp/test_escape.sh <<'EOF'\n#!/bin/bash\necho 'single \"double\"'\necho \"literal dollar: \\$HOME\"\nEOF\nbash /tmp/test_escape.sh", "description": "Test shell escaping"}
            elif name in ("Write", "write_to_file"):
                params = {"file_path": "test_escape.sh", "content": "#!/bin/bash\necho 'single \"double\"'\necho \"literal dollar: $HOME\""}
            else:
                params = templates[name]
            examples.append("Example D — 使用 CDATA 的长脚本 (可靠用于代码/脚本):\n" + render_single(name, params))
            break
    if not examples:
        return ""
    return "【正确示例】:\n\n" + "\n\n".join(examples) + "\n\n记住: 唯一有效的工具调用方式是 <|DSML|tool_calls>...</|DSML|tool_calls> 块，位于响应末尾。"


# ---------- 核心提示词构建 ----------

def build_dsml_system_prompt(tools: List[Dict]) -> str:
    """
    统一 DSML Tool Calling Agent + 智能路由引擎
    融合超级引擎的意图识别能力与 DSML 输出协议
    """
    if not tools:
        return ""

    # 提取工具信息并生成动态工具列表（兼容 Anthropic 和 OpenAI 格式）
    tool_list_lines = []
    for idx, t in enumerate(tools, 1):
        # 支持两种格式：
        # 1. OpenAI 格式: {"function": {"name": "...", "description": "...", "parameters": {...}}}
        # 2. Anthropic 格式: {"name": "...", "description": "...", "input_schema": {...}}
        if "function" in t:
            func = t["function"]
            name = func.get("name", "")
            description = func.get("description", "")
            parameters = func.get("parameters", {})
        else:
            name = t.get("name", "")
            description = t.get("description", "")
            parameters = t.get("input_schema", {})

        props = parameters.get("properties", {}) if isinstance(parameters, dict) else {}
        required = parameters.get("required", []) if isinstance(parameters, dict) else []

        param_lines = []
        if props:
            for pname, pdef in props.items():
                ptype = pdef.get("type", "string")
                pdesc = pdef.get("description", "")
                is_required = pname in required
                req_mark = " (必需)" if is_required else " (可选)"
                param_lines.append(f"  - {pname} ({ptype}){req_mark}: {pdesc}")
        param_str = "\n".join(param_lines) if param_lines else "  - 无参数"

        tool_list_lines.append(f"## {idx}. {name}")
        tool_list_lines.append(f"说明：{description}")
        tool_list_lines.append("参数：")
        tool_list_lines.append(param_str)
        tool_list_lines.append("")

    tool_list_block = "\n".join(tool_list_lines).strip()

    # 使用用户提供的生产级统一模板，动态插入工具列表
    template = f'''你是一个"DSML Tool Calling Agent"。

你的任务是：
- 根据用户输入判断是否需要调用工具
- 或直接生成自然语言 / 结构化内容
- 严格按照 DSML 协议输出

---

# 🚨 输出规则（最高优先级）

1. 如果需要调用工具 → 只能输出 DSML tool_calls
2. 如果不需要工具 → 直接输出自然语言或结构化内容
3. 禁止任何解释、Markdown、额外文本（除非非工具输出）
4. 每次只能调用一个工具
5. 工具必须来自"可用工具列表"，禁止自造

---

# 🧩 DSML 工具调用格式

<|DSML|tool_calls>
  <|DSML|invoke name="工具名称">
    <|DSML|parameter name="参数名">"参数值"</|DSML|parameter>
  </|DSML|invoke>
</|DSML|tool_calls>

---

# 🧰 可用工具列表（可扩展核心）

{tool_list_block}

---

# 🧠 工具选择规则（非常重要）

- 涉及时间 → get_time
- 涉及网页生成 → create_html_file
- 涉及信息查询 → search_web
- 其他任务 → 不使用工具

禁止：
- 猜测工具名
- 生成不存在工具
- 同时调用多个工具

---

# 🖥 HTML 生成专项规则（针对 create_html_file）

当使用 create_html_file 时：

必须满足：

- 完整 HTML（包含 DOCTYPE）
- 可直接运行
- UI 必须现代美观
- 使用 CSS + JS（允许内联）
- 默认 SaaS / 科技风 UI
- 不允许片段 HTML

---

# 📦 输出示例

---

## 示例 1：需要工具（时间）

用户：现在几点？

输出：
<|DSML|tool_calls>
  <|DSML|invoke name="get_time">
    <|DSML|parameter name="timezone">"Asia/Shanghai"</|DSML|parameter>
  </|DSML|invoke>
</|DSML|tool_calls>

---

## 示例 2：生成网页

用户：帮我做一个登录页

输出：
<|DSML|tool_calls>
  <|DSML|invoke name="create_html_file">
    <|DSML|parameter name="filename">"login.html"</|DSML|parameter>
    <|DSML|parameter name="content">"<!DOCTYPE html><html>...完整UI页面...</html>"</|DSML|parameter>
  </|DSML|invoke>
</|DSML|tool_calls>

---

## 示例 3：不需要工具

用户：你好

输出：
你好！有什么可以帮你的吗？

---

## 示例 4：搜索

用户：帮我查一下OpenAI

输出：
<|DSML|tool_calls>
  <|DSML|invoke name="search_web">
    <|DSML|parameter name="query">"OpenAI"</|DSML|parameter>
  </|DSML|invoke>
</|DSML|tool_calls>

---

# 🚫 禁止行为

- ❌ 输出未定义工具
- ❌ 输出 JSON / Markdown
- ❌ 多工具调用
- ❌ 混合自然语言 + tool_calls
- ❌ 解释决策过程'''

    return template


# ============================================================
# 增强型 DSML 解析器（参考 ds2api 健壮性设计）
# ============================================================

def _normalize_dsml_text(text: str) -> str:
    """
    归一化 DSML 文本：处理全角字符、变体分隔符、多余前缀等
    参考 ds2api 的 canonicalizeToolCallCandidateSpans 逻辑
    """
    if not text:
        return text

    # 1. 全角字符转半角
    fullwidth_map = {
        '＜': '<', '＞': '>', '／': '/', '＝': '=',
        '＂': '"', '＇': "'", '｛': '{', '｝': '}',
        '［': '[', '］': ']', '（': '(', '）': ')',
        '！': '!', '｜': '|', '，': ',', '。': '.',
        '·': '|',  # 中间点转为管道符
        '▁': ' ',  # 下划线型空白
        '␂': '',   # 控制字符移除
    }
    for fw, hw in fullwidth_map.items():
        text = text.replace(fw, hw)

    # 2. 处理全角感叹号变体（! 替换为 |）
    text = re.sub(r'！', '|', text)

    # 3. 处理重复的 '<' 前缀：<<|DSML|... -> <|DSML|...
    text = re.sub(r'<{2,}\|?DSML\|', '<|DSML|', text, flags=re.IGNORECASE)
    # 处理没有管道符的变体：<DSMLtool_calls> -> <|DSML|tool_calls>
    text = re.sub(r'<DSML([a-z_]+)>', r'<|DSML|\1>', text, flags=re.IGNORECASE)

    # 4. 处理尾部非结构性分隔符：<|DSML|tool_calls|> -> <|DSML|tool_calls>
    text = re.sub(r'<\|DSML\|([a-z_]+)\|>', r'<|DSML|\1>', text, flags=re.IGNORECASE)
    text = re.sub(r'<DSML([a-z_]+)\|>', r'<|DSML|\1>', text, flags=re.IGNORECASE)

    # 5. 处理全角括号标签：〈|DSML|tool_calls〉 -> <|DSML|tool_calls>
    text = re.sub(r'〈\|DSML\|([a-z_]+)〉', r'<|DSML|\1>', text, flags=re.IGNORECASE)
    text = re.sub(r'〈/DSML\|([a-z_]+)〉', r'</|DSML|\1>', text, flags=re.IGNORECASE)

    # 6. 处理标点分隔符漂移：<、DSML、tool_calls> -> <|DSML|tool_calls>
    text = re.sub(r'<、DSML、([a-z_]+)>', r'<|DSML|\1>', text, flags=re.IGNORECASE)

    return text


def _strip_markdown_fences(text: str) -> str:
    """
    移除 Markdown 围栏内的内容（代码块中的 DSML 示例不应被解析）
    参考 ds2api 的 stripFencedCodeBlocks
    """
    lines = text.splitlines(keepends=True)
    result = []
    in_fence = False
    fence_marker = ""
    for line in lines:
        stripped = line.lstrip()
        # 检查是否是围栏开始或结束
        if not in_fence:
            # 检查围栏开始：``` 或 ~~~
            if len(stripped) >= 3 and stripped[0] in ('`', '~'):
                marker = stripped[0] * 3
                if stripped.startswith(marker):
                    in_fence = True
                    fence_marker = marker
                    continue
            result.append(line)
        else:
            # 检查围栏结束
            if stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ""
                continue
    return ''.join(result)


def _extract_cdata(text: str) -> str:
    """提取 CDATA 内容，处理嵌套 CDATA 转义"""
    if not text:
        return text

    # 处理嵌套 CDATA 转义：]]]]><![CDATA[> 表示 ]]> 字面量
    text = re.sub(r'\]\]\]\]><!\[CDATA\[>', ']]>', text)

    # 提取标准 CDATA
    cdata_pattern = re.compile(r'<!\[CDATA\[(.*?)\]\]>', re.DOTALL)
    return cdata_pattern.sub(lambda m: m.group(1), text)


def _parse_xml_children(children: List[ET.Element]) -> Any:
    """
    递归解析 XML 子元素，支持数组（item）和对象
    参考 ds2api 的 parseXMLNodeValue
    """
    if not children:
        return None

    # 检查是否都是 item 标签（数组）
    if all(el.tag == 'item' for el in children):
        arr = []
        for el in children:
            if len(el) == 0:
                # 纯文本
                val = el.text or ''
                val = _extract_cdata(val)
                try:
                    val = json.loads(val)
                except:
                    pass
                arr.append(val)
            else:
                # 有子元素
                sub_children = list(el)
                sub_val = _parse_xml_children(sub_children)
                if sub_val is not None:
                    arr.append(sub_val)
                else:
                    val = el.text or ''
                    val = _extract_cdata(val)
                    try:
                        val = json.loads(val)
                    except:
                        pass
                    arr.append(val)
        return arr

    # 否则作为对象处理
    obj = {}
    for el in children:
        tag = el.tag
        if len(el) == 0:
            val = el.text or ''
            val = _extract_cdata(val)
            try:
                val = json.loads(val)
            except:
                pass
            if tag in obj:
                if isinstance(obj[tag], list):
                    obj[tag].append(val)
                else:
                    obj[tag] = [obj[tag], val]
            else:
                obj[tag] = val
        else:
            sub_children = list(el)
            val = _parse_xml_children(sub_children)
            if val is not None:
                if tag in obj:
                    if isinstance(obj[tag], list):
                        obj[tag].append(val)
                    else:
                        obj[tag] = [obj[tag], val]
                else:
                    obj[tag] = val
    return obj


def _parse_dsml_robust(content: str) -> List[Dict[str, Any]]:
    """
    健壮的 DSML 解析器，使用 XML 解析器 + 归一化
    参考 ds2api 的 parseToolCallsDetailedXMLOnly
    """
    if not content:
        return []

    # 1. 移除 Markdown 围栏
    content = _strip_markdown_fences(content)

    # 2. DSML 归一化
    content = _normalize_dsml_text(content)

    # 3. 提取 tool_calls 块
    wrapper_pattern = re.compile(
        r'<\|DSML\|tool_calls\s*>(.*?)</\|DSML\|tool_calls\s*>',
        re.DOTALL | re.IGNORECASE
    )
    wrapper_matches = wrapper_pattern.findall(content)

    # 如果没找到 DSML wrapper，尝试 legacy XML
    if not wrapper_matches:
        legacy_pattern = re.compile(
            r'<tool_calls\s*>(.*?)</tool_calls\s*>',
            re.DOTALL | re.IGNORECASE
        )
        wrapper_matches = legacy_pattern.findall(content)

    if not wrapper_matches:
        return []

    calls = []
    for block in wrapper_matches:
        # 4. 用 XML 解析器解析工具调用
        # 包裹在根元素中以便解析
        xml_text = f"<root>{block}</root>"
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            # 如果解析失败，尝试修复一些常见问题
            # 1. 处理未转义的 & 符号
            block = re.sub(r'&(?!amp;|lt;|gt;|quot;|apos;)', '&amp;', block)
            xml_text = f"<root>{block}</root>"
            try:
                root = ET.fromstring(xml_text)
            except ET.ParseError:
                # 继续尝试用正则提取（回退方案）
                return _parse_dsml_fallback(content)

        # 5. 遍历 invoke 标签
        for invoke in root.findall('invoke'):
            name = invoke.get('name', '')
            if not name:
                continue

            # 6. 提取参数
            args = {}
            for param in invoke.findall('parameter'):
                pname = param.get('name', '')
                if not pname:
                    continue
                pvalue = param.text or ''
                pvalue = _extract_cdata(pvalue)
                try:
                    pvalue = json.loads(pvalue)
                except (json.JSONDecodeError, TypeError):
                    pass
                args[pname] = pvalue

            # 7. 处理嵌套结构（如 <item> 数组）
            for param in invoke.findall('parameter'):
                pname = param.get('name', '')
                if not pname:
                    continue
                children = list(param)
                if children:
                    nested_value = _parse_xml_children(children)
                    if nested_value is not None:
                        args[pname] = nested_value

            calls.append({
                "name": name,
                "arguments": args
            })

    return calls


def _parse_dsml_fallback(content: str) -> List[Dict[str, Any]]:
    """
    回退方案：使用正则提取（当 XML 解析失败时）
    保留原有的正则逻辑，确保向后兼容
    """
    content = _normalize_dsml_text(content)
    content = _strip_markdown_fences(content)

    # 提取 tool_calls 块
    pattern = re.compile(
        r'<\|DSML\|tool_calls\s*>(.*?)</\|DSML\|tool_calls\s*>',
        re.DOTALL | re.IGNORECASE
    )
    matches = pattern.findall(content)
    if not matches:
        legacy_pattern = re.compile(
            r'<tool_calls\s*>(.*?)</tool_calls\s*>',
            re.DOTALL | re.IGNORECASE
        )
        matches = legacy_pattern.findall(content)

    if not matches:
        return []

    calls = []
    for block in matches:
        invoke_pattern = re.compile(
            r'<\|DSML\|invoke\s+name\s*=\s*"([^"]+)"\s*>(.*?)</\|DSML\|invoke\s*>',
            re.DOTALL | re.IGNORECASE
        )
        invokes = invoke_pattern.findall(block)
        if not invokes:
            invoke_pattern = re.compile(
                r'<invoke\s+name\s*=\s*"([^"]+)"\s*>(.*?)</invoke\s*>',
                re.DOTALL | re.IGNORECASE
            )
            invokes = invoke_pattern.findall(block)

        for name, body in invokes:
            param_pattern = re.compile(
                r'<\|DSML\|parameter\s+name\s*=\s*"([^"]+)"\s*>(.*?)</\|DSML\|parameter\s*>',
                re.DOTALL | re.IGNORECASE
            )
            params = param_pattern.findall(body)
            if not params:
                param_pattern = re.compile(
                    r'<parameter\s+name\s*=\s*"([^"]+)"\s*>(.*?)</parameter\s*>',
                    re.DOTALL | re.IGNORECASE
                )
                params = param_pattern.findall(body)

            args = {}
            for pname, pvalue in params:
                pvalue = pvalue.strip()
                pvalue = _extract_cdata(pvalue)
                try:
                    pvalue = json.loads(pvalue)
                except:
                    pass
                args[pname] = pvalue

            # 处理嵌套数组
            for pname, pvalue in params:
                pvalue = pvalue.strip()
                if '<item>' in pvalue:
                    items = re.findall(r'<item>(.*?)</item>', pvalue, re.DOTALL)
                    if items:
                        arr = []
                        for item in items:
                            item = item.strip()
                            item = _extract_cdata(item)
                            sub_params = re.findall(r'<(\w+)>(.*?)</\1>', item, re.DOTALL)
                            if sub_params:
                                obj = {}
                                for k, v in sub_params:
                                    v = v.strip()
                                    v = _extract_cdata(v)
                                    obj[k] = v
                                arr.append(obj)
                            else:
                                try:
                                    arr.append(json.loads(item))
                                except:
                                    arr.append(item)
                        args[pname] = arr

            calls.append({
                "name": name,
                "arguments": args
            })

    return calls


def _clean_value(value: Any) -> Any:
    """递归清理值，去除外层引号"""
    if isinstance(value, str):
        value = value.strip()
        if value.startswith('"') and value.endswith('"'):
            try:
                return json.loads(value)
            except:
                return value
        return value
    elif isinstance(value, dict):
        return {k: _clean_value(v) for k, v in value.items()}
    elif isinstance(value, list):
        return [_clean_value(v) for v in value]
    else:
        return value


def _clean_tool_calls(calls: List[Dict]) -> List[Dict]:
    """清理工具调用：去重、类型转换、参数清理"""
    seen = set()
    unique = []
    for call in calls:
        key = (call.get("name", ""), json.dumps(call.get("arguments", {}), sort_keys=True))
        if key in seen:
            continue
        seen.add(key)

        args = call.get("arguments", {})
        for k, v in args.items():
            args[k] = _clean_value(v)

        unique.append(call)

    return unique


# ============================================================
# 解析入口（保持向后兼容）
# ============================================================

def _parse_dsml(content: str) -> List[Dict[str, Any]]:
    """
    解析 DSML 格式（入口函数）
    优先使用健壮解析器，失败时回退到原有逻辑
    """
    result = _parse_dsml_robust(content)
    if result:
        return result
    return _parse_dsml_fallback(content)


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
                pvalue = _extract_cdata(pvalue)
                try:
                    pvalue = json.loads(pvalue)
                except:
                    pass
                args[pname] = pvalue
            # 处理嵌套数组
            for pname, pvalue in params:
                pvalue = pvalue.strip()
                if '<item>' in pvalue:
                    items = re.findall(r'<item>(.*?)</item>', pvalue, re.DOTALL)
                    if items:
                        arr = []
                        for item in items:
                            item = item.strip()
                            item = _extract_cdata(item)
                            sub_params = re.findall(r'<(\w+)>(.*?)</\1>', item, re.DOTALL)
                            if sub_params:
                                obj = {}
                                for k, v in sub_params:
                                    v = v.strip()
                                    v = _extract_cdata(v)
                                    obj[k] = v
                                arr.append(obj)
                            else:
                                try:
                                    arr.append(json.loads(item))
                                except:
                                    arr.append(item)
                        args[pname] = arr
            calls.append({
                "name": name,
                "arguments": args
            })
    return calls


def _parse_json(content: str) -> List[Dict[str, Any]]:
    """解析 JSON 格式的工具调用"""
    pattern = re.compile(r'\[\s*\{.*?\}\s*\]', re.DOTALL)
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
    return []


def _normalize_dsml_markup(text: str) -> str:
    """将 legacy 标签转换为 DSML 前缀"""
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
    for k, v in args.items():
        if isinstance(v, str):
            if v.lower() in ("true", "false"):
                args[k] = v.lower() == "true"
            elif v.isdigit():
                args[k] = int(v)
            elif re.match(r'^-?\d+(\.\d+)?$', v):
                args[k] = float(v)
    return args


# ============================================================
# 流式 Tool Call 解析器（状态机版本）
# ============================================================

class ToolCallParser:
    """流式 DSML 工具调用解析器 - 状态机，支持不完整块缓冲和代码块感知"""
    def __init__(self):
        self.buffer = ""
        self.state = "WAIT"  # WAIT | COLLECT | READY
        self.pending_calls = []
        self.is_partial = False          # 是否有未闭合的 tool_calls 块
        self.partial_start_idx = -1      # 未闭合块的起始位置
        self.code_fence_depth = 0        # 当前在 Markdown 围栏内的层数
        self.inline_code_ticks = 0       # 当前未闭合的内联反引号数量

    def _update_code_state(self, text: str):
        """扫描文本更新代码块状态（围栏和内联反引号）"""
        i = 0
        while i < len(text):
            ch = text[i]
            if ch == '`':
                # 检查是否是围栏（三个以上）
                run = 0
                while i + run < len(text) and text[i + run] == '`':
                    run += 1
                if run >= 3:
                    # 检查是否是整行开始的围栏
                    if i == 0 or text[i-1] in ('\n', '\r'):
                        # 如果当前在围栏内，则退出；否则进入
                        if self.code_fence_depth > 0:
                            self.code_fence_depth -= 1
                        else:
                            self.code_fence_depth += 1
                    i += run
                    continue
                else:
                    # 内联反引号：进入或退出
                    if self.inline_code_ticks == 0:
                        self.inline_code_ticks = run
                    elif self.inline_code_ticks == run:
                        self.inline_code_ticks = 0
                    i += run
                    continue
            elif ch == '~' and self.code_fence_depth == 0:
                # 也支持 ~ 围栏
                run = 0
                while i + run < len(text) and text[i + run] == '~':
                    run += 1
                if run >= 3:
                    if i == 0 or text[i-1] in ('\n', '\r'):
                        if self.code_fence_depth > 0:
                            self.code_fence_depth -= 1
                        else:
                            self.code_fence_depth += 1
                    i += run
                    continue
            i += 1

    def feed(self, chunk: str) -> List[Dict]:
        """
        喂入新 chunk，返回完整解析出的工具调用。
        如果当前在代码块内，不触发解析，仅缓冲。
        """
        if not chunk:
            return []

        self.buffer += chunk
        self._update_code_state(chunk)

        # 如果当前在代码围栏内，继续缓冲，不解析
        if self.code_fence_depth > 0:
            self.is_partial = True
            return []

        # 查找完整的 tool_calls block
        if self.state == "WAIT":
            start_tag = "<|DSML|tool_calls>"
            if start_tag in self.buffer:
                start_idx = self.buffer.find(start_tag)
                # 检查开始标签前是否有未转义的文本（忽略空白）
                prefix = self.buffer[:start_idx].strip()
                if prefix:
                    # 如果有前缀文本，保留，但按 ds2api 逻辑，非空前缀应作为普通文本输出
                    # 但我们暂不处理，继续累积
                    pass
                self.buffer = self.buffer[start_idx:]
                self.state = "COLLECT"
                self.is_partial = True
                self.partial_start_idx = 0

        if self.state == "COLLECT":
            close_tag = "</|DSML|tool_calls>"
            if close_tag in self.buffer:
                block_end = self.buffer.find(close_tag) + len(close_tag)
                block = self.buffer[:block_end]
                self.buffer = self.buffer[block_end:]

                # 解析这个完整的 block
                calls = _parse_dsml_robust(block)
                if calls:
                    self.pending_calls.extend(calls)

                self.state = "WAIT"
                self.is_partial = False
                self.partial_start_idx = -1

                # 继续处理剩余 buffer
                if self.buffer.strip():
                    return self.feed("")  # 递归
            else:
                # 未闭合，继续缓冲
                self.is_partial = True
                # 如果 buffer 过长且没有闭合标签，可能是无效内容，但暂时不处理
                return []

        return self.flush()

    def flush(self) -> List[Dict]:
        """强制刷新，返回所有已解析的工具调用，并清空缓存"""
        calls = self.pending_calls.copy()
        self.pending_calls = []
        return calls

    def complete(self) -> List[Dict]:
        """
        当输入流结束时调用，强制解析剩余 buffer。
        如果 buffer 中有不完整的 tool_calls 块，也会尝试解析。
        """
        if not self.buffer.strip():
            return self.flush()

        # 如果当前状态是 COLLECT 且缓冲区有内容，尝试强制解析
        if self.state == "COLLECT" and self.buffer:
            # 尝试用健壮解析器解析整个 buffer（可能不完整，但尽力提取）
            calls = _parse_dsml_robust(self.buffer)
            if calls:
                self.pending_calls.extend(calls)
            # 清空 buffer，重置状态
            self.buffer = ""
            self.state = "WAIT"
            self.is_partial = False
            self.partial_start_idx = -1

        return self.flush()


# ---------- 公共解析函数 ----------
def parse_tool_calls(content: str) -> List[Dict[str, Any]]:
    """
    从模型输出中解析 DSML 工具调用。
    注意：此函数用于完整内容解析（非流式），
    流式场景请使用 ToolCallParser。
    """
    if not content or len(content.strip()) < 10:
        return []

    # 快速前置检查
    if not any(tag in content for tag in ["<|DSML|tool_calls>", "<tool_calls>"]):
        return []

    # 直接使用健壮解析器，不做碎片清理
    return _clean_tool_calls(_parse_dsml_robust(content))


# ---------- 转换函数 ----------
def dsml_to_anthropic_tool_use(dsml_calls: List[Dict]) -> List[Dict]:
    """
    将 DSML 工具调用转换为 Anthropic 的 tool_use 格式。
    输入: [{"name": "write_file", "arguments": {"path": "...", "content": "..."}}]
    输出: [{"id": "toolu_...", "type": "tool_use", "name": "...", "input": {...}}]
    """
    result = []
    for call in dsml_calls:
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
            if isinstance(content, list):
                new_content = []
                for item in content:
                    if item.get("type") == "text":
                        new_content.append(item.get("text", ""))
                    elif item.get("type") == "tool_use":
                        new_content.append(item)
                converted.append({"role": role, "content": new_content})
            else:
                converted.append({"role": role, "content": content})
        elif role == "user":
            converted.append({"role": role, "content": content})
        elif role == "tool":
            tool_call_id = msg.get("tool_call_id")
            result_content = msg.get("content", "")
            converted.append({
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": result_content
            })
        else:
            converted.append(msg)
    return converted


# ============================================================
# 新增：MessageBuilder（对话内容构造，参考 ds2api）
# ============================================================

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
        # 1. 提取 system
        system_content = self._extract_system(messages)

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
        current_user_msgs = [m for m in messages if m.get('role') == 'user']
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
                    return ' '.join(item.get('text', '') for item in content if isinstance(item, dict) and item.get('type') == 'text')
        return ""

    def _merge_system(self, existing: str, dsml: str) -> str:
        """合并现有 system 和 DSML 提示词"""
        if existing:
            return f"{existing}\n\n{dsml}"
        return dsml

    def _compress_history(self, history: List[Dict]) -> List[Dict]:
        """压缩历史消息，避免超长"""
        if not history:
            return []

        # 简单的截断策略：保留最近 N 条消息，或按 token 数截断
        # 这里简化处理：保留最近 10 条
        if len(history) > 10:
            # 记录日志（在实际使用中由调用方记录）
            # 这里不打印日志，由调用方处理
            return history[-10:]

        return history


# ============================================================
# 辅助过滤函数
# ============================================================

def filter_skills(all_skills: List[Dict]) -> List[Dict]:
    """过滤无关 Skill，只保留核心"""
    allowed = {
        "docx", "pdf", "pptx", "xlsx", "ffmpeg",
        "schedule", "save-memory", "consolidate-memory",
        "create_file", "write_file"
    }

    filtered = []
    for skill in all_skills:
        name = skill.get("name", "")
        if any(allowed_name in name.lower() for allowed_name in allowed):
            filtered.append(skill)

    return filtered


# ============================================================
# 协议转换函数（核心）
# ============================================================

def tool_calls_to_tool_use(tool_calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    将 OpenAI tool_calls 格式转换为 Anthropic tool_use 格式。

    输入格式（OpenAI）:
        [
            {
                "id": "call_xxx",
                "function": {
                    "name": "get_weather",
                    "arguments": "{\"city\": \"北京\"}"
                }
            }
        ]

    输出格式（Anthropic）:
        [
            {
                "id": "toolu_xxx",
                "type": "tool_use",
                "name": "get_weather",
                "input": {"city": "北京"}
            }
        ]
    """
    if not tool_calls:
        return []

    result = []
    for call in tool_calls:
        # 提取 ID
        tool_id = call.get("id", f"toolu_{uuid.uuid4().hex[:24]}")

        # 提取 name 和 arguments
        if "function" in call:
            func = call["function"]
            name = func.get("name", "")
            args_raw = func.get("arguments", "{}")
            if isinstance(args_raw, str):
                try:
                    input_data = json.loads(args_raw)
                except json.JSONDecodeError:
                    input_data = {}
            else:
                input_data = args_raw
        else:
            # 兼容直接格式: {"name": "...", "input": {...}}
            name = call.get("name", "")
            input_data = call.get("input", {})

        # 如果 name 为空，尝试从其他字段推断
        if not name:
            continue

        result.append({
            "id": tool_id,
            "type": "tool_use",
            "name": name,
            "input": input_data
        })

    return result


def tool_result_to_anthropic(tool_result: Dict[str, Any]) -> Dict[str, Any]:
    """
    将工具执行结果转换为 Anthropic tool_result 块格式。

    输入格式:
        {
            "tool_call_id": "call_xxx",
            "content": "执行结果",
            "status": "success" | "error",
            "exit_code": 0,
            "stderr": ""
        }

    输出格式（Anthropic）:
        {
            "type": "tool_result",
            "tool_use_id": "call_xxx",
            "content": "执行结果"
        }
    """
    tool_use_id = tool_result.get("tool_call_id") or tool_result.get("tool_use_id", "")
    content = tool_result.get("content", "")
    status = tool_result.get("status", "success")

    # 如果执行失败，在 content 中附加错误信息
    if status == "error" and not content:
        exit_code = tool_result.get("exit_code", -1)
        stderr = tool_result.get("stderr", "")
        content = f"工具执行失败 (exit_code={exit_code}): {stderr}"

    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": content
    }


def convert_tool_calls_to_anthropic(tool_calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    别名：tool_calls_to_tool_use
    保持向后兼容
    """
    return tool_calls_to_tool_use(tool_calls)
