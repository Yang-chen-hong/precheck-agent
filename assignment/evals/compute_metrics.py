"""指标计算：对一次检查结果算 4 个指标，并支持两次运行对比。

用法：
    # 单次运行
    python evals/compute_metrics.py --runs run_baseline.json

    # 两次对比（改进前 / 改进后）
    python evals/compute_metrics.py --baseline run_baseline.json --improved run_improved.json

输入 `run_*.json` 的结构与 `CheckResult.to_dict()` 一致：
    {"assignment_id": "...", "rows": [{item_id, source_quote, desc, verdict, evidence_quote, mandatory, ...}]}

输出：
    evals/out/metrics.json
    evals/out/metrics_table.md   （可直接贴进报告）
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Iterable

ROOT = pathlib.Path(__file__).resolve().parent
OUT_DIR = ROOT / "out"
VERDICTS = ("达标", "部分达标", "缺失", "不适用")


@dataclass
class CaseMetrics:
    case_id: str
    gold_total: int = 0
    predicted_total: int = 0
    matched: int = 0
    correct_verdict: int = 0
    mandatory_total: int = 0
    mandatory_missed: int = 0
    quotes_total: int = 0
    quotes_fabricated: int = 0
    details: list[dict[str, Any]] = field(default_factory=list)

    @property
    def recall(self) -> float:
        return self.matched / self.gold_total if self.gold_total else 0.0

    @property
    def miss_mandatory(self) -> float:
        return self.mandatory_missed / self.mandatory_total if self.mandatory_total else 0.0

    @property
    def agreement(self) -> float:
        return self.correct_verdict / self.matched if self.matched else 0.0

    @property
    def hallucination(self) -> float:
        return self.quotes_fabricated / self.quotes_total if self.quotes_total else 0.0


def normalize(text: str) -> str:
    """归一化：全半角统一、去空白与中文引号书名号（要求原文与 gold key 的写法常不一致）。"""
    lowered = (text or "").lower()
    pairs = (
        ("，", ","), ("。", "."), ("：", ":"), ("（", "("), ("）", ")"),
        ("「", ""), ("」", ""), ("《", ""), ("》", ""), ('"', ""), ("'", ""),
    )
    for src, dst in pairs:
        lowered = lowered.replace(src, dst)
    return re.sub(r"\s+", "", lowered)


def match_gold(predicted: list[dict], gold: list[dict]) -> dict[str, dict]:
    """为每条 gold 找最匹配的预测条目，返回 {gold_id: pred_row}。

    允许多条 gold 共用一个预测条目：抽取器倾向把"须含 A、B、C、D 四节"合成一条，
    而 gold 会拆成四条。一条预测覆盖四条要求是合理的，不该算成漏检。
    """
    mapping: dict[str, dict] = {}

    for item in gold:
        best_row: dict | None = None
        best_score = 0.0
        for pred in predicted:
            score = _similarity(item, pred)
            if score > best_score:
                best_row, best_score = pred, score
        if best_row is not None and best_score >= 0.42:
            mapping[item["item_id"]] = best_row

    return mapping


def _similarity(gold_item: dict, pred: dict) -> float:
    """gold 与预测的相似度：先看关键词是否命中条目要点，再用 Dice 兜底。

    Dice 只拿 desc（条目要点）比，不把 source_quote 拼进来：
    复合要求拆成要素后，同一句原文会挂在多条要素上，拼进去会稀释词重叠度，
    让本该匹配上的要素掉到门槛以下（工具缺陷，不是模型退步）。
    source_quote 只作为弱信号兜底，权重 0.85，不会压过 desc 的命中。
    """
    key = normalize(gold_item.get("key", ""))
    desc = normalize(pred.get("desc", ""))
    quote = normalize(pred.get("source_quote", ""))

    tokens = [normalize(t) for t in re.split(r"[、,，/]", gold_item.get("key", "")) if len(t) >= 2]
    if any(token and desc and token in desc for token in tokens):
        return 1.0

    return max(_dice(desc, key), 0.85 * _dice(quote, key))


def _bigrams(text: str) -> set[str]:
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _dice(left: str, right: str) -> float:
    """Dice 系数：2|A∩B| / (|A|+|B|)。用于衡量两段中文的用词重叠。"""
    a, b = _bigrams(left), _bigrams(right)
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


def evaluate(case_dir: pathlib.Path, run: dict) -> CaseMetrics:
    case_id = case_dir.name
    gold = json.loads((case_dir / "gold.json").read_text(encoding="utf-8"))
    submission = (case_dir / "submission.md").read_text(encoding="utf-8")
    # 与 pipeline 保持一致：系统看到的是「文件信息行 + 正文」，
    # 引文校验必须用同一份上下文，否则文件信息行里的引文会被误判为幻觉。
    submission_name = gold.get("submission_name", "submission.md")
    chars = len(re.sub(r"\s+", "", submission))
    context = f"【提交文件信息】文件名：{submission_name}；正文约 {chars} 字\n\n{submission}"
    normalized_submission = normalize(context)

    predicted = run.get("rows") or []
    metrics = CaseMetrics(case_id=case_id, gold_total=len(gold["items"]), predicted_total=len(predicted))

    mapping = match_gold(predicted, gold["items"])  # gold_id -> 预测条目
    metrics.matched = len(mapping)

    for gold_item in gold["items"]:
        pred = mapping.get(gold_item["item_id"])
        if pred is None:
            continue
        if pred.get("verdict") == gold_item["verdict"]:
            metrics.correct_verdict += 1
        else:
            metrics.details.append(
                {
                    "item_id": gold_item["item_id"],
                    "gold": gold_item["verdict"],
                    "pred": pred.get("verdict"),
                    "desc": gold_item.get("key", "")[:40],
                }
            )

    # 幻觉：给出的引文在稿件里找不到（只看预测条目，与匹配无关）
    for pred in predicted:
        quote = normalize(pred.get("evidence_quote", ""))
        if quote:
            metrics.quotes_total += 1
            if quote not in normalized_submission:
                metrics.quotes_fabricated += 1

    for gold_item in gold["items"]:
        if not gold_item.get("mandatory"):
            continue
        metrics.mandatory_total += 1
        if gold_item["verdict"] != "缺失":
            continue
        pred = mapping.get(gold_item["item_id"])
        # 真值说缺失，系统却没判缺失（漏检或判成部分达标）→ 记一次硬性漏检
        if pred is None or pred.get("verdict") != "缺失":
            metrics.mandatory_missed += 1

    return metrics


def cohen_kappa(pairs: Iterable[tuple[str, str]], labels: tuple[str, ...] = VERDICTS) -> float:
    """Cohen's kappa：κ = (po - pe) / (1 - pe)。pairs 为 (gold, pred)。"""
    pairs = list(pairs)
    if not pairs:
        return 0.0
    total = len(pairs)
    observed = sum(1 for gold, pred in pairs if gold == pred) / total
    expected = 0.0
    for label in labels:
        gold_rate = sum(1 for gold, _ in pairs if gold == label) / total
        pred_rate = sum(1 for _, pred in pairs if pred == label) / total
        expected += gold_rate * pred_rate
    if expected >= 1.0:
        return 1.0
    return (observed - expected) / (1 - expected)


def aggregate(results: list[CaseMetrics], kappa: float) -> dict[str, float]:
    gold_total = sum(r.gold_total for r in results)
    matched = sum(r.matched for r in results)
    mand_total = sum(r.mandatory_total for r in results)
    mand_missed = sum(r.mandatory_missed for r in results)
    corrected = sum(r.correct_verdict for r in results)
    quotes = sum(r.quotes_total for r in results)
    fake = sum(r.quotes_fabricated for r in results)
    return {
        "cases": len(results),
        "recall": matched / gold_total if gold_total else 0.0,
        "miss_mandatory": mand_missed / mand_total if mand_total else 0.0,
        "agreement": corrected / matched if matched else 0.0,
        "kappa": kappa,
        "hallucination": fake / quotes if quotes else 0.0,
        "quotes": quotes,
        "gold_total": gold_total,
    }


def load_runs(spec: str) -> list[tuple[pathlib.Path, dict]]:
    """一个 spec 可以是一个 json 文件，也可以是「case 目录 => run.json 的列表」。"""
    path = pathlib.Path(spec)
    if path.is_dir():
        return [(path, json.loads(item.read_text(encoding="utf-8"))) for item in sorted(path.glob("*.json"))]
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [(pathlib.Path(entry["case_id"]), entry) for entry in data]
    return [(path, data)]


def evaluate_all(spec: str) -> tuple[dict[str, float], list[CaseMetrics], list[tuple[str, str]]]:
    results: list[CaseMetrics] = []
    verdict_pairs: list[tuple[str, str]] = []

    for path, run in load_runs(spec):
        case_dir = path if path.is_dir() else _resolve_case_dir(run.get("case_id", ""))
        if case_dir is None or not (case_dir / "gold.json").exists():
            print(f"跳过 {run.get('case_id')}（找不到 gold.json）", file=sys.stderr)
            continue
        metrics = evaluate(case_dir, run)
        results.append(metrics)
        gold = json.loads((case_dir / "gold.json").read_text(encoding="utf-8"))
        mapping = match_gold(run.get("rows") or [], gold["items"])  # gold_id -> pred
        for gold_item in gold["items"]:
            pred = mapping.get(gold_item["item_id"])
            if pred:
                verdict_pairs.append((gold_item["verdict"], pred.get("verdict", "")))

    return aggregate(results, cohen_kappa(verdict_pairs)), results, verdict_pairs


def markdown_table(rows: list[dict[str, Any]]) -> str:
    header = "| run | cases | Recall | Miss_mandatory | Agreement | kappa | Hallucination |"
    sep = "|---|---|---|---|---|---|---|"
    lines = [header, sep]
    for row in rows:
        lines.append(
            f"| {row['run']} | {row['cases']} | {row['recall']:.1%} | {row['miss_mandatory']:.1%} "
            f"| {row['agreement']:.1%} | {row['kappa']:.3f} | {row['hallucination']:.1%} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="计算作业检查的四个指标")
    parser.add_argument("--runs", action="append", help="一次运行（目录或 json）；可重复给多个做横向对比")
    parser.add_argument("--baseline", help="改进前运行")
    parser.add_argument("--improved", help="改进后运行")
    args = parser.parse_args()

    if not args.runs and not (args.baseline and args.improved):
        parser.error("需要 --runs，或同时给 --baseline 与 --improved")

    rows: list[dict[str, Any]] = []
    details: dict[str, Any] = {}

    for spec in args.runs or []:
        agg, results, _pairs = evaluate_all(spec)
        rows.append({"run": pathlib.Path(spec).stem, **agg})
        details[pathlib.Path(spec).stem] = [
            {
                "case_id": r.case_id,
                "recall": r.recall,
                "agreement": r.agreement,
                "hallucination": r.hallucination,
                "mismatches": r.details,
            }
            for r in results
        ]

    if args.baseline and args.improved:
        for label, spec in (("baseline", args.baseline), ("improved", args.improved)):
            agg, results, _pairs = evaluate_all(spec)
            rows.append({"run": label, **agg})
            details[label] = [
                {
                    "case_id": r.case_id,
                    "recall": r.recall,
                    "agreement": r.agreement,
                    "hallucination": r.hallucination,
                    "mismatches": r.details,
                }
                for r in results
            ]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "metrics.json").write_text(
        json.dumps({"summary": rows, "per_case": details}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    table = markdown_table(rows)
    (OUT_DIR / "metrics_table.md").write_text(table + "\n", encoding="utf-8")
    print(table)
    print(f"\n已写入 {OUT_DIR / 'metrics.json'} 与 {OUT_DIR / 'metrics_table.md'}")
    return 0


DATA_DIR = ROOT / "data"
DATA_DIR_REAL = ROOT / "data_real"


def _resolve_case_dir(case_id: str) -> pathlib.Path | None:
    """在 evals/data 与 evals/data_real 里找 case 目录。"""
    for root in (DATA_DIR, DATA_DIR_REAL):
        candidate = root / case_id
        if candidate.is_dir():
            return candidate
    return None

if __name__ == "__main__":
    raise SystemExit(main())
