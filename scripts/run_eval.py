"""评测运行器：跑一批 case，产出 compute_metrics 能直接读的 run_*.json。

用法（在项目根目录）：
    C:\\keyan\\python.exe scripts\\run_eval.py --mode pipeline --out assignment\\evals\\out\\run_pipeline.json
    C:\\keyan\\python.exe scripts\\run_eval.py --mode pipeline-noverify --out assignment\\evals\\out\\run_noverify.json
    C:\\keyan\\python.exe scripts\\run_eval.py --mode baseline --out assignment\\evals\\out\\run_baseline.json

模式（答辩会问"你的增益从哪来"，这四个对照就是答案）：
    baseline           单段 prompt，一次调用直接判 —— 对照组
    baseline-evidence  单段 prompt，但要求给出原文证据 —— 隔离"多要求一步"的影响
    pipeline           两段式（定位 → 判定）+ 置信度校准 + 证据验证 Agent —— 当前系统
    pipeline-noverify  两段式但不做交叉验证 —— 隔离验证 Agent 单独的增益

跑完用 compute_metrics 对比：
    C:\\keyan\\python.exe assignment\\evals\\compute_metrics.py ^
        --baseline assignment\\evals\\out\\run_baseline.json ^
        --improved assignment\\evals\\out\\run_pipeline.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys
import time
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from precheck.assignment.baseline import run_baseline  # noqa: E402
from precheck.assignment.pipeline import run_check  # noqa: E402
from precheck.assignment.schemas import CheckReport  # noqa: E402

DEFAULT_DATA = ROOT / "assignment" / "evals" / "data_real"


def _rows_of(report: CheckReport) -> list[dict[str, Any]]:
    """把 CheckReport 摊平成 compute_metrics 认识的 rows（与 CheckResult.to_dict 同构）。"""
    return [
        {
            "item_id": row.item.id,
            "desc": row.item.desc,
            "type": row.item.type.value,
            "weight": row.item.weight,
            "mandatory": row.item.mandatory,
            "source_quote": row.item.source_quote,
            "coverage": row.evidence.coverage.value,
            "evidence_quote": row.evidence.evidence_quote,
            "evidence_location": row.evidence.evidence_location,
            "document": row.evidence.document,
            "page": row.evidence.page,
            "section": row.evidence.section,
            "start_offset": row.evidence.start_offset,
            "end_offset": row.evidence.end_offset,
            "verdict": row.judgement.verdict.value,
            "reason": row.judgement.reason,
            "fix_suggestion": row.judgement.fix_suggestion,
            "confidence": row.judgement.confidence,
            "needs_review": row.judgement.needs_review,
            "review_reason": row.judgement.review_reason,
            "source": row.judgement.source,
            "verification": row.judgement.verification,
            "verification_note": row.judgement.verification_note,
        }
        for row in report.rows
    ]


def _disable_verifier() -> None:
    """把验证 Agent 换成就地放行，用来量化它单独的贡献。"""

    from precheck.assignment import verifier

    async def _passthrough(triples, **_kwargs):
        return {item.id: judgement for item, _evidence, judgement in triples}

    verifier.verify_judgements = _passthrough  # type: ignore[assignment]


async def _run_case(case_dir: pathlib.Path, mode: str) -> dict[str, Any]:
    requirement = (case_dir / "requirement.md").read_text(encoding="utf-8")
    submission = (case_dir / "submission.md").read_text(encoding="utf-8")
    gold = json.loads((case_dir / "gold.json").read_text(encoding="utf-8"))
    name = gold.get("submission_name") or "submission.md"
    started = time.time()

    if mode.startswith("baseline"):
        report, dropped = await run_baseline(
            requirement,
            submission,
            submission_name=name,
            assignment_id=case_dir.name,
            with_evidence=(mode == "baseline-evidence"),
        )
        rows = _rows_of(report)
        extra = {"dropped": len(dropped)}
    else:
        result = await run_check(
            requirement,
            submission,
            submission_name=name,
            assignment_id=case_dir.name,
        )
        rows = _rows_of(result.report)
        extra = {
            "dropped": len(result.dropped_items),
            "flagged": sum(1 for r in rows if r["verification"] == "flagged"),
            "avg_confidence": round(
                sum(r["confidence"] for r in rows) / len(rows), 3
            ) if rows else 0.0,
        }

    return {
        "case_id": case_dir.name,
        "mode": mode,
        "major": gold.get("major", ""),
        "elapsed": round(time.time() - started, 1),
        "rows": rows,
        **extra,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="跑评测，产出 run_*.json")
    ap.add_argument("--mode", default="pipeline",
                    choices=["pipeline", "pipeline-noverify", "baseline", "baseline-evidence"])
    ap.add_argument("--data", default=str(DEFAULT_DATA), help="case 根目录（含 requirement/submission/gold）")
    ap.add_argument("--out", required=True, help="输出 run_*.json（compute_metrics 的输入）")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 个 case（0 = 全部）")
    ap.add_argument("--only", default="", help="只跑指定 case，逗号分隔")
    ap.add_argument("--resume", action="store_true", help="沿用已有 out 文件，跳过跑完的 case")
    args = ap.parse_args()

    data_dir = pathlib.Path(args.data)
    cases = sorted(p for p in data_dir.iterdir() if (p / "gold.json").exists())
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        cases = [c for c in cases if c.name in wanted]
    if args.limit:
        cases = cases[: args.limit]

    out_path = pathlib.Path(args.out)
    done: dict[str, dict[str, Any]] = {}
    if args.resume and out_path.exists():
        for entry in json.loads(out_path.read_text(encoding="utf-8")):
            done[entry["case_id"]] = entry
        print(f"续跑：已有 {len(done)} 份结果")

    if args.mode == "pipeline-noverify":
        _disable_verifier()

    results = list(done.values())
    errors = 0
    for index, case in enumerate(cases, start=1):
        if case.name in done:
            continue
        print(f"[{index}/{len(cases)}] {case.name} …", flush=True)
        try:
            entry = asyncio.run(_run_case(case, args.mode))
        except Exception as exc:  # noqa: BLE001 - 单份失败不该毁掉整轮评测
            errors += 1
            entry = {"case_id": case.name, "mode": args.mode, "rows": [], "error": f"{type(exc).__name__}: {exc}"}
            print(f"    ✗ {entry['error'][:120]}", flush=True)
        else:
            print(
                f"    ✓ {len(entry['rows'])} 条 · {entry['elapsed']}s"
                + (f" · 存疑 {entry.get('flagged')}" if entry.get("flagged") else ""),
                flush=True,
            )
        results.append(entry)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    ok = [r for r in results if r.get("rows")]
    rows_total = sum(len(r["rows"]) for r in ok)
    flagged = sum(r.get("flagged", 0) for r in ok)
    print(
        f"\n完成：{len(ok)} 份 / 共 {len(cases)} 份，条目 {rows_total} 条，"
        f"存疑 {flagged} 条，失败 {errors} 份 → {out_path}"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
