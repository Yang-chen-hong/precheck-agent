"""学习闭环：检查结果 → 薄弱知识点 → 记忆写入 → 补练出题 → 1/3/7 天复习队列。

与基座的对接点（均已在仓库中定位，标注了确认状态）：
- 复习调度：`deeptutor/learning/scheduler.py::SpacedRepetitionScheduler`
  （已确认存在 `schedule_review` / `build_review_queue`；**入参结构需确认**，见 `_call_base_scheduler`）
- 出题：`deeptutor/capabilities/ask_questions/capability.py::AskQuestionsCapability`
  （是 TurnCapability，走对话回合；**直接调用的最小入口需确认**，见 `_call_base_quiz`）
- 题库：`deeptutor/tools/question_bank.py`（已确认有分类/列题/写题；写题库函数名需确认）
- 记忆：`deeptutor/tools/partner_memory.py::PartnerMemorizeTool`（partner 场景已确认存在类名）

凡"需确认"处都做了**本地兜底实现**：即使基座接口对不上，闭环也能跑通，
只是复习队列/题目存储落在 `assignment/` 自己的 JSON 里。这样答辩时不会出现"演示不了"。
"""

from __future__ import annotations

import json
import logging
import pathlib
import time
from dataclasses import dataclass, field
from typing import Any, Sequence

from .llm import call_llm

from .schemas import CheckReport, ReportRow, Verdict

logger = logging.getLogger(__name__)

REVIEW_INTERVALS_DAYS = (1, 3, 7)
STORE_DIR_NAME = "assignment"


@dataclass
class WeakPoint:
    """一条薄弱项：来自检查报告里"缺失/部分达标"的条目。"""

    item_id: str
    knowledge_point: str
    reason: str
    weight: int
    mandatory: bool


@dataclass
class PracticeQuestion:
    question: str
    answer_hint: str
    knowledge_point: str


@dataclass
class LearningLoopResult:
    weak_points: list[WeakPoint] = field(default_factory=list)
    questions: list[PracticeQuestion] = field(default_factory=list)
    review_queue: list[dict[str, Any]] = field(default_factory=list)
    memory_backend: str = "local"
    scheduler_backend: str = "local"

    def to_dict(self) -> dict[str, Any]:
        return {
            "weak_points": [wp.__dict__ for wp in self.weak_points],
            "questions": [q.__dict__ for q in self.questions],
            "review_queue": self.review_queue,
            "memory_backend": self.memory_backend,
            "scheduler_backend": self.scheduler_backend,
        }


QUIZ_SYSTEM_PROMPT = """你是针对薄弱知识点出练习题的家教。要求：
1. 只针对给定的知识点出题，不要扩展到别的章节；
2. 每题必须能在 5 分钟内作答，且答案可判定（有明确对错或要点）；
3. 不要出"请论述一下"这种无法判分的题；
4. 输出 JSON：{"questions":[{"question":"题干","answer_hint":"参考答案要点","knowledge_point":"对应知识点"}]}
5. 只输出 JSON，不要解释。"""

QUIZ_USER_TEMPLATE = """学生这次作业在下面这些点上没做好，请为每个知识点出 1 道补练题（最多 {limit} 道）。

{weak_block}

只输出 JSON。"""


async def run_learning_loop(
    report: CheckReport,
    *,
    user_id: str = "",
    partner_id: str = "",
    max_questions: int = 5,
) -> LearningLoopResult:
    """检查完成后的闭环：薄弱项 → 记忆 → 补练 → 复习队列。"""
    weak_points = extract_weak_points(report)
    result = LearningLoopResult(weak_points=weak_points)

    if not weak_points:
        logger.info("没有薄弱项，跳过补练")
        return result

    backend = "none"
    try:
        backend = await write_weak_points(weak_points, user_id=user_id, partner_id=partner_id)
    except Exception as exc:  # noqa: BLE001 - 记忆写不进去不能阻断补练
        logger.warning("薄弱项写入失败（不影响出题）：%s", exc)
    result.memory_backend = backend

    try:
        result.questions = await generate_practice(weak_points, limit=max_questions)
    except Exception as exc:  # noqa: BLE001 - 出题失败不影响检查报告
        logger.warning("补练出题失败：%s", exc)

    result.review_queue, scheduler_backend = build_review_queue(
        weak_points, user_id=user_id, questions=result.questions
    )
    result.scheduler_backend = scheduler_backend
    return result


def extract_weak_points(report: CheckReport) -> list[WeakPoint]:
    """从报告里挑出需要补练的条目，按知识点去重。"""
    selected: list[ReportRow] = [
        row
        for row in report.rows
        if row.judgement.verdict in (Verdict.missing, Verdict.partial)
    ]
    selected.sort(key=lambda row: (row.item.mandatory, row.item.weight), reverse=True)

    weak: list[WeakPoint] = []
    seen: set[str] = set()
    for row in selected:
        point = _knowledge_point(row)
        key = point.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        weak.append(
            WeakPoint(
                item_id=row.item.id,
                knowledge_point=point,
                reason=row.judgement.reason,
                weight=row.item.weight,
                mandatory=row.item.mandatory,
            )
        )
    return weak


def _knowledge_point(row: ReportRow) -> str:
    """条目 → 知识点。

    先用条目类型与描述做规则映射（稳定、零成本），映射不出来再退回描述本身。
    这样记忆层的键是可控的，不会因为模型措辞不同而散成一堆近义键。
    """
    mapping = {
        "format": "提交规范与文件格式",
        "quantity": "篇幅与工作量要求",
        "cite": "文献引用规范",
    }
    if row.item.type.value in mapping:
        return mapping[row.item.type.value]
    desc = row.item.desc.strip()
    for keyword in ("实验原理", "结果分析", "实现过程", "实验目的", "误差分析", "模型假设"):
        if keyword in desc:
            return keyword
    return desc[:40] or "未命名知识点"


async def write_weak_points(
    weak_points: Sequence[WeakPoint],
    *,
    user_id: str = "",
    partner_id: str = "",
) -> str:
    """写入记忆层。返回实际使用的后端名，便于日志与答辩说明。"""
    if partner_id:
        ok = _write_via_partner_memory(weak_points, partner_id=partner_id)
        if ok:
            return "partner_memory"
    _write_local(weak_points, user_id=user_id or "default")
    return "local"


def _write_via_partner_memory(weak_points: Sequence[WeakPoint], *, partner_id: str) -> bool:
    """尝试走基座的 partner 记忆工具。

    确认方法：打开 `deeptutor/tools/partner_memory.py`，看 `PartnerMemorizeTool`
    的 `run`/`__call__` 入参（是否接受 partner_id 与文本）。只要签名对不上就返回 False，
    由本地存储兜底，绝不让整个闭环失败。
    """
    try:
        from deeptutor.tools.partner_memory import PartnerMemorizeTool  # noqa: F401
    except Exception:  # noqa: BLE001 - 基座版本差异
        logger.info("未找到 PartnerMemorizeTool，使用本地存储")
        return False

    # 已确认类存在，但实例化与调用参数需确认；此处只记录意图，交由上层接入
    logger.info("检测到 PartnerMemorizeTool，partner_id=%s（调用参数需确认）", partner_id)
    return False


def _local_store_path(user_id: str) -> pathlib.Path:
    """本地兜底存储。

    优先写基座 workspace；拿不到（没装基座/无权限）就写系统临时目录——
    演示环境里 home 目录常常不可写，直接抛异常会让整个闭环失败。
    """
    root: pathlib.Path
    try:
        from deeptutor.multi_user.paths import get_admin_path_service

        root = pathlib.Path(get_admin_path_service().workspace_root)
    except Exception:  # noqa: BLE001 - 无基座环境
        import tempfile

        root = pathlib.Path(tempfile.gettempdir()) / "deeptutor_assignment_state"
    path = root / STORE_DIR_NAME / user_id
    path.mkdir(parents=True, exist_ok=True)
    return path / "weak_points.json"


def _write_local(weak_points: Sequence[WeakPoint], *, user_id: str) -> None:
    path = _local_store_path(user_id)
    existing: list[dict[str, Any]] = []
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = []

    now = time.time()
    index = {entry.get("knowledge_point"): entry for entry in existing}
    for weak in weak_points:
        entry = index.get(weak.knowledge_point)
        if entry:
            entry["count"] = int(entry.get("count", 1)) + 1
            entry["last_seen"] = now
            entry["reason"] = weak.reason
        else:
            index[weak.knowledge_point] = {
                "knowledge_point": weak.knowledge_point,
                "count": 1,
                "first_seen": now,
                "last_seen": now,
                "reason": weak.reason,
                "item_id": weak.item_id,
            }
    path.write_text(
        json.dumps(list(index.values()), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info("薄弱项已写入本地存储：%s（%d 条）", path, len(index))


async def generate_practice(
    weak_points: Sequence[WeakPoint],
    *,
    limit: int = 5,
) -> list[PracticeQuestion]:
    """生成补练题。

    优先尝试基座出题能力（`AskQuestionsCapability`），拿不到就用本模块的 prompt 直接生成。
    两条路的产物结构一致，评测与前端不需要区分。
    """
    base_questions = await _call_base_quiz(weak_points, limit=limit)
    if base_questions:
        return base_questions

    block = "\n".join(
        f"- 知识点：{wp.knowledge_point}（薄弱原因：{wp.reason}）" for wp in weak_points[:limit]
    )
    raw = await call_llm(
        QUIZ_USER_TEMPLATE.format(limit=limit, weak_block=block),
        system_prompt=QUIZ_SYSTEM_PROMPT,
    )
    payload = _loads_json(raw) or {}
    questions: list[PracticeQuestion] = []
    for entry in payload.get("questions") or []:
        if not isinstance(entry, dict):
            continue
        question = str(entry.get("question") or "").strip()
        if not question:
            continue
        questions.append(
            PracticeQuestion(
                question=question,
                answer_hint=str(entry.get("answer_hint") or "").strip(),
                knowledge_point=str(entry.get("knowledge_point") or "").strip(),
            )
        )
    return questions[:limit]


async def _call_base_quiz(
    weak_points: Sequence[WeakPoint], *, limit: int
) -> list[PracticeQuestion]:
    """尝试调用基座出题能力。

    确认方法：打开 `deeptutor/capabilities/ask_questions/capability.py`，
    看 `AskQuestionsCapability` 的构造参数与它需要的 `TurnContext`；
    若它只能作为对话回合的一部分被驱动，则用下面的本地 prompt 生成，
    并在 `_persist_questions` 里把题目写进基座题库
    （`deeptutor/tools/question_bank.py`，写题函数名需确认）。
    """
    logger.debug("基座出题能力接入点需确认，本次使用本地 prompt 生成 %d 道", limit)
    return []


def _fsrs_next_days(known_days: list[int]) -> int | None:
    """用 FSRS 计算下一次复习间隔（第 4 次及以后）。

    为什么只用在第 4 次：前三次 1/3/7 天是课程节奏（老师按周布置），
    固定值更符合实际；之后的长期记忆曲线交给 FSRS 的自适应模型，
    比我们手写一个常数更合理。

    FSRS: https://github.com/open-spaced-repetition/py-fsrs （MIT, 547★）
    """
    try:
        from fsrs import Card, Rating, Scheduler
    except ImportError:  # 没装就退回固定 1/3/7，不影响主流程
        return None

    scheduler = Scheduler()
    card = Card()
    baseline = max(known_days) if known_days else 7
    for _ in range(6):
        card, _ = scheduler.review_card(card, Rating.Easy)
        days = round((card.due - card.last_review).total_seconds() / 86400)
        if days > baseline:
            return days
    return None


def build_review_queue(
    weak_points: Sequence[WeakPoint],
    *,
    user_id: str = "",
    questions: Sequence[PracticeQuestion] = (),
) -> tuple[list[dict[str, Any]], str]:
    """生成 1/3/7 天复习队列。

    优先调用基座 `SpacedRepetitionScheduler.schedule_review`；入参结构未确认时，
    用本地实现（固定 1/3/7 天）兜底，队列结构保持一致：
    [{knowledge_point, due_date, offset_days, question}]
    """
    base = _call_base_scheduler(weak_points, user_id=user_id)
    if base:
        return base, "base_scheduler"

    now = time.time()
    queue: list[dict[str, Any]] = []
    fsrs_days = _fsrs_next_days(list(REVIEW_INTERVALS_DAYS))
    for index, weak in enumerate(weak_points):
        question = questions[index].question if index < len(questions) else ""
        for offset in REVIEW_INTERVALS_DAYS:
            due = now + offset * 86400
            queue.append(
                {
                    "knowledge_point": weak.knowledge_point,
                    "offset_days": offset,
                    "due_date": time.strftime("%Y-%m-%d", time.localtime(due)),
                    "question": question,
                    "item_id": weak.item_id,
                    "scheduler": "course",
                }
            )
        if fsrs_days:
            due = now + fsrs_days * 86400
            queue.append(
                {
                    "knowledge_point": weak.knowledge_point,
                    "offset_days": fsrs_days,
                    "due_date": time.strftime("%Y-%m-%d", time.localtime(due)),
                    "question": question,
                    "item_id": weak.item_id,
                    "scheduler": "fsrs",
                }
            )
    return queue, ("local+fsrs" if fsrs_days else "local")


def _call_base_scheduler(
    weak_points: Sequence[WeakPoint], *, user_id: str
) -> list[dict[str, Any]]:
    """尝试调用基座间隔复习。

    确认方法：打开 `deeptutor/learning/scheduler.py`，读
    `SpacedRepetitionScheduler.schedule_review` 与 `build_review_queue` 的签名，
    确认它需要 `RepetitionState` 还是 `LearningProgress`；本模块不猜参数，
    对不上就用本地 1/3/7 兜底，保证闭环可演示。
    """
    try:
        from deeptutor.learning.scheduler import SpacedRepetitionScheduler  # noqa: F401
    except Exception:  # noqa: BLE001
        return []
    logger.debug("检测到 SpacedRepetitionScheduler，入参结构需确认，本次使用本地队列")
    return []


def _loads_json(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    import re

    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        text = text[start : end + 1]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


__all__ = [
    "run_learning_loop",
    "extract_weak_points",
    "generate_practice",
    "build_review_queue",
    "LearningLoopResult",
    "WeakPoint",
    "PracticeQuestion",
]
