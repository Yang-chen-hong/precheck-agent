"""工具箱抽象 + Day 2 的本地实现。

内核只依赖 `list_tools()` 和 `call()` 两个方法：
- Day 2：LocalToolbox，直接调 Python 函数；
- Day 5：MCPToolbox，通过 stdio 连 MCP Server，接口一模一样；
- 换实现不用改 loop.py —— 这就是"工具层可替换"的证据。

安全要点（答辩会被问）：
1. zip 解包做 zip-slip 防护，任何成员解析后必须仍在沙箱目录内；
2. read_text 限制在解包目录内，禁止 ../ 逃逸；
3. 所有工具只读用户文件，写操作（apply_fix）留到 Day 5 并走审批。
"""
from __future__ import annotations

import ast
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Protocol

from ..llm.base import ToolSpec


class ToolBox(Protocol):
    def list_tools(self) -> list[ToolSpec]: ...
    def call(self, name: str, args: dict[str, Any]) -> str: ...


class LocalToolbox:
    """把提交包解到临时沙箱目录，再用本地函数做只读检查。"""

    SPECS = [
        ToolSpec(
            name="unpack_submission",
            description="解压提交包 zip 到沙箱目录，返回目录树与文件统计。必须先调用它。",
            parameters={
                "type": "object",
                "properties": {"zip_path": {"type": "string", "description": "提交包 zip 的路径"}},
                "required": ["zip_path"],
            },
        ),
        ToolSpec(
            name="read_text",
            description="读取提交包内某个文本文件的内容（最多 2000 字）。",
            parameters={
                "type": "object",
                "properties": {
                    "rel_path": {"type": "string", "description": "相对提交包根目录的路径"},
                    "max_chars": {"type": "integer", "default": 2000},
                },
                "required": ["rel_path"],
            },
        ),
        ToolSpec(
            name="check_python_syntax",
            description="对提交包内所有 .py 做语法检查，返回语法错误的文件与行号。",
            parameters={"type": "object", "properties": {}},
        ),
    ]

    def __init__(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="precheck-"))
        self.root = self._tmp / "submission"
        self.root.mkdir()

    # ---------- 内核接口 ----------

    def list_tools(self) -> list[ToolSpec]:
        return list(self.SPECS)

    def call(self, name: str, args: dict[str, Any]) -> str:
        handlers = {
            "unpack_submission": self._unpack,
            "read_text": self._read_text,
            "check_python_syntax": self._check_syntax,
        }
        if name not in handlers:
            raise KeyError(f"未知工具 {name}")
        return handlers[name](**args)

    # ---------- 具体实现 ----------

    def _unpack(self, zip_path: str) -> str:
        src = Path(zip_path).expanduser()
        if not src.exists():
            raise FileNotFoundError(f"提交包不存在：{src}")
        if src.suffix.lower() != ".zip":
            raise ValueError(f"只支持 .zip，收到 {src.suffix}")

        extracted = 0
        with zipfile.ZipFile(src) as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                target = (self.root / member.filename).resolve()
                if not str(target).startswith(str(self.root.resolve())):
                    raise ValueError(f"检测到 zip-slip，拒绝解包：{member.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as fsrc, target.open("wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst)
                extracted += 1

        lines = [f"解包成功：{extracted} 个文件 → {self.root}"]
        for path in sorted(self.root.rglob("*")):
            if path.is_file():
                rel = path.relative_to(self.root).as_posix()
                lines.append(f"  {rel}  ({path.stat().st_size}B)")
        return "\n".join(lines[:60])

    def _read_text(self, rel_path: str, max_chars: int = 2000) -> str:
        target = (self.root / rel_path).resolve()
        if not str(target).startswith(str(self.root.resolve())):
            raise ValueError("路径越界，拒绝读取")
        if not target.exists():
            raise FileNotFoundError(f"文件不存在：{rel_path}")
        text = target.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            return text[:max_chars] + f"\n...（已截断，原文 {len(text)} 字）"
        return text

    def _check_syntax(self) -> str:
        py_files = sorted(self.root.rglob("*.py"))
        if not py_files:
            return "提交包内没有 .py 文件"
        errors = []
        for path in py_files:
            try:
                ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
            except SyntaxError as exc:
                rel = path.relative_to(self.root).as_posix()
                errors.append(f"{rel}:{exc.lineno}: {exc.msg}")
        if not errors:
            return f"语法检查通过：{len(py_files)} 个 .py 文件全部可解析"
        return "发现语法错误：\n" + "\n".join(errors)

    # ---------- 清理 ----------

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def __enter__(self) -> LocalToolbox:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
