"""入口意图分类：assignment_check / reminder / general_chat。

为什么需要它：作业检查要读文档、跑三次模型、还要用户确认，成本远高于闲聊。
误触发一次检查的代价（等待 + token + 打断）远大于漏触发（用户再问一次），
所以**不确定一律归 general_chat**，这是本模块最重要的设计约束。
"""

from __future__ import annotations

import json
import logging
import re
from enum import Enum
from typing import Any

from .llm import call_llm

logger = logging.getLogger(__name__)


class Intent(str, Enum):
    assignment_check = "assignment_check"
    reminder = "reminder"
    general_chat = "general_chat"


SYSTEM_PROMPT = """你是入口意图分类器，只做三分类，不回答用户问题本身。

三类定义：
- assignment_check：用户上传了（或提到）作业要求，并希望检查自己的完成稿是否达标。
  典型："帮我看看这份作业能拿多少分""老师要求我做到了吗""这稿子还差什么"
- reminder：用户想设置提醒、查时间、问截止日期。
  典型："10 月 20 号提醒我交作业""后天要交高数实验，提醒我一下""今天星期几"
- general_chat：其余一切（概念问答、闲聊、写作、翻译、代码问题、情绪表达）。

判定规则：
1. 只有同时出现"要求/标准/评分细则"与"我的稿子/我写的/帮我检查"两类信号，才判 assignment_check；
2. 只提到"截止/提醒/别忘了/几号"判 reminder；
3. 信号冲突、模糊、拿不准 → general_chat；
4. 用户只是在问"作业怎么写"（没有稿件）→ general_chat，不要触发检查。

只输出 JSON：{"intent": "assignment_check|reminder|general_chat", "confidence": 0.0-1.0, "reason": "一句话"}"""

USER_PROMPT_TEMPLATE = """【用户输入】
{user_input}

【本轮是否附带文件】
{has_files}

只输出 JSON。"""


# 强信号：命中才可能判 assignment_check，避免模型自由心证
_CHECK_SIGNALS = ("要求", "评分", "标准", "rubric", "细则", "检查", "达标", "对照")
_SUBMISSION_SIGNALS = ("我的", "我这", "稿子", "报告", "文档", "写完了", "帮我看看", "提交前")


async def classify(user_input: str, *, has_files: bool = False) -> Intent:
    """分类入口。任何异常都返回 general_chat。"""
    text = (user_input or "").strip()
    if not text:
        return Intent.general_chat

    # 规则前置拦一道：没有"要求 + 稿件"双信号的，直接普通对话，省一次模型调用
    if not _has_check_signals(text) and not (has_files and any(s in text for s in _CHECK_SIGNALS)):
        if _looks_like_reminder(text):
            return Intent.reminder
        return Intent.general_chat

    try:
        raw = await call_llm(
            USER_PROMPT_TEMPLATE.format(user_input=text[:2000], has_files="是" if has_files else "否"),
            system_prompt=SYSTEM_PROMPT,
        )
        payload = _loads_json(raw)
        if not payload:
            return Intent.general_chat
        intent_raw = str(payload.get("intent") or "").strip()
        confidence = float(payload.get("confidence") or 0.0)
        try:
            intent = Intent(intent_raw)
        except ValueError:
            return Intent.general_chat

        # 置信度不足时降级，不硬判
        if intent is Intent.assignment_check and confidence < 0.75:
            logger.info("检查意图置信度不足（%.2f），降级为 general_chat", confidence)
            return Intent.general_chat
        return intent
    except Exception as exc:  # noqa: BLE001 - 模型不可用一律降级
        logger.warning("意图分类失败，降级为 general_chat：%s", exc)
        return Intent.general_chat


def _has_check_signals(text: str) -> bool:
    return any(sig in text for sig in _CHECK_SIGNALS) and any(
        sig in text for sig in _SUBMISSION_SIGNALS
    )


def _looks_like_reminder(text: str) -> bool:
    keywords = ("提醒", "别忘了", "截止", "几号", "星期几", "今天", "明天", "后天", "要交")
    time_hint = bool(re.search(r"\d{1,2}\s*[月/.-]\s*\d{1,2}|\d{1,2}\s*点", text))
    return any(k in text for k in keywords) or time_hint


def _loads_json(raw: str) -> dict[str, Any] | None:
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


__all__ = ["classify", "Intent"]
