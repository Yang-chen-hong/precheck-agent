"""8 个工具的冒烟测试：全部离线，不依赖 LLM。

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


def test_unpack_lists_tree(box):
    out = _unpack(box)
    assert "requirements.txt" in out
    assert "src/main.py" in out
    assert "报告.docx" in out


def test_list_files(box):
    _unpack(box)
    out = box.call("list_files", {})
    assert out.startswith("共 3 个文件")


def test_read_text(box):
    _unpack(box)
    out = box.call("read_text", {"rel_path": "src/main.py"})
    assert "print" in out


def test_read_text_path_escape(box):
    _unpack(box)
    with pytest.raises(ValueError, match="越界"):
        box.call("read_text", {"rel_path": "../secret.txt"})


def test_search_text(box):
    _unpack(box)
    out = box.call("search_text", {"keyword": "hello"})
    assert "src/main.py:1" in out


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
    out = box.call("read_docx_headings", {"rel_path": "报告.docx"})
    assert "实验目的" in out  # case-01 报告只有这一个标题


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


def test_zip_slip_guard(box, tmp_path):
    malicious = tmp_path / "evil.zip"
    with zipfile.ZipFile(malicious, "w") as zf:
        zf.writestr("../evil.txt", "boom")
    with pytest.raises(ValueError, match="zip-slip"):
        box.call("unpack_submission", {"zip_path": str(malicious)})
