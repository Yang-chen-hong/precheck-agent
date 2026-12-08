"""单规则子 Agent。

每个子 Agent 只干一件事：判定一条语义规则（R07 / R08 / R09 / R10）。
它不关心其他规则、不与其他子 Agent 对话，只把结论写到黑板。

为什么把 prompt 压到"一条规则"：
- 原单 Agent 要同时判 4 条，容易漏判（Day 6 发现 case-01 时有 4 条没登记完就 final）；
- 拆成 4 个后每个子 Agent 的任务边界极清晰，"判完就收工"，漏判率下降；
- 这也是消融实验 E2（单 Agent vs 集群）要对比的核心变量。

为什么把证据直接塞进 prompt（v2 修正）：
- v1 让子 Agent 自己 list_files / read_docx_headings / search_text 摸证据，
  结果它逐词 search（"目的""引言""实验"…），6 步预算用完还没登记判定，
  case-05 上 4 个子 Agent 有 3 个失败降级；
- v2 由编排器一次性提取标题证据随任务包下发，子 Agent 2–3 步就能判完。
  分工变成：**确定性提取归编排器，语义判断归子 Agent**。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from ...kernel.budget import Budget
from ...kernel.loop import AgentLoop
from ...llm.base import Provider
from ...trace.recorder import TraceRecorder
from .toolbox import SubAgentToolbox
from ..blackboard import Blackboard, SubAgentResult, TaskPackage

SUB_AGENT_TASK = """你是语义规则判定子 Agent，**只负责这一条规则**：{rule_id} —— {desc}

判定标准：报告是否包含「{section}」类章节（标题语义相近即可，不要求字字吻合）。

编排器已经把证据提取好了，直接用：
{evidence}

工作方式：
1. 先基于上面这份标题证据做判断；
2. 只有在证据明显不足时，才补一次 read_text 读报告正文；
   **不要逐个关键词去 search_text 试**——那是浪费步数，你只有 8 步；
3. 立刻调用 record_semantic_verdict 登记：rule_id={rule_id}，verdict=pass/fail，
   evidence=引用你看到的实际标题原文（或说明"报告没有任何标题"），confidence=0~1；
4. 登记完就给最终结论，不要再继续探索。

只判 {rule_id} 这一条。**没登记判定 = 本次判定作废**，所以登记优先于"再查一下"。
"""


class SubAgent:
    """负责单条语义规则的子 Agent。"""

    def __init__(
        self,
        task: TaskPackage,
        blackboard: Blackboard,
        provider_factory: Callable[[str], Provider],
        *,
        max_steps: int = 8,
        trace_dir: Path | None = None,
    ) -> None:
        self.task = task
        self.bb = blackboard
        self.provider_factory = provider_factory
        self.max_steps = max_steps
        self.trace_dir = trace_dir

    def run(self) -> SubAgentResult:
        """执行判定，把结果写到黑板并返回。

        任何异常都在这里兜住，转成 status=failed 的结果 ——
        编排器的失败降级靠这个：一个子 Agent 挂了不影响整体。
        """
        rule_id = self.task.rule_id
        self.bb.mark_running(rule_id)
        try:
            toolbox = SubAgentToolbox(self.bb.root)
            provider = self.provider_factory(rule_id)
            recorder = TraceRecorder(
                trace_id=f"sub-{rule_id}", out_dir=self.trace_dir,
            ) if self.trace_dir else None
            loop = AgentLoop(
                provider, toolbox,
                recorder=recorder,
                budget=Budget(max_steps=self.max_steps),
            )
            task_text = SUB_AGENT_TASK.format(
                rule_id=rule_id,
                desc=self.task.desc,
                section=self.task.section,
                evidence=self.task.evidence or "（编排器未提供证据）",
            )
            run_result = loop.run(task_text)
            tokens, steps = run_result.tokens, run_result.steps

            v = toolbox.verdict
            if v is None:
                result = SubAgentResult(
                    rule_id=rule_id, verdict="", confidence=0.0,
                    evidence="子 Agent 未登记判定结果", status="failed",
                    error="no_verdict_recorded", tokens=tokens, steps=steps,
                )
            else:
                result = SubAgentResult(
                    rule_id=rule_id, verdict=v["verdict"],
                    confidence=v["confidence"], evidence=v["evidence"],
                    status="ok", tokens=tokens, steps=steps,
                )
        except Exception as exc:  # noqa: BLE001 - 子 Agent 失败必须降级，不能炸编排器
            result = SubAgentResult(
                rule_id=rule_id, verdict="", confidence=0.0, evidence="",
                status="failed", error=f"{type(exc).__name__}: {exc}",
            )

        self.bb.post_result(result)
        return result
