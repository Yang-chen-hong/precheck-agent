"""8 个工具的冒烟测试 + 沙箱边界测试，全部离线，不依赖 LLM。

跑法：.venv\\Scripts\\python.exe -m pytest tests/ -v
"""
import zipfile
from pathlib import Path

import pytest

from precheck.tools.base import LocalToolbox

ROOT = Path(__file__).parent.parent
CASES = ROOT / "bench" / "cases"


@pytest.fixture()
def box():
    with LocalToolbox() as b:
        yield b


def _unpack(box, name="case-01_mild.zip"):
    return box.call("unpack_submission", {"zip_path": str(CASES / name)})


# ---------- 8 个工具的正常路径 ----------

def test_unpack_lists_tree(box):
    out = _unpack(box)
    assert "requirements.txt" in out
    assert "src/main.py" in out
    assert "报告.docx" in out


def test_list_files(box):
    _unpack(box)
    out = box.call("list_files", {})
    assert out.startswith("共 ")
    assert "src/main.py" in out


def test_read_text(box):
    _unpack(box)
    out = box.call("read_text", {"rel_path": "src/main.py"})
    assert "print" in out


def test_search_text(box):
    _unpack(box)
    out = box.call("search_text", {"keyword": "算法导论"})
    assert "data/borrow.csv" in out


def test_search_text_miss(box):
    _unpack(box)
    out = box.call("search_text", {"keyword": "不存在的词xyz"})
    assert "未找到" in out


def test_syntax_ok_on_healthy(box):
    _unpack(box, "healthy_submission.zip")
    out = box.call("check_python_syntax", {})
    assert "通过" in out


def test_syntax_finds_error(box):
    _unpack(box, "case-03_severe.zip")
    out = box.call("check_python_syntax", {})
    assert "语法错误" in out
    assert "was never closed" in out


def test_docx_headings(box):
    _unpack(box)
    # 报告文件名因案例而异，动态找第一个 docx，避免测试绑死字面文件名
    report = next(box.root.rglob("*.docx")).relative_to(box.root).as_posix()
    out = box.call("read_docx_headings", {"rel_path": report})
    assert "实验目的" in out


def test_docx_rejects_non_docx(box):
    _unpack(box)
    with pytest.raises(ValueError, match="不是 .docx"):
        box.call("read_docx_headings", {"rel_path": "src/main.py"})


def test_filename_rules(box):
    _unpack(box)
    out = box.call("check_filename_rules", {})
    assert "[FAIL]" in out and "不含学号" in out


def test_filename_rules_ok_on_healthy(box):
    _unpack(box, "healthy_submission.zip")
    out = box.call("check_filename_rules", {})
    assert "[OK]" in out


def test_requirements_empty(box):
    _unpack(box)
    out = box.call("check_requirements", {})
    assert "[FAIL]" in out and "空" in out


def test_requirements_ok_on_healthy(box):
    _unpack(box, "healthy_submission.zip")
    out = box.call("check_requirements", {})
    assert "[OK]" in out


def test_unknown_tool(box):
    with pytest.raises(KeyError):
        box.call("no_such_tool", {})


# ---------- 真实结构：套一层目录必须自动下钻 ----------

def test_nested_package_auto_descend(box):
    out = _unpack(box, "case-04_nested.zip")
    assert "自动下钻" in out
    assert box.call("check_requirements", {}).startswith("[OK]")
    assert "运行" in box.call("read_text", {"rel_path": "README.md"})
    # 学号写在目录名上，也要认
    assert "[OK]" in box.call("check_filename_rules", {})
    assert "通过" in box.call("check_python_syntax", {})


# ---------- 沙箱边界：三种必须被拦住的逃逸 ----------

def test_read_text_path_escape(box):
    _unpack(box)
    with pytest.raises(ValueError, match="越界"):
        box.call("read_text", {"rel_path": "../secret.txt"})


def test_prefix_bypass_blocked(box):
    """../submission-evil/ 与沙箱同前缀 —— 旧版用 startswith 会被绕过。"""
    evil = box._tmp / "submission-evil"
    evil.mkdir()
    (evil / "secret.txt").write_text("不该被读到", encoding="utf-8")
    with pytest.raises(ValueError, match="越界"):
        box.call("read_text", {"rel_path": "../submission-evil/secret.txt"})


def test_zip_slip_prefix_blocked(box, tmp_path):
    """zip-slip 的进阶版：成员路径指向同前缀兄弟目录。"""
    malicious = tmp_path / "evil2.zip"
    with zipfile.ZipFile(malicious, "w") as zf:
        zf.writestr("../submission-evil/pwned.txt", "boom")
    with pytest.raises(ValueError, match="zip-slip"):
        box.call("unpack_submission", {"zip_path": str(malicious)})


def test_zip_slip_guard(box, tmp_path):
    malicious = tmp_path / "evil.zip"
    with zipfile.ZipFile(malicious, "w") as zf:
        zf.writestr("../evil.txt", "boom")
    with pytest.raises(ValueError, match="zip-slip"):
        box.call("unpack_submission", {"zip_path": str(malicious)})

# ---------- 规则层工具 / 双通道合流 ----------

def test_run_deterministic_rules_returns_structured(box):
    _unpack(box, "case-03_severe.zip")
    out = box.call("run_deterministic_rules", {})
    assert "确定性规则 19 条" in out
    assert "R01" in out and "R11" in out
    assert "需要你判定" in out and "R07" in out


def test_run_rules_healthy_all_pass(box):
    _unpack(box, "healthy_submission.zip")
    out = box.call("run_deterministic_rules", {})
    assert "未通过 0" in out
    assert "（全部通过）" in out


def test_record_verdict_rejects_deterministic_rule(box):
    _unpack(box)
    with pytest.raises(ValueError, match="不是语义规则"):
        box.call("record_semantic_verdict", {"rule_id": "R01", "verdict": "fail", "evidence": "x"})


def test_record_verdict_accepts_semantic_rule(box):
    _unpack(box)
    out = box.call("record_semantic_verdict",
                   {"rule_id": "R07", "verdict": "fail", "confidence": 0.9, "evidence": "只有说明标题"})
    assert "[OK]" in out
    verdicts = box.get_semantic_verdicts()
    assert len(verdicts) == 1
    assert verdicts[0]["rule"] == "R07"
    assert verdicts[0]["verdict"] == "fail"
    assert verdicts[0]["desc"]  # 必须带规则描述，报告才不至于只有一个编号


def test_record_verdict_overwrites(box):
    _unpack(box)
    box.call("record_semantic_verdict", {"rule_id": "R08", "verdict": "fail", "evidence": "a"})
    box.call("record_semantic_verdict", {"rule_id": "R08", "verdict": "pass", "evidence": "b"})
    verdicts = box.get_semantic_verdicts()
    assert len(verdicts) == 1
    assert verdicts[0]["verdict"] == "pass"


def test_record_verdict_rejects_bad_verdict(box):
    _unpack(box)
    with pytest.raises(ValueError, match="pass/fail"):
        box.call("record_semantic_verdict", {"rule_id": "R07", "verdict": "maybe", "evidence": "x"})
