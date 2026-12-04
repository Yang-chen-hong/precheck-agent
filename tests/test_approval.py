"""审批与快照的测试：超时必须真的超时，回滚必须真的还原。"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from precheck.approval import (
    ApprovalGate,
    ApprovalRequest,
    ApprovalStatus,
    SnapshotManager,
    cli_approve,
)


# ---------- 状态机 ----------

def test_默认是_pending() -> None:
    req = ApprovalRequest(tool_name="apply_fix", args={})
    assert req.pending and not req.approved


def test_重复_resolve_以先到的为准() -> None:
    req = ApprovalRequest(tool_name="apply_fix", args={})
    req.approve()
    req.reject()
    assert req.status == ApprovalStatus.APPROVED


# ---------- 闸门：超时 / 放行 ----------

def test_gate_超时自动判拒绝() -> None:
    gate = ApprovalGate(default_timeout=0.05)
    req = gate.request("apply_fix", {"path": "a.txt"}, "改文件")
    result = gate.wait(req.request_id)
    assert result.status == ApprovalStatus.TIMEOUT
    assert not result.approved


def test_gate_另一个线程批准() -> None:
    gate = ApprovalGate(default_timeout=2.0)
    req = gate.request("apply_fix", {})

    def _later() -> None:
        time.sleep(0.05)
        gate.approve(req.request_id)

    threading.Thread(target=_later, daemon=True).start()
    result = gate.wait(req.request_id)
    assert result.status == ApprovalStatus.APPROVED


def test_gate_未知请求报错() -> None:
    with pytest.raises(KeyError):
        ApprovalGate().wait("nope")


# ---------- CLI 审批：超时不再是注释 ----------

def test_cli_approve_超时按拒绝(monkeypatch) -> None:
    """把 input 换成一个"卡住 0.3 秒"的函数，模拟用户不输入。"""
    monkeypatch.setattr("builtins.input", lambda *a, **k: (time.sleep(0.3), "y")[1])
    req = ApprovalRequest(tool_name="apply_fix", args={}, description="测试")
    result = cli_approve(req, timeout_sec=0.05)
    assert result.status == ApprovalStatus.TIMEOUT


def test_cli_approve_输入_y_批准(monkeypatch) -> None:
    monkeypatch.setattr("builtins.input", lambda *a, **k: "y")
    req = ApprovalRequest(tool_name="apply_fix", args={})
    assert cli_approve(req, timeout_sec=1.0).approved


# ---------- 快照 ----------

def test_同秒两次快照不覆盖(tmp_path: Path) -> None:
    """旧版按秒命名，同秒第二次会 rmtree 掉第一次 —— 这是回归测试。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("v1", encoding="utf-8")

    mgr = SnapshotManager(tmp_path / "snaps")
    first = mgr.take("fix", src)
    second = mgr.take("fix", src)

    assert first != second
    assert first.exists() and second.exists()


def test_回滚还原文件内容(tmp_path: Path) -> None:
    src = tmp_path / "submission"
    src.mkdir()
    (src / "README.md").write_text("原始内容", encoding="utf-8")

    mgr = SnapshotManager(tmp_path / "snaps")
    snap = mgr.take("before-fix", src)

    (src / "README.md").write_text("被改坏了", encoding="utf-8")
    (src / "junk.txt").write_text("多余文件", encoding="utf-8")

    mgr.rollback(snap, src)

    assert (src / "README.md").read_text(encoding="utf-8") == "原始内容"
    assert not (src / "junk.txt").exists()
    # 清理临时目录，不留 .rollback-tmp / .rollback-old
    assert not (tmp_path / "submission.rollback-tmp").exists()
    assert not (tmp_path / "submission.rollback-old").exists()


def test_回滚不存在的快照报错(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        SnapshotManager(tmp_path / "snaps").rollback(tmp_path / "nope", tmp_path / "target")
