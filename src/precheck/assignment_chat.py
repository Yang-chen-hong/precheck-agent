"""作业检查的对话层：把「一次检查结果」变成能追问的会话。

相比第一版的三处升级（2026-12-13）：
1. **多轮**：把最近几轮对话一起送进模型，"那第 4 条呢"这类指代才解得开；
2. **能查原文**：新增 `search_submission` 工具，在稿件全文里检索，
   回答"报告里到底有没有写 E-R 图"这种问题；
3. **能代写**：新增 `draft_section` 工具，把要求原文 + 相邻内容交给模型起草一段，
   回答"帮我补一段结论"这种请求；
4. **放开知识问答**：以前问"什么是争议焦点"会直接拒答，现在允许讲通用知识，
   但必须标注"不是来自你的稿件"。

分工仍然是：**确定性只兜住三类高频问题**（先改哪个 / 补练题 / 能不能交），
其余全部交给模型 + 工具，避免把对话做成固定话术。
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

MAX_HISTORY_TURNS = 4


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
    requirement_text: str = "",
    submission_text: str = "",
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
        # 对话要能"查原文"，所以把正文留在会话里（截断，够检索即可）
        "requirement_text": (requirement_text or "")[:20000],
        "submission_text": (submission_text or "")[:20000],
        "messages": [],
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
    {
        "type": "function",
        "function": {
            "name": "search_submission",
            "description": "在学生的稿件全文里检索关键词（如“E-R”“测试用例”“参考文献”），返回命中的段落。用来回答“报告里到底写没写某内容”。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "关键词，2–10 个字"},
                    "limit": {"type": "integer", "description": "最多返回几段，默认 3"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draft_section",
            "description": "为某条未达标的要求起草一段可直接粘进报告的文字。返回该条的要求原文、现有相关内容和写作约束，你据此写草稿。",
            "parameters": {
                "type": "object",
                "properties": {
                    "item_id": {"type": "string", "description": "要补写的条目编号，如 R7"},
                    "style": {"type": "string", "description": "写法要求，如“正式”“简洁”“分点”"},
                },
                "required": ["item_id"],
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
        row = _find_row(rows, str(args.get("item_id") or ""))
        if row is None:
            return json.dumps({"error": "没有这个编号的条目"}, ensure_ascii=False)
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

    if name == "search_submission":
        query = str(args.get("query") or "").strip()
        limit = int(args.get("limit") or 3)
        hits = _search(session.get("submission_text") or "", query, limit)
        return json.dumps(
            {"关键词": query, "命中段数": len(hits), "段落": hits}, ensure_ascii=False
        )

    if name == "draft_section":
        row = _find_row(rows, str(args.get("item_id") or ""))
        if row is None:
            return json.dumps({"error": "没有这个编号的条目"}, ensure_ascii=False)
        related = _search(
            session.get("submission_text") or "",
            (row.get("desc") or "")[:6],
            2,
        )
        return json.dumps(
            {
                "编号": row.get("item_id"),
                "要求": row.get("desc"),
                "要求原文": row.get("source_quote"),
                "当前判定": row.get("verdict"),
                "为什么不合格": row.get("reason"),
                "稿件里相关内容": related,
                "写法要求": args.get("style") or "正式、分点、可直接粘进报告",
                "约束": "不要编造实验数据；不确定的数字用占位符（如 XX%）并提示学生替换",
            },
            ensure_ascii=False,
        )

    return json.dumps({"error": f"未知工具 {name}"}, ensure_ascii=False)


def _find_row(rows: list[dict], item_id: str) -> dict | None:
    target = item_id.strip().upper()
    if not target.startswith("R") and target.isdigit():
        target = f"R{target}"
    for row in rows:
        if str(row.get("item_id", "")).upper() == target:
            return row
    return None


def _search(text: str, query: str, limit: int) -> list[str]:
    """在正文里找包含关键词的段落，返回段落原文（截断）。"""
    keyword = (query or "").strip()
    if not keyword or not text:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    hits = [p[:220] for p in paragraphs if keyword.lower() in p.lower()]
    return hits[:limit]


# ---------- 对话入口 ----------

SYSTEM_PROMPT = """你是作业检查助教。你刚帮学生检查完一份作业，现在回答他的追问。

你能做四类事：
1. 查检查结果（工具：summary / list_items / explain_item / practice_questions）
2. 查稿件原文（工具：search_submission）——"报告里有没有写 X"必须用它，不要凭印象
3. 代写补写（工具：draft_section）——先取要求与现有内容，再写一段可直接用的草稿
4. 讲通用知识（不需要工具）——但要先说明"这不是你稿子里的内容"

回答要求：
- 中文大白话，不用"rubric/语义层/确定性"这类术语；
- 讲检查结果时，要指出证据在稿件的哪一节；
- 讲知识点时，控制在 150 字以内，并给一个和当前作业相关的例子；
- 代写时给完整段落，不要写"你可以补充……"这类空话；不确定的数据用 XX 占位并提醒替换；
- 工具里没有的信息，直说"这次检查没覆盖到"，不要编。"""


def _deterministic(session: dict, question: str) -> dict | None:
    """只兜三类高频问题；其余交给模型，避免对话变成固定话术。"""
    q = (question or "").strip()
    rows: list[dict] = session.get("rows") or []

    if any(k in q for k in ("先改", "优先", "从哪改", "改了最划算")):
        missing = [r for r in rows if r.get("verdict") == "缺失"]
        partial = [r for r in rows if r.get("verdict") == "部分达标"]
        if not missing and not partial:
            return _reply("没有需要改的条目，可以交。", source="检索")
        lines = ["按「改了最划算」排序："]
        for index, row in enumerate((missing + partial)[:4], start=1):
            flag = "必须改" if row.get("mandatory") else "建议改"
            lines.append(f"{index}. [{flag}] {row.get('item_id')} {row.get('desc')}")
        lines.append("\n要不要我从第 1 条开始，直接给你可以粘进报告的草稿？")
        return _reply("\n".join(lines), source="检索")

    if any(k in q for k in ("补练", "出题", "练一练")):
        questions = (session.get("learning") or {}).get("questions") or []
        if not questions:
            return _reply("这次没有生成补练题（可能没有薄弱项）。", source="检索")
        lines = [f"针对薄弱点出了 {len(questions)} 道，先做前 3 道："]
        for index, item in enumerate(questions[:3], start=1):
            lines.append(f"{index}. {item.get('question')}")
        return _reply("\n".join(lines), source="检索")

    if any(k in q for k in ("能交吗", "能不能交", "达标率", "多少分")):
        summary = session.get("summary") or {}
        return _reply(
            f"共 {summary.get('total')} 条要求，达标率 {round((summary.get('pass_rate') or 0) * 100)}%，"
            f"硬性要求缺失 {summary.get('missing_mandatory')} 条，风险等级：{summary.get('risk')}。",
            source="检索",
        )

    return None


async def answer(session: dict, question: str) -> dict:
    """回答追问：先看三类高频，再交给模型 + 工具。"""
    deterministic = _deterministic(session, question)
    if deterministic is not None:
        return deterministic
    try:
        return await _tool_loop(session, question)
    except Exception as exc:  # noqa: BLE001 - 模型不可用
        logger.warning("作业检查追问走模型失败：%s", exc)
        return _reply(
            "模型暂时不可用。可以问我：先改哪个、第几条为什么、给我补练题。",
            source="兜底",
        )


def _history_messages(session: dict) -> list[dict[str, Any]]:
    """取最近几轮问答，供模型解指代（"那第 4 条呢"）。"""
    history = session.get("messages") or []
    picked: list[dict[str, Any]] = []
    for msg in history[-MAX_HISTORY_TURNS * 2:]:
        role = msg.get("role")
        text = (msg.get("text") or "").strip()
        if not text or role not in ("me", "bot"):
            continue
        picked.append({"role": "user" if role == "me" else "assistant", "content": text[:600]})
    return picked


async def _tool_loop(session: dict, question: str) -> dict:
    """最小函数调用循环：模型 → 工具 → 观察 → 模型。"""
    import httpx
    from openai import AsyncOpenAI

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

    facts = (
        f"本次检查：{session.get('summary', {}).get('total')} 条要求，"
        f"达标率 {session.get('summary', {}).get('pass_rate')}，"
        f"硬性缺失 {session.get('summary', {}).get('missing_mandatory')} 条；"
        f"稿件文件名：{session.get('zip_name')}。"
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT + "\n\n【事实】" + facts},
    ]
    messages += _history_messages(session)
    messages.append({"role": "user", "content": question})

    for _round in range(4):
        response = await client.chat.completions.create(
            model=model,
            messages=messages,
            tools=TOOLS,
            tool_choice="auto",
            temperature=0.3,
            max_tokens=900,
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
            messages.append(
                {"role": "tool", "tool_call_id": call.id, "content": _run_tool(session, call.function.name, args)}
            )

    return _reply("这个问题查了几轮还没结论，换个问法试试？", source="模型")


async def stream_answer(session: dict, question: str):
    """流式版 answer：产出 {"delta": str} 与末尾 {"done": True, ...}。

    工具轮次不流式（需要完整 JSON 才能解析），只把最终那段自然语言流式吐出来；
    三类确定性回答直接一次性吐出（本来就是 0 秒）。
    """
    deterministic = _deterministic(session, question)
    if deterministic is not None:
        yield {"delta": deterministic["text"]}
        yield {"done": True, "chips": deterministic.get("chips"), "source": deterministic.get("source", "检索")}
        return

    try:
        async for piece in _tool_rounds_then_stream(session, question):
            yield piece
    except Exception as exc:  # noqa: BLE001
        logger.warning("流式回答失败：%s", exc)
        text = "模型暂时不可用。可以问我：先改哪个、第几条为什么、给我补练题。"
        yield {"delta": text}
        yield {"done": True, "chips": ["先改哪个？"], "source": "兜底"}


async def _tool_rounds_then_stream(session: dict, question: str):
    """真正的流式：第一轮就开 stream，token 边到边吐。

    难点是工具调用也在流里：需要按 index 累积 tool_calls，等这一轮结束
    （finish_reason=tool_calls）才能执行工具，然后再发下一轮。
    没有工具调用的轮次，文本已经边生成边吐出，不再"攒完整段再发"。
    """
    import httpx
    from openai import AsyncOpenAI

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

    facts = (
        f"本次检查：{session.get('summary', {}).get('total')} 条要求，"
        f"达标率 {session.get('summary', {}).get('pass_rate')}，"
        f"硬性缺失 {session.get('summary', {}).get('missing_mandatory')} 条；"
        f"稿件文件名：{session.get('zip_name')}。"
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT + "\n\n【事实】" + facts},
    ]
    messages += _history_messages(session)
    messages.append({"role": "user", "content": question})

    for _round in range(3):
        content, tool_calls = "", []
        stream = await client.chat.completions.create(
            model=model,
            messages=messages,
            tools=TOOLS,
            tool_choice="auto",
            temperature=0.3,
            max_tokens=900,
            stream=True,
        )
        async for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                content += delta.content
                yield {"delta": delta.content}
            for call in delta.tool_calls or []:
                index = call.index if call.index is not None else 0
                while len(tool_calls) <= index:
                    tool_calls.append({"id": "", "name": "", "arguments": ""})
                slot = tool_calls[index]
                if call.id:
                    slot["id"] = call.id
                if call.function and call.function.name:
                    slot["name"] = call.function.name
                if call.function and call.function.arguments:
                    slot["arguments"] += call.function.arguments

        if not tool_calls:
            yield {"done": True, "chips": None, "source": "模型"}
            return

        messages.append(
            {
                "role": "assistant",
                "content": content,
                "tool_calls": [
                    {
                        "id": slot["id"] or f"call_{i}",
                        "type": "function",
                        "function": {"name": slot["name"], "arguments": slot["arguments"] or "{}"},
                    }
                    for i, slot in enumerate(tool_calls)
                ],
            }
        )
        for i, slot in enumerate(tool_calls):
            try:
                args = json.loads(slot["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": slot["id"] or f"call_{i}",
                    "content": _run_tool(session, slot["name"], args),
                }
            )

    # 工具轮次用尽：最后再要一段纯文本，仍走流式
    stream = await client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=0.3,
        max_tokens=900,
        stream=True,
    )
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            yield {"delta": chunk.choices[0].delta.content}
    yield {"done": True, "chips": None, "source": "模型"}


def _reply(text: str, *, source: str = "检索") -> dict:
    return {
        "text": text,
        "code": None,
        "chips": ["先改哪个？", "R3 为什么不合格？", "帮我补一段结论"],
        "source": source,
    }


__all__ = ["build_session", "answer", "to_findings"]
