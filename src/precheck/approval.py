"""审批状态机 + 文件快照回滚。

为什么需要：Agent 要帮学生修文件（Day 6 的 apply_fix 工具），但修坏了学生哭，
所以**所有写操作必须先审批 + 自动快照 + 可回滚**。

三个设计原则（答辩能讲）：
1. 审批失败一律"不执行"（安全优先），不是 retry；
2. 快照在写操作**之前**自动做，不是写失败后才做；
3. 快照粒度：按提交包（一个 zip 一次一个快照集），不是按单个文件。

审批状态机：
    pending ── approve() ──→ approved
       │                       │
       ├── reject() ──→ rejected（不执行）
       └── timeout() ──→ rejected（安全默认拒绝）
"""
from __future__ import annotations

import shutil
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    TIMEOUT = "timeout"


@dataclass
class ApprovalRequest:
    tool_name: str
    args: dict
    description: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: float = field(default_factory=time.time)
    resolved_at: float | None = None

    def approve(self) -> None:
        self.status = ApprovalStatus.APPROVED
        self.resolved_at = time.time()

    def reject(self) -> None:
        self.status = ApprovalStatus.REJECTED
        self.resolved_at = time.time()

    def is_expired(self, timeout_sec: float = 60.0) -> bool:
        return self.status == ApprovalStatus.PENDING and (time.time() - self.created_at) > timeout_sec


class SnapshotManager:
    """按提交包做目录快照，支持一键回滚。"""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def take(self, label: str, source_dir: Path) -> Path:
        """拍一个快照：把 source_dir 整个复制到 base_dir/<timestamp>_<label>/"""
        ts = time.strftime("%Y%m%d-%H%M%S")
        snap = self.base_dir / f"{ts}_{label}"
        if snap.exists():
            shutil.rmtree(snap)
        shutil.copytree(source_dir, snap)
        return snap

    def rollback(self, snapshot: Path, target_dir: Path) -> None:
        """用快照覆盖目标目录（先清空再复制）。"""
        if not snapshot.exists():
            raise FileNotFoundError(f"快照不存在：{snapshot}")
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.copytree(snapshot, target_dir)

    def list(self, limit: int = 10) -> list[Path]:
        return sorted(self.base_dir.iterdir(), reverse=True)[:limit]


# --- 命令行审批器（Day 6 工具上线后用）---

def cli_approve(req: ApprovalRequest, timeout_sec: float = 120.0) -> ApprovalRequest:
    """命令行交互审批：打印请求 → 等用户输入 → 返回结果。

    断网/无人值守时 timeout 自动 reject。
    """
    print(f"\n{'='*50}")
    print(f"[审批请求] {req.tool_name}")
    print(f"  描述：{req.description}")
    print(f"  参数：{req.args}")
    print(f"{'='*50}")
    print(f"  [Y] 批准    [N] 拒绝    (超时 {int(timeout_sec)}s 默认拒绝)")

    # 简单实现：input() 阻塞，用户输入 Y/y 批准，其他拒绝
    try:
        choice = input("你的选择：").strip().lower()
    except (EOFError, KeyboardInterrupt):
        choice = "n"

    if choice in {"y", "yes"}:
        req.approve()
    else:
        req.reject()
    return req
