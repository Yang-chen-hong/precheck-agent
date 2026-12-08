"""多 Agent 集群测试 —— B4 加分项。

覆盖：并行派发、失败降级、投票一致、冲突消解、黑板线程安全、CLI 端到端。
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from precheck.cli import app
from precheck.llm.base import Step, ToolCall
from precheck.llm.client import MockProvider
from precheck.multi import Blackboard, Orchestrator, TaskPackage
from precheck.multi.subagents.agent import SubAgent
from precheck.multi.subagents.toolbox import SubAgentToolbox
from precheck.rules.engine import RuleEngine, open_submission


# ---------- 夹具 ----------

def _make_docx(path: Path, sections: list[tuple[int, str]]) -> None:
    from docx import Document
    doc = Document()
    for level, text in sections:
        if level == 0:
            doc.add_paragraph(text)
        else:
            doc.add_heading(text, level=level)
    doc.save(str(path))


def make_submission_zip(tmp_path: Path, sections: list[tuple[int, str]], name: str = "sub.zip") -> Path:
    """造一个含真 docx 的提交包 zip。"""
    case = tmp_path / "case"
    case.mkdir()
    (case / "src").mkdir()
    (case / "src" / "main.py").write_text("if __name__ == '__main__':\n    print('hi')\n", encoding="utf-8")
    (case / "README.md").write_text("# x\n\n## 运行方法\npython src/main.py\n", encoding="utf-8")
    (case / "requirements.txt").write_text("pytest>=8.0\n", encoding="utf-8")
    _make_docx(case / "report.docx", sections)
    zip_path = tmp_path / name
    with zipfile.ZipFile(zip_path, "w") as zf:
        for p in case.rglob("*"):
            if p.is_file():
                zf.write(p, p.relative_to(case).as_posix())
    return zip_path


def _verdict_script(rule_id: str, verdict: str = "pass", confidence: float = 0.9) -> list[Step]:
    return [
        Step(thought="看文件。", tool_calls=[ToolCall("list_files", {})]),
        Step(thought="读标题。", tool_calls=[ToolCall("read_docx_headings", {"rel_path": "report.docx"})]),
        Step(thought="登记。", tool_calls=[ToolCall("record_semantic_verdict", {
            "rule_id": rule_id, "verdict": verdict, "evidence": "标题命中", "confidence": confidence,
        })]),
        Step(final="完成"),
    ]


def _fail_script() -> list[Step]:
    """子 Agent 不登记 verdict，模拟失败。"""
    return [Step(final="我忘了登记")]


# ---------- 编排器核心 ----------

def test_4个子Agent并行返回4条判定(tmp_path: Path) -> None:
    zip_path = make_submission_zip(tmp_path, [
        (1, "实验目的"), (0, "x"), (1, "实验原理"), (0, "x"),
        (1, "实现过程"), (0, "x"), (1, "结果分析"), (0, "x"),
    ])
    with open_submission(zip_path) as (root, _):
        findings = RuleEngine().run(root)

    factory = lambda rid: MockProvider(_verdict_script(rid))
    orch = Orchestrator(factory)
    result = orch.run(zip_path, findings)

    assert len(result.verdicts) == 4
    assert {v["rule"] for v in result.verdicts} == {"R07", "R08", "R09", "R10"}
    # 所有子 Agent 都成功
    assert all(s == "done" for s in result.blackboard.statuses.values())


def test_失败降级_一个子Agent挂了整体仍出结论(tmp_path: Path) -> None:
    """R08 子 Agent 失败（不登记 verdict），其余 3 条正常，R08 降级到确定性标题检查。"""
    zip_path = make_submission_zip(tmp_path, [
        (1, "实验目的"), (0, "x"), (1, "实验原理"), (0, "x"),
        (1, "实现过程"), (0, "x"), (1, "结果分析"), (0, "x"),
    ])
    with open_submission(zip_path) as (root, _):
        findings = RuleEngine().run(root)

    def factory(rid: str):
        if rid == "R08":
            return MockProvider(_fail_script())
        return MockProvider(_verdict_script(rid))

    orch = Orchestrator(factory)
    result = orch.run(zip_path, findings)

    # 4 条规则都有结论（R08 走降级）
    assert len(result.verdicts) == 4
    r08 = next(v for v in result.verdicts if v["rule"] == "R08")
    assert "降级" in r08["evidence"]
    # R08 的标题"实验原理"存在，所以降级后 verdict=pass
    assert r08["verdict"] == "pass"
    # 黑板上 R08 标记为 failed
    assert result.blackboard.statuses["R08"] == "failed"


def test_投票_LLM与确定性一致时置信度加权(tmp_path: Path) -> None:
    zip_path = make_submission_zip(tmp_path, [(1, "实验目的"), (0, "内容")])
    with open_submission(zip_path) as (root, _):
        findings = RuleEngine().run(root)

    factory = lambda rid: MockProvider(_verdict_script(rid, verdict="pass", confidence=0.8))
    orch = Orchestrator(factory)
    result = orch.run(zip_path, findings)

    r07 = next(v for v in result.verdicts if v["rule"] == "R07")
    # 一致：0.6*0.8 + 0.4*1.0 = 0.88
    assert r07["verdict"] == "pass"
    assert abs(r07["confidence"] - 0.88) < 0.01
    # R07 没有冲突（其余规则因 docx 缺对应标题会有冲突，与本测试无关）
    assert not any("R07" in c for c in result.conflicts)


def test_冲突消解_LLM低置信度时采纳确定性(tmp_path: Path) -> None:
    """确定性检查说 pass（标题"实验目的"存在），LLM 说 fail 但置信度 0.5 < 0.7 → 采纳确定性。"""
    zip_path = make_submission_zip(tmp_path, [(1, "实验目的"), (0, "内容")])
    with open_submission(zip_path) as (root, _):
        findings = RuleEngine().run(root)

    factory = lambda rid: MockProvider(_verdict_script(rid, verdict="fail", confidence=0.5))
    orch = Orchestrator(factory)
    result = orch.run(zip_path, findings)

    r07 = next(v for v in result.verdicts if v["rule"] == "R07")
    assert r07["verdict"] == "pass"  # 采纳确定性
    assert any("冲突" in c and "R07" in c for c in result.conflicts)


def test_冲突消解_LLM高置信度时采纳LLM(tmp_path: Path) -> None:
    """确定性检查说 fail（无标题命中），LLM 说 pass 置信度 0.9 ≥ 0.7 → 采纳 LLM。"""
    zip_path = make_submission_zip(tmp_path, [(1, "一些无关标题"), (0, "内容")])
    with open_submission(zip_path) as (root, _):
        findings = RuleEngine().run(root)

    factory = lambda rid: MockProvider(_verdict_script(rid, verdict="pass", confidence=0.9))
    orch = Orchestrator(factory)
    result = orch.run(zip_path, findings)

    r07 = next(v for v in result.verdicts if v["rule"] == "R07")
    assert r07["verdict"] == "pass"  # 采纳 LLM
    assert any("冲突" in c and "R07" in c for c in result.conflicts)


# ---------- 子 Agent 工具箱 ----------

def test_SubAgentToolbox_只暴露语义工具(tmp_path: Path) -> None:
    tb = SubAgentToolbox(tmp_path)
    names = {t.name for t in tb.list_tools()}
    assert names == {"list_files", "read_docx_headings", "read_text", "search_text", "record_semantic_verdict"}
    # 不能调 run_deterministic_rules / unpack_submission
    assert "run_deterministic_rules" not in names
    assert "unpack_submission" not in names


def test_SubAgentToolbox_共享root不清理(tmp_path: Path) -> None:
    """SubAgentToolbox.close() 不能删共享 root（编排器统一清理）。"""
    root = tmp_path / "submission"
    root.mkdir()
    (root / "a.txt").write_text("hi", encoding="utf-8")
    tb = SubAgentToolbox(root)
    tb.close()
    assert (root / "a.txt").exists()


# ---------- 黑板线程安全 ----------

def test_黑板并发写不丢结果(tmp_path: Path) -> None:
    import threading
    bb = Blackboard(root=tmp_path, findings=[])
    for i in range(10):
        bb.post_task(TaskPackage(rule_id=f"R{i:02d}", desc="x", section="x", report_files=[]))

    def worker(rid: str):
        bb.post_result(bb.results.get(rid) or __import__("precheck.multi.blackboard", fromlist=["SubAgentResult"]).SubAgentResult(
            rule_id=rid, verdict="pass", confidence=0.8, evidence="ok",
        ))

    threads = [threading.Thread(target=worker, args=(f"R{i:02d}",)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert bb.all_done()
    assert len(bb.results) == 10


# ---------- CLI 端到端 ----------

def test_cli_multi_mock_跑通并写报告(tmp_path: Path) -> None:
    zip_path = make_submission_zip(tmp_path, [
        (1, "实验目的"), (0, "x"), (1, "实验原理"), (0, "x"),
        (1, "实现过程"), (0, "x"), (1, "结果分析"), (0, "x"),
    ])
    report = tmp_path / "report.md"
    result = CliRunner().invoke(app, ["check", str(zip_path), "--mock", "--multi", "--report", str(report)])

    # 提交包有确定性违规（R06 无学号 / R21 无 docs / R22 无概述 / R20 字数不足），exit=1 是正确行为
    assert result.exit_code in (0, 1), result.stdout
    assert report.exists()
    text = report.read_text(encoding="utf-8")
    assert "预检报告" in text
    assert "语义规则 4 条" in text


def test_任务包携带预提取证据(tmp_path: Path) -> None:
    """子 Agent 不该自己摸证据：任务包里必须带好标题列表。"""
    zip_path = make_submission_zip(tmp_path, [(1, "实验目的"), (1, "实验原理"), (0, "正文")])
    engine = RuleEngine()
    with open_submission(zip_path) as (root, _meta):
        findings = engine.run(root)

    orch = Orchestrator(lambda rid: MockProvider([Step(final="跳过")]))
    result = orch.run(zip_path, findings)

    evidence = result.blackboard.tasks["R07"].evidence
    assert "实验目的" in evidence
    assert "实验原理" in evidence


def test_子Agent_prompt_把证据写进去() -> None:
    from precheck.multi.subagents.agent import SUB_AGENT_TASK

    text = SUB_AGENT_TASK.format(
        rule_id="R07", desc="报告包含实验目的", section="实验目的|目的",
        evidence="报告标题：实验目的、实验原理",
    )
    assert "报告标题：实验目的、实验原理" in text
    assert "没登记判定 = 本次判定作废" in text
