"""证据驱动的置信度校准。

为什么不直接把模型自报的 0.95 当作结论可靠度：
LLM 的概率没有经过校准，系统性偏高，而且和"证据是否真的存在"无关。
这里的 confidence 由三路信号加权：

  evidence  证据本身有多硬（覆盖度 + 能否在原文精确定位）
  model     模型自报把握（只占一小部分权重）
  rule      确定性规则是否给出同向结论

并且「该不该自动下结论」由规则判定（needs_review），不由模型自己决定。
"""

from __future__ import annotations

from .schemas import Coverage, Evidence, Judgement, Verdict

# 自动结论的置信度门槛：低于它一律标「建议人工复核」
REVIEW_THRESHOLD = 0.55

_COVERAGE_SCORE = {
    Coverage.full: 0.90,
    Coverage.partial: 0.55,
    Coverage.none: 0.30,
}


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def calibrate(
    judgement: Judgement,
    evidence: Evidence,
    *,
    rule_agrees: bool | None = None,
) -> Judgement:
    """给一条判定算校准后的置信度，并标记是否需要人工复核。

    Args:
        judgement: 模型（或规则）给出的判定。
        evidence: 该条目的证据（已完成 locate/verified）。
        rule_agrees: 规则通道是否给出相同判定；None 表示规则没覆盖这条。
    """
    parts = _score_parts(judgement, evidence, rule_agrees)
    confidence = _combine(parts, judgement.source)
    needs_review, reason = _review_decision(judgement, evidence, parts, confidence, rule_agrees)
    return judgement.model_copy(
        update={
            "confidence": round(confidence, 3),
            "confidence_parts": {key: round(value, 3) for key, value in parts.items()},
            "needs_review": needs_review,
            "review_reason": reason,
        }
    )


def _score_parts(
    judgement: Judgement, evidence: Evidence, rule_agrees: bool | None
) -> dict[str, float]:
    evidence_score = _COVERAGE_SCORE[evidence.coverage]
    if evidence.coverage is not Coverage.none and evidence.start_offset is not None:
        # 引文能在原文按偏移精确定位 → 证据更硬
        evidence_score = min(1.0, evidence_score + 0.05)
    if judgement.source == "rule" and evidence.coverage is Coverage.none:
        # 规则说缺失是"算出来的事实"，比模型说没找到更确定
        evidence_score = 0.95
    if (
        judgement.source != "rule"
        and evidence.coverage is not Coverage.none
        and evidence.evidence_quote
        and evidence.start_offset is None
    ):
        # 引文没法按偏移坐实（比如只是文件头元数据），只扣分，不强制复核
        evidence_score = max(0.0, evidence_score - 0.06)

    model_score = 0.5 if judgement.model_confidence is None else _clamp(judgement.model_confidence)
    if judgement.source == "rule":
        model_score = 0.9

    if rule_agrees is True:
        rule_score = 1.0
    elif rule_agrees is False:
        rule_score = 0.35
    else:
        rule_score = 0.5

    return {"evidence": evidence_score, "model": model_score, "rule": rule_score}


def _combine(parts: dict[str, float], source: str) -> float:
    if source == "rule":
        # 规则判定主要看事实本身，模型只作陪衬
        return _clamp(0.85 * parts["evidence"] + 0.15 * parts["rule"])
    return _clamp(0.55 * parts["evidence"] + 0.25 * parts["model"] + 0.20 * parts["rule"])


def _review_decision(
    judgement: Judgement,
    evidence: Evidence,
    parts: dict[str, float],
    confidence: float,
    rule_agrees: bool | None,
) -> tuple[bool, str]:
    """需要复核的情形，按「越具体越先说」的顺序判定。"""
    if judgement.verdict is Verdict.pass_ and evidence.coverage is Coverage.none:
        return True, "判定为达标，但没有找到任何证据支撑"
    if rule_agrees is False:
        return True, "规则通道与模型判定不一致"
    if (
        judgement.verdict is Verdict.missing
        and evidence.coverage is Coverage.none
        and judgement.source != "rule"
    ):
        return True, "未找到支撑证据，判定为缺失；建议抽查确认确实未写"
    if (
        evidence.coverage is Coverage.partial
        and parts["model"] < 0.5
        and judgement.source != "rule"
    ):
        return True, "证据只支撑一部分，且模型把握偏低"
    if confidence < REVIEW_THRESHOLD:
        return True, f"置信度 {confidence:.3f}，低于门槛 {REVIEW_THRESHOLD:.2f}"
    return False, ""


__all__ = ["calibrate", "REVIEW_THRESHOLD"]
