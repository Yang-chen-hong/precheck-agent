"""课件 / 通知 / 文档 → 重点笔记。

支持 pdf / docx / pptx / txt / md。有模型就用模型提炼；正文太长就分块提炼再合并；
抽不出文字（扫描版 PDF、图片型 PPT）时用本地 OCR 兜底；没网就退回确定性抽取。
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

MAX_CHARS = 14000   # 一次能喂给模型的正文上限
CHUNK_CHARS = 6000  # 长文档分块大小
MAX_CHUNKS = 12     # 最多提炼多少块（约 7.2 万字，再多的只提炼前面部分）
OCR_MAX_PAGES = 12  # OCR 兜底最多处理多少页 / 张图


def extract_text(path: Path, info: dict | None = None, *, ocr: bool = True) -> str:
    """把文件里的文字抽出来。抽不出（比如纯图片）就返回空串。

    ocr=False 用于"只要文字层、别为了 OCR 拖慢请求"的场合（如报告原文快照）。
    """
    suf = path.suffix.lower()
    if suf in {".txt", ".md", ".csv"}:
        for enc in ("utf-8", "gb18030", "utf-16"):
            try:
                return path.read_text(encoding=enc)
            except (UnicodeDecodeError, UnicodeError):
                continue
        return path.read_bytes().decode("utf-8", "ignore")

    if suf == ".pdf":
        text = _pdf_text(path)
        if ocr and len(_squeeze(text)) < 80:
            ocr = _ocr_pdf(path)
            if len(_squeeze(ocr)) > len(_squeeze(text)):
                if info is not None:
                    info["ocr"] = True
                return ocr
        return text

    if suf == ".docx":
        from docx import Document

        doc = Document(str(path))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        return "\n".join(parts)

    if suf == ".pptx":
        text = _pptx_text(path)
        if ocr and len(_squeeze(text)) < 200:
            ocr = _ocr_pptx(path)
            if ocr.strip():
                if info is not None:
                    info["ocr"] = True
                return (text + "\n" + ocr).strip()
        return text

    return ""


def _squeeze(text: str) -> str:
    """去掉空白，用来判断「到底有没有字」。"""
    return re.sub(r"\s+", "", text or "")


def _pdf_text(path: Path) -> str:
    try:
        import fitz  # PyMuPDF

        with fitz.open(str(path)) as doc:
            return "\n".join(page.get_text() for page in doc)
    except Exception:  # noqa: BLE001
        try:
            from pypdf import PdfReader

            return "\n".join((pg.extract_text() or "") for pg in PdfReader(str(path)).pages)
        except Exception:  # noqa: BLE001
            return ""


def _pptx_text(path: Path) -> str:
    from pptx import Presentation

    prs = Presentation(str(path))
    parts = []
    for i, slide in enumerate(prs.slides, 1):
        parts.append(f"【第 {i} 页】")
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                parts.append(shape.text)
    return "\n".join(parts)


def _ocr_one(engine, img: Path) -> str:
    try:
        result, _ = engine(str(img))
    except Exception:  # noqa: BLE001
        return ""
    if not result:
        return ""
    return "\n".join(str(t).strip() for _box, t, _s in result if str(t).strip())


def _ocr_pdf(path: Path) -> str:
    """扫描版 PDF：渲染成图片再 OCR，最多前 OCR_MAX_PAGES 页。"""
    try:
        import fitz
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return ""

    out: list[str] = []
    try:
        engine = RapidOCR()
        with tempfile.TemporaryDirectory(prefix="precheck-ocr-") as tmp:
            with fitz.open(str(path)) as doc:
                for i, page in enumerate(doc):
                    if i >= OCR_MAX_PAGES:
                        break
                    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
                    img = Path(tmp) / f"p{i}.png"
                    pix.save(str(img))
                    txt = _ocr_one(engine, img)
                    if txt:
                        out.append(f"【第 {i + 1} 页】\n{txt}")
    except Exception:  # noqa: BLE001 - OCR 挂了就当没有，别拖垮上传
        return "\n".join(out)
    return "\n".join(out)


def _ocr_pptx(path: Path) -> str:
    """图片型 PPT：把幻灯片里的图片抽出来 OCR，最多 OCR_MAX_PAGES 张。"""
    try:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return ""

    out: list[str] = []
    try:
        engine = RapidOCR()
        prs = Presentation(str(path))
        with tempfile.TemporaryDirectory(prefix="precheck-ocr-") as tmp:
            n = 0
            for i, slide in enumerate(prs.slides, 1):
                if n >= OCR_MAX_PAGES:
                    break
                for shape in slide.shapes:
                    if n >= OCR_MAX_PAGES:
                        break
                    if shape.shape_type != MSO_SHAPE_TYPE.PICTURE:
                        continue
                    try:
                        blob = shape.image.blob
                    except Exception:  # noqa: BLE001
                        continue
                    n += 1
                    img = Path(tmp) / f"s{i}_{n}.png"
                    img.write_bytes(blob)
                    txt = _ocr_one(engine, img)
                    if txt:
                        out.append(f"【第 {i} 页】\n{txt}")
    except Exception:  # noqa: BLE001
        return "\n".join(out)
    return "\n".join(out)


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

_CHUNK_SYSTEM = (
    "你是学生的资料整理助手。用户给你一份长文档中的一段，你只提炼这一段的内容。"
    "只输出 JSON，不要任何解释，格式："
    '{"summary": "这一段的主题一句话", '
    '"points": ["这一段的要点1", "要点2"], '
    '"keywords": ["术语"], '
    '"todos": ["要学生做的事，没有就空数组"]}'
    "要求：points 3-8 条，保留关键数字、定义和结论；不要编造。"
)

_MERGE_SYSTEM = (
    "你是学生的资料整理助手。用户给你同一份文档各段分别提炼出的要点（JSON 数组）。"
    "请合并成一份完整笔记：去掉重复，按原文顺序组织，前面几段通常是概念，后面常是结论和作业要求。"
    "只输出 JSON，不要解释，格式："
    '{"summary": "两三句话说明全文讲了什么", "points": ["..."], '
    '"keywords": ["..."], "todos": ["..."]}'
    "要求：points 8-14 条，每条一句话；保留关键数字和结论；不要编造。"
)


def _llm_client():
    try:
        from openai import OpenAI

        from .config import load_settings

        s = load_settings(None)
        if s.backend == "mock":
            return None
        if s.backend != "ollama" and not s.api_key:
            return None
        return OpenAI(api_key=s.api_key or "local", base_url=s.base_url, timeout=60.0), s.model
    except Exception:  # noqa: BLE001 - 没网 / 没装 openai
        return None


def _ask_json(client, model: str, system: str, user: str, max_tokens: int) -> dict | None:
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.2,
            max_tokens=max_tokens,
        )
        raw = (resp.choices[0].message.content or "").strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - 模型抽风就降级
        return None


def _norm(data: dict | None) -> dict | None:
    """把模型返回的 JSON 收敛成统一的笔记结构；一条重点都没有就算失败。"""
    if not isinstance(data, dict):
        return None
    points = [str(p).strip() for p in (data.get("points") or []) if str(p).strip()]
    if not points:
        return None
    return {
        "summary": str(data.get("summary") or "").strip(),
        "points": points[:14],
        "keywords": [str(k).strip() for k in (data.get("keywords") or []) if str(k).strip()][:12],
        "todos": [str(t).strip() for t in (data.get("todos") or []) if str(t).strip()][:8],
    }


def _split_chunks(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """按换行切块，尽量不把一段话劈开；超长单行硬切。"""
    chunks: list[str] = []
    cur = ""
    for line in text.split("\n"):
        while len(line) > size:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:size])
            line = line[size:]
        if cur and len(cur) + len(line) + 1 > size:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur.strip():
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def _merge_notes(parts: list[dict], total_chunks: int, total_chars: int) -> dict:
    """模型合并失败时的本地合并：去重点，拼关键词和待办。"""
    seen: set[str] = set()
    points: list[str] = []
    for p in parts:
        for pt in p["points"]:
            key = pt[:30]
            if key in seen:
                continue
            seen.add(key)
            points.append(pt)
    keywords: list[str] = []
    todos: list[str] = []
    for p in parts:
        keywords += p["keywords"]
        todos += p["todos"]
    summary = parts[0]["summary"]
    if total_chunks > len(parts):
        summary += f"（全文约 {total_chars} 字，分成 {total_chunks} 段提炼）"
    return {
        "summary": summary,
        "points": points[:14],
        "keywords": list(dict.fromkeys(keywords))[:12],
        "todos": list(dict.fromkeys(todos))[:8],
    }


def _llm_note(text: str, title: str) -> dict | None:
    c = _llm_client()
    if c is None:
        return None
    client, model = c

    if len(text) <= MAX_CHARS:
        return _norm(_ask_json(client, model, _SYSTEM, f"文件名：{title}\n\n正文：\n{text}", 1200))

    chunks = _split_chunks(text)[:MAX_CHUNKS]
    if len(chunks) <= 1:
        return _norm(_ask_json(client, model, _SYSTEM, f"文件名：{title}\n\n正文：\n{text[:MAX_CHARS]}", 1200))

    # 第一步：逐块提要点（长文档只喂前 MAX_CHUNKS 块，避免一次上传打爆额度）
    parts: list[dict] = []
    for i, ch in enumerate(chunks, 1):
        d = _ask_json(
            client, model, _CHUNK_SYSTEM,
            f"文件名：{title}\n第 {i}/{len(chunks)} 段：\n{ch}",
            800,
        )
        n = _norm(d)
        if n:
            parts.append(n)
    if not parts:
        return None
    if len(parts) == 1:
        note = parts[0]
        note["chunked"] = True
        return note

    # 第二步：把各段要点合并成一份笔记；这一步失败就本地拼
    merged = _norm(_ask_json(
        client, model, _MERGE_SYSTEM,
        json.dumps(parts, ensure_ascii=False)[:18000],
        1600,
    ))
    note = merged or _merge_notes(parts, len(chunks), len(text))
    note["chunked"] = True
    return note


def make_note(path: Path, title: str) -> dict:
    """解析文件并生成笔记。"""
    info: dict = {}
    text = _clean(extract_text(path, info))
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
    if note.pop("chunked", False):
        engine += " · 分块"
    if info.get("ocr"):
        engine += " · OCR"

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
