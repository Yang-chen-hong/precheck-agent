"""规则引擎 + 报告生成测试（全部离线）。

跑法：.venv\\Scripts\\python.exe -m pytest tests/test_rules.py -v
"""
import tomllib
from pathlib import Path

import pytest

from precheck import __version__
from precheck.report import render_markdown
from precheck.rules.engine import Finding, RuleEngine, open_submission, summarize

ROOT = Path(__file__).parent.parent
CASES = ROOT / "bench" / "cases"


@pytest.fixture(scope="module")
def engine():
    return RuleEngine()


def _violated(engine: RuleEngine, zip_name: str):
    with open_submission(CASES / zip_name) as (root, meta):
        findings = engine.run(root)
    return {f.rule_id for f in findings if f.violated}, findings, meta


# ---------- 规则清单本身 ----------

def test_rule_count_is_23(engine):
    assert len(engine.rules) == 23
    assert len(engine.deterministic_rules) == 19
    assert len(engine.semantic_rules) == 4


def test_all_rule_ids_unique(engine):
    ids = [r["id"] for r in engine.rules]
    assert len(ids) == len(set(ids))


def test_version_matches_pyproject():
    """版本号只有一处真源（src/precheck/__init__.py），pyproject 必须跟它一致。"""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["version"] == __version__


# ---------- 基准集 ----------

def test_healthy_has_zero_violations(engine):
    bad, _, _ = _violated(engine, "healthy_submission.zip")
    assert bad == set(), f"健康包不应有任何违规，实际：{sorted(bad)}"


def test_case01_core_defects(engine):
    bad, _, _ = _violated(engine, "case-01_mild.zip")
    assert {"R01", "R03", "R06"} <= bad  # R08/R09 是语义规则，确定性层不判


def test_nested_dir_no_false_positive(engine):
    """case-04 套了一层「学号_姓名_作业」目录，不应产生任何违规。"""
    bad, _, _ = _violated(engine, "case-04_nested.zip")
    assert bad == set()


def test_readme_missing_skips_dependent_rules(engine):
    """没有 README 时 R02/R22 必须 skipped，不能重复计数。"""
    with open_submission(CASES / "case-01_mild.zip") as (root, _):
        findings = {f.rule_id: f for f in engine.run(root)}
    assert findings["R02"].status == "skipped"
    assert findings["R22"].status == "skipped"


def test_syntax_error_skips_entrypoint(engine, tmp_path):
    """包里只剩一个语法错误的 .py 时，R23 应跳过而不是重复报。"""
    pkg = tmp_path / "pkg"
    (pkg / "src").mkdir(parents=True)
    (pkg / "src" / "bad.py").write_text("def broken(\n", encoding="utf-8")
    findings = {f.rule_id: f for f in engine.run(pkg)}
    assert findings["R11"].status == "violated"
    assert findings["R23"].status == "skipped"


# ---------- 回归：以前踩过的坑 ----------

def test_r06_只看包内相对路径(tmp_path):
    """绝对路径里如果碰巧有 8 位以上数字，旧实现会误判"文件名含学号"。"""
    pkg = tmp_path / "12345678" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "报告.docx").write_text("x", encoding="utf-8")

    findings = {f.rule_id: f for f in RuleEngine().run(pkg)}
    assert findings["R06"].status == "violated", "路径里的临时目录数字不该被当成学号"


def test_r23_注释里的_main_不算入口(tmp_path):
    """旧实现用 "__main__" in text 做子串匹配，注释写一句也会判通过。"""
    pkg = tmp_path / "pkg"
    (pkg / "src").mkdir(parents=True)
    (pkg / "src" / "a.py").write_text('# TODO: 记得加 if __name__ == "__main__"\nprint(1)\n', encoding="utf-8")

    findings = {f.rule_id: f for f in RuleEngine().run(pkg)}
    assert findings["R23"].status == "violated"


def test_secret_scan打码到看不出原文(tmp_path):
    pkg = tmp_path / "pkg"
    (pkg / "src").mkdir(parents=True)
    (pkg / "src" / "app.py").write_text('API_KEY = "sk-abcdefghijklmnopqrst"\n', encoding="utf-8")

    findings = {f.rule_id: f for f in RuleEngine().run(pkg)}
    evidence = findings["R12"].evidence
    assert findings["R12"].status == "violated"
    assert "***" in evidence
    assert "abcdef" not in evidence, f"密钥前缀泄漏到报告里：{evidence}"


def test_open_submission_用完就清理():
    """旧实现把 mkdtemp 目录交出去，谁都不清理，%TEMP% 里会积压学生提交包。"""
    with open_submission(CASES / "healthy_submission.zip") as (root, meta):
        temp_root = root.parent
        assert root.exists() and meta.file_count > 0
    assert not temp_root.exists(), "临时解包目录没有被清理"


# ---------- 报告 ----------

def test_report_renders_sections(engine):
    _, findings, meta = _violated(engine, "case-02_medium.zip")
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


def test_report_写明语义规则未判定(engine):
    """不写这句，读报告的人会以为"0 条未通过"= 全都查过了。"""
    _, findings, meta = _violated(engine, "healthy_submission.zip")
    md = render_markdown(findings, meta, semantic_total=len(engine.semantic_rules))
    assert "4 条语义规则未判定" in md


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


def test_检测提交类型(tmp_path):
    """有 .py → code；只有 docx/pdf → paper。"""
    from precheck.rules.engine import detect_profile

    code = tmp_path / "code"
    (code / "src").mkdir(parents=True)
    (code / "src" / "m.py").write_text("print(1)\n", encoding="utf-8")
    assert detect_profile(code) == "code"

    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "报告.docx").write_bytes(b"PK\x03\x04")
    assert detect_profile(paper) == "paper"


def test_论文类不把编程规则当违规():
    """法学/英语/数学的包不该被判"缺 .py、缺 requirements"。"""
    engine = RuleEngine()
    with open_submission(CASES / "case-13_law.zip") as (root, _meta):
        findings = {f.rule_id: f for f in engine.run(root)}
    assert engine.profile == "paper"
    for rid in ("R03", "R04", "R05", "R11", "R23"):
        assert findings[rid].status == "skipped", f"{rid} 应标不适用，实际 {findings[rid].status}"
    assert findings["R06"].status == "violated"  # 通用规则照常检查


def test_跨专业三份命中与真值一致():
    engine = RuleEngine()
    for case, expect in (("case-13_law.zip", {"R06"}),
                         ("case-14_english.zip", {"R06", "R14", "R20"}),
                         ("case-15_math.zip", {"R15"})):
        with open_submission(CASES / case) as (root, _meta):
            bad = {f.rule_id for f in engine.run(root) if f.violated}
        assert bad == expect, f"{case}: {bad} != {expect}"


def test_fast路由_标题覆盖才跳过():
    """确定性全过、但标题没覆盖全部语义章节时，fast 必须继续叫 LLM。"""
    from precheck.router import decide
    from precheck.rules.engine import Finding

    ok = [Finding("R19", "critical", "报告可打开", "passed")]
    d = decide(ok, "fast", coverage=False, missing=["R08", "R09"])
    assert d.run_llm is True
    assert "R08" in d.reason

    d2 = decide(ok, "fast", coverage=True)
    assert d2.run_llm is False


def test_语义覆盖度_无标题为假(tmp_path):
    from precheck.rules.engine import RuleEngine

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "a.txt").write_text("x", encoding="utf-8")
    covered, missing = RuleEngine().semantic_coverage(pkg)
    assert covered is False
    assert len(missing) == 4

def test_多报告只判最终版(tmp_path):
    """初稿和终稿都交时，语义章节只看终稿。"""
    from precheck.rules.engine import select_primary_report

    d = tmp_path / "report"
    d.mkdir()
    (d / "202530224014_杨陈宏_初稿.docx").write_bytes(b"x")
    (d / "202530224014_杨陈宏_终稿.docx").write_bytes(b"x")
    picked = select_primary_report(tmp_path)
    assert picked is not None and picked.name.endswith("终稿.docx")
