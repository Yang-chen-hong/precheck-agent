"""证据验证 Agent 的单元测试：通过、造假被拦、冲突降级、模型复核反对。"""

import asyncio

from precheck.assignment import verifier
from precheck.assignment.confidence import calibrate
from precheck.assignment.schemas import Coverage, Evidence, ItemType, Judgement, RubricItem, Verdict
from precheck.assignment.verifier import verify_judgements

TEXT = (
    "# 实验报告\n\n"
    "## 3.1 结果分析\n\n"
    "本次实验测得的数据与理论值偏差在 5% 以内。\n\n"
    "## 4 结论\n\n"
    "可以认为模型有效。"
)

QUOTE = "本次实验测得的数据与理论值偏差在 5% 以内。"


def _item(item_id: str = "R1") -> RubricItem:
    return RubricItem(
        id=item_id,
        desc="须包含结果分析",
        type=ItemType.content,
        weight=4,
        mandatory=True,
        source_quote="须包含结果分析",
    )


def _evidence(quote: str = QUOTE, coverage: Coverage = Coverage.full) -> Evidence:
    return Evidence(item_id="R1", evidence_quote=quote, coverage=coverage).locate(TEXT, "report.md")


def _verify(evidence: Evidence, judgement: Judgement, *, use_agent: bool = False, rule=None):
    return asyncio.run(
        verify_judgements(
            [(_item(), evidence, judgement)],
            submission_text=TEXT,
            rule_agrees={"R1": rule} if rule is not None else None,
            use_agent=use_agent,
        )
    )["R1"]


def test_引文真实且判定自洽_验证通过():
    judgement = Judgement(item_id="R1", verdict=Verdict.pass_, reason="写了结果分析", model_confidence=0.9)
    out = _verify(_evidence(), judgement)
    assert out.verification == "passed"
    assert out.verified_by == "rules"
    assert out.needs_review is False
    assert out.confidence == judgement.confidence  # 通过不动置信度


def test_编造引文被拦下():
    fake = Evidence(item_id="R1", evidence_quote="本实验完全推翻了量子力学。", coverage=Coverage.full)
    judgement = calibrate(
        Judgement(item_id="R1", verdict=Verdict.pass_, reason="有分析", model_confidence=0.9), fake
    )
    out = _verify(fake, judgement)
    assert out.verification == "flagged"
    assert out.needs_review is True
    assert "引文" in out.verification_note
    assert out.confidence < judgement.confidence


def test_达标但无证据被拦下():
    judgement = Judgement(item_id="R1", verdict=Verdict.pass_, reason="看起来没问题", model_confidence=0.95)
    out = _verify(Evidence(item_id="R1", coverage=Coverage.none), judgement)
    assert out.verification == "flagged"
    assert "自洽核验" in out.verification_note


def test_规则通道冲突被拦下():
    judgement = Judgement(item_id="R1", verdict=Verdict.partial, reason="写了一半", model_confidence=0.8)
    out = _verify(_evidence(), judgement, rule=False)
    assert out.verification == "flagged"
    assert "冲突核验" in out.verification_note  # 规则一致时这里应为 passed


def test_规则来源的拼接引文不做逐字核验():
    # 规则通道的引文是代码从原文截取/拼接的（" / " 连接），不该被判成编造
    ev = Evidence(
        item_id="R1",
        evidence_quote="解：设 x=1 / 解：x+1=2",
        coverage=Coverage.full,
        evidence_location="共找到 2 段“解：”过程",
    )
    judgement = Judgement(item_id="R1", verdict=Verdict.pass_, reason="规则判定：有解题过程", source="rule")
    out = _verify(ev, judgement)
    assert out.verification == "passed"


def test_模型复核反对时降级(monkeypatch):
    async def _disagree(prompt, system_prompt, **_kwargs):
        return '{"agree": false, "note": "证据只写了标题，没有结果分析"}'

    monkeypatch.setattr(verifier, "call_llm", _disagree)

    # 证据完整却只判部分达标 → 触发模型复核，复核器反对
    judgement = Judgement(item_id="R1", verdict=Verdict.partial, reason="写得不够", model_confidence=0.8)
    out = _verify(_evidence(), judgement, use_agent=True)
    assert out.verification == "flagged"
    assert out.verified_by == "rules+agent"
    assert "模型复核" in out.verification_note
    assert out.needs_review is True


def test_模型复核挂掉时保留确定性结论(monkeypatch):
    async def _boom(prompt, system_prompt, **_kwargs):
        raise RuntimeError("模型调用失败：Connection error")

    monkeypatch.setattr(verifier, "call_llm", _boom)

    judgement = Judgement(item_id="R1", verdict=Verdict.partial, reason="写得不够", model_confidence=0.8)
    out = _verify(_evidence(), judgement, use_agent=True)
    assert out.verification == "passed"
    assert "不可用" in out.verification_note
    assert out.needs_review is False


def test_流水线接入验证环节(monkeypatch):
    from precheck.assignment import pipeline

    async def _locate(items, text):
        return {item.id: _evidence() for item in items}

    async def _judge(pairs):
        return {
            item.id: Judgement(
                item_id=item.id, verdict=Verdict.pass_, reason="有结果分析", model_confidence=0.9
            )
            for item, _ev in pairs
        }

    monkeypatch.setattr(pipeline, "locate_evidence", _locate)
    monkeypatch.setattr(pipeline, "judge_items", _judge)

    rubric = pipeline.Rubric(items=[_item()])
    result = asyncio.run(
        pipeline.evaluate_with_rubric(rubric, TEXT, "report.md", assignment_id="t-1")
    )
    row = result.report.rows[0]
    assert row.judgement.verification == "passed"
    payload = result.to_dict()["rows"][0]
    assert payload["verification"] == "passed"
    assert payload["verified_by"] == "rules"
    assert "证据验证" in result.markdown
