"""教师端项目存储：一个项目 = 一份要求 + 若干次班级检查。

为什么做成「项目」：
教师端不是一次性工具——同一门课会反复收作业。项目把「要求 + 检查历史」放在一起，
像聊天会话一样可切换、可回看；下面再分「检查」和「分析」两块。

存储：teacher_data/projects/<id>.json（本地 JSON，不引入数据库）
"""

from __future__ import annotations

import json
import pathlib
import time
import uuid
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[2] / "teacher_data" / "projects"
MAX_RUNS = 30

__all__ = [
    "create_project",
    "list_projects",
    "get_project",
    "update_project",
    "delete_project",
    "save_run",
]


def _dir() -> pathlib.Path:
    ROOT.mkdir(parents=True, exist_ok=True)
    return ROOT


def _path(pid: str) -> pathlib.Path:
    return _dir() / f"{pid}.json"


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _write(project: dict[str, Any]) -> None:
    project["updated_at"] = _now()
    _path(project["id"]).write_text(
        json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def create_project(
    name: str,
    requirement_text: str,
    answer_key: str = "",
    checks: list[str] | None = None,
    plugin: str = "",
    owner: str = "",
) -> dict[str, Any]:
    name = (name or "").strip() or "未命名项目"
    project = {
        "id": "p" + uuid.uuid4().hex[:10],
        "name": name[:80],
        "owner": (owner or "").strip(),
        "created_at": _now(),
        "updated_at": _now(),
        "requirement_text": requirement_text or "",
        "answer_key": answer_key or "",
        "checks": checks or ["completeness"],
        "plugin": plugin or "",
        "runs": [],
    }
    _write(project)
    return project


def _owned(project: dict[str, Any], owner: str | None) -> bool:
    """owner=None 表示不做归属校验（内部调用）；空 owner 表示历史演示数据，登录后可见。"""
    if owner is None:
        return True
    project_owner = str(project.get("owner") or "")
    return project_owner in ("", (owner or "").strip())


def _load(pid: str) -> dict[str, Any] | None:
    path = _path(pid)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _brief(project: dict[str, Any]) -> dict[str, Any]:
    runs = project.get("runs") or []
    latest = runs[-1] if runs else None
    return {
        "id": project["id"],
        "name": project["name"],
        "created_at": project.get("created_at", ""),
        "updated_at": project.get("updated_at", ""),
        "plugin": project.get("plugin", ""),
        "runs": len(runs),
        "latest": {
            "at": latest.get("at", ""),
            "students": latest.get("students", 0),
            "avg_pass_rate": latest.get("avg_pass_rate", 0.0),
            "high_risk": latest.get("high_risk", 0),
        }
        if latest
        else None,
    }


def list_projects(owner: str | None = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in sorted(_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            project = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(project, dict) and project.get("id") and _owned(project, owner):
            items.append(_brief(project))
    return items


def get_project(pid: str, owner: str | None = None) -> dict[str, Any] | None:
    project = _load(pid)
    if project is None or not _owned(project, owner):
        return None
    return project


def update_project(pid: str, owner: str | None = None, **fields: Any) -> dict[str, Any] | None:
    project = get_project(pid, owner)
    if project is None:
        return None
    for key in ("name", "requirement_text", "answer_key"):
        if key in fields and fields[key] is not None:
            project[key] = str(fields[key])[:160 if key == "name" else 100000]
    if fields.get("checks") is not None:
        project["checks"] = list(fields["checks"])
    if fields.get("plugin") is not None:
        project["plugin"] = str(fields["plugin"])
    _write(project)
    return project


def delete_project(pid: str, owner: str | None = None) -> bool:
    project = get_project(pid, owner)
    if project is None:
        return False
    path = _path(pid)
    if path.exists():
        path.unlink()
        return True
    return False


def save_run(
    pid: str, summary: dict[str, Any], report_md: str, report_html: str = ""
) -> dict[str, Any] | None:
    """把一次批量检查追加到项目的 runs 里。"""
    project = _load(pid)
    if project is None:
        return None
    run = {
        "id": "r" + uuid.uuid4().hex[:8],
        "at": _now(),
        "students": summary.get("students", 0),
        "failed": summary.get("failed", 0),
        "avg_pass_rate": summary.get("avg_pass_rate", 0.0),
        "high_risk": (summary.get("risk_counts") or {}).get("高", 0),
        "requirement_count": summary.get("requirement_count", 0),
        "answer_points": summary.get("answer_points", 0),
        "summary": summary,
        "report_md": report_md,
        "report_html": report_html,
    }
    runs = project.setdefault("runs", [])
    runs.append(run)
    project["runs"] = runs[-MAX_RUNS:]
    _write(project)
    return run
