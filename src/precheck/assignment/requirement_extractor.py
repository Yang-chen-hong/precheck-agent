"""要求抽取：把老师的作业要求文档拆成条目化 rubric。

设计取舍：
- 一次 LLM 调用，强 schema，输出直接进 `parse_rubric` 做二次校验；
- 抽不出原文的条目在解析层就丢弃，并记入 `dropped`，代价（丢弃率）进评测；
- 模型返回非法 JSON 时，用"修复提示"重试一次，仍失败则抛 `RequirementExtractionError`，
  由上层返回"无法解析要求"，绝不返回空 rubric 冒充成功。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from .llm import call_llm

from .schemas import Rubric, RubricItem, parse_rubric

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是课程作业要求的结构化解析器。你的唯一任务是把老师的要求文档拆成可逐条核对的检查项。

硬性规则：
1. 每一条必须带 source_quote，内容是要求文档里的**原文字符串**，必须逐字复制，不得改写、不得拼接、不得翻译。
2. 如果某条要求你只能"概括"而找不到对应原文，就不要输出这一条。宁可少输出，也不要编造。
3. 只抽要求文档里明确写出的内容；不要根据学科常识补充"一般来说还要有…"。
4. **一条要求包含多个可独立判断的要素时，必须拆成多条**。例如"报告须包含需求分析、数据库设计、
   系统实现、测试与结果分析四节"要拆成 4 条，每条的 source_quote 都用同一句原文。
   拆分粒度标准：一条只判断一件事，能独立回答"做了/没做"。
   **但同一句原文最多拆 5 条**：要素超过 5 个时按主题合并（如把"排版、字号、行距"合成一条格式项）。
5. 如果一条要求里有多个要素、但拆成多条会丢掉原句结构（例如"给出 E-R 图，并列出主要表结构"
   这类一句话里的并列动作），不要硬拆，改用 atoms 列出 2–8 个要素：
   每个要素一句话、能独立核对，且必须写清关键限定词（如"源文本简介不超过 100 字"、
   "译文不少于 600 字"、"至少引用 3 处原文并分析"）。单一要求 atoms 留空数组 []。
   拆成多条时，每条的 atoms 也必须留空 —— 两个机制不要同时用。
6. deadline 只填要求文档里出现的提交截止日期；没写就留空字符串。
7. 截止日期只填进 deadline 字段，不要把「xx 日前提交」单独作为一条 item——它不是对稿件内容的要求。
8. 只输出一个 JSON 对象，不要输出解释、不要用 Markdown 代码块包裹。

字段含义：
- type：format=格式/排版/文件类型，content=内容/论点/方法，quantity=数量/字数/页数，cite=引用/参考文献，other=其他
- weight：1-5，要求越关键越大；老师用"必须/务必/否则"等措辞的给 4-5
- mandatory：硬性要求 true（不做就扣分/退回），建议性 false
- source_page：能判断页码就填，判断不了填 null"""

USER_PROMPT_TEMPLATE = """请把下面的作业要求拆成条目。

【输出 JSON 结构】
{{
  "items": [
    {{
      "id": "R1",
      "desc": "要求要点（一句话，可独立阅读）",
      "type": "format|content|quantity|cite|other",
      "weight": 3,
      "mandatory": true,
      "source_quote": "要求文档中的原文片段（逐字复制）",
      "atoms": ["要素 1", "要素 2"],
      "source_page": null
    }}
  ],
  "deliverable": ["需要提交的产物，如 实验报告.docx、源码压缩包"],
  "deadline": "2026-10-20 或空字符串"
}}

{plugin_context}【作业要求原文】
---
{requirement_text}
---

现在输出 JSON。"""

REPAIR_PROMPT = """你上一次的输出不是合法 JSON，或缺少必要字段。错误信息：{error}

请只输出修正后的 JSON 对象，结构与之前要求一致。不要输出任何解释。"""


class RequirementExtractionError(RuntimeError):
    """要求抽取失败（模型不可用 / 输出无法解析）。"""


async def extract_requirement(
    requirement_text: str,
    *,
    max_retries: int = 1,
    plugin_context: str = "",
    plugin_name: str = "",
) -> tuple[Rubric, list[dict[str, Any]]]:
    """抽取 rubric。

    Args:
        requirement_text: 要求文档的纯文本（已由解析层抽取，保留段落换行）。
        max_retries: JSON 修复重试次数。

    Returns:
        (rubric, dropped)：rubric 为校验后的条目集合，dropped 为被丢弃条目及原因。

    Raises:
        RequirementExtractionError: 文本为空，或重试后仍无法得到合法 JSON。
    """
    text = (requirement_text or "").strip()
    if not text:
        raise RequirementExtractionError("要求文档为空，无法抽取条目")

    if len(text) > 20000:
        logger.warning("要求文档过长（%d 字），将被截断到 20000 字", len(text))
        text = text[:20000]

    plugin_section = (
        f"【专业背景（来自插件：{plugin_name or plugin_context[:20]}）】\n{plugin_context.strip()}\n\n"
        if plugin_context.strip()
        else ""
    )
    prompt = USER_PROMPT_TEMPLATE.format(requirement_text=text, plugin_context=plugin_section)
    last_error = ""

    for attempt in range(max_retries + 1):
        raw = await call_llm(prompt, system_prompt=SYSTEM_PROMPT)
        payload = _loads_json(raw)
        if payload is None:
            last_error = "输出不是合法 JSON"
            logger.warning("要求抽取第 %d 次失败：%s", attempt + 1, last_error)
            if attempt < max_retries:
                prompt = prompt.replace("现在输出 JSON。", "") + REPAIR_PROMPT.format(error=last_error)
            continue

        if not isinstance(payload.get("items"), list):
            last_error = "缺少 items 数组"
            if attempt < max_retries:
                prompt = prompt.replace("现在输出 JSON。", "") + REPAIR_PROMPT.format(error=last_error)
            continue

        rubric, dropped = parse_rubric(payload)
        if not rubric.items:
            last_error = "所有条目都因缺少 source_quote 被丢弃"
            if attempt < max_retries:
                prompt = (
                    "你上一次的输出里没有任何一条带有原文 source_quote。"
                    "请重新抽取，确保每条 source_quote 都是要求文档中的逐字原文。"
                )
                continue
            raise RequirementExtractionError(last_error)

        logger.info(
            "要求抽取成功：%d 条，丢弃 %d 条，deadline=%r",
            len(rubric.items),
            len(dropped),
            rubric.deadline,
        )
        return rubric, dropped

    raise RequirementExtractionError(f"要求抽取失败：{last_error}")


def _loads_json(raw: str) -> dict[str, Any] | None:
    """从模型输出里抠出 JSON 对象；容忍 ```json 包裹与前后废话。"""
    if not raw:
        return None
    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        text = text[start : end + 1]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


__all__ = ["extract_requirement", "RequirementExtractionError", "RubricItem"]
