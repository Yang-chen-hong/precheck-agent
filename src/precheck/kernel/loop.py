"""T-A-O 主循环 —— 整个项目的核心，答辩要能默写这一段。

三个终止条件：
  1. 模型给出最终结论（step.final 不为空）
  2. 预算耗尽（步数 / token / 墙钟时间）
  3. 连续 3 次完全相同的动作 —— 无进展检测，防死循环

一条关键原则：**工具报错不是异常，是观察**。
模型看到 "[ERROR] 文件不存在" 才有机会改路径重试，
这正是 Agent 与"写死的流水线"的本质区别。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..llm.base import Provider, Step, ToolCall, ToolSpec
from ..tools.base import ToolBox
from ..trace.recorder import TraceRecorder
from .budget import Budget


@dataclass
class RunResult:
    trace_id: str
    answer: str
    status: str  # ok / budget / stalled / error
    steps: int
    tokens: int
    trace_path: Path

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class AgentLoop:
    def __init__(
        self,
        llm: Provider,
        toolbox: ToolBox,
        *,
        recorder: TraceRecorder | None = None,
        budget: Budget | None = None,
        approve: Callable[[ToolCall], bool] | None = None,
    ) -> None:
        self.llm = llm
        self.toolbox = toolbox
        self.rec = recorder or TraceRecorder()
        self.budget = budget or Budget()
        self.approve = approve
        self.observations: list[str] = []

    # ---------- 主循环 ----------

    def run(self, task: str) -> RunResult:
        self.rec.record("task", task=task)
        tools = self.toolbox.list_tools()
        history: list[dict[str, str]] = [{"role": "user", "content": task}]
        last_sig: str | None = None
        repeats = 0

        while True:
            reason = self.budget.exhausted()
            if reason:
                return self._finish("budget", f"预算耗尽（{reason}）。已获得 {len(self.observations)} 条观察：\n" + self._digest())

            try:
                step: Step = self.llm.think(task, history, tools)
            except Exception as exc:  # noqa: BLE001 - 模型侧失败不应让整个进程崩
                return self._finish("error", f"模型调用失败：{type(exc).__name__}: {exc}")

            self.budget.tick()
            self.budget.add_tokens(step.tokens)
            self.rec.record("thought", thought=step.thought, tokens=step.tokens)

            if step.is_final:
                return self._finish("ok", step.final or "")
            if not step.tool_calls:
                # 模型没调工具也没给结论：把它这一句当作回答，避免空转
                return self._finish("ok", step.thought)

            for call in step.tool_calls:
                sig = f"{call.name}:{json.dumps(call.args, sort_keys=True, ensure_ascii=False)}"
                repeats = repeats + 1 if sig == last_sig else 0
                last_sig = sig
                if repeats >= 2:
                    return self._finish(
                        "stalled",
                        f"检测到无进展：连续 {repeats + 1} 次重复动作 {call.name}，主动终止。\n" + self._digest(),
                    )

                observation = self._act(call, tools)
                self.observations.append(observation)
                history.append({"role": "assistant", "content": step.thought or "（这一步没有说明）"})
                history.append({"role": "user", "content": f"[观察] {call.name} 返回：\n{observation}"})

    # ---------- 执行单个动作 ----------

    def _act(self, call: ToolCall, tools: list[ToolSpec]) -> str:
        spec = next((t for t in tools if t.name == call.name), None)

        # 工具名幻觉：不抛异常，把可用工具列表回灌给模型让它重选
        if spec is None:
            observation = "[ERROR] 工具 " f"{call.name!r} 不存在。可用工具：" + ", ".join(t.name for t in tools)
            self.rec.record("action", name=call.name, args=call.args, status="unknown_tool")
            self.rec.record("observation", text=observation)
            return observation

        # 危险操作：先问人，拒绝或超时都按"不执行"处理
        if spec.dangerous and self.approve is not None and not self.approve(call):
            observation = "[ERROR] 该操作需要人工审批，已被拒绝，未执行。"
            self.rec.record("action", name=call.name, args=call.args, status="rejected")
            self.rec.record("observation", text=observation)
            return observation

        try:
            observation = self.toolbox.call(call.name, call.args)
            status = "ok"
        except Exception as exc:  # noqa: BLE001 - 工具失败要变成观察，不是崩溃
            observation = f"[ERROR] {type(exc).__name__}: {exc}"
            status = "error"

        self.rec.record("action", name=call.name, args=call.args, status=status)
        self.rec.record("observation", text=observation)
        return observation

    # ---------- 收尾 ----------

    def _digest(self) -> str:
        if not self.observations:
            return "（没有拿到任何观察）"
        return "\n".join(f"- {obs[:200]}" for obs in self.observations[-5:])

    def _finish(self, status: str, answer: str) -> RunResult:
        self.rec.record(
            "final",
            status=status,
            answer=answer,
            steps=self.budget.steps,
            tokens=self.budget.tokens,
            elapsed=round(self.budget.elapsed(), 2),
        )
        path = self.rec.close()
        return RunResult(
            trace_id=self.rec.trace_id,
            answer=answer,
            status=status,
            steps=self.budget.steps,
            tokens=self.budget.tokens,
            trace_path=path,
        )
