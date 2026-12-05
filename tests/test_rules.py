"""规则引擎 + 报告生成测试（全部离线）。

跑法：.venv\\Scripts\\python.exe -m pytest tests/test_rules.py -v
"""
from pathlib import Path

import pytest

from precheck.report import render_markdown
from precheck.rules.engine import Finding, RuleEngine, SubmissionMeta, load_submission, summarize

CASES = Path(__file__).parent.parent / "bench" / "cases"


@pytest.fixture(scope="module")
def engine():
    return RuleEngine()


def _violated(engine, zip_name):
    root, meta = load_submission(CASES / zip_name)
    findings = engine.run(root)
    return {f.rule_id for f in findings if f.violated}, findings, meta


def test_rule_count_is_23(engine):
    assert len(engine.rules) == 23
    assert len(engine.deterministic_rules) == 19
    assert len(engine.semantic_rules) == 4


def test_all_rule_ids_unique(engine):
    ids = [r["id"] for r in engine.rules]
    assert len(ids) == len(set(ids))


def test_healthy_has_zero_violations(engine):
    bad, _, _ = _violated(engine, "healthy_submission.zip")
    assert bad == set(), f"健康包不应有任何违规，实际：{sorted(bad)}"


def test_case01_core_defects(engine):
    bad, _, _ = _violated(engine, "case-01_mild.zip")
    assert {"R01", "R03", "R06", "R20", "R21"} <= bad


def test_readme_missing_skips_dependent_rules(engine):
    """没有 README 时 R02/R22 必须 skipped，不能重复计数。"""
    root, _ = load_submission(CASES / "case-01_mild.zip")
    findings = {f.rule_id: f for f in engine.run(root)}
    assert findings["R02"].status == "skipped"
    assert findings["R22"].status == "skipped"


def test_syntax_error_skips_entrypoint(engine):
    """语法错误由 R11 报告，R23 应跳过而不是再报一次。"""
    root, _ = load_submission(CASES / "case-03_severe.zip")
    findings = {f.rule_id: f for f in engine.run(root)}
    assert findings["R11"].status == "violated"
    assert findings["R23"].status == "skipped"


def test_nested_dir_no_false_positive(engine):
    """case-04 套了一层「学号_姓名_作业」目录，不应产生任何违规。"""
    bad, _, _ = _violated(engine, "case-04_nested.zip")
    assert bad == set()


def test_secret_scan(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "src").mkdir()
    (pkg / "src" / "app.py").write_text('API_KEY = "sk-abcdefghijklmnopqrst"\n', encoding="utf-8")
    findings = {f.rule_id: f for f in RuleEngine().run(pkg)}
    assert findings["R12"].status == "violated"
    # 安全属性：证据里必须打码，绝不能把密钥原文回显到报告
    assert "***" in findings["R12"].evidence
    assert "abcdefghijklmnopqrst" not in findings["R12"].evidence


def test_report_renders_sections(engine):
    bad, findings, meta = _violated(engine, "case-02_medium.zip")
    md = render_markdown(findings, meta, zip_name="case-02_medium.zip")
    assert "# 提交包预检报告" in md
    assert "## 结论" in md
    assert "🔴 致命" in md
    assert "## 全量明细" in md
    assert "R11" in md


def test_report_clean_submission_says_ok(engine):
    _, findings, meta = _violated(engine, "healthy_submission.zip")
    md = render_markdown(findings, meta, zip_name="healthy_submission.zip")
    assert "全部确定性规则通过" in md


def test_summarize_counts():
    findings = [
        Finding("R01", "critical", "d", "violated"),
        Finding("R03", "warning", "d", "violated"),
        Finding("R23", "suggestion", "d", "violated"),
        Finding("R05", "critical", "d", "passed"),
        Finding("R02", "critical", "d", "skipped"),
    ]
    s = summarize(findings)
    assert s == {"total": 5, "violated": 3, "critical": 1, "warning": 1,
                 "suggestion": 1, "passed": 1, "skipped": 1}
