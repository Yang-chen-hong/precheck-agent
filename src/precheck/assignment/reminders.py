"""截止提醒：用基座已有的 CronService 建一次性任务，走基座 IM 渠道推送。

已确认的基座 API（`deeptutor/services/cron/service.py`）：
    svc = get_cron_service()
    svc.add_job(
        name=..., message=..., schedule=CronSchedule(kind="at", at_ms=...),
        owner=CronOwner(kind="chat", user_id=...), delete_after_run=True,
    )
    svc.list_jobs(owner_key=...), svc.cancel_job(job_id, owner_key=...)

因此**不引入 APScheduler**——基座已有调度器，再引一个会带来两套调度、两种时区处理。
"""

from __future__ import annotations

import hashlib
import json
import logging
import pathlib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

REMIND_OFFSETS_DAYS = (3, 1)
REMIND_HOUR = 9  # 提前 N 天的上午 9 点提醒


@dataclass
class ReminderPlan:
    """一条待建的提醒计划。"""

    assignment_id: str
    title: str
    due_at: datetime
    offsets: tuple[int, ...] = REMIND_OFFSETS_DAYS


@dataclass
class ReminderResult:
    created: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    failed: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"created": self.created, "skipped": self.skipped, "failed": self.failed}


def plan_from_deadline(assignment_id: str, title: str, deadline: str) -> ReminderPlan | None:
    """从 rubric 的 deadline 字段生成提醒计划；解析不了返回 None。"""
    due = parse_deadline(deadline)
    if due is None:
        logger.info("deadline 无法解析（%r），不建提醒", deadline)
        return None
    return ReminderPlan(assignment_id=assignment_id, title=title, due_at=due)


def parse_deadline(value: str, *, now: datetime | None = None) -> datetime | None:
    """解析截止日期。支持 YYYY-MM-DD / YYYY年M月D日 / M月D日 / 今天/明天/后天。"""
    text = (value or "").strip()
    if not text:
        return None
    base = now or datetime.now()

    for keyword, delta in (("今天", 0), ("明天", 1), ("后天", 2), ("大后天", 3)):
        if keyword in text:
            return (base + timedelta(days=delta)).replace(
                hour=23, minute=59, second=0, microsecond=0
            )

    match = re.search(r"(20\d{2})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})", text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return datetime(year, month, day, 23, 59)
        except ValueError:
            return None

    match = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日?", text)
    if match:
        month, day = (int(part) for part in match.groups())
        year = base.year
        try:
            candidate = datetime(year, month, day, 23, 59)
        except ValueError:
            return None
        if candidate < base:  # 已经过了 → 认为指明年
            candidate = datetime(year + 1, month, day, 23, 59)
        return candidate

    return None


def create_reminders(
    plan: ReminderPlan,
    *,
    user_id: str,
    channel: str = "",
    now: datetime | None = None,
) -> ReminderResult:
    """按计划建 cron 任务；同一 (assignment, offset) 只建一次。"""
    result = ReminderResult()
    base = now or datetime.now()

    try:
        from deeptutor.services.cron import CronOwner, CronSchedule, get_cron_service

        service = get_cron_service()
    except Exception as exc:  # noqa: BLE001 - 无基座环境
        logger.error("拿不到基座 CronService：%s", exc)
        result.failed.append({"reason": f"cron service unavailable: {exc}"})
        return result

    owner = CronOwner(kind="chat", user_id=user_id, channel=channel)

    for offset in plan.offsets:
        fire_at = plan.due_at - timedelta(days=offset)
        fire_at = fire_at.replace(hour=REMIND_HOUR, minute=0, second=0, microsecond=0)
        if fire_at <= base:
            result.skipped.append(
                {"offset_days": offset, "reason": "触发时间已过", "fire_at": fire_at.isoformat()}
            )
            continue

        dedup_key = _dedup_key(plan.assignment_id, offset)
        if _already_scheduled(service, owner, dedup_key):
            result.skipped.append({"offset_days": offset, "reason": "已存在同键提醒"})
            continue

        message = _message(plan, offset)
        try:
            job = _add_job_with_retry(
                service,
                name=f"{plan.title}（T-{offset}）[{dedup_key}]",
                message=message,
                schedule=CronSchedule(kind="at", at_ms=int(fire_at.timestamp() * 1000)),
                owner=owner,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("建提醒失败（offset=%d）：%s", offset, exc)
            result.failed.append({"offset_days": offset, "reason": str(exc)})
            continue

        result.created.append(
            {
                "job_id": getattr(job, "id", ""),
                "offset_days": offset,
                "fire_at": fire_at.isoformat(),
                "message": message,
                "dedup_key": dedup_key,
            }
        )

    return result


def _add_job_with_retry(service: Any, *, name: str, message: str, schedule: Any, owner: Any):
    """建任务，最多重试 3 次（写 sqlite 偶发失败时有用）。"""
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            return service.add_job(name=name, message=message, schedule=schedule, owner=owner)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"add_job 连续失败 3 次：{last_error}")


def _already_scheduled(service: Any, owner: Any, dedup_key: str) -> bool:
    """去重：任务名里带 dedup_key，列出该 owner 的任务逐一比对。"""
    try:
        jobs = service.list_jobs(owner_key=owner.key())
    except Exception:  # noqa: BLE001
        return False
    return any(dedup_key in (getattr(job, "name", "") or "") for job in jobs)


def _dedup_key(assignment_id: str, offset: int) -> str:
    digest = hashlib.sha1(f"{assignment_id}:{offset}".encode()).hexdigest()[:8]
    return f"T-{offset}:{digest}"


def _message(plan: ReminderPlan, offset: int) -> str:
    when = plan.due_at.strftime("%Y-%m-%d %H:%M")
    if offset == 0:
        return f"「{plan.title}」今天 {when} 截止，记得提交。"
    return f"「{plan.title}」还有 {offset} 天截止（{when}），需要提交的内容别落下。"


def parse_natural_task(text: str, *, now: datetime | None = None) -> tuple[str, datetime] | None:
    """解析"后天要交高数实验"这类自然语言，返回 (任务名, 截止时间)。

    只处理明确的时间词（今天/明天/后天/大后天/N月N日），解析不出返回 None，
    交给上层让用户补充信息，而不是猜一个时间建错提醒。
    """
    base = now or datetime.now()
    stripped = (text or "").strip()
    if not stripped:
        return None

    due = parse_deadline(stripped, now=base)
    if due is None:
        return None

    name = stripped
    for keyword in ("今天", "明天", "后天", "大后天"):
        name = name.replace(keyword, "")
    name = re.sub(r"(20\d{2}[-/年.]\d{1,2}[-/月.]\d{1,2}日?)", "", name)
    name = re.sub(r"(\d{1,2}月\d{1,2}日?)", "", name)
    for filler in ("要交", "交", "提醒我", "记得", "帮我", "一下", "的"):
        name = name.replace(filler, "")
    name = name.strip(" ，,。.、")

    return (name or "作业", due)


def list_owner_jobs(user_id: str) -> list[dict[str, Any]]:
    """本地验证用：列出该用户已建的提醒（答辩演示时用来证明任务真的进了调度器）。"""
    try:
        from deeptutor.services.cron import CronOwner, get_cron_service

        service = get_cron_service()
        owner = CronOwner(kind="chat", user_id=user_id)
        jobs = service.list_jobs(owner_key=owner.key())
    except Exception as exc:  # noqa: BLE001
        logger.error("读取 cron 任务失败：%s", exc)
        return []
    return [
        {
            "job_id": job.id,
            "name": job.name,
            "next_run_at_ms": getattr(job.state, "next_run_at_ms", None),
            "enabled": job.enabled,
        }
        for job in jobs
    ]


__all__ = [
    "plan_from_deadline",
    "create_reminders",
    "parse_deadline",
    "parse_natural_task",
    "list_owner_jobs",
    "ReminderPlan",
    "ReminderResult",
]
