"""确定性规则空跑：证明 truth 里的 deterministic 缺陷"确实查得出来"。

为什么需要它：
  光有 validate_truth.py 只能证明"rule id 写得对"，不能证明"这条缺陷真能被检出"。
  如果真值本身写错（例如把 R07 当成 R08），消融实验算出来的召回率就是错的，
  而且很难发现 —— 这个脚本就是用来堵这个洞的。

当前只实现 deterministic 子集（8 条），semantic 4 条需要 LLM，跳过并列出。
Day 6 这套判定逻辑会并入 src/precheck/rules/engine.py，这里保持零依赖、可独立运行。

用法：
    python bench/check_deterministic.py
"""
import ast
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
RULES = ROOT / "src" / "precheck" / "rules" / "checklist.yaml"
CASES = ROOT / "bench" / "cases"

FALLBACK_KEYWORDS = ["运行方法", "如何运行", "使用方法", "运行步骤", "运行", "run", "usage"]
OS_PATH_ATTRS = set(dir(os.path))
RE_DIGITS = re.compile(r"\d{8,}")


# ---------- 工具 ----------

def _norm_root(root: Path) -> Path:
    """zip 里如果套了一层目录，自动下钻。"""
    entries = list(root.iterdir())
    dirs = [p for p in entries if p.is_dir()]
    files = [p for p in entries if p.is_file()]
    if not files and len(dirs) == 1:
        return dirs[0]
    return root


def _root_file(root: Path, name: str):
    for p in root.iterdir():
        if p.is_file() and p.name.lower() == name.lower():
            return p
    return None


def _py_files(root: Path):
    return sorted(p for p in root.rglob("*.py") if p.is_file())


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="ignore")


# ---------- 8 条 deterministic 判定（返回 True = 违规） ----------

def r_file_exists(root, rule):
    return _root_file(root, rule["target"]) is None


def r_keyword_in_file(root, rule):
    p = _root_file(root, rule["target"])
    if p is None:
        return False  # 跳过，由 R01 负责报，避免重复计数
    text = _read(p).lower()
    kws = rule.get("keywords") or FALLBACK_KEYWORDS
    return not any(k.lower() in text for k in kws)


def r_file_not_empty(root, rule):
    p = _root_file(root, rule["target"])
    return p is None or not _read(p).strip()


def r_dir_exists(root, rule):
    return not (root / rule["target"].rstrip("/")).is_dir()


def r_glob_exists(root, rule):
    return not _py_files(root)


def r_filename_regex(root, rule):
    patterns = rule.get("target_pattern") or ["*.docx", "*.pdf"]
    reports = [p for p in root.rglob("*") if p.is_file() and any(p.match(pat) for pat in patterns)]
    if not reports:
        return False
    return not any(RE_DIGITS.search(p.name) for p in reports)


def r_ast_parse(root, rule):
    for p in _py_files(root):
        try:
            ast.parse(_read(p), filename=p.name)
        except SyntaxError:
            return True
    return False


def r_ast_attr_whitelist(root, rule):
    """静态扫描 os.path.xxx 拼写错误，全程不执行学生代码。"""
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
                and node.attr not in OS_PATH_ATTRS
            ):
                return True
    return False


CHECKS = {
    "file_exists": r_file_exists,
    "keyword_in_file": r_keyword_in_file,
    "file_not_empty": r_file_not_empty,
    "dir_exists": r_dir_exists,
    "glob_exists": r_glob_exists,
    "filename_regex": r_filename_regex,
    "ast_parse": r_ast_parse,
    "ast_attr_whitelist": r_ast_attr_whitelist,
}


def evaluate(zip_path: Path, rules: dict) -> set:
    found = set()
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(tmp)
        root = _norm_root(Path(tmp))
        for rid, rule in rules.items():
            if rule["check_type"] != "deterministic":
                continue
            fn = CHECKS.get(rule["check"])
            if fn is None:
                print(f"  [WARN] {rid} 的 check={rule['check']} 未实现，跳过")
                continue
            if fn(root, rule):
                found.add(rid)
    return found


def main() -> int:
    rules = {r["id"]: r for r in yaml.safe_load(RULES.read_text(encoding="utf-8"))["rules"]}
    det_ids = [rid for rid, r in rules.items() if r["check_type"] == "deterministic"]
    sem_ids = [rid for rid, r in rules.items() if r["check_type"] == "semantic"]

    print(f"规则：deterministic {len(det_ids)} 条（本次空跑），semantic {len(sem_ids)} 条（需 LLM，跳过）\n")

    failures = 0
    for truth_path in sorted(CASES.glob("*-truth.yaml")):
        truth = yaml.safe_load(truth_path.read_text(encoding="utf-8"))
        name = truth["case"]
        zip_path = CASES / truth["zip"]

        expected = {d["rule"] for d in truth["defects"] if rules[d["rule"]]["check_type"] == "deterministic"}
        expected_sem = {d["rule"] for d in truth["defects"] if rules[d["rule"]]["check_type"] == "semantic"}
        found = evaluate(zip_path, rules)

        missing = expected - found
        extra = found - expected

        status = "OK" if not missing and not extra else "MISMATCH"
        if status != "OK":
            failures += 1
        print(f"[{status:8s}] {name:10s} 应检出 {len(expected)} 条，实检出 {len(found)} 条")
        if missing:
            print(f"           漏检（真值有、引擎没报）: {sorted(missing)}")
        if extra:
            print(f"           误报（引擎报了、真值没有）: {sorted(extra)}")
        if expected_sem:
            print(f"           跳过 semantic（需 LLM）: {sorted(expected_sem)}")

    print()
    if failures:
        print(f"空跑失败：{failures} 个 case 与真值不一致 —— 先修真值或判定逻辑，别急着跑消融。")
        return 1
    total = len(list(CASES.glob("*-truth.yaml")))
    print(f"确定性规则空跑通过：{total} 个 case 的命中集合与真值完全一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
