import re
import json
from typing import Dict, Any, List, Optional

class IntentClassifier:
    def __init__(self, tools_dict: Dict):
        self.TOOLS = tools_dict
        self.CHAT_KEYWORDS = ["你好", "你是谁", "在吗", "hello", "hi", "help"]
        self.REASONING_KEYWORDS = ["怎么", "为什么", "解释", "学习", "方法", "如何"]

    def classify(self, text: str) -> Dict[str, Any]:
        text_low = text.lower()
        matched_tools = []

        # 先检查是否匹配工具关键词
        for name, tool in self.TOOLS.items():
            for kw in tool.get("keywords", []):
                if kw.lower() in text_low:
                    matched_tools.append(name)
                    break

        # 如果匹配到任何工具，直接判定为 tool_use
        if matched_tools:
            return {
                "intent": "tool_use",
                "confidence": 0.8,
                "matched_tools": list(set(matched_tools))
            }

        # 聊天关键词检测
        if any(k in text_low for k in self.CHAT_KEYWORDS):
            return {"intent": "chat", "confidence": 0.9, "matched_tools": []}

        # 推理关键词检测
        if any(k in text_low for k in self.REASONING_KEYWORDS):
            return {"intent": "reasoning", "confidence": 0.8, "matched_tools": []}

        return {"intent": "chat", "confidence": 0.6, "matched_tools": []}


class ToolRouter:
    def __init__(self, tools_dict: Dict):
        self.TOOLS = tools_dict

    def select_tools(self, intent_result: Dict, text: str) -> List[Dict]:
        tools = []
        for tool_name in intent_result.get("matched_tools", []):
            tool_def = self.TOOLS.get(tool_name)
            if not tool_def:
                continue
            args = self._extract_arguments(tool_name, tool_def, text)
            tools.append({"tool": tool_name, "arguments": args})
        return tools

    def _extract_arguments(self, tool_name: str, tool_def: Dict, text: str) -> Dict:
        schema = tool_def.get("schema", [])
        args = {}

        # 特殊处理 write_file / create_file / write_to_file 类工具
        if tool_name in ("write_file", "create_file", "write_to_file"):
            # 提取文件名：匹配带常见扩展名的文件名（更宽松）
            ext_pattern = r'[a-zA-Z0-9_\-]+\.(html|txt|md|json|xml|yaml|yml|js|css|py|java|cpp|go|rs|ts|jsx|tsx|sh|bat|ps1|csv|xlsx|docx|pdf)'
            file_match = re.search(ext_pattern, text, re.IGNORECASE)
            if file_match:
                filename = file_match.group(0)
                # 内容：从文件名结束位置之后提取
                content_start = file_match.end()
                content = text[content_start:].strip()
                # 去除引导词：内容为、内容是、内容是：
                content = re.sub(r'^内容[为是]\s*[:：]?\s*', '', content)
                # 如果内容为空，使用原始文本
                if not content:
                    content = text
            else:
                filename = "output.txt"
                content = text

            # 根据 schema 填充参数
            for param in schema:
                param_lower = param.lower()
                if any(k in param_lower for k in ["filename", "path", "file", "name"]):
                    args[param] = filename
                elif any(k in param_lower for k in ["content", "text", "html"]):
                    args[param] = content
                else:
                    args[param] = ""
            return args

        # 通用参数提取
        for param in schema:
            param_lower = param.lower()
            if any(k in param_lower for k in ["content", "text", "html", "query", "input"]):
                args[param] = text.strip()
            elif any(k in param_lower for k in ["filename", "path", "file", "name"]):
                match = re.search(r'[a-zA-Z0-9_]+\.[a-zA-Z0-9]+', text)
                args[param] = match.group(0) if match else f"{tool_name}_output.txt"
            elif param in tool_def.get("required", []):
                args[param] = ""
            else:
                args[param] = ""
        return args


class Planner:
    def plan(self, tools: List[Dict]) -> List[Dict]:
        return tools


class SmartToolAgent:
    def __init__(self, tools: Optional[List[Dict]] = None):
        self.tools = tools or []
        self.TOOLS = self._build_tools_dict()
        self.classifier = IntentClassifier(self.TOOLS)
        self.router = ToolRouter(self.TOOLS)
        self.planner = Planner()

    def _build_tools_dict(self) -> Dict:
        import re
        tools_dict = {}

        # 英文→中文同义词映射
        EN_TO_CN = {
            'file': ['文件', '文档'],
            'html': ['网页', '页面', 'html'],
            'code': ['代码', '程序'],
            'web': ['网页', '网络'],
            'query': ['查询', '搜索'],
            'time': ['时间', '日期'],
            'weather': ['天气'],
            'email': ['邮件', '邮箱'],
            'image': ['图片', '图像'],
            'video': ['视频'],
            'audio': ['音频'],
            'data': ['数据'],
            'report': ['报告', '报表'],
            'config': ['配置'],
            'log': ['日志'],
            'user': ['用户'],
            'order': ['订单'],
            'product': ['产品', '商品'],
            'price': ['价格'],
            'stock': ['库存'],
            'search': ['搜索', '查找'],
            'create': ['创建', '生成', '新建'],
            'delete': ['删除', '移除'],
            'update': ['更新', '修改'],
            'read': ['读取', '查看'],
            'write': ['写入', '写'],
        }

        for t in self.tools:
            name = t.get("name")
            if not name:
                continue
            desc = t.get("description", "")
            input_schema = t.get("input_schema", {})
            props = input_schema.get("properties", {})
            required = input_schema.get("required", [])
            schema = list(props.keys())

            # 关键词：工具名本身
            keywords = [name]

            # 从工具名中提取英文词，并映射到中文同义词
            # 例如 "write_file" -> ["write", "file"]
            parts = re.split(r'[_.-]', name)
            for part in parts:
                part_lower = part.lower()
                if part_lower in EN_TO_CN:
                    keywords.extend(EN_TO_CN[part_lower])
                elif len(part_lower) > 2:
                    # 如果不在映射表中，直接添加英文词本身
                    keywords.append(part_lower)

            # 从描述中提取中文词（如果描述正常的话）
            if desc:
                chinese_words = re.findall(r'[一-龥]+', desc)
                keywords.extend(chinese_words)

            # 去重并过滤空字符串
            keywords = list(set([k for k in keywords if k]))

            tools_dict[name] = {
                "desc": desc,
                "keywords": keywords,
                "schema": schema,
                "properties": props,
                "required": required
            }
        return tools_dict

    def run(self, user_input: str) -> Dict[str, Any]:
        intent = self.classifier.classify(user_input)
        tool_calls = self.router.select_tools(intent, user_input)

        if intent["intent"] == "chat":
            return {
                "mode": "text",
                "intent": intent["intent"],
                "confidence": intent["confidence"],
                "tool_calls": [],
                "final_answer": "收到消息，无需使用工具"
            }

        if len(tool_calls) == 1:
            return {
                "mode": "tool",
                "intent": intent["intent"],
                "confidence": intent["confidence"],
                "tool_calls": tool_calls,
                "final_answer_strategy": "after_tools"
            }

        if len(tool_calls) > 1:
            return {
                "mode": "hybrid",
                "intent": intent["intent"],
                "confidence": intent["confidence"],
                "tool_calls": self.planner.plan(tool_calls),
                "final_answer_strategy": "planner"
            }

        return {
            "mode": "text",
            "intent": "fallback",
            "confidence": 0.5,
            "tool_calls": [],
            "final_answer": "未匹配到合适的工具"
        }
