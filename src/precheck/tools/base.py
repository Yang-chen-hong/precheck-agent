"""工具箱抽象 + 本地实现（8 工具，与 Day 3 的 MCP Server 共用同一批函数）。

内核只依赖 `list_tools()` 和 `call()` 两个方法：
- 本地模式：LocalToolbox，直接调 Python 函数；
- Day 3：MCPToolbox，通过 stdio 连 MCP Server，接口一模一样；
- 换实现不用改 loop.py —— 这就是"工具层可替换"的证据。

安全要点（答辩会被问）：
1. zip 解包做 zip-slip 防护：解析后的路径必须是沙箱目录的子路径；
2. read_text / read_docx 同样限制在沙箱内，禁止 ../ 逃逸；
3. 用 `Path.is_relative_to` 而不是字符串 startswith —— 后者会被
   `../submission-evil/` 这种"同前缀兄弟目录"绕过（Day 2 自审时发现的洞）；
4. 大文件不整体读入内存；
5. 所有工具只读用户文件，写操作留到审批机制上线后再加。
"""
from __future__ import annotations

import ast
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Protocol

from ..llm.base import ToolSpec

# 学号规则：8 位及以上连续数字（沿用 R06 的口径）
RE_STUDENT_ID = re.compile(r"\d{8,}")

# 单个文本文件读取上限，防止学生交个 500MB 日志把进程吃爆
MAX_READ_BYTES = 5 * 1024 * 1024
# search_text 跳过的二进制后缀
BINARY_SUFFIXES = {".docx", ".pdf", ".zip", ".png", ".jpg", ".jpeg", ".gif", ".mp4", ".exe", ".dll"}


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
            name="list_files",
            description="列出提交包内全部文件（相对路径 + 大小）。解包后想再看一遍目录结构时用。",
            parameters={"type": "object", "properties": {}},
        ),
        ToolSpec(
            name="read_text",
            description="读取提交包内某个文本文件的内容（默认最多 2000 字）。适合 README / requirements / .py。",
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
            name="search_text",
            description="在提交包的文本文件里搜关键词，返回 文件:行号:内容。找'运行方法'这类章节时先用它。",
            parameters={
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "要搜的关键词"},
                    "glob": {"type": "string", "description": "文件过滤通配符，如 *.md", "default": "**/*"},
                },
                "required": ["keyword"],
            },
        ),
        ToolSpec(
            name="check_python_syntax",
            description="对提交包内所有 .py 做语法检查，返回语法错误的文件与行号。",
            parameters={"type": "object", "properties": {}},
        ),
        ToolSpec(
            name="read_docx_headings",
            description="解析一个 .docx 的标题层级和段落统计，判断报告章节是否齐全。",
            parameters={
                "type": "object",
                "properties": {"rel_path": {"type": "string", "description": "docx 相对路径"}},
                "required": ["rel_path"],
            },
        ),
        ToolSpec(
            name="check_filename_rules",
            description="检查报告类文件（.docx/.pdf）：学号是否出现在路径的任一环节（含目录名）。",
            parameters={"type": "object", "properties": {}},
        ),
        ToolSpec(
            name="check_requirements",
            description="检查 requirements.txt：是否存在、是否为空、有几条依赖。",
            parameters={"type": "object", "properties": {}},
        ),
        ToolSpec(
            name="run_deterministic_rules",
            description=(
                "一次跑完全部 19 条确定性规则，返回结构化结论（已验证规则无需你再看）"
                "以及需要你判定的语义规则清单。解包后应立即调用，不要自己数文件。"
            ),
            parameters={"type": "object", "properties": {}},
        ),
        ToolSpec(
            name="record_semantic_verdict",
            description=(
                "登记一条语义规则的判定结果（只能登记语义规则，不能登记确定性规则）。"
                "每条语义规则判定完必须调用一次，报告从这里取结论。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "rule_id": {"type": "string", "description": "语义规则 id，如 R07"},
                    "verdict": {"type": "string", "enum": ["pass", "fail"], "description": "pass=符合要求，fail=不符合"},
                    "confidence": {"type": "number", "description": "置信度 0~1"},
                    "evidence": {"type": "string", "description": "依据，引用文档里的实际标题或原文"},
                },
                "required": ["rule_id", "verdict", "evidence"],
            },
        ),
    ]

    def __init__(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="precheck-"))
        self.root = self._tmp / "submission"
        self.root.mkdir()
        # 语义规则判定结果（Agent 通过 record_semantic_verdict 写入）
        self.semantic_verdicts: list[dict[str, Any]] = []

    # ---------- 内核接口 ----------

    def list_tools(self) -> list[ToolSpec]:
        return list(self.SPECS)

    def call(self, name: str, args: dict[str, Any]) -> str:
        handlers = {
            "unpack_submission": self._unpack,
            "list_files": self._list_files,
            "read_text": self._read_text,
            "search_text": self._search_text,
            "check_python_syntax": self._check_syntax,
            "read_docx_headings": self._read_docx_headings,
            "check_filename_rules": self._check_filename_rules,
            "check_requirements": self._check_requirements,
            "run_deterministic_rules": self._run_rules,
            "record_semantic_verdict": self._record_verdict,
        }
        if name not in handlers:
            raise KeyError(f"未知工具 {name}")
        return handlers[name](**args)

    def get_semantic_verdicts(self) -> list[dict[str, Any]]:
        """给 CLI 收尾用：取出 Agent 登记的语义判定。"""
        return list(self.semantic_verdicts)

    # ---------- 路径安全 ----------

    def _resolve_in_root(self, rel_path: str) -> Path:
        """把相对路径解析到沙箱内，越界（../ 逃逸）直接拒绝。

        注意：必须用 is_relative_to，不能用字符串 startswith：
        root=.../submission 时，.../submission-evil/x 也以 .../submission 开头。
        """
        target = (self.root / rel_path).resolve()
        if not target.is_relative_to(self.root.resolve()):
            raise ValueError(f"路径越界，拒绝访问：{rel_path}")
        return target

    def _maybe_descend(self) -> str | None:
        """真实提交包常常整体套一层「学号_姓名_作业」目录；只有目录且唯一时自动下钻。"""
        entries = list(self.root.iterdir())
        dirs = [p for p in entries if p.is_dir()]
        files = [p for p in entries if p.is_file()]
        if not files and len(dirs) == 1:
            self.root = dirs[0]
            return dirs[0].name
        return None

    # ---------- 具体实现 ----------

    def _unpack(self, zip_path: str) -> str:
        src = Path(zip_path).expanduser()
        if not src.exists():
            raise FileNotFoundError(f"提交包不存在：{src}")
        if src.suffix.lower() != ".zip":
            raise ValueError(f"只支持 .zip，收到 {src.suffix}")

        root_resolved = self.root.resolve()
        extracted = 0
        with zipfile.ZipFile(src) as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                target = (self.root / member.filename).resolve()
                if not target.is_relative_to(root_resolved):
                    raise ValueError(f"检测到 zip-slip，拒绝解包：{member.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as fsrc, target.open("wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst)
                extracted += 1

        lines = [f"解包成功：{extracted} 个文件 → {self.root}"]
        moved = self._maybe_descend()
        if moved:
            lines.append(f"检测到唯一的顶层目录「{moved}」，已自动下钻（真实提交包常见结构）")
        for path in sorted(self.root.rglob("*")):
            if path.is_file():
                rel = path.relative_to(self.root).as_posix()
                lines.append(f"  {rel}  ({path.stat().st_size}B)")
        return "\n".join(lines[:60])

    def _list_files(self) -> str:
        files = sorted(p for p in self.root.rglob("*") if p.is_file())
        if not files:
            return "提交包为空（还没解包？先调 unpack_submission）"
        lines = [f"共 {len(files)} 个文件："]
        lines += [f"  {p.relative_to(self.root).as_posix()}  ({p.stat().st_size}B)" for p in files]
        return "\n".join(lines[:60])

    def _read_text(self, rel_path: str, max_chars: int = 2000) -> str:
        target = self._resolve_in_root(rel_path)
        if not target.exists():
            raise FileNotFoundError(f"文件不存在：{rel_path}")
        if target.stat().st_size > MAX_READ_BYTES:
            raise ValueError(f"文件过大（{target.stat().st_size}B），拒绝整体读入：{rel_path}")
        text = target.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            return text[:max_chars] + f"\n...（已截断，原文 {len(text)} 字）"
        return text

    def _search_text(self, keyword: str, glob: str = "**/*") -> str:
        if not keyword:
            raise ValueError("keyword 不能为空")
        if ".." in glob:
            raise ValueError(f"glob 不允许包含 ..：{glob}")
        hits: list[str] = []
        for path in sorted(self.root.rglob(glob.replace("\\", "/"))):
            if not path.is_file():
                continue
            if path.suffix.lower() in BINARY_SUFFIXES:
                continue
            try:
                if path.stat().st_size > MAX_READ_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if keyword.lower() in line.lower():
                    rel = path.relative_to(self.root).as_posix()
                    hits.append(f"{rel}:{lineno}: {line.strip()[:120]}")
                    if len(hits) >= 30:
                        return f"命中 {len(hits)} 条（截断）：\n" + "\n".join(hits)
        if not hits:
            return f"未找到关键词「{keyword}」"
        return f"命中 {len(hits)} 条：\n" + "\n".join(hits)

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

    def _read_docx_headings(self, rel_path: str) -> str:
        target = self._resolve_in_root(rel_path)
        if not target.exists():
            raise FileNotFoundError(f"文件不存在：{rel_path}")
        if target.suffix.lower() != ".docx":
            raise ValueError(f"不是 .docx：{rel_path}")
        try:
            from docx import Document

            doc = Document(str(target))
        except Exception as exc:  # noqa: BLE001 - 坏 docx 是常见缺陷，报成可读信息
            return f"[BAD DOCX] 无法解析 {rel_path}：{type(exc).__name__}: {exc}"

        headings, para_count, char_count = [], 0, 0
        for para in doc.paragraphs:
            text = para.text.strip()
            char_count += len(text)
            if not text:
                continue
            para_count += 1
            if para.style.name.startswith("Heading"):
                level = para.style.name.replace("Heading ", "")
                headings.append(f"  H{level} {text}")
        if not headings:
            headings.append("  （没有任何标题样式 —— 报告可能缺章节结构）")
        return (
            f"{rel_path}：{para_count} 个非空段落，共 {char_count} 字\n"
            f"标题结构：\n" + "\n".join(headings[:30])
        )

    def _check_filename_rules(self) -> str:
        reports = [p for p in self.root.rglob("*") if p.is_file() and p.suffix.lower() in {".docx", ".pdf"}]
        if not reports:
            return "没找到任何报告类文件（.docx/.pdf）"
        lines = []
        for p in reports:
            rel = p.relative_to(self.root).as_posix()
            # 学号写在目录名上也认（真实结构：202530224014_张三_作业/报告.docx）
            ok = bool(RE_STUDENT_ID.search(rel))
            lines.append(f"  {'[OK]' if ok else '[FAIL]'} {rel}" + ("" if ok else "  ← 路径和文件名都不含学号"))
        return "报告文件名检查：\n" + "\n".join(lines)

    def _check_requirements(self) -> str:
        target = self._resolve_in_root("requirements.txt")
        if not target.exists():
            return "[FAIL] requirements.txt 不存在"
        text = target.read_text(encoding="utf-8", errors="replace")
        deps = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if not deps:
            return "[FAIL] requirements.txt 存在但是空的"
        return f"[OK] requirements.txt 存在，{len(deps)} 条依赖：\n" + "\n".join(f"  {d}" for d in deps[:20])

    # ---------- 规则层工具 ----------

    def _run_rules(self) -> str:
        """把 19 条确定性规则的结果一次性交给模型，避免它自己数文件。"""
        from ..rules.engine import RuleEngine, summarize

        engine = RuleEngine()
        findings = engine.run(self.root)
        stats = summarize(findings)
        violated = [f for f in findings if f.violated]

        lines = [
            f"确定性规则 {stats['total']} 条：通过 {stats['passed']}，"
            f"未通过 {stats['violated']}（致命 {stats['critical']}／警告 {stats['warning']}／建议 {stats['suggestion']}），"
            f"跳过 {stats['skipped']}",
            "",
            "【已判定·不要再重复检查】",
        ]
        if violated:
            lines += [f"- {f.rule_id} {f.severity}：{f.desc}｜{f.evidence}" for f in violated]
        else:
            lines.append("- （全部通过）")

        sem = engine.semantic_rules
        lines += ["", f"【需要你判定】{len(sem)} 条语义规则（用 read_docx_headings / read_text 取证，然后逐条调 record_semantic_verdict）"]
        for r in sem:
            lines.append(f"- {r['id']}：{r['desc']}（标题关键词参考：{r.get('section', '')}）")
        return "\n".join(lines)

    def _record_verdict(self, rule_id: str, verdict: str, evidence: str,
                        confidence: float = 0.8) -> str:
        from ..rules.engine import RuleEngine

        sem_ids = {r["id"]: r for r in RuleEngine().semantic_rules}
        if rule_id not in sem_ids:
            raise ValueError(
                f"{rule_id} 不是语义规则（语义规则只有：{', '.join(sorted(sem_ids))}）。"
                f"确定性规则由 run_deterministic_rules 自动判定，无需登记。"
            )
        if verdict not in {"pass", "fail"}:
            raise ValueError(f"verdict 只能是 pass/fail，收到 {verdict!r}")
        try:
            confidence = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            confidence = 0.8

        # 同一规则重复登记时覆盖，保留最后一次判断
        self.semantic_verdicts = [v for v in self.semantic_verdicts if v["rule"] != rule_id]
        self.semantic_verdicts.append({
            "rule": rule_id,
            "desc": sem_ids[rule_id].get("plain") or sem_ids[rule_id]["desc"],
            "verdict": verdict,
            "confidence": round(confidence, 2),
            "evidence": evidence[:200],
        })
        return f"[OK] 已登记 {rule_id} = {verdict}（置信度 {confidence:.2f}）"

    # ---------- 清理 ----------

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def __enter__(self) -> LocalToolbox:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
