"""课表截图 → 课程列表。

思路：先用本地 OCR 把图里的文字连坐标一起取出来，按 y/x 还原成表格行，
再让模型把表格读成结构化课程。没网/没模型时退回基于表头的规则解析。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

# 大学常见作息，节次 → 起止时间。识别出的节次用它换算成时间。
PERIOD_TIME = {
    1: ("08:00", "08:45"), 2: ("08:55", "09:40"),
    3: ("10:00", "10:45"), 4: ("10:55", "11:40"),
    5: ("14:00", "14:45"), 6: ("14:55", "15:40"),
    7: ("16:00", "16:45"), 8: ("16:55", "17:40"),
    9: ("19:00", "19:45"), 10: ("19:55", "20:40"),
    11: ("20:50", "21:35"), 12: ("21:45", "22:30"),
}

DAY_MAP = {
    "周一": 1, "星期一": 1, "礼拜一": 1, "mon": 1, "monday": 1,
    "周二": 2, "星期二": 2, "礼拜二": 2, "tue": 2, "tuesday": 2,
    "周三": 3, "星期三": 3, "礼拜三": 3, "wed": 3, "wednesday": 3,
    "周四": 4, "星期四": 4, "礼拜四": 4, "thu": 4, "thursday": 4,
    "周五": 5, "星期五": 5, "礼拜五": 5, "fri": 5, "friday": 5,
    "周六": 6, "星期六": 6, "礼拜六": 6, "sat": 6, "saturday": 6,
    "周日": 7, "周天": 7, "星期日": 7, "星期天": 7, "sun": 7, "sunday": 7,
}


def ocr_table(path: Path) -> list[list[str]]:
    """OCR 出文字后按坐标还原成二维表格（每行一个 list）。

    关键点：空白格子不会产生文字，所以必须按表头的横坐标把每个格子放回它所在的列，
    否则整行会左移，课程就排到别的星期去了。
    """
    from rapidocr_onnxruntime import RapidOCR

    engine = RapidOCR()
    result, _ = engine(str(path))
    if not result:
        return []

    items = []
    for box, text, _score in result:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        items.append({
            "text": str(text).strip(),
            "cy": sum(ys) / len(ys),
            "cx": sum(xs) / len(xs),
            "h": max(ys) - min(ys),
        })
    items = [it for it in items if it["text"]]
    if not items:
        return []

    heights = sorted(it["h"] for it in items)
    tol = max(8.0, heights[len(heights) // 2] * 0.6)

    items.sort(key=lambda it: it["cy"])
    rows: list[list[dict]] = []
    for it in items:
        if rows and abs(it["cy"] - rows[-1][0]["cy"]) <= tol:
            rows[-1].append(it)
        else:
            rows.append([it])

    for row in rows:
        row.sort(key=lambda it: it["cx"])

    # 找表头（含 ≥3 个星期的那一行），拿它的横向位置当作列坐标
    head_idx, day_cols = -1, {}
    for i, row in enumerate(rows[:4]):
        found = {}
        for it in row:
            d = _parse_day(it["text"])
            if d and d not in found:
                found[d] = it["cx"]
        if len(found) >= 3:
            head_idx, day_cols = i, found
            break

    # 同一节课常被 OCR 拆成两行（课程名一行、教室一行），没有节次标签的行并回上一行
    merged: list[list[dict]] = []
    for i, row in enumerate(rows):
        if i == head_idx or i < 2 or not merged:
            merged.append(row)
            continue
        first = row[0]["text"] if row else ""
        if _parse_day(first) or not _parse_period(first):
            merged[-1].extend(row)
            merged[-1].sort(key=lambda it: it["cx"])
        else:
            merged.append(row)
    rows = merged

    if head_idx < 0 or len(day_cols) < 3:
        return [[it["text"] for it in row] for row in rows]

    centers = sorted(day_cols.values())
    if len(centers) >= 2:
        step = (centers[-1] - centers[0]) / (len(centers) - 1)
    else:
        step = 120.0
    tol_x = max(step * 0.55, 40.0)

    table = []
    for row in rows:
        period_txt = ""
        slots = ["" for _ in centers]
        spill: list[str] = []
        for it in row:
            if it["cx"] < centers[0] - tol_x:
                period_txt = it["text"]  # 第一个星期列左侧的都算节次列
                continue
            best, bestd = -1, 1e9
            for k, c in enumerate(centers):
                d = abs(it["cx"] - c)
                if d < bestd:
                    best, bestd = k, d
            if best >= 0 and bestd <= tol_x:
                # 同一格里的第二行（教室 / 老师）并进同一格，避免列错位
                slots[best] = (slots[best] + " " + it["text"]).strip() if slots[best] else it["text"]
            else:
                spill.append(it["text"])
        table.append([period_txt] + slots + spill)
    return table


def _parse_day(text: str) -> int | None:
    low = text.lower()
    for k, v in DAY_MAP.items():
        if k in low:
            return v
    return None


def _parse_period(text: str) -> tuple[int, int] | None:
    """从「1-2节」「第3,4节」「5」里取节次区间。"""
    m = re.search(r"(\d{1,2})\s*[-~－—至到]\s*(\d{1,2})", text)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if 1 <= a <= b <= 12:
            return a, b
    nums = [int(n) for n in re.findall(r"\d{1,2}", text)]
    nums = [n for n in nums if 1 <= n <= 12]
    if len(nums) == 1:
        return nums[0], nums[0]
    if len(nums) >= 2:
        return min(nums[:2]), max(nums[:2])
    return None


def _to_time(a: int, b: int) -> tuple[str, str]:
    return PERIOD_TIME.get(a, ("08:00", "08:45"))[0], PERIOD_TIME.get(b, ("09:40", "09:40"))[1]


def _rule_parse(table: list[list[str]]) -> list[dict]:
    """不依赖模型：找表头定位星期列，再按每一行的节次标签配对。"""
    if len(table) < 2:
        return []

    head_idx, day_cols = -1, {}
    for i, row in enumerate(table[:4]):
        found = {}
        for j, cell in enumerate(row):
            d = _parse_day(cell)
            if d and d not in found:
                found[d] = j
        if len(found) >= 3:
            head_idx, day_cols = i, found
            break
    if head_idx < 0:
        return []

    out = []
    for row in table[head_idx + 1:]:
        if not row:
            continue
        period = _parse_period(row[0])
        if not period:
            continue
        for day, col in day_cols.items():
            if col >= len(row):
                continue
            name = row[col].strip()
            if not name or _parse_day(name):
                continue
            start, end = _to_time(*period)
            out.append({
                "name": name, "day": day, "start": start, "end": end,
                "place": "", "teacher": "",
            })
    return out


_SYSTEM = (
    "你是课表识别助手。用户会给你一张课程表截图里 OCR 出来的文字，按行排列，"
    "同一行用 | 分隔。请还原成课程列表。只输出 JSON 数组，不要解释，格式："
    '[{"name":"课程名","day":1,"start_period":1,"end_period":2,"place":"教室","teacher":"老师"}]'
    "day 用 1-7 表示周一到周日；start_period/end_period 是第几节，整数。"
    "没有的信息留空字符串。忽略表头、节次行、空白。不要编造课程。"
)


def _llm_parse(table: list[list[str]], title: str) -> list[dict] | None:
    try:
        from openai import OpenAI

        from .config import load_settings

        s = load_settings(None)
        if s.backend == "mock" or (s.backend != "ollama" and not s.api_key):
            return None

        text = "\n".join(" | ".join(r) for r in table)[:8000]
        client = OpenAI(api_key=s.api_key or "local", base_url=s.base_url, timeout=40.0)
        resp = client.chat.completions.create(
            model=s.model,
            messages=[
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": f"文件名：{title}\n\nOCR 结果：\n{text}"},
            ],
            temperature=0.1,
            max_tokens=1500,
        )
        raw = (resp.choices[0].message.content or "").strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
        data = json.loads(raw)
        if not isinstance(data, list) or not data:
            return None

        out = []
        for it in data:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or "").strip()
            day = int(it.get("day") or 0)
            a = int(it.get("start_period") or 1)
            b = int(it.get("end_period") or a)
            if not name or not (1 <= day <= 7):
                continue
            if not (1 <= a <= 12) or not (1 <= b <= 12):
                continue
            b = max(a, b)
            start, end = _to_time(a, b)
            out.append({
                "name": name, "day": day, "start": start, "end": end,
                "place": str(it.get("place") or "").strip(),
                "teacher": str(it.get("teacher") or "").strip(),
                "period": f"{a}-{b}",
            })
        return out or None
    except Exception:  # noqa: BLE001 - 没网 / 模型不听话
        return None


def recognize(path: Path, title: str = "课表") -> dict:
    """识别一张课表截图。返回 items 供前端确认后导入。"""
    try:
        table = ocr_table(path)
    except ImportError:
        return {"ok": False, "items": [], "rows": [], "engine": "none",
                "error": "本地没装 OCR 组件（rapidocr-onnxruntime），无法识别图片"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "items": [], "rows": [], "engine": "none",
                "error": f"图片读取失败：{type(exc).__name__}: {exc}"}

    if not table:
        return {"ok": False, "items": [], "rows": [], "engine": "none",
                "error": "图里没识别到文字，换一张清晰点的截图试试"}

    items = _llm_parse(table, title)
    engine = "模型"
    if items is None:
        items = _rule_parse(table)
        engine = "规则"

    return {
        "ok": bool(items),
        "items": items or [],
        "rows": table[:40],
        "engine": engine,
        "error": "" if items else "没能从这张图里还原出课程，可以手动补几条",
    }
