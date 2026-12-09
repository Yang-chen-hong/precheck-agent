"""多 Agent 编排器 —— B4 加分项的核心。

流程：分解 → 派发 → 黑板 → 汇总

1. **分解**：把 4 条语义规则（R07–R10）拆成 4 个结构化任务包；
2. **派发**：4 个子 Agent 通过 ThreadPoolExecutor 并行执行，互不对话；
3. **黑板**：子 Agent 只把结论写到黑板，编排器统一读取；
4. **汇总**：对每条规则做"投票 + 冲突消解 + 失败降级"，产出最终判定。

投票机制（答辩会被问"4 个 Agent 怎么投票"）：
- 每条规则有两个独立判断源：① LLM 子 Agent 的结论；② 确定性标题关键词检查。
- 两者一致 → 直接采纳，置信度取加权平均；
- 两者不一致 → 冲突消解：LLM 置信度 ≥ 0.7 时信 LLM，否则信确定性检查
  （因为标题关键词匹配是启发式，"研究背景"可能覆盖"目的"但不含关键词）；
- 子 Agent 挂了 → 失败降级：直接用确定性检查的结论，整体仍出报告。
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..llm.base import Provider
from ..rules.engine import Finding, RuleEngine
from .blackboard import Blackboard, SubAgentResult, TaskPackage
from .subagents.agent import SubAgent


@dataclass
class OrchestratorResult:
    verdicts: list[dict[str, Any]]   # 给 report.py 用的语义判定
    blackboard: Blackboard           # 留痕：每个子 Agent 的状态与原始结论
    conflicts: list[str]             # 冲突消解记录（答辩时讲"我们怎么处理分歧"）
    tokens: int = 0                  # 所有子 Agent 的 token 汇总（E2 用）
    steps: int = 0                   # 所有子 Agent 的步数汇总
    complete_rate: float = 0.0      # 语义登记完整率（ok 子 Agent / 总数）


class Orchestrator:
    def __init__(
        self,
        provider_factory: Callable[[str], Provider],
        *,
        max_workers: int = 4,
        per_agent_timeout: float = 90.0,
        trace_dir: Path | None = None,
    ) -> None:
        self.provider_factory = provider_factory
        self.max_workers = max_workers
        self.per_agent_timeout = per_agent_timeout
        self.trace_dir = trace_dir

    # ---------- 主入口 ----------

    def run(self, zip_path: Path, findings: list[Finding]) -> OrchestratorResult:
        """对一份提交包跑 4 个子 Agent 集群，返回语义判定。

        findings 是编排器外部已经跑好的确定性结果（CLI 路由阶段算的），
        这里只负责语义层，不重复跑确定性规则。
        """
        from ..rules.engine import detect_profile, open_submission

        engine = RuleEngine()
        sem_rules = engine.semantic_rules

        with open_submission(zip_path) as (root, _meta):
            profile = detect_profile(root)
            bb = Blackboard(root=root, findings=findings)
            report_files = self._find_reports(root)
            headings = self._all_headings(root)
            evidence = (
                "报告标题：" + "、".join(headings)
                if headings else "（报告没有任何标题样式）"
            )

            # 1. 分解：每条语义规则 → 一个任务包（证据随包下发，子 Agent 不用自己摸）
            for r in sem_rules:
                bb.post_task(TaskPackage(
                    rule_id=r["id"],
                    desc=r["desc"],
                    section=engine.section_for(r["id"], profile),
                    report_files=report_files,
                    evidence=evidence,
                ))

            # 2. 派发：并行跑 4 个子 Agent
            agents = [
                SubAgent(
                    task=bb.tasks[rid], blackboard=bb,
                    provider_factory=self.provider_factory,
                    trace_dir=self.trace_dir,
                )
                for rid in bb.tasks
            ]
            self._dispatch(agents)

            # 3. 汇总：投票 + 冲突消解 + 失败降级
            verdicts: list[dict[str, Any]] = []
            conflicts: list[str] = []
            for r in sem_rules:
                rid = r["id"]
                llm_result = bb.get_result(rid)
                det = self._heading_check(root, engine.section_for(r["id"], profile))

                verdict, note = self._resolve(rid, r["desc"], llm_result, det)
                if note:
                    conflicts.append(note)
                if verdict is not None:
                    verdicts.append(verdict)

        # 汇总子 Agent 级别的 token / 步数 / 完整率
        total_tokens = sum(r.tokens for r in bb.results.values())
        total_steps = sum(r.steps for r in bb.results.values())
        n_rules = len(bb.tasks)
        n_ok = sum(1 for r in bb.results.values() if r.status == "ok" and r.verdict in {"pass", "fail"})
        complete_rate = n_ok / n_rules if n_rules else 0.0

        return OrchestratorResult(
            verdicts=verdicts, blackboard=bb, conflicts=conflicts,
            tokens=total_tokens, steps=total_steps, complete_rate=complete_rate,
        )

    # ---------- 派发 ----------

    def _dispatch(self, agents: list[SubAgent]) -> None:
        """并行执行所有子 Agent，超时/异常都降级为 failed。"""
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            future_map = {pool.submit(a.run): a for a in agents}
            for fut in future_map:
                agent = future_map[fut]
                try:
                    fut.result(timeout=self.per_agent_timeout)
                except FutTimeout:
                    agent.bb.mark_failed(agent.task.rule_id, f"timeout after {self.per_agent_timeout}s")
                except Exception as exc:  # noqa: BLE001 - 线程内异常也要降级
                    agent.bb.mark_failed(agent.task.rule_id, f"{type(exc).__name__}: {exc}")

    # ---------- 投票 + 冲突消解 + 失败降级 ----------

    def _resolve(
        self,
        rule_id: str,
        desc: str,
        llm: SubAgentResult | None,
        det: tuple[str, float, str] | None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """对单条规则做最终判定。

        返回 (verdict_dict, conflict_note)。verdict_dict 为 None 表示无法判定。
        """
        llm_ok = llm is not None and llm.status == "ok" and llm.verdict in {"pass", "fail"}
        det_ok = det is not None

        # 两个源都有
        if llm_ok and det_ok:
            det_verdict, det_conf, det_ev = det  # type: ignore[misc]
            if llm.verdict == det_verdict:  # type: ignore[union-attr]
                # 一致：加权平均置信度
                conf = round(0.6 * llm.confidence + 0.4 * det_conf, 2)  # type: ignore[union-attr]
                return (
                    {
                        "rule": rule_id, "desc": desc,
                        "verdict": llm.verdict,  # type: ignore[union-attr]
                        "confidence": conf,
                        "evidence": llm.evidence,  # type: ignore[union-attr]
                    },
                    None,
                )
            # 不一致：冲突消解
            if llm.confidence >= 0.7:  # type: ignore[union-attr]
                chosen = llm.verdict  # type: ignore[union-attr]
                ev = llm.evidence  # type: ignore[union-attr]
                conf = round(llm.confidence * 0.8, 2)  # type: ignore[union-attr]
                note = f"{rule_id}: LLM({llm.verdict}, conf={llm.confidence}) 与确定性检查({det_verdict}) 冲突，采纳 LLM（置信度≥0.7）"  # type: ignore[union-attr]
            else:
                chosen = det_verdict
                ev = det_ev
                conf = det_conf
                note = f"{rule_id}: LLM({llm.verdict}, conf={llm.confidence}) 与确定性检查({det_verdict}) 冲突，采纳确定性检查（LLM 置信度<0.7）"  # type: ignore[union-attr]
            return (
                {"rule": rule_id, "desc": desc, "verdict": chosen, "confidence": conf, "evidence": ev},
                note,
            )

        # 只有 LLM（确定性检查跑不了，比如没有 docx）
        if llm_ok:
            return (
                {
                    "rule": rule_id, "desc": desc,
                    "verdict": llm.verdict,  # type: ignore[union-attr]
                    "confidence": llm.confidence,  # type: ignore[union-attr]
                    "evidence": llm.evidence,  # type: ignore[union-attr]
                },
                None,
            )

        # 只有确定性检查（LLM 子 Agent 挂了）—— 失败降级
        if det_ok:
            det_verdict, det_conf, det_ev = det  # type: ignore[misc]
            err = llm.error if llm else "子 Agent 未返回结果"
            return (
                {
                    "rule": rule_id, "desc": desc,
                    "verdict": det_verdict, "confidence": det_conf,
                    "evidence": f"[降级·确定性检查] {det_ev}（子 Agent 失败：{err}）",
                },
                f"{rule_id}: 子 Agent 失败，降级到确定性标题检查",
            )

        # 都没有 → 不输出这条判定（报告里会显示"未判定"）
        return None, f"{rule_id}: LLM 与确定性检查均不可用，标记为未判定"

    # ---------- 工具函数 ----------

    @staticmethod
    def _find_reports(root: Path) -> list[str]:
        return sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and p.suffix.lower() in {".docx", ".pdf"}
        )

    @staticmethod
    def _all_headings(root: Path) -> list[str]:
        """一次性提取报告里的所有标题（任务包与确定性检查共用，避免读两遍）。"""
        try:
            from docx import Document
        except ImportError:
            return []
        headings: list[str] = []
        for p in root.rglob("*.docx"):
            if not p.is_file():
                continue
            try:
                doc = Document(str(p))
            except Exception:  # noqa: BLE001 - 坏 docx 跳过
                continue
            for para in doc.paragraphs:
                text = para.text.strip()
                if text and para.style.name.startswith("Heading"):
                    headings.append(text)
        return headings

    @staticmethod
    def _heading_check(root: Path, section_keywords: str) -> tuple[str, float, str] | None:
        """确定性标题检查：读所有 docx 的标题，看是否有关键词命中。

        返回 (verdict, confidence, evidence) 或 None（没有 docx 时）。
        这是子 Agent 的"第二投票人"，也是失败降级的兜底。
        """
        if not section_keywords:
            return None
        keywords = [k.strip() for k in re.split(r"[|｜]", section_keywords) if k.strip()]
        if not keywords:
            return None

        if not any(p.is_file() for p in root.rglob("*.docx")):
            return None

        all_headings = Orchestrator._all_headings(root)
        if not all_headings:
            return ("fail", 0.9, "报告无任何标题样式")

        matched = [h for h in all_headings if any(k in h for k in keywords)]
        if matched:
            return ("pass", 1.0, f"命中标题：{matched[0]}")
        # 没命中关键词，但有标题 —— 可能是同义不同名，给中等置信度 fail
        return ("fail", 0.6, f"未命中关键词「{'/'.join(keywords)}」，现有标题：{'、'.join(all_headings[:5])}")
