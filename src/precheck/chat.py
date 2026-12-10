"""对话层：把「一次预检的结果」变成可以追问的助手。

设计取舍（答辩会问）：
- 规则类问题走**确定性检索**：答案直接来自 checklist 的 plain / fix 字段，
  零成本、零幻觉、每次都一样，答辩时同一句话问三遍结果不变。
- 只有「开放问题」才交给 LLM，并且只把本次检查的事实塞进 prompt，
  不让模型自由发挥。
- LLM 不可用（没配 key / 断网）时自动降级为检索兜底，页面不会报错。

对外只有一个入口：answer(session, question) -> dict
"""
from __future__ import annotations

import re

# ---------- 会话 ----------

def build_session(
    findings: list[dict],
    stats: dict,
    ran_llm: bool,
    zip_name: str,
    route_note: str = "",
) -> dict:
    """把一次检查的结果整理成可追问的会话状态。"""
    return {
        "findings": findings,
        "stats": stats,
        "ran_llm": ran_llm,
        "zip_name": zip_name,
        "route_note": route_note,
    }


SEVERITY_LABEL = {
    "critical": "必须改",
    "warning": "需要改",
    "suggestion": "可选",
    "semantic": "内容检查",
}

_CHIPS_DEFAULT = ["先改哪个？", "有哪些规则？", "README 怎么写？", "我能交了吗？"]


def _answer_core(session: dict, question: str) -> dict:
    """回答一个追问。返回 {text, code, chips, source}。"""
    q = (question or "").strip()
    if not q:
        return _reply("你想问什么？可以点下面的快捷问题。", chips=_CHIPS_DEFAULT)

    low = q.lower()

    # 0) wrapper 已经把会话切到历史包：这里的上一份/刚才那份就是这一份
    if any(k in q for k in ("上一份", "上一个", "前一份", "前一个", "刚才那份", "刚才那个")):
        if any(k in q for k in ("问题", "哪里", "什么毛病", "错")):
            return _priority(session)
        return _verdict(session)

    # 0.5) 对比多份包
    if len(session.get("packages") or []) > 1 and any(
        k in q for k in ("哪份", "哪个", "对比", "比较", "谁的问题", "问题少", "问题多")
    ):
        return _compare(session)

    # 1) 点名某条规则（R02 / r2 / 第 2 条）
    hit = _match_rule(session, q)
    if hit:
        return _rule_card(session, hit)

    # 2) 优先级 / 从哪开始
    if any(k in q for k in ("先改", "优先", "顺序", "从哪", "最重要", "紧急", "先做")):
        return _priority(session)

    # 3) 规则总览
    if any(k in q for k in ("有哪些规则", "都查什么", "检查什么", "规则列表", "所有规则", "查了哪些")):
        return _rule_overview(session)

    # 4) 结论 / 能不能交
    if any(k in q for k in ("能过", "能交", "几分", "多少分", "结果怎样", "通过吗", "要不要交", "能交了吗")):
        return _verdict(session)

    # 5) 写作模板
    if "readme" in low:
        return _readme_template(session)
    if "requirements" in low or "依赖" in q:
        return _requirements_template()
    if any(k in q for k in ("入口", "main", "__main__")):
        return _entry_template()

    # 6) 报告章节
    if any(k in q for k in ("实验目的", "实验原理", "实现过程", "结果分析", "章节", "报告怎么写", "正文")):
        return _report_guide(session)

    # 7) 开放问题 → LLM，失败则兜底
    text = _llm_answer(session, q)
    if text:
        return _reply(text, chips=_CHIPS_DEFAULT, source="模型")
    return _reply(
        "这个问题我暂时回答不了。不过你可以问我：某条规则是什么意思、先改哪个、"
        "README 或报告该怎么写。",
        chips=_CHIPS_DEFAULT,
        source="兜底",
    )


# ---------- 各类回答 ----------

def _pick_history(session: dict, q: str) -> int | None:
    """判断问题是不是在问"之前上传过的某一份"。返回下标或 None。"""
    pkgs = session.get("packages") or []
    if len(pkgs) < 2:
        return None
    low = q.lower()
    cur = session.get("current", len(pkgs) - 1)

    for i, pkg in enumerate(pkgs):
        name = (pkg.get("zip_name") or "").lower()
        stem = name.rsplit(".", 1)[0]
        if (stem and stem in low) or (name and name in low):
            return i

    if any(k in q for k in ("上一个", "上一份", "前一个", "前一份", "前面那", "刚才那", "刚才上传")):
        return cur - 1 if cur > 0 else None
    if any(k in q for k in ("第一个", "第一份", "最开始", "最早")):
        return 0
    if any(k in q for k in ("第二个", "第二份")):
        return 1 if len(pkgs) > 1 else None
    return None


def _names(session: dict) -> str:
    names = [p.get("zip_name") for p in (session.get("packages") or []) if p.get("zip_name")]
    return "、".join(names) if names else session.get("zip_name", "当前这一份")


def answer(session: dict, question: str) -> dict:
    """回答追问。如果问的是"之前那份包"，先切到那份的上下文再回答。"""
    q = (question or "").strip()
    low = q.lower()
    pkgs = session.get("packages") or []

    # 问了一个不在本次对话里的文件 → 直说，别拿当前包硬答
    if ".zip" in low:
        known = [(p.get("zip_name") or "").lower() for p in pkgs]
        known.append((session.get("zip_name") or "").lower())
        if not any(n and n in low for n in known):
            return _reply(
                f"这次对话里没有你说的那份包。我检查过的是：{_names(session)}。",
                chips=["先改哪个？", "有哪些规则？"],
            )

    idx = _pick_history(session, q)
    prefix = ""
    if idx is not None and pkgs:
        pkg = pkgs[idx]
        if pkg.get("zip_name") != session.get("zip_name"):
            session = {
                **session,
                **{k: pkg.get(k) for k in ("findings", "stats", "ran_llm", "zip_name", "route_note")},
            }
            prefix = f"（按你说的「{pkg.get('zip_name')}」回答）\n\n"

    res = _answer_core(session, q)
    if prefix:
        res["text"] = prefix + res["text"]
    return res


def _compare(session: dict) -> dict:
    """对比本次对话里检查过的多份包。"""
    pkgs = session.get("packages") or []
    rows = []
    for p in pkgs:
        bad = [f for f in (p.get("findings") or []) if f.get("violated")]
        crit = [f for f in bad if f.get("severity") == "critical"]
        rows.append((p.get("zip_name", "?"), len(bad), len(crit)))
    if not rows:
        return _reply("这次对话里还没有检查过包。")

    lines = ["这次对话里检查过的包："]
    for name, n, c in rows:
        lines.append(f"· {name}：未通过 {n} 条（必须改 {c} 条）")
    best = min(rows, key=lambda r: (r[2], r[1]))
    worst = max(rows, key=lambda r: (r[2], r[1]))
    if best[0] != worst[0]:
        lines.append(f"\n问题最少的是 {best[0]}（必须改 {best[2]} 条、共 {best[1]} 条）；最多的是 {worst[0]}。")
    return _reply("\n".join(lines), chips=["先改哪个？", "我能交了吗？"])


def _reply(text: str, code: str | None = None, chips: list[str] | None = None, source: str = "检索") -> dict:
    return {"text": text, "code": code, "chips": chips or [], "source": source}


def _violated(session: dict) -> list[dict]:
    return [f for f in session.get("findings", []) if f.get("violated")]


def _match_rule(session: dict, q: str) -> dict | None:
    m = re.search(r"\bR\s*(\d{1,2})\b", q, re.IGNORECASE)
    rid = f"R{int(m.group(1)):02d}" if m else None
    if not rid:
        m2 = re.search(r"第\s*(\d{1,2})\s*条", q)
        rid = f"R{int(m2.group(1)):02d}" if m2 else None
    if not rid:
        return None
    for f in session.get("findings", []):
        if f.get("rule_id") == rid:
            return f
    return None


def _rule_card(session: dict, f: dict) -> dict:
    rid = f.get("rule_id", "")
    sev = SEVERITY_LABEL.get(f.get("severity", ""), f.get("severity", ""))
    title = f.get("plain") or f.get("desc") or ""
    lines = [f"「{rid} · {sev}」{title}"]

    if f.get("violated"):
        ev = (f.get("evidence") or "").strip()
        if ev:
            lines.append(f"问题在哪：{ev}")
        fix = (f.get("fix") or "").strip()
        if fix:
            lines.append(f"怎么改：{fix}")
    else:
        lines.append("这条你已经过了，不用管。")

    chips = ["先改哪个？"]
    if "README" in title.upper():
        chips.insert(0, "README 怎么写？")
    return _reply("\n".join(lines), chips=chips)


def _priority(session: dict) -> dict:
    bad = _violated(session)
    if not bad:
        return _reply("这次检查没有发现必须处理的问题，可以直接交。", chips=["有哪些规则？"])

    order = {"critical": 0, "warning": 1, "semantic": 2, "suggestion": 3}
    ranked = sorted(bad, key=lambda f: order.get(f.get("severity", ""), 9))

    lines = ["按「改了最划算」排序，建议这个顺序："]
    for i, f in enumerate(ranked[:5], 1):
        sev = SEVERITY_LABEL.get(f.get("severity", ""), f.get("severity", ""))
        lines.append(f"{i}. {f.get('rule_id')}（{sev}）{f.get('plain') or f.get('desc')}")

    must = [f for f in bad if f.get("severity") == "critical"]
    if must:
        lines.append(f"前 {len(must)} 条是「必须改」，不改会被退回；后面的会扣分。")
    else:
        lines.append("没有「必须改」的条目，剩下的是扣分项。")
    return _reply("\n".join(lines), chips=["我能交了吗？", "有哪些规则？"])


def _rule_overview(session: dict) -> dict:
    fs = session.get("findings", [])
    if not fs:
        return _reply("还没有检查记录，先把提交包传上来我才能告诉你。")

    groups: dict[str, list[str]] = {}
    for f in fs:
        sev = SEVERITY_LABEL.get(f.get("severity", ""), f.get("severity", ""))
        groups.setdefault(sev, []).append(f.get("rule_id", ""))

    lines = [f"我这次一共检查了 {len(fs)} 条要求，按轻重分组："]
    for sev in ("必须改", "需要改", "内容检查", "可选"):
        if sev in groups:
            lines.append(f"· {sev} {len(groups[sev])} 条：{'、'.join(groups[sev])}")

    lines.append("想看某一条具体查什么，直接问「R02 是什么」。")
    if not session.get("ran_llm"):
        lines.append("注意：报告内容是否写全（实验目的/原理/过程/结果）这 4 条还没检查。")
    return _reply("\n".join(lines), chips=["先改哪个？", "R02 是什么？"])


def _verdict(session: dict) -> dict:
    s = session.get("stats", {})
    must, warn, sug = s.get("critical", 0), s.get("warning", 0), s.get("suggestion", 0)

    if must:
        head = f"还不行：有 {must} 条必须改的问题，现在交大概率被退回。"
    elif warn:
        head = f"可以交，但会扣分：还有 {warn} 条需要改。"
    elif sug:
        head = f"基本没问题，只剩 {sug} 条可选建议。"
    else:
        head = "这次检查全部通过，可以放心交。"

    lines = [head]
    if not session.get("ran_llm"):
        lines.append("另外，报告内容是否写全还没查（那 4 条要勾「深入检查」才行）。")
    return _reply("\n".join(lines), chips=["先改哪个？"])


def _readme_template(session: dict) -> dict:
    text = (
        "README 是老师打开压缩包看到的第一份文件，写这四段就够了：\n"
        "项目概述（这是什么）、运行方法（怎么跑起来）、文件说明（每个文件干什么）、作者信息。"
    )
    code = (
        "# 提交包预检 Agent\n"
        "\n"
        "## 项目概述\n"
        "把课程设计的提交包按老师要求逐条检查，指出不符合的地方。\n"
        "\n"
        "## 运行方法\n"
        "1. 安装依赖：pip install -r requirements.txt\n"
        "2. 运行程序：python src/main.py\n"
        "3. 预期输出：终端打印检查结果表格\n"
        "\n"
        "## 文件说明\n"
        "- src/        源代码\n"
        "- docs/       过程文档\n"
        "- report/     实验报告\n"
    )
    return _reply(text, code=code, chips=["requirements 怎么写？", "我能交了吗？"])


def _requirements_template() -> dict:
    text = (
        "依赖清单不用手写。在项目目录打开命令行，运行下面这一行，"
        "它会把你当前环境装了什么都写进 requirements.txt。"
    )
    code = "pip freeze > requirements.txt"
    return _reply(text, code=code, chips=["README 怎么写？"])


def _entry_template() -> dict:
    text = "在入口文件（比如 src/main.py）末尾加这三行，程序就有了明确的开始位置。"
    code = (
        "def main():\n"
        "    # 你的主逻辑\n"
        "    pass\n"
        "\n"
        "if __name__ == \"__main__\":\n"
        "    main()\n"
    )
    return _reply(text, code=code, chips=["先改哪个？"])


def _report_guide(session: dict) -> dict:
    text = (
        "报告一般要有四块内容，缺哪块就补哪块：\n"
        "· 实验目的：为什么做这个实验，要解决什么问题\n"
        "· 实验原理：用了什么理论、公式或技术路线\n"
        "· 实现过程：具体怎么做的，关键步骤和遇到的问题\n"
        "· 结果分析：跑出来什么结果，说明了什么\n"
        "每部分写两三段、配上截图或数据就够，不用凑字数。"
    )
    sem = [f for f in session.get("findings", []) if f.get("check_type") == "semantic"]
    if sem and not session.get("ran_llm"):
        text += "\n\n提示：这 4 块我还没实际检查，勾上「深入检查」我才能告诉你缺哪块。"
    return _reply(text, chips=["我能交了吗？", "先改哪个？"])


# ---------- LLM 兜底（可选） ----------

_SYSTEM = (
    "你是一个提交包预检助教，服务对象是非计算机专业的大学生。"
    "要求：用大白话说，不要出现专业术语（不要说 LLM、规则引擎、确定性、语义层）；"
    "回答控制在 120 字以内；只依据给出的事实回答，事实里没有的就直说不知道。"
)


def _facts(session: dict) -> str:
    bad = _violated(session)
    lines = [f"当前提交包：{session.get('zip_name', '未知')}"]
    lines.append(f"共检查 {len(session.get('findings', []))} 条要求，未通过 {len(bad)} 条。")
    pkgs = session.get("packages") or []
    if len(pkgs) > 1:
        lines.append("本次对话检查过的包（都查过内容）：")
        for p in pkgs:
            pbad = [f for f in (p.get("findings") or []) if f.get("violated")]
            crit = sum(1 for f in pbad if f.get("severity") == "critical")
            lines.append(f"- {p.get('zip_name')}：未通过 {len(pbad)} 条（必须改 {crit} 条）")
        lines.append(f"当前详细回答的对象：{session.get('zip_name')}")
    for f in bad[:10]:
        sev = SEVERITY_LABEL.get(f.get("severity", ""), "")
        ev = (f.get("evidence") or "")[:60]
        lines.append(f"- {f.get('rule_id')}（{sev}）{f.get('plain') or f.get('desc')}｜{ev}")
    return "\n".join(lines)


def _llm_answer(session: dict, question: str) -> str | None:
    try:
        from openai import OpenAI

        from .config import load_settings

        s = load_settings(None)
        if s.backend == "mock":
            return None
        if s.backend != "ollama" and not s.api_key:
            return None

        client = OpenAI(api_key=s.api_key or "local", base_url=s.base_url, timeout=20.0)
        resp = client.chat.completions.create(
            model=s.model,
            messages=[
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": f"【本次检查的事实】\n{_facts(session)}\n\n【学生的问题】\n{question}"},
            ],
            temperature=0.3,
            max_tokens=400,
        )
        return (resp.choices[0].message.content or "").strip() or None
    except Exception:  # noqa: BLE001 - 没网 / 没 key / 超时，一律降级
        return None


__all__ = ["answer", "build_session"]
