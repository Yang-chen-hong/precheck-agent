"""自适应路由：先用零成本规则跑一遍，再决定要不要上 LLM。

为什么需要（答辩可以这么讲）：
  混合方案 100% 召回/精确，但每个包要 1.4 万 token。而 13 个包里有一批
  「根本不需要语义判断」的情况：没有报告、报告打不开、或者确定性层已经判死。
  这些包再让 LLM 走一遍 6 步，纯属烧钱。

两种策略，取舍不同：

  safe（默认推荐）
    只在「没有可判语义的对象」时跳过 LLM：
      - 包里没有 .docx/.pdf（R19 skipped）→ 语义规则不适用，跳过；
      - 报告打不开（R19 violated）→ 让 LLM 猜只会复现它的老毛病（benchmark 里 4 个误报都是 R19），跳过。
    有可读报告就一定上 LLM，**不牺牲召回**。

  fast（省钱，有风险）
    在 safe 的基础上再加一条：确定性 19 条全部通过就跳过 LLM。
    风险很具体：一个「README/依赖/源码/报告都在、字数也够，但报告全是废话没有章节」的包，
    确定性层全过，语义层却该报 R07–R10 —— 这正是 benchmark 里 case-12 的用途。
"""
from __future__ import annotations

from dataclasses import dataclass

from .rules.engine import Finding

POLICIES = ("safe", "fast")


@dataclass(frozen=True)
class Decision:
    run_llm: bool
    policy: str
    reason: str
    semantic_applicable: bool = True  # False = 语义规则根本无从判定（不是"没跑"）


def _index(findings: list[Finding]) -> dict[str, Finding]:
    return {f.rule_id: f for f in findings}


def decide(findings: list[Finding], policy: str = "safe",
           coverage: bool = True, missing: list[str] | None = None) -> Decision:
    if policy not in POLICIES:
        raise ValueError(f"未知路由策略 {policy!r}，可选 {POLICIES}")

    idx = _index(findings)
    r19 = idx.get("R19")
    report_state = r19.status if r19 else "skipped"
    violated = [f.rule_id for f in findings if f.violated]

    # 1) 没有任何报告文件：R07–R10 无从判定
    if report_state == "skipped":
        return Decision(
            run_llm=False,
            policy=policy,
            reason="包内没有 .docx/.pdf 报告（R19 skipped），语义规则不适用，跳过 LLM",
            semantic_applicable=False,
        )

    # 2) 报告打不开：LLM 只能猜，而它恰恰最容易在这里误报
    if report_state == "violated":
        return Decision(
            run_llm=False,
            policy=policy,
            reason="报告无法打开（R19 违规），语义判断没有依据，跳过 LLM 以免产生误报",
            semantic_applicable=False,
        )

    # 3) fast：确定性全过 **且标题覆盖全部语义章节** 才跳过 LLM
    if policy == "fast" and not violated:
        if coverage:
            return Decision(
                run_llm=False,
                policy=policy,
                reason="确定性全过，且标题已覆盖 4 类语义章节（fast 策略：信任标题，跳过 LLM）",
                semantic_applicable=True,
            )
        return Decision(
            run_llm=True,
            policy=policy,
            reason=f"确定性全过，但标题未覆盖 {missing or '部分语义章节'}，仍需 LLM 判语义",
        )

    if violated:
        return Decision(
            run_llm=True,
            policy=policy,
            reason=f"确定性层有 {len(violated)} 条违规，需语义层补全章节判断",
        )
    return Decision(run_llm=True, policy=policy, reason="有可读报告，交由 LLM 判定语义章节")


__all__ = ["Decision", "decide", "POLICIES"]
