"""班级作业相似度互查：基于 datasketch 的 MinHash-LSH（开源库，MIT）。

为什么用字符 n-gram 而不是分词：
- 中文不需要依赖分词器，对改写、调换段落顺序比较稳；
- 5-gram 集合的 Jaccard 相似度，经 MinHash-LSH 近似后能在 O(n²)→近似 O(n) 内找出候选对；
- 对候选对再算一遍精确 Jaccard，报告里给的是准确值。

用法：
    from .similarity import find_similar
    res = find_similar({"张三": "...", "李四": "..."}, threshold=0.6)
"""

from __future__ import annotations

import re
from typing import Any

try:  # 开源实现：https://github.com/ekzhu/datasketch
    from datasketch import MinHash, MinHashLSH
except ImportError:  # pragma: no cover - 没装时退回纯计算（n 小时可用）
    MinHash = None  # type: ignore[assignment]
    MinHashLSH = None  # type: ignore[assignment]

__all__ = ["find_similar", "render_similarity_md", "shingles"]

_CLEAN = re.compile(r"[\s\W_]+", re.UNICODE)


def _clean(text: str) -> str:
    """去空白、标点、符号，统一小写。"""
    return _CLEAN.sub("", (text or "").lower())


def shingles(text: str, k: int = 5) -> set[str]:
    cleaned = _clean(text)
    if not cleaned:
        return set()
    if len(cleaned) <= k:
        return {cleaned}
    return {cleaned[i : i + k] for i in range(len(cleaned) - k + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def find_similar(
    texts: dict[str, str],
    *,
    threshold: float = 0.6,
    k: int = 5,
    num_perm: int = 128,
) -> dict[str, Any]:
    """找出相似度超过阈值的作业对。

    Args:
        texts: {学生/文件名: 正文}。
        threshold: Jaccard 相似度阈值（0~1）。
        k: 字符 n-gram 长度。
        num_perm: MinHash 置换数。

    Returns:
        {
          "threshold": 0.6, "engine": "datasketch MinHash-LSH",
          "pairs": [{"a": "...", "b": "...", "similarity": 0.82}],
          "max_by_student": [{"name": "...", "max": 0.82, "with": "..."}],
          "note": "字符 5-gram 的 Jaccard 相似度"
        }
    """
    sets = {name: shingles(text, k) for name, text in texts.items()}
    names = list(sets)

    pairs: list[dict[str, Any]] = []
    engine = "纯 Python Jaccard"
    if MinHash is not None and MinHashLSH is not None and len(names) > 1:
        engine = "datasketch MinHash-LSH"
        lsh = MinHashLSH(threshold=threshold, num_perm=num_perm)
        minhashes = {}
        for name in names:
            mh = MinHash(num_perm=num_perm)
            for sh in sets[name]:
                mh.update(sh.encode("utf-8"))
            minhashes[name] = mh
            lsh.insert(name, mh)
        seen: set[tuple[str, str]] = set()
        for name in names:
            for other in lsh.query(minhashes[name]):
                if other == name:
                    continue
                key = tuple(sorted((name, other)))
                if key in seen:
                    continue
                seen.add(key)
                score = round(_jaccard(sets[name], sets[other]), 3)
                if score >= threshold:
                    pairs.append({"a": key[0], "b": key[1], "similarity": score})
    else:
        # 小规模退化：直接两两比较
        for i, name in enumerate(names):
            for other in names[i + 1 :]:
                score = round(_jaccard(sets[name], sets[other]), 3)
                if score >= threshold:
                    pairs.append({"a": name, "b": other, "similarity": score})

    pairs.sort(key=lambda p: p["similarity"], reverse=True)

    best: dict[str, dict[str, Any]] = {}
    for pair in pairs:
        for me, peer in ((pair["a"], pair["b"]), (pair["b"], pair["a"])):
            if me not in best or pair["similarity"] > best[me]["max"]:
                best[me] = {"name": me, "max": pair["similarity"], "with": peer}
    max_by_student = sorted(best.values(), key=lambda x: x["max"], reverse=True)

    return {
        "threshold": threshold,
        "engine": engine,
        "pairs": pairs,
        "max_by_student": max_by_student,
        "note": f"字符 {k}-gram 的 Jaccard 相似度；阈值 {threshold}",
    }


def render_similarity_md(result: dict[str, Any]) -> str:
    """把相似度结果渲染成 Markdown 段落（追加在班级报告后）。"""
    pairs = result.get("pairs") or []
    lines = [
        "## 五、班级内相似度互查",
        "",
        f"> {result.get('note', '')}｜引擎：{result.get('engine', '')}",
        "",
    ]
    if not pairs:
        lines.append("- 没有发现相似度超过阈值的作业对。")
        return "\n".join(lines)
    lines += [
        "| 学生 A | 学生 B | 相似度 | 判定 |",
        "|---|---|---|---|",
    ]
    for p in pairs[:20]:
        score = p["similarity"]
        flag = "高度相似，建议人工复核" if score >= 0.8 else "较相似，可抽查"
        lines.append(f"| {p['a']} | {p['b']} | {score:.2f} | {flag} |")
    lines += [
        "",
        "> 说明：基于字符 n-gram 的统计相似度，只作为**线索**——同一份模板/同一道题容易相似，",
        "> 不能直接当作抄袭结论；请老师结合原文复核。",
    ]
    return "\n".join(lines)
