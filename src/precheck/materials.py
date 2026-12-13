"""课件 / 通知 / 文档 → 重点笔记。

支持 pdf / docx / pptx / txt / md。有模型就用模型提炼，没网就退回确定性抽取，
保证任何情况下都能给出可读的重点列表。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

MAX_CHARS = 14000


def extract_text(path: Path) -> str:
    """把文件里的文字抽出来。抽不出（比如纯图片）就返回空串。"""
    suf = path.suffix.lower()
    if suf in {".txt", ".md", ".csv"}:
        for enc in ("utf-8", "gb18030", "utf-16"):
            try:
                return path.read_text(encoding=enc)
            except (UnicodeDecodeError, UnicodeError):
                continue
        return path.read_bytes().decode("utf-8", "ignore")

    if suf == ".pdf":
        try:
            import fitz  # PyMuPDF

            with fitz.open(str(path)) as doc:
                return "\n".join(page.get_text() for page in doc)
        except Exception:  # noqa: BLE001
            from pypdf import PdfReader

            return "\n".join((pg.extract_text() or "") for pg in PdfReader(str(path)).pages)

    if suf == ".docx":
        from docx import Document

        doc = Document(str(path))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        return "\n".join(parts)

    if suf == ".pptx":
        from pptx import Presentation

        prs = Presentation(str(path))
        parts = []
        for i, slide in enumerate(prs.slides, 1):
            parts.append(f"【第 {i} 页】")
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False):
                    parts.append(shape.text)
        return "\n".join(parts)

    return ""


def _clean(text: str) -> str:
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。！？；!?;])\s*|\n+", text)
    out = []
    for p in parts:
        p = p.strip(" -·•\t")
        if 12 <= len(p) <= 120:
            out.append(p)
    return out


def _fallback_note(text: str) -> dict:
    """没模型时的确定性提炼：按句子长度 + 关键词密度挑出重点。"""
    sents = _split_sentences(text)
    if not sents:
        return {
            "summary": "没能从这个文件里读到文字，可能是扫描版 PDF 或纯图片。",
            "points": [],
            "keywords": [],
            "todos": [],
        }

    keys = ["重点", "注意", "考试", "考核", "截止", "提交", "要求", "必考", "作业", "时间", "地点"]
    scored = []
    for i, s in enumerate(sents):
        score = sum(2 for k in keys if k in s) + min(len(s), 60) / 60
        scored.append((score, i, s))
    scored.sort(reverse=True)
    top = [s for _, _, s in scored[:8]]
    top.sort(key=lambda s: sents.index(s))

    todos = [s for s in sents if any(k in s for k in ("截止", "提交", "交作业", "报名", "考试时间"))][:4]
    words = re.findall(r"[\u4e00-\u9fa5]{2,6}", text)
    freq: dict[str, int] = {}
    for w in words:
        freq[w] = freq.get(w, 0) + 1
    stop = {"我们", "这个", "那个", "可以", "如果", "因为", "所以", "以及", "一个", "没有", "就是", "这些"}
    kws = [w for w, c in sorted(freq.items(), key=lambda x: -x[1]) if c >= 3 and w not in stop][:8]

    return {
        "summary": f"共读到约 {len(text)} 字，抽取了 {len(top)} 条重点。",
        "points": top,
        "keywords": kws,
        "todos": todos,
    }


_SYSTEM = (
    "你是学生的资料整理助手。用户给你一份课件或通知的文字，你要提炼成能直接复习的笔记。"
    "只输出 JSON，不要任何解释，格式："
    '{"summary": "两三句话说明这份材料讲了什么", '
    '"points": ["重点1", "重点2", "..."], '
    '"keywords": ["术语1", "术语2"], '
    '"todos": ["需要学生去做的事，没有就空数组"]}'
    "要求：points 控制在 5-10 条，每条一句话，保留关键数字和结论；不要编造材料里没有的内容。"
)


def _llm_note(text: str, title: str) -> dict | None:
    try:
        from openai import OpenAI

        from .config import load_settings

        s = load_settings(None)
        if s.backend == "mock":
            return None
        if s.backend != "ollama" and not s.api_key:
            return None

        client = OpenAI(api_key=s.api_key or "local", base_url=s.base_url, timeout=40.0)
        resp = client.chat.completions.create(
            model=s.model,
            messages=[
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": f"文件名：{title}\n\n正文：\n{text[:MAX_CHARS]}"},
            ],
            temperature=0.2,
            max_tokens=1200,
        )
        raw = (resp.choices[0].message.content or "").strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        points = [str(p).strip() for p in (data.get("points") or []) if str(p).strip()]
        if not points:
            return None
        return {
            "summary": str(data.get("summary") or "").strip(),
            "points": points[:12],
            "keywords": [str(k).strip() for k in (data.get("keywords") or [])][:12],
            "todos": [str(t).strip() for t in (data.get("todos") or [])][:8],
        }
    except Exception:  # noqa: BLE001 - 没网 / 模型抽风就降级
        return None


def make_note(path: Path, title: str) -> dict:
    """解析文件并生成笔记。"""
    text = _clean(extract_text(path))
    if not text:
        return {
            "title": title,
            "ok": False,
            "summary": "这个文件里没读到文字。如果是扫描版 PDF 或图片，需要 OCR，暂时处理不了。",
            "points": [],
            "keywords": [],
            "todos": [],
            "chars": 0,
            "engine": "none",
        }

    note = _llm_note(text, title)
    engine = "模型"
    if note is None:
        note = _fallback_note(text)
        engine = "离线抽取"

    note.update({"title": title, "ok": True, "chars": len(text), "engine": engine})
    return note


def note_to_md(note: dict) -> str:
    lines = [f"# {note.get('title', '资料笔记')}", ""]
    if note.get("summary"):
        lines += [note["summary"], ""]
    if note.get("points"):
        lines.append("## 重点")
        lines += [f"- {p}" for p in note["points"]]
        lines.append("")
    if note.get("keywords"):
        lines.append("## 关键词")
        lines.append("、".join(note["keywords"]))
        lines.append("")
    if note.get("todos"):
        lines.append("## 待办")
        lines += [f"- [ ] {t}" for t in note["todos"]]
        lines.append("")
    return "\n".join(lines)
