"""审批状态机 + 文件快照回滚。

为什么需要：Agent 要帮学生修文件，但修坏了学生哭，
所以**所有写操作必须先审批 + 自动快照 + 可回滚**。

四条设计原则（答辩能讲）：
1. 审批失败一律"不执行"（安全优先），不做重试；
2. 快照在写操作**之前**自动做，不是写失败后才做；
3. 快照粒度按提交包（一次 zip 一个快照集）；
4. **超时按拒绝处理，而且超时是真的实现了**（旧版只有注释里有"超时"，
   实际是阻塞 input()，无人值守会永久卡住 —— 这是审查时抓出来的）。

状态机：
    pending ──approve──→ approved
       ├──reject──→ rejected
       └──timeout──→ timeout（安全默认：不执行）
"""
from __future__ import annotations

import os
import shutil
import threading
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
    description: str = ""
    status: ApprovalStatus = ApprovalStatus.PENDING
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: float = field(default_factory=time.time)
    resolved_at: float | None = None

    # ---- 状态迁移 ----

    def approve(self) -> None:
        self._resolve(ApprovalStatus.APPROVED)

    def reject(self) -> None:
        self._resolve(ApprovalStatus.REJECTED)

    def mark_timeout(self) -> None:
        self._resolve(ApprovalStatus.TIMEOUT)

    def _resolve(self, status: ApprovalStatus) -> None:
        if self.status != ApprovalStatus.PENDING:
            return  # 幂等：先到的结果说了算
        self.status = status
        self.resolved_at = time.time()

    # ---- 查询 ----

    @property
    def approved(self) -> bool:
        return self.status == ApprovalStatus.APPROVED

    @property
    def pending(self) -> bool:
        return self.status == ApprovalStatus.PENDING

    def is_expired(self, timeout_sec: float = 60.0) -> bool:
        return self.pending and (time.time() - self.created_at) > timeout_sec


class ApprovalGate:
    """程序化审批闸门：API / Web 用它（Day 8），CLI 用 cli_approve。

    调用方在另一个线程里 resolve，这里 wait 到超时自动判拒绝。
    """

    def __init__(self, default_timeout: float = 60.0) -> None:
        self.default_timeout = default_timeout
        self._requests: dict[str, ApprovalRequest] = {}
        self._lock = threading.Lock()

    def request(self, tool_name: str, args: dict, description: str = "") -> ApprovalRequest:
        req = ApprovalRequest(tool_name=tool_name, args=args, description=description)
        with self._lock:
            self._requests[req.request_id] = req
        return req

    def get(self, request_id: str) -> ApprovalRequest | None:
        with self._lock:
            return self._requests.get(request_id)

    def approve(self, request_id: str) -> bool:
        return self._resolve(request_id, "approve")

    def reject(self, request_id: str) -> bool:
        return self._resolve(request_id, "reject")

    def _resolve(self, request_id: str, action: str) -> bool:
        req = self.get(request_id)
        if req is None or not req.pending:
            return False
        getattr(req, action)()
        return True

    def wait(self, request_id: str, timeout: float | None = None) -> ApprovalRequest:
        """阻塞等到有结果；超时自动置 TIMEOUT（= 拒绝）。"""
        req = self.get(request_id)
        if req is None:
            raise KeyError(f"未知审批请求：{request_id}")
        limit = self.default_timeout if timeout is None else timeout
        deadline = time.monotonic() + limit
        while req.pending and time.monotonic() < deadline:
            time.sleep(0.02)
        if req.pending:
            req.mark_timeout()
        return req


class SnapshotManager:
    """按提交包做目录快照，支持一键回滚。

    两个旧版隐患（审查时抓出来的）：
    1. 快照名只到秒，同一秒两次 take 会 rmtree 掉前一个 → 现在加毫秒 + 短 uuid；
    2. rollback 先删目标再拷贝，中途失败目标就没了 → 现在先拷临时目录，
       再把目标改名备份、临时目录改名就位、最后删备份（任何一步失败都还能回退）。
    """

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def take(self, label: str, source_dir: Path) -> Path:
        ts = time.strftime("%Y%m%d-%H%M%S")
        suffix = f"{int(time.time() * 1000) % 1000:03d}-{uuid.uuid4().hex[:4]}"
        snap = self.base_dir / f"{ts}-{suffix}_{label}"
        if snap.exists():  # 理论上不会，防御性
            shutil.rmtree(snap)
        shutil.copytree(source_dir, snap)
        return snap

    def rollback(self, snapshot: Path, target_dir: Path) -> None:
        snapshot = Path(snapshot)
        target_dir = Path(target_dir)
        if not snapshot.exists():
            raise FileNotFoundError(f"快照不存在：{snapshot}")

        tmp = target_dir.with_name(target_dir.name + ".rollback-tmp")
        backup = target_dir.with_name(target_dir.name + ".rollback-old")
        if tmp.exists():
            shutil.rmtree(tmp)
        if backup.exists():
            shutil.rmtree(backup)

        shutil.copytree(snapshot, tmp)  # 先拷到临时目录：这一步失败，目标毫发无损
        if target_dir.exists():
            target_dir.rename(backup)
        try:
            tmp.rename(target_dir)
        except OSError:
            if backup.exists():  # 就位失败，把原目录还回去
                backup.rename(target_dir)
            raise
        if backup.exists():
            shutil.rmtree(backup)

    def list(self, limit: int = 10) -> list[Path]:
        return sorted(self.base_dir.iterdir(), reverse=True)[:limit]


# ---------- CLI 审批（带真超时） ----------

def cli_approve(req: ApprovalRequest, timeout_sec: float = 120.0) -> ApprovalRequest:
    """终端交互审批：超时未输入按拒绝处理。

    实现说明：input() 无法原生超时，所以放到守护线程里读，主线程 join(timeout)。
    超时后线程仍在阻塞（daemon，不阻止进程退出），因此**一次审批只能用一次**；
    需要连续审批时用 ApprovalGate。
    """
    print(f"\n{'=' * 52}")
    print(f"[审批请求] {req.tool_name}  ({req.request_id})")
    print(f"  描述：{req.description}")
    print(f"  参数：{req.args}")
    print(f"{'=' * 52}")
    print(f"  [Y] 批准    [N] 拒绝    (超时 {int(timeout_sec)}s 默认拒绝)")

    answer: dict[str, str] = {}

    def _read() -> None:
        try:
            answer["choice"] = (input("你的选择：") or "").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer["choice"] = "n"

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    reader.join(timeout_sec)

    if reader.is_alive():
        req.mark_timeout()
        print(f"\n[超时 {int(timeout_sec)}s] 按拒绝处理，操作未执行。")
        return req

    if answer.get("choice") in {"y", "yes"}:
        req.approve()
    else:
        req.reject()
    return req


__all__ = [
    "ApprovalStatus",
    "ApprovalRequest",
    "ApprovalGate",
    "SnapshotManager",
    "cli_approve",
]
