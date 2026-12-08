"""黑板（Blackboard）—— 子 Agent 之间唯一的共享通道。

设计原则（答辩会被问"为什么不用 Agent 互相对话"）：
- 子 Agent **不互相对话**，只把结构化结果写到黑板；编排器从黑板汇总。
- 理由：① 可复现 —— 同一批输入永远产出同一批任务包，结果可回放；
        ② 成本可控 —— 没有"你问我答"的额外 token 消耗；
        ③ 易观测 —— 黑板是一张表，谁判了什么、置信度多少，一眼看清。

线程安全：多个子 Agent 并发写结果，用一把锁保护 results / statuses。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..rules.engine import Finding


@dataclass
class TaskPackage:
    """派发给一个子 Agent 的结构化任务包。

    子 Agent 只看这个包，不看其他 Agent 的状态 —— 这是"不互相对话"的落地。

    `evidence` 是编排器**预先提取好的证据**（报告标题列表）。
    为什么要有它：一开始让子 Agent 自己用 list_files/read_docx_headings/search_text
    去摸证据，结果模型逐词 search（"目的""引言""实验"…），6 步预算耗尽还没登记判定。
    现在的分工是：**确定性提取归编排器，语义判断归子 Agent**，子 Agent 拿到证据直接判。
    """

    rule_id: str
    desc: str
    section: str  # 标题关键词，如 "实验目的|目的|引言|概述"
    report_files: list[str]  # 候选报告路径（相对 root）
    evidence: str = ""  # 编排器预提取的证据（标题列表 / 无标题说明）


@dataclass
class SubAgentResult:
    """一个子 Agent 的判定结果。"""

    rule_id: str
    verdict: str  # pass / fail
    confidence: float
    evidence: str
    status: str = "ok"  # ok / failed / timeout
    error: str = ""
    tokens: int = 0
    steps: int = 0


class Blackboard:
    def __init__(self, root: Path, findings: list[Finding]) -> None:
        self.root = root
        self.findings = findings
        self.tasks: dict[str, TaskPackage] = {}
        self.results: dict[str, SubAgentResult] = {}
        self.statuses: dict[str, str] = {}  # pending / running / done / failed
        self._lock = threading.Lock()

    # ---------- 编排器写任务 ----------

    def post_task(self, task: TaskPackage) -> None:
        with self._lock:
            self.tasks[task.rule_id] = task
            self.statuses[task.rule_id] = "pending"

    def mark_running(self, rule_id: str) -> None:
        with self._lock:
            self.statuses[rule_id] = "running"

    # ---------- 子 Agent 写结果 ----------

    def post_result(self, result: SubAgentResult) -> None:
        with self._lock:
            self.results[result.rule_id] = result
            self.statuses[result.rule_id] = "done" if result.status == "ok" else "failed"

    def mark_failed(self, rule_id: str, error: str) -> None:
        with self._lock:
            self.results[rule_id] = SubAgentResult(
                rule_id=rule_id, verdict="", confidence=0.0, evidence="",
                status="failed", error=error,
            )
            self.statuses[rule_id] = "failed"

    # ---------- 编排器读 ----------

    def get_result(self, rule_id: str) -> SubAgentResult | None:
        with self._lock:
            return self.results.get(rule_id)

    def all_done(self) -> bool:
        with self._lock:
            return all(s in {"done", "failed"} for s in self.statuses.values())

    def snapshot(self) -> dict[str, Any]:
        """给报告 / trace 用的只读快照。"""
        with self._lock:
            return {
                "tasks": {rid: t.__dict__ for rid, t in self.tasks.items()},
                "results": {rid: r.__dict__ for rid, r in self.results.items()},
                "statuses": dict(self.statuses),
            }
