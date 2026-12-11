"""DeepTutor 扩展：作业要求检查（assignment checker）。

对外入口（其他模块只应该 import 这几个）：
- `handle_message`：对话入口，做意图分类后分流；
- `check_assignment`：直接跑一次检查（CLI / API / 评测脚本用）；
- `run_learning_loop`：检查后的补练闭环；
- `create_reminders`：截止提醒。

设计上不 import 任何 `deeptutor.assignment.*` 的内部符号，保证这个包可以整体
拷进基座 `deeptutor/assignment/` 后直接工作。
"""

from __future__ import annotations

from .intent import Intent, classify
from .learning_loop import run_learning_loop
from .pipeline import CheckResult, DocumentParseError, parse_document, run_check
from .reminders import create_reminders, list_owner_jobs, parse_natural_task, plan_from_deadline
from .report import render_markdown
from .requirement_extractor import RequirementExtractionError
from .schemas import CheckReport, Coverage, Evidence, Judgement, Rubric, RubricItem, Verdict

__all__ = [
    "handle_message",
    "check_assignment",
    "run_check",
    "CheckResult",
    "parse_document",
    "DocumentParseError",
    "run_learning_loop",
    "create_reminders",
    "plan_from_deadline",
    "parse_natural_task",
    "list_owner_jobs",
    "classify",
    "Intent",
    "render_markdown",
    "RequirementExtractionError",
    "CheckReport",
    "Rubric",
    "RubricItem",
    "Evidence",
    "Judgement",
    "Coverage",
    "Verdict",
]


async def check_assignment(
    requirement_path: str,
    submission_path: str,
    *,
    user_id: str = "",
    with_learning_loop: bool = True,
    with_reminder: bool = True,
) -> dict:
    """跑一次完整检查，返回前端/CLI 需要的全部东西。

    Returns:
        {
          "markdown": 报告正文,
          "report": 结构化数据（评测用）,
          "learning": 补练闭环结果或 None,
          "reminders": 提醒结果或 None,
        }
    """
    requirement_text = parse_document(requirement_path)
    submission_text = parse_document(submission_path)

    result = await run_check(
        requirement_text,
        submission_text,
        submission_name=_basename(submission_path),
    )

    payload: dict = {
        "markdown": result.markdown,
        "report": result.to_dict(),
        "learning": None,
        "reminders": None,
    }

    if with_learning_loop:
        try:
            loop_result = await run_learning_loop(result.report, user_id=user_id)
            payload["learning"] = loop_result.to_dict()
        except Exception as exc:  # noqa: BLE001 - 闭环失败不影响报告
            payload["learning"] = {"error": str(exc)}

    if with_reminder and result.rubric.deadline:
        plan = plan_from_deadline(
            result.report.assignment_id,
            _basename(submission_path),
            result.rubric.deadline,
        )
        if plan is not None:
            try:
                payload["reminders"] = create_reminders(plan, user_id=user_id or "default").to_dict()
            except Exception as exc:  # noqa: BLE001
                payload["reminders"] = {"error": str(exc)}

    return payload


async def handle_message(
    user_input: str,
    *,
    requirement_path: str | None = None,
    submission_path: str | None = None,
    user_id: str = "",
) -> dict:
    """对话入口：先分类，再分流。

    返回 {"intent": ..., "reply": ..., "data": ...}。
    分类为 general_chat / reminder 时不触发检查流程。
    """
    has_files = bool(requirement_path and submission_path)
    intent = await classify(user_input, has_files=has_files)

    if intent is Intent.assignment_check:
        if not has_files:
            return {
                "intent": intent.value,
                "reply": "可以检查。请把「老师的要求文件」和「你的完成稿」一起发给我，我逐条对照。",
                "data": None,
            }
        result = await check_assignment(
            requirement_path or "",
            submission_path or "",
            user_id=user_id,
        )
        return {
            "intent": intent.value,
            "reply": _summarize(result),
            "data": result,
        }

    if intent is Intent.reminder:
        parsed = parse_natural_task(user_input)
        if parsed is None:
            return {
                "intent": intent.value,
                "reply": "我可以建提醒，但需要明确时间：比如「后天要交高数实验」或「10 月 20 日提醒我交报告」。",
                "data": None,
            }
        title, due = parsed
        return {
            "intent": intent.value,
            "reply": (
                f"已记下：{title}，截止 {due:%Y-%m-%d %H:%M}。"
                "我会在截止前 3 天和前 1 天各提醒你一次。"
            ),
            "data": {"title": title, "due": due.isoformat()},
        }

    return {
        "intent": intent.value,
        "reply": "",
        "data": None,  # 空 reply 表示交给基座原本的对话链路处理
    }


def _summarize(payload: dict) -> str:
    """把报告压成一句话结论，避免对话里贴一整张表。"""
    report = payload.get("report") or {}
    rows = report.get("rows") or []
    total = len(rows)
    missing = [row for row in rows if row.get("verdict") == "缺失"]
    missing_mandatory = [row for row in missing if row.get("mandatory")]
    passed = [row for row in rows if row.get("verdict") == "达标"]
    rate = (len(passed) / total) if total else 0.0
    head = f"共 {total} 条要求，达标 {len(passed)} 条（{rate:.0%}）。"
    if missing_mandatory:
        ids = "、".join(row["item_id"] for row in missing_mandatory[:5])
        return f"{head}有 {len(missing_mandatory)} 条硬性要求缺失（{ids}），建议先补这些。完整报告见附件。"
    if missing:
        return f"{head}没有硬性缺失，但有 {len(missing)} 条没写全，可以对照报告补一下。"
    return f"{head}没有发现缺失项，可以提交。"


def _basename(path: str) -> str:
    import pathlib

    return pathlib.Path(path).name
