"""作业检查的对话层：把「一次检查结果」变成能追问的会话状态。

与原有预检共用一个对话壳，区别只在 session 里的 `mode`：
- mode="precheck"：23 条规则的 findings
- mode="assignment"：rubric 逐条判定 + 证据 + 补练

为什么单独一层：
1. 作业检查的可追问维度不同（"第 3 条为什么缺失""哪些是硬性要求"），
   规则型会话的检索分支覆盖不到；
2. 这里用**函数调用**让模型自己查数据（explain_item / list_by_verdict / practice），
   而不是把整份报告塞进 prompt——报告 17 条时 prompt 会很长且容易答错。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

VERDICT_SEVERITY = {
    "缺失": "critical",
    "部分达标": "warning",
    "达标": "suggestion",
    "不适用": "suggestion",
}


def to_findings(rows: list[dict]) -> list[dict]:
    """把作业检查的行转成前端既有的 findings 结构，复用同一套渲染。"""
    findings: list[dict] = []
    for row in rows:
        verdict = row.get("verdict", "")
        violated = verdict in ("缺失", "部分达标")
        findings.append(
            {
                "rule_id": row.get("item_id", ""),
                "severity": VERDICT_SEVERITY.get(verdict, "suggestion"),
                "desc": row.get("desc", ""),
                "plain": row.get("fix_suggestion") or row.get("reason") or "",
                "evidence": _evidence_text(row),
                "status": "violated" if violated else "passed",
                "violated": violated,
                "verdict": verdict,
                "mandatory": bool(row.get("mandatory")),
                "weight": row.get("weight", 3),
            }
        )
    return findings


def _evidence_text(row: dict) -> str:
    quote = (row.get("evidence_quote") or "").strip()
    location = (row.get("evidence_location") or "").strip()
    if not quote:
        return "未找到相关段落"
    return f"{location}：「{quote}」" if location else f"「{quote}」"


def build_session(
    rows: list[dict],
    summary: dict,
    learning: dict | None,
    requirement_name: str,
    submission_name: str,
    report_url: str = "",
) -> dict:
    """构造会话状态。顶层也放 findings，兼容原有追问分支。"""
    findings = to_findings(rows)
    return {
        "assignment": True,
        "findings": findings,
        "rows": rows,
        "summary": summary,
        "learning": learning or {},
        "zip_name": submission_name,
        "requirement_name": requirement_name,
        "route_note": "",
        "ran_llm": True,
        "report_url": report_url,
    }


# ---------- 工具（模型可调用） ----------

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "summary",
            "description": "获取这次检查的总览：条目数、达标率、硬性要求缺失数、风险等级、截止日期",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_items",
            "description": "按判定结果筛选条目。verdict 可为 缺失 / 部分达标 / 达标 / 不适用，传 all 表示全部",
            "parameters": {
                "type": "object",
                "properties": {
                    "verdict": {"type": "string", "description": "缺失/部分达标/达标/不适用/all"},
                    "mandatory_only": {"type": "boolean", "description": "只看硬性要求"},
                    "limit": {"type": "integer", "description": "最多返回几条，默认 8"},
                },
                "required": ["verdict"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "explain_item",
            "description": "解释某一条要求的判定依据：要求原文、判定、证据位置与原文、修改建议",
            "parameters": {
                "type": "object",
                "properties": {"item_id": {"type": "string", "description": "条目编号，如 R3"}},
                "required": ["item_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "practice_questions",
            "description": "获取根据薄弱项生成的补练题（题目、参考答案要点、知识点）",
            "parameters": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "description": "最多几道，默认 3"}},
                "required": [],
            },
        },
    },
]


def _run_tool(session: dict, name: str, args: dict) -> str:
    rows: list[dict] = session.get("rows") or []
    summary = session.get("summary") or {}

    if name == "summary":
        return json.dumps(
            {
                "条目数": summary.get("total"),
                "达标率": summary.get("pass_rate"),
                "硬性要求缺失": summary.get("missing_mandatory"),
                "风险等级": summary.get("risk"),
                "截止日期": summary.get("deadline") or "未要求",
            },
            ensure_ascii=False,
        )

    if name == "list_items":
        verdict = str(args.get("verdict") or "all")
        mandatory_only = bool(args.get("mandatory_only"))
        limit = int(args.get("limit") or 8)
        picked = [
            r
            for r in rows
            if (verdict == "all" or r.get("verdict") == verdict)
            and (not mandatory_only or r.get("mandatory"))
        ][:limit]
        return json.dumps(
            [
                {
                    "编号": r.get("item_id"),
                    "要求": r.get("desc"),
                    "判定": r.get("verdict"),
                    "硬性": r.get("mandatory"),
                    "修改建议": r.get("fix_suggestion"),
                }
                for r in picked
            ],
            ensure_ascii=False,
        )

    if name == "explain_item":
        item_id = str(args.get("item_id") or "").strip().upper()
        for row in rows:
            if str(row.get("item_id", "")).upper() == item_id:
                return json.dumps(
                    {
                        "编号": row.get("item_id"),
                        "要求": row.get("desc"),
                        "要求原文": row.get("source_quote"),
                        "判定": row.get("verdict"),
                        "理由": row.get("reason"),
                        "证据位置": row.get("evidence_location"),
                        "证据原文": row.get("evidence_quote"),
                        "修改建议": row.get("fix_suggestion"),
                    },
                    ensure_ascii=False,
                )
        return json.dumps({"error": f"没有编号为 {item_id} 的条目"}, ensure_ascii=False)

    if name == "practice_questions":
        limit = int(args.get("limit") or 3)
        questions = (session.get("learning") or {}).get("questions") or []
        return json.dumps(
            [
                {"题目": q.get("question"), "参考答案要点": q.get("answer_hint"),
                 "知识点": q.get("knowledge_point")}
                for q in questions[:limit]
            ],
            ensure_ascii=False,
        )

    return json.dumps({"error": f"未知工具 {name}"}, ensure_ascii=False)


# ---------- 对话入口 ----------

SYSTEM_PROMPT = """你是作业检查助教。你刚帮学生检查完一份作业，现在要回答他的追问。

规则：
1. 只依据工具返回的数据回答，工具里没有的就直说"这次检查没有覆盖到"。
2. 用大白话，不要出现"rubric""语义层""确定性"这类术语。
3. 回答控制在 120 字以内；要列条目时最多列 5 条。
4. 涉及"为什么判定"时，必须说出证据在稿件的位置（章节或段落）。
5. 需要数据时先调工具，不要凭记忆回答。"""


def _deterministic(session: dict, question: str) -> dict | None:
    """不依赖模型也能答的几类问题（断网 / 没配 key 时的兜底）。"""
    q = (question or "").strip()
    rows: list[dict] = session.get("rows") or []

    match = re.search(r"R\d+", q, re.IGNORECASE)
    if match:
        payload = json.loads(_run_tool(session, "explain_item", {"item_id": match.group(0)}))
        if "error" in payload:
            return _reply(payload["error"])
        return _reply(_item_card(payload), source="检索")

    if any(k in q for k in ("先改", "优先", "顺序", "从哪", "最重要")):
        missing = [r for r in rows if r.get("verdict") == "缺失"]
        partial = [r for r in rows if r.get("verdict") == "部分达标"]
        if not missing and not partial:
            return _reply("没有需要改的条目，可以交。", source="检索")
        lines = ["按「改了最划算」排序："]
        for index, row in enumerate((missing + partial)[:5], start=1):
            flag = "必须改" if row.get("mandatory") else "建议改"
            lines.append(f"{index}. [{flag}] {row.get('item_id')} {row.get('desc')}——{row.get('fix_suggestion')}")
        return _reply("\n".join(lines), source="检索")

    if any(k in q for k in ("补练", "出题", "练习")):
        questions = (session.get("learning") or {}).get("questions") or []
        if not questions:
            return _reply("这次检查没有生成补练题（可能没有薄弱项）。", source="检索")
        lines = [f"针对薄弱点出了 {len(questions)} 道："]
        for index, item in enumerate(questions[:3], start=1):
            lines.append(f"{index}. {item.get('question')}（知识点：{item.get('knowledge_point')}）")
        return _reply("\n".join(lines), source="检索")

    if any(k in q for k in ("能交", "多少分", "达标率", "怎么样", "结果")):
        summary = session.get("summary") or {}
        return _reply(
            f"共 {summary.get('total')} 条要求，达标率 {round((summary.get('pass_rate') or 0) * 100)}%，"
            f"硬性要求缺失 {summary.get('missing_mandatory')} 条，风险等级：{summary.get('risk')}。",
            source="检索",
        )

    return None


async def answer(session: dict, question: str) -> dict:
    """回答追问。优先让模型调工具，失败则用确定性兜底。"""
    deterministic = _deterministic(session, question)
    if deterministic is not None:
        return deterministic

    try:
        return await _tool_loop(session, question)
    except Exception as exc:  # noqa: BLE001 - 模型不可用
        logger.warning("作业检查追问走模型失败：%s", exc)
        return _reply(
            "这个问题我先答不上来（模型暂时不可用）。可以问我：先改哪个、第几条为什么、有哪些硬性要求。",
            source="兜底",
        )


async def _tool_loop(session: dict, question: str) -> dict:
    """最小函数调用循环：模型 → 工具 → 观察 → 模型。"""
    from openai import AsyncOpenAI
    import httpx

    from .assignment.llm import _override

    override = _override()
    if not override:
        raise RuntimeError("未配置模型")

    client = AsyncOpenAI(
        api_key=override["api_key"],
        base_url=override["base_url"],
        timeout=60.0,
        max_retries=1,
        http_client=httpx.AsyncClient(trust_env=False, timeout=60.0),
    )
    model = override.get("model") or "deepseek-chat"

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]

    for _round in range(3):
        response = await client.chat.completions.create(
            model=model,
            messages=messages,
            tools=TOOLS,
            tool_choice="auto",
            temperature=0.2,
            max_tokens=600,
        )
        message = response.choices[0].message
        if not message.tool_calls:
            return _reply((message.content or "").strip(), source="模型")

        messages.append(
            {
                "role": "assistant",
                "content": message.content or "",
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.function.name, "arguments": call.function.arguments},
                    }
                    for call in message.tool_calls
                ],
            }
        )
        for call in message.tool_calls:
            try:
                args = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            result = _run_tool(session, call.function.name, args)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

    return _reply("这个问题查了几轮还没结论，换个问法试试？", source="模型")


def _item_card(payload: dict) -> str:
    verdict = payload.get("判定") or ""
    head = f"{payload.get('编号')}「{payload.get('要求')}」判定为「{verdict}」。"
    reason = payload.get("理由") or ""
    location = payload.get("证据位置") or ""
    fix = payload.get("修改建议") or ""
    parts = [head]
    if reason:
        parts.append(f"理由：{reason}")
    if location:
        parts.append(f"证据位置：{location}")
    if fix:
        parts.append(f"怎么改：{fix}")
    return "\n".join(parts)


def _reply(text: str, *, source: str = "检索") -> dict:
    return {"text": text, "code": None, "chips": ["先改哪个？", "第 3 条为什么？", "给我补练题"], "source": source}


__all__ = ["build_session", "answer", "to_findings"]
