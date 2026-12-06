"""扫描流水线：CLI / HTTP API / Web 共用的唯一实现。

多入口的关键不是"有一个 API"，而是三个入口走**同一条**流水线——
否则演示时会出现"命令行说 3 条违规、网页说 2 条"的尴尬。
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from .rules.engine import Finding, RuleEngine, SubmissionMeta, open_submission, summarize


def scan_zip(zip_path: Path) -> tuple[list[Finding], SubmissionMeta]:
    """解包 + 跑 19 条确定性规则。调用方拿到的是同一份 Finding 列表。"""
    engine = RuleEngine()
    with open_submission(zip_path) as (root, meta):
        return engine.run(root), meta


def stats_of(findings: list[Finding]) -> dict:
    return summarize(findings)


def findings_to_dict(findings: list[Finding]) -> list[dict]:
    """给 API 用的可序列化形式（dataclass + violated 属性）。"""
    out: list[dict] = []
    for f in findings:
        item = asdict(f)
        item["violated"] = f.violated
        out.append(item)
    return out


__all__ = ["scan_zip", "stats_of", "findings_to_dict"]
