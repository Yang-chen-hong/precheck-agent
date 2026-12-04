"""工具层测试：重点是安全边界（zip-slip / 路径穿越）和只读约束。"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from precheck.tools.base import LocalToolbox


def make_zip(tmp_path: Path, entries: dict[str, str]) -> Path:
    path = tmp_path / "pkg.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return path


def test_解包并列出文件(tmp_path: Path) -> None:
    src = make_zip(tmp_path, {"src/main.py": "print(1)\n", "README.md": "# hi\n"})
    with LocalToolbox() as box:
        out = box.call("unpack_submission", {"zip_path": str(src)})
        assert "2 个文件" in out
        assert "src/main.py" in out
        assert "README.md" in out


def test_拒绝_zip_slip(tmp_path: Path) -> None:
    src = make_zip(tmp_path, {"../evil.txt": "pwned"})
    with LocalToolbox() as box:
        with pytest.raises(ValueError, match="zip-slip"):
            box.call("unpack_submission", {"zip_path": str(src)})


def test_拒绝路径穿越读取(tmp_path: Path) -> None:
    src = make_zip(tmp_path, {"a.txt": "ok"})
    with LocalToolbox() as box:
        box.call("unpack_submission", {"zip_path": str(src)})
        with pytest.raises(ValueError, match="越界"):
            box.call("read_text", {"rel_path": "../../etc/passwd"})


def test_读取不存在文件报错(tmp_path: Path) -> None:
    src = make_zip(tmp_path, {"a.txt": "ok"})
    with LocalToolbox() as box:
        box.call("unpack_submission", {"zip_path": str(src)})
        with pytest.raises(FileNotFoundError):
            box.call("read_text", {"rel_path": "nope.txt"})


def test_语法检查定位到行号(tmp_path: Path) -> None:
    src = make_zip(tmp_path, {"bad.py": "def broken()\n    return 1\n"})
    with LocalToolbox() as box:
        box.call("unpack_submission", {"zip_path": str(src)})
        out = box.call("check_python_syntax", {})
    assert "语法错误" in out
    assert "bad.py:1" in out


def test_语法检查通过时给通过信息(tmp_path: Path) -> None:
    src = make_zip(tmp_path, {"good.py": "def ok():\n    return 1\n"})
    with LocalToolbox() as box:
        box.call("unpack_submission", {"zip_path": str(src)})
        out = box.call("check_python_syntax", {})
    assert "通过" in out


def test_非_zip_文件被拒绝(tmp_path: Path) -> None:
    p = tmp_path / "x.tar"
    p.write_text("not a zip")
    with LocalToolbox() as box:
        with pytest.raises(ValueError, match="只支持"):
            box.call("unpack_submission", {"zip_path": str(p)})
