"""报告原文快照：让「点检查项 → 跳到原文那一句」有材料可跳。

为什么要单独存一份：
`scan_zip` 用 `open_submission` 上下文管理器，退出时临时解包目录就删了；
报告落盘之后原文已经不在，前端想定位证据时无据可查。

这里只存**文本层**（不存二进制、不存图片），并对长度设上限：
定位一句话用不到整篇文档的排版信息，但正文要基本完整。

动作：
  collect_sources(zip_path)                另开临时目录解包 + 抽文字
  locate_spans(docs, findings)             证据 → (文档序号, 起止偏移)，找不到就不给
  locate_doc_hints(docs, findings)         证据里提到的文件名 → 文档序号（弱定位）
  save_sources / load_sources              落盘 / 读回 reports/source/<rid>.json
"""
from __future__ import annotations

import json
import re
import time
from array import array
from pathlib import Path
from urllib.parse import unquote

SOURCE_DIR = Path("reports") / "source"

MAX_DOC_CHARS = 200_000    # 单份文档最多存多少字
MAX_TOTAL_CHARS = 600_000  # 一份报告总共最多存多少字
MAX_DOCS = 12              # 最多存几份文档
MIN_QUOTE = 8              # 归一化后短于这个长度的证据不定位（太容易误命中）
MAX_LINES = 40             # 逐行兜底时最多试多少行

TEXT_SUFFIXES = {".txt", ".md", ".csv", ".py", ".json", ".html", ".htm", ".tex", ".sql"}
DOC_SUFFIXES = {".pdf", ".docx", ".pptx"}
SOURCE_SUFFIXES = TEXT_SUFFIXES | DOC_SUFFIXES

# 证据里的 "config.py:15" 这种「文件:行号」，代码类规则基本都用这个格式
RE_FILE_LINE = re.compile(r"([A-Za-z0-9_./\\-]+\.[A-Za-z0-9]{1,5}):(\d{1,6})")
# 证据里出现的文件名（含中文名，如「实验报告.docx」）
RE_FILE_TOKEN = re.compile(r"[A-Za-z0-9_./\\\u4e00-\u9fa5-]+\.[A-Za-z0-9]{1,5}")
# 证据里的「...」/“...”/"..."，模型给的引文常带这层壳
RE_QUOTED = re.compile(r"「([^」]{4,300})」|“([^”]{4,300})”|\"([^\"]{4,300})\"")


def collect_sources(zip_path: Path) -> list[dict]:
    """把提交包里的可读文档抽成 [{name, text}]，大的排前面（通常是正文报告）。"""
    from .rules.engine import open_submission

    docs: list[dict] = []
    total = 0
    try:
        with open_submission(zip_path) as (root, _meta):
            files = [
                p for p in root.rglob("*")
                if p.is_file() and p.suffix.lower() in SOURCE_SUFFIXES
            ]
            files.sort(key=lambda p: (-p.stat().st_size, str(p)))
            for path in files:
                if len(docs) >= MAX_DOCS or total >= MAX_TOTAL_CHARS:
                    break
                try:
                    text = _read_file(path)
                except Exception:  # noqa: BLE001 - 单个文件抽不出来就跳过，不影响别的
                    continue
                text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
                if not text:
                    continue
                room = MAX_TOTAL_CHARS - total
                if room <= 0:
                    break
                docs.append({
                    "name": str(path.relative_to(root)).replace("\\", "/"),
                    "text": text[: min(MAX_DOC_CHARS, room)],
                })
                total += len(docs[-1]["text"])
    except Exception:  # noqa: BLE001 - 快照失败不能影响检查结果
        return docs
    return docs


def _read_file(path: Path) -> str:
    """纯文本自己读（extract_text 不认识 .py/.json），其余交给 materials。"""
    suf = path.suffix.lower()
    if suf in TEXT_SUFFIXES:
        raw = path.read_bytes()
        for enc in ("utf-8", "gb18030", "utf-16"):
            try:
                return raw.decode(enc)
            except (UnicodeDecodeError, UnicodeError):
                continue
        return raw.decode("utf-8", "ignore")
    from .materials import extract_text

    # ocr=False：OCR 在检查阶段已经跑过，这里再来一遍只会拖慢上传
    return extract_text(path, ocr=False)


def save_sources(
    rid: str,
    docs: list[dict],
    spans: dict | None = None,
    hints: dict | None = None,
) -> None:
    """落盘原文快照 + 预计算好的定位。没有原文就什么都不写。"""
    if not rid or not docs:
        return
    SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"documents": docs, "spans": spans or {}, "hints": hints or {}, "at": time.time()}
    (SOURCE_DIR / f"{rid}.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def load_sources(rid: str) -> dict:
    """读回快照；没有就返回空结构，让调用方走「这份报告没有原文」分支。"""
    path = SOURCE_DIR / f"{rid}.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"documents": [], "spans": {}, "hints": {}}
    if not isinstance(raw, dict):
        return {"documents": [], "spans": {}, "hints": {}}
    docs = [
        d for d in (raw.get("documents") or [])
        if isinstance(d, dict) and isinstance(d.get("text"), str)
    ]
    spans = {str(k): v for k, v in (raw.get("spans") or {}).items() if isinstance(v, dict)}
    hints = {str(k): v for k, v in (raw.get("hints") or {}).items() if isinstance(v, int)}
    return {"documents": docs, "spans": spans, "hints": hints}


def locate_spans(docs: list[dict], findings: list[dict]) -> dict[str, dict]:
    """把每条 finding 的证据精确定位到原文偏移。

    找不到就**不给** span：宁可前端显示「没有可直接定位的原文」，
    也不要指到一句无关的话上——伪造定位比没有定位更伤信任。
    """
    prepared = [_prepare(str(d.get("text") or "")) for d in docs]
    out: dict[str, dict] = {}
    for f in findings or []:
        if not isinstance(f, dict):
            continue
        rule_id = str(f.get("rule_id") or "").strip()
        evidence = str(f.get("evidence") or "")
        if not rule_id or not evidence.strip():
            continue
        hit = _search_quotes(prepared, docs, evidence) or _search_file_line(docs, evidence)
        if hit:
            out[rule_id] = hit
    return out


def locate_doc_hints(docs: list[dict], findings: list[dict]) -> dict[str, int]:
    """证据里提到的文件名 → 文档序号。只定位到文件，不定位到句子。"""
    out: dict[str, int] = {}
    for f in findings or []:
        if not isinstance(f, dict):
            continue
        rule_id = str(f.get("rule_id") or "").strip()
        evidence = str(f.get("evidence") or "")
        if not rule_id or not evidence:
            continue
        for token in RE_FILE_TOKEN.findall(evidence):
            idx = _doc_mentioned(docs, token)
            if idx is not None:
                out[rule_id] = idx
                break
    return out


# ---------- 内部实现 ----------


def _prepare(text: str) -> tuple[str, array]:
    """归一化（去掉所有空白）+ 「归一化位置 → 原文位置」的映射。"""
    buf: list[str] = []
    idx = array("i")
    for i, ch in enumerate(text):
        if ch.isspace():
            continue
        buf.append(ch)
        idx.append(i)
    return "".join(buf), idx


def _candidates(evidence: str):
    """先整段，再逐行，再引号里的句子：证据常带一句说明文字。"""
    ev = evidence.strip()
    if ev:
        yield ev
    for line in ev.splitlines()[:MAX_LINES]:
        line = line.strip()
        if line and line != ev:
            yield line
    for m in RE_QUOTED.finditer(ev):
        quoted = next((g for g in m.groups() if g), "").strip()
        if quoted:
            yield quoted


def _search_quotes(prepared: list[tuple[str, array]], docs: list[dict], evidence: str) -> dict | None:
    for needle in _candidates(evidence):
        norm = re.sub(r"\s+", "", needle)
        if len(norm) < MIN_QUOTE:
            continue
        for i, (hay, idx) in enumerate(prepared):
            pos = hay.find(norm)
            if pos < 0:
                continue
            start = idx[pos]
            end = idx[pos + len(norm) - 1] + 1
            text = str(docs[i].get("text") or "")
            return {"doc": i, "start": start, "end": end, "quote": text[start:end]}
    return None


def _search_file_line(docs: list[dict], evidence: str) -> dict | None:
    """「config.py:15」→ 打开那份文件、高亮第 15 行（行内容真实取自原文）。"""
    for m in RE_FILE_LINE.finditer(evidence):
        rel, line_no = m.group(1), int(m.group(2))
        idx = _doc_mentioned(docs, rel)
        if idx is None:
            continue
        span = _line_span(str(docs[idx].get("text") or ""), line_no)
        if span:
            return {"doc": idx, "start": span[0], "end": span[1], "quote": span[2]}
    return None


def _line_span(text: str, line_no: int) -> tuple[int, int, str] | None:
    if line_no < 1:
        return None
    start = 0
    for _ in range(line_no - 1):
        nl = text.find("\n", start)
        if nl < 0:
            return None
        start = nl + 1
    nl = text.find("\n", start)
    end = len(text) if nl < 0 else nl
    line = text[start:end].strip()
    if not line:
        return None
    # 去掉行首缩进，让 start 正好落在有内容的字符上
    lead = len(text[start:end]) - len(text[start:end].lstrip())
    return start + lead, end, line


def _doc_mentioned(docs: list[dict], path_hint: str) -> int | None:
    """按文件名匹配文档；带路径的优先整段匹配，否则退回同名匹配。"""
    hint = unquote(path_hint).strip().replace("\\", "/").lower()
    if not hint:
        return None
    hint_base = hint.rsplit("/", 1)[-1]
    # 1) 全路径包含（证据里写的是 report/xxx.docx）
    for i, d in enumerate(docs):
        name = str(d.get("name") or "").lower()
        if name and name.endswith(hint):
            return i
    # 2) 同一个文件名（证据里只写 xxx.docx）
    for i, d in enumerate(docs):
        name = str(d.get("name") or "").lower().rsplit("/", 1)[-1]
        if name and name == hint_base:
            return i
    return None


__all__ = ["collect_sources", "save_sources", "load_sources", "locate_spans", "locate_doc_hints"]
