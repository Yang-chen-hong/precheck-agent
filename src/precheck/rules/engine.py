"""规则引擎 —— 确定性层（deterministic）。

职责边界（答辩重点）：
- 这里只做"能用代码判定、零误报"的检查：文件在不在、语法过不过、字数够不够；
- 内容是否"讲清楚了实验原理"这类主观判断，交给 semantic 层（LLM + Tool calling），
  因为规则写不出来，硬写就是误报机器；
- 两层结果在 report.py 里合并，并各自标注来源与置信度。

为什么不用 Agent 跑这些检查：
  确定性的东西让模型去判断，只会引入幻觉与 token 成本。
  Agent 的价值在"自主决定查什么、查到问题后怎么办"，不在"数文件个数"。

用法：
    from precheck.rules.engine import RuleEngine, load_submission
    root, meta = load_submission(zip_path)
    findings = RuleEngine().run(root)
"""
from __future__ import annotations

import ast
import re
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from . import RULES_FILE

# ---------- 数据结构 ----------


@dataclass
class Finding:
    """一条规则的判定结果。"""

    rule_id: str
    severity: str
    desc: str
    status: str  # violated / passed / skipped
    evidence: str = ""
    check_type: str = "deterministic"
    plain: str = ""  # 学生看的标题（不出现实现术语）
    fix: str = ""    # 学生看的改法

    @property
    def violated(self) -> bool:
        return self.status == "violated"


@dataclass
class SubmissionMeta:
    file_count: int
    total_bytes: int
    root_name: str


# ---------- 常量 ----------

# 学号：≥8 位连续数字（和 R06 口径一致）
RE_STUDENT_ID = re.compile(r"\d{8,}")
# 疑似密钥：sk- 开头的长串、password/token/secret 后跟字符串字面量
RE_SECRET = re.compile(
    r"(sk-[A-Za-z0-9_\-]{16,})"
    r"|((?:password|passwd|pwd|token|secret|api_key)\s*=\s*['\"][^'\"]{6,}['\"])",
    re.IGNORECASE,
)
# 硬编码绝对路径
RE_ABS_PATH = re.compile(r"(['\"])([A-Za-z]:\\\\|[A-Za-z]:/|/home/|/Users/|/root/)")
# 入口函数
RE_MAIN_FUNC = re.compile(r"^def\s+main\s*\(", re.MULTILINE)

TEXT_SUFFIXES = {".py"}
JUNK_NAMES = {"__pycache__", ".DS_Store", "Thumbs.db", ".idea", ".venv", "node_modules", ".pytest_cache"}


# ---------- 解包 ----------


def _extract(zip_path: Path, tmp: Path) -> tuple[Path, SubmissionMeta]:
    """把 zip 解到 tmp/submission（zip-slip 防护），返回根目录与元信息。"""
    root = tmp / "submission"
    root.mkdir()

    total = 0
    count = 0
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            target = (root / member.filename).resolve()
            if not target.is_relative_to(root.resolve()):
                raise ValueError(f"检测到 zip-slip，拒绝解包：{member.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            total += member.file_size
            count += 1

    # root_name 用提交包自己的名字，而不是临时目录名 "submission"
    meta = SubmissionMeta(file_count=count, total_bytes=total, root_name=zip_path.stem)
    return _norm_root(root), meta


@contextmanager
def open_submission(zip_path: Path):
    """推荐用法：with 块结束就清掉临时解包目录。

    旧版 load_submission 把 mkdtemp 目录直接交出去，调用方又拿不到路径，
    结果每跑一次 scan/bench 就在 %TEMP% 里留一份学生提交包 —— 既不卫生也不安全。
    """
    tmp = Path(tempfile.mkdtemp(prefix="precheck-scan-"))
    try:
        yield _extract(zip_path, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def load_submission(zip_path: Path) -> tuple[Path, SubmissionMeta]:
    """兼容旧接口：解包但**不清理**临时目录。新代码请用 open_submission。"""
    return _extract(zip_path, Path(tempfile.mkdtemp(prefix="precheck-scan-")))


FINAL_MARKERS = ("终稿", "最终", "定稿", "final", "提交版")
DRAFT_MARKERS = ("初稿", "草稿", "draft", "旧版", "backup", "备份")


def select_primary_report(root: Path) -> Path | None:
    """多份报告时挑"最终版"来判定语义章节。

    为什么不能合并所有 docx 的标题：学生常把初稿和终稿一起交，
    初稿里的「结论」会给终稿的缺失打掩护（实测 case-20 就是这样漏报的）。
    """
    reports = [p for p in root.rglob("*")
               if p.is_file() and p.suffix.lower() in {".docx", ".pdf"}]
    if not reports:
        return None
    finals = [p for p in reports if any(m in p.name.lower() for m in FINAL_MARKERS)]
    if finals:
        return sorted(finals)[-1]
    non_draft = [p for p in reports if not any(m in p.name.lower() for m in DRAFT_MARKERS)]
    return sorted(non_draft or reports)[-1]


def report_headings(root: Path) -> list[str]:
    """提取包内所有 docx 的标题（跨报告合并；多报告场景的取舍见 docs/09）。"""
    try:
        from docx import Document
    except ImportError:
        return []
    primary = select_primary_report(root)
    if primary is None or primary.suffix.lower() != ".docx":
        return []
    try:
        doc = Document(str(primary))
    except Exception:  # noqa: BLE001 - 坏 docx 跳过（R19 会单独报）
        return []
    return [para.text.strip() for para in doc.paragraphs
            if para.text.strip() and para.style.name.startswith("Heading")]


def detect_profile(root: Path) -> str:
    """按包内容判断提交类型。

    有 .py → code（编程类，跑全量规则）
    只有 docx/pdf → paper（论文/案例类，跑交付物形态规则）
    其余 → code（保守：宁可多查）
    """
    if any(root.rglob("*.py")):
        return "code"
    if any(p.is_file() and p.suffix.lower() in {".docx", ".pdf"} for p in root.rglob("*")):
        return "paper"
    return "code"


def _norm_root(root: Path) -> Path:
    """zip 里如果只套了一个目录，自动下钻。"""
    entries = list(root.iterdir())
    dirs = [p for p in entries if p.is_dir()]
    files = [p for p in entries if p.is_file()]
    if not files and len(dirs) == 1:
        return dirs[0]
    return root


# ---------- 小工具 ----------


def _root_file(root: Path, name: str) -> Path | None:
    for p in root.iterdir():
        if p.is_file() and p.name.lower() == name.lower():
            return p
    return None


def _py_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if p.is_file())


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="ignore")


def _reports(root: Path, patterns: list[str]) -> list[Path]:
    return [
        p for p in root.rglob("*")
        if p.is_file() and any(p.match(pat) for pat in patterns)
    ]


# ---------- 检查实现（返回 (status, evidence)） ----------
# status: violated / passed / skipped

Result = tuple[str, str]


def c_file_exists(root: Path, rule: dict) -> Result:
    p = _root_file(root, rule["target"])
    if p is None:
        return "violated", f"根目录没有 {rule['target']}"
    return "passed", f"找到 {p.name}"


def c_keyword_in_file(root: Path, rule: dict) -> Result:
    p = _root_file(root, rule["target"])
    if p is None:
        return "skipped", f"{rule['target']} 不存在，由 R01 报告"
    text = _read(p).lower()
    hits = [k for k in rule.get("keywords", []) if k.lower() in text]
    if not hits:
        return "violated", f"{rule['target']} 中未找到任一关键词：{'/'.join(rule.get('keywords', [])[:4])}"
    return "passed", f"命中关键词：{hits[0]}"


def c_file_not_empty(root: Path, rule: dict) -> Result:
    p = _root_file(root, rule["target"])
    if p is None:
        return "violated", f"缺少 {rule['target']}"
    text = _read(p).strip()
    if not text:
        return "violated", f"{rule['target']} 存在但内容为空"
    return "passed", f"{rule['target']} 有 {len(text.splitlines())} 行内容"


def c_dir_exists(root: Path, rule: dict) -> Result:
    target = rule["target"].rstrip("/")
    if (root / target).is_dir():
        return "passed", f"存在 {target}/"
    dirs = [p.name for p in root.iterdir() if p.is_dir()]
    return "violated", f"没有 {target}/（现有目录：{', '.join(dirs) or '无'}）"


def c_glob_exists(root: Path, rule: dict) -> Result:
    files = _py_files(root)
    if not files:
        return "violated", "提交包内没有任何 .py 文件"
    return "passed", f"{len(files)} 个 .py 文件"


def c_filename_regex(root: Path, rule: dict) -> Result:
    reports = _reports(root, rule.get("target_pattern") or ["*.docx", "*.pdf"])
    if not reports:
        return "skipped", "没有报告类文件"
    bad = [p for p in reports if not RE_STUDENT_ID.search(p.relative_to(root).as_posix())]
    if bad:
        return "violated", "文件名/目录不含学号：" + ", ".join(p.name for p in bad[:3])
    return "passed", f"{len(reports)} 份报告均含学号"


def c_ast_parse(root: Path, rule: dict) -> Result:
    files = _py_files(root)
    if not files:
        return "skipped", "没有 .py 文件，由 R05 报告"
    errors = []
    for p in files:
        try:
            ast.parse(_read(p), filename=p.name)
        except SyntaxError as exc:
            errors.append(f"{p.name}:{exc.lineno}: {exc.msg}")
    if errors:
        return "violated", "；".join(errors[:3])
    return "passed", f"{len(files)} 个文件语法正确"


def c_ast_attr_whitelist(root: Path, rule: dict) -> Result:
    import os

    allowed = set(dir(os.path))
    hits = []
    for p in _py_files(root):
        try:
            tree = ast.parse(_read(p), filename=p.name)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            owner = node.value
            if (
                isinstance(owner, ast.Attribute)
                and owner.attr == "path"
                and isinstance(owner.value, ast.Name)
                and owner.value.id == "os"
                and node.attr not in allowed
            ):
                hits.append(f"{p.name}:{node.lineno}: os.path.{node.attr}")
    if hits:
        return "violated", "；".join(hits[:3])
    return "passed", "标准库调用链无拼写错误"


def _mask_secret(raw: str) -> str:
    """脱敏：证据会进报告、进 trace、进录屏，密钥原文绝不能带出去。"""
    if raw.lower().startswith("sk-"):
        return "sk-***"
    return (raw[:4] + "***") if len(raw) > 4 else "***"


def c_secret_scan(root: Path, rule: dict) -> Result:
    hits = []
    for p in _py_files(root):
        for i, line in enumerate(_read(p).splitlines(), 1):
            m = RE_SECRET.search(line)
            if m:
                hits.append(f"{p.name}:{i}: {_mask_secret(m.group(0))}")
    if hits:
        return "violated", "疑似密钥：" + "；".join(hits[:3])
    return "passed", "未发现硬编码密钥"


def c_abs_path_scan(root: Path, rule: dict) -> Result:
    hits = []
    for p in _py_files(root):
        for i, line in enumerate(_read(p).splitlines(), 1):
            if RE_ABS_PATH.search(line):
                hits.append(f"{p.name}:{i}")
    if hits:
        return "violated", "硬编码绝对路径：" + "、".join(hits[:3])
    return "passed", "无硬编码绝对路径"


def _has_entrypoint(tree: ast.AST) -> bool:
    """AST 判入口：if __name__ == "__main__" 或定义了 main 函数。

    旧版用 `"__main__" in text` 子串匹配 —— 注释里写一句"记得加 __main__"
    也会被判通过，这是误报；改 AST 后只认真正的语法结构。
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            left = node.test.left
            if isinstance(left, ast.Name) and left.id == "__name__":
                return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "main":
            return True
    return False


def c_has_entrypoint(root: Path, rule: dict) -> Result:
    files = _py_files(root)
    if not files:
        return "skipped", "没有 .py 文件，由 R05 报告"
    parsed = 0
    for p in files:
        try:
            tree = ast.parse(_read(p), filename=p.name)
        except SyntaxError:
            continue  # 语法错误由 R11 报告
        parsed += 1
        if _has_entrypoint(tree):
            return "passed", f"{p.name} 有明确入口（AST 判定）"
    if parsed == 0:
        return "skipped", "所有 .py 都有语法错误，由 R11 报告"
    return "violated", f"{parsed} 个可解析文件均无 if __name__ == '__main__' 或 main() 函数"


def c_utf8_decodable(root: Path, rule: dict) -> Result:
    bad = []
    for p in _py_files(root):
        try:
            p.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            bad.append(p.name)
    if bad:
        return "violated", "非 UTF-8 编码：" + "、".join(bad[:3])
    return "passed", "所有 .py 均为 UTF-8"


def c_doc_openable(root: Path, rule: dict) -> Result:
    reports = _reports(root, rule.get("target_pattern") or ["*.docx", "*.pdf"])
    if not reports:
        return "skipped", "没有报告类文件"
    bad = []
    for p in reports:
        try:
            if p.suffix.lower() == ".docx":
                from docx import Document
                Document(str(p))
            elif p.suffix.lower() == ".pdf":
                from pypdf import PdfReader
                PdfReader(str(p))
        except Exception as exc:  # noqa: BLE001 - 坏文件是高发缺陷，报成可读信息
            bad.append(f"{p.name}（{type(exc).__name__}）")
    if bad:
        return "violated", "报告打不开（可能是改名的假文件）：" + "、".join(bad[:3])
    return "passed", f"{len(reports)} 份报告均可打开"


def c_docx_min_chars(root: Path, rule: dict) -> Result:
    reports = [p for p in _reports(root, rule.get("target_pattern") or ["*.docx"])
               if p.suffix.lower() == ".docx"]
    if not reports:
        return "skipped", "没有 .docx 报告"
    threshold = int(rule.get("min_chars", 100))
    short = []
    for p in reports:
        try:
            from docx import Document
            doc = Document(str(p))
            chars = sum(len(para.text.strip()) for para in doc.paragraphs)
        except Exception:  # noqa: BLE001 - 打不开由 R19 报告
            continue
        if chars < threshold:
            short.append(f"{p.name}（{chars} 字）")
    if short:
        return "violated", f"报告正文不足 {threshold} 字：" + "、".join(short[:3])
    return "passed", f"报告正文达标（≥{threshold} 字）"


def c_no_nested_zip(root: Path, rule: dict) -> Result:
    nested = [p for p in root.rglob("*.zip") if p.is_file()]
    if nested:
        return "violated", "存在未解压的嵌套 zip：" + "、".join(p.name for p in nested[:3])
    return "passed", "无嵌套 zip"


def c_junk_files(root: Path, rule: dict) -> Result:
    junk = set(rule.get("junk_names") or JUNK_NAMES)
    hits = [p for p in root.rglob("*") if p.name in junk]
    if hits:
        return "violated", "存在临时/缓存文件：" + "、".join(p.name for p in hits[:3])
    return "passed", "无临时/缓存文件"


def c_size_limit(root: Path, rule: dict) -> Result:
    total = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    limit = int(rule.get("max_bytes", 52428800))
    if total > limit:
        return "violated", f"体积 {total/1048576:.1f} MB，超过上限 {limit/1048576:.0f} MB"
    return "passed", f"体积 {total/1024:.0f} KB"


CHECKS: dict[str, Callable[[Path, dict], Result]] = {
    "file_exists": c_file_exists,
    "keyword_in_file": c_keyword_in_file,
    "file_not_empty": c_file_not_empty,
    "dir_exists": c_dir_exists,
    "glob_exists": c_glob_exists,
    "filename_regex": c_filename_regex,
    "ast_parse": c_ast_parse,
    "ast_attr_whitelist": c_ast_attr_whitelist,
    "secret_scan": c_secret_scan,
    "abs_path_scan": c_abs_path_scan,
    "has_entrypoint": c_has_entrypoint,
    "utf8_decodable": c_utf8_decodable,
    "doc_openable": c_doc_openable,
    "docx_min_chars": c_docx_min_chars,
    "no_nested_zip": c_no_nested_zip,
    "junk_files": c_junk_files,
    "size_limit": c_size_limit,
}


# ---------- 引擎 ----------


class RuleEngine:
    """加载 checklist.yaml，对解包目录跑全部 deterministic 规则。"""

    def __init__(self, rules_file: Path | None = None) -> None:
        data = yaml.safe_load((rules_file or RULES_FILE).read_text(encoding="utf-8"))
        self.rules: list[dict[str, Any]] = data["rules"]
        self._by_id = {r["id"]: r for r in self.rules}
        self.profiles: dict[str, Any] = data.get("profiles") or {}
        self.profile: str = "code"  # 由 run() 写入，供 CLI/报告读取

    @property
    def deterministic_rules(self) -> list[dict]:
        return [r for r in self.rules if r["check_type"] == "deterministic"]

    @property
    def semantic_rules(self) -> list[dict]:
        return [r for r in self.rules if r["check_type"] == "semantic"]

    def section_for(self, rule_id: str, profile: str | None = None) -> str:
        """取该规则在指定提交类型下的章节关键词（code 用自带词表，paper 用画像词表）。"""
        profile = profile or self.profile
        override = ((self.profiles.get(profile) or {}).get("sections") or {}).get(rule_id)
        return override or self._by_id.get(rule_id, {}).get("section", "")

    def semantic_coverage(self, root: Path, profile: str | None = None) -> tuple[bool, list[str]]:
        """标题是否覆盖全部语义章节。

        返回 (covered, missing_rule_ids)。fast 路由用它当闸门：
        标题没覆盖全就说明"可能有章节藏在正文里"，这时不能跳过 LLM。
        """
        profile = profile or self.profile
        headings = report_headings(root)
        missing: list[str] = []
        for rule in self.semantic_rules:
            kws = [k.strip() for k in re.split(r"[|｜]", self.section_for(rule["id"], profile)) if k.strip()]
            if not headings or not any(k in h for h in headings for k in kws):
                missing.append(rule["id"])
        return (not missing), missing

    def _allowed(self, profile: str) -> set[str] | None:
        """该画像允许跑的规则集合；None 表示全量。"""
        only = (self.profiles.get(profile) or {}).get("only")
        return set(only) if only else None

    def run(self, root: Path, profile: str | None = None) -> list[Finding]:
        self.profile = profile or detect_profile(root)
        allowed = self._allowed(self.profile)
        findings: list[Finding] = []
        for rule in self.deterministic_rules:
            if allowed is not None and rule["id"] not in allowed:
                findings.append(Finding(
                    rule_id=rule["id"], severity=rule["severity"], desc=rule["desc"],
                    status="skipped",
                    evidence=f"不适用：{self.profile} 类提交不检查这条（仅编程类）",
                ))
                continue
            fn = CHECKS.get(rule["check"])
            if fn is None:
                findings.append(Finding(
                    rule_id=rule["id"], severity=rule["severity"], desc=rule["desc"],
                    status="skipped", evidence=f"检查项 {rule['check']} 未实现",
                    plain=rule.get("plain", ""), fix=rule.get("fix", ""),
                ))
                continue
            try:
                status, evidence = fn(root, rule)
            except Exception as exc:  # noqa: BLE001 - 单条规则炸掉不应拖垮整轮检查
                status, evidence = "skipped", f"检查异常：{type(exc).__name__}: {exc}"
            findings.append(Finding(
                rule_id=rule["id"], severity=rule["severity"], desc=rule["desc"],
                status=status, evidence=evidence,
                plain=rule.get("plain", ""), fix=rule.get("fix", ""),
            ))
        return findings

    def pending_semantic(self) -> list[dict]:
        """需要 LLM 参与判定的规则（由 Agent 层调用工具完成）。"""
        return self.semantic_rules


def summarize(findings: list[Finding]) -> dict[str, int]:
    """按状态/严重度计数，给报告和 CLI 用。"""
    violated = [f for f in findings if f.violated]
    return {
        "total": len(findings),
        "violated": len(violated),
        "critical": sum(1 for f in violated if f.severity == "critical"),
        "warning": sum(1 for f in violated if f.severity == "warning"),
        "suggestion": sum(1 for f in violated if f.severity == "suggestion"),
        "passed": sum(1 for f in findings if f.status == "passed"),
        "skipped": sum(1 for f in findings if f.status == "skipped"),
    }
