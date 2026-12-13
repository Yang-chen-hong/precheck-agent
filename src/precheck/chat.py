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


# ---------- 闲聊判定（专注模式用） ----------

_CHITCHAT_WORDS = (
    "你好", "在吗", "哈喽", "嗨", "hi", "hello", "早上好", "下午好", "晚上好",
    "晚安", "再见", "拜拜", "谢谢", "感谢", "辛苦了", "不错", "挺好",
    "聊聊天", "闲聊", "讲个笑话", "你是谁", "你叫什么", "几岁",
)


def _is_chitchat(q: str) -> bool:
    low = q.lower()
    if any(w in low for w in _CHITCHAT_WORDS):
        return True
    # 明显的闲聊意图（推荐影视/游戏、问吃什么、吐槽无聊等），学习场景不要
    fun_kw = ("电影", "电视剧", "综艺", "游戏", "玩什么", "吃什么", "吃啥", "无聊",
              "推荐个", "陪我", "聊聊", "说说你", "夸夸")
    if any(k in q for k in fun_kw):
        return True
    return False


# ---------- 基础工具问答（时间 / 日期 / 计算 / 换算） ----------

import datetime as _dt


def _tool_answer(q: str) -> dict | None:
    low = q.lower()
    now = _dt.datetime.now()

    # 只有明确在问"现在几点"才回时间，避免把"时间复杂度"之类的问题抢走
    if any(k in q for k in ("几点", "几点钟", "现在时间", "当前时间", "现在是什么时候")) and not any(
        k in q for k in ("提醒", "任务", "交")
    ):
        return _reply(f"现在是 {now.strftime('%H:%M')}（{now.strftime('%Y年%m月%d日 %A')}）。", chips=["今天星期几？"])

    if any(k in q for k in ("今天几号", "今天日期", "今天是几", "日期是", "星期几", "周几")):
        return _reply(f"今天是 {now.strftime('%Y年%m月%d日')}，星期{'一二三四五六日'[now.weekday()]}。")

    if any(k in q for k in ("换算", "等于", "公里", "英里", "摄氏度", "华氏度", "cm", "inch")):
        conv = _unit_convert(q)
        if conv:
            return conv

    # 纯算式
    if re.match(r"^[\s\d+\-*/×÷.()（）]+$", q) and re.search(r"\d", q):
        return _calc(q)

    # 句子里夹着算式，例如“1+1等于几”“帮我算 25*4+7”
    m = re.search(r"\d+(?:\.\d+)?(?:\s*[+\-*×÷]\s*\d+(?:\.\d+)?)+", q)
    if m:
        return _calc(m.group(0))

    return None


def _calc(expr: str) -> dict | None:
    try:
        safe = (expr.replace("（", "(").replace("）", ")")
                    .replace("×", "*").replace("÷", "/")
                    .replace("^", "**"))
        val = eval(safe, {"__builtins__": {}}, {})  # noqa: S307 - 只含数字和运算符
        if isinstance(val, float) and val.is_integer():
            val = int(val)
        return _reply(f"{expr.strip()} = {val}")
    except Exception:
        return None


def _unit_convert(q: str) -> dict | None:
    # 米 ↔ 公里（必须先判，否则“3000米等于多少公里”会漏到模型那去）
    if "米" in q and any(k in q.lower() for k in ("公里", "千米", "km")):
        m = re.search(r"(-?\d+(?:\.\d+)?)\s*米", q)
        if m:
            v = float(m.group(1))
            return _reply(f"{v:g} 米 = {v / 1000:g} 公里")
        m = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:公里|千米|km)", q, re.I)
        if m:
            v = float(m.group(1))
            return _reply(f"{v:g} 公里 = {v * 1000:g} 米")

    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(公里|km|千米)", q, re.I)
    if m:
        v = float(m.group(1))
        return _reply(f"{v} 公里 = {v * 0.621371:.2f} 英里")
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(英里|mile)", q, re.I)
    if m:
        v = float(m.group(1))
        return _reply(f"{v} 英里 = {v * 1.60934:.2f} 公里")
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(摄氏度|℃|°c)", q, re.I)
    if m:
        v = float(m.group(1))
        return _reply(f"{v}℃ = {v * 9 / 5 + 32:.1f}℉")
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(华氏度|℉|°f)", q, re.I)
    if m:
        v = float(m.group(1))
        return _reply(f"{v}℉ = {(v - 32) * 5 / 9:.1f}℃")
    return None


# ---------- 文字辅助路由 ----------

_WRITING_KW = {
    "润色": ("润色", "改得更好", "改一下文字", "帮我改", "改通顺"),
    "摘要": ("摘要", "提炼", "总结", "概括", "一句话"),
    "翻译": ("翻译", "译成英文", "译成中文", "用英语说", "用中文说"),
    "提纲": ("提纲", "大纲", "目录", "结构", "框架", "分点"),
    "答辩": ("答辩", "上台讲", "怎么讲", "讲稿", "台词"),
}


def _writing_assist(q: str) -> str | None:
    for kind, words in _WRITING_KW.items():
        if any(w in q for w in words):
            return kind
    return None



def _answer_core(session: dict, question: str, mode: str = "chat") -> dict:
    """回答一个追问。返回 {text, code, chips, source}。"""
    q = (question or "").strip()
    if not q:
        return _reply("你想问什么？直接说就行。")

    low = q.lower()

    # 专注模式：学习外的闲聊先拦一下
    if mode == "focus" and _is_chitchat(q):
        return _reply(
            "现在是专注模式，我只处理作业和学习相关的问题。想闲聊可以先关掉专注模式。",
            chips=["先改哪个？", "有哪些规则？"],
        )

    # A) 基础工具：时间 / 日期 / 计算 / 换算（不依赖 LLM，永远能用）
    tool = _tool_answer(q)
    if tool:
        return tool

    # B) 文字辅助：润色 / 摘要 / 翻译 / 提纲 / 答辩话术
    wa = _writing_assist(q)
    if wa:
        text = _llm_answer(session, q, persona="writing")
        if text:
            return _reply(text, source="模型")
        return _reply("润色 / 翻译这类需要模型才能做，现在没连上。你可以把文字发我，我帮你列结构和要点。")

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

    # 2.5) 直接问“有什么问题” → 给确定性的问题清单，不依赖模型
    if any(k in q for k in ("有什么问题", "哪里有问题", "哪些问题", "什么毛病", "有问题吗")):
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
    text = _llm_answer(session, q, persona="study")
    if text:
        return _reply(text, source="模型")
    return _reply(
        "这条得连模型才能答，现在没连上（没网或没配 key）。\n"
        "离线我还能干这些：查时间日期、单位换算、简单计算，"
        "以及围绕本次提交包逐条讲解规则、排优先级。",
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
    if names:
        return "、".join(names)
    return session.get("zip_name") or "还没传过包"


def answer(session: dict, question: str, mode: str = "chat") -> dict:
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

    res = _answer_core(session, q, mode=mode)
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
    # 还没检查过 / 该条不在结果里：退回规则表本身
    try:
        from .rules.engine import RuleEngine

        rule = next((r for r in RuleEngine().rules if r.get("id") == rid), None)
    except Exception:  # noqa: BLE001
        rule = None
    if not rule:
        return None
    return {
        "rule_id": rid,
        "severity": rule.get("severity", ""),
        "plain": rule.get("plain") or rule.get("desc") or "",
        "fix": rule.get("fix", ""),
        "_table": True,
    }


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
    elif f.get("_table"):
        fix = (f.get("fix") or "").strip()
        if fix:
            lines.append(f"怎么改：{fix}")
        lines.append("（还没检查过你的包，这是规则本身的说明）")
    else:
        lines.append("这条你已经过了，不用管。")

    chips = ["先改哪个？"]
    if "README" in title.upper():
        chips.insert(0, "README 怎么写？")
    return _reply("\n".join(lines), chips=chips)


def _has_package(session: dict) -> bool:
    return bool(session.get("findings")) or bool(session.get("zip_name"))


def _priority(session: dict) -> dict:
    if not _has_package(session):
        return _reply(
            "还没检查过提交包，暂时排不出优先级。你可以先把 .zip 拖进来，"
            "或者直接问我别的（知识点、算题、改文字都行）。",
            chips=["有哪些规则？", "README 怎么写？"],
        )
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
        # 还没检查过：直接用规则表回答，别让用户只有"先传包"一条路
        try:
            from .rules.engine import RuleEngine

            rules = RuleEngine().rules
        except Exception:  # noqa: BLE001
            rules = []
        if not rules:
            return _reply("还没有检查记录，先把提交包传上来我才能告诉你。")
        groups: dict[str, list[str]] = {}
        for r in rules:
            sev = SEVERITY_LABEL.get(r.get("severity", ""), r.get("severity", ""))
            groups.setdefault(sev, []).append(r.get("id", ""))
        lines = [f"我按 {len(rules)} 条要求检查提交包，按轻重分组："]
        for sev in ("必须改", "需要改", "内容检查", "可选"):
            if sev in groups:
                lines.append(f"· {sev} {len(groups[sev])} 条：{'、'.join(groups[sev])}")
        lines.append("想看某一条具体查什么，直接问「R02 是什么」；要看能不能交，先把包传上来。")
        return _reply("\n".join(lines), chips=["R01 是什么？", "README 怎么写？"])

    groups = {}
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
    if not _has_package(session):
        return _reply(
            "还没检查过提交包，所以还判断不了能不能交。把 .zip 传上来我就告诉你。",
            chips=["有哪些规则？"],
        )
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

_SYSTEM_WRITING = (
    "你是一个作业写作助手，专门帮大学生润色文字、写摘要、翻译、列提纲、准备答辩话术。"
    "要求：输出结构清晰、用中文、不要堆砌套话；润色要保留原意，翻译要自然，"
    "提纲要带层级，答辩话术要口语化、控制在 2 分钟内。如果用户给了文字就直接处理，没给就请他贴上文字。"
)

_SYSTEM_STUDY = (
    "你是一个耐心的大学生学习伙伴，什么都能聊：知识点、概念、题目、写作、生活建议、情绪。"
    "要求：用大白话，必要时举个例子；讲清楚为准，简单问题一两句，复杂问题可以分点细讲，不要硬凑字数也别敷衍。"
    "解题时先讲思路再给答案；遇到生活或情绪问题，给 2-3 条具体可做的小事，不说教；"
    "不知道就直说不知道，不要编。"
)


def _persona_system(persona: str) -> str:
    if persona == "writing":
        return _SYSTEM_WRITING
    if persona == "study":
        return _SYSTEM_STUDY
    return _SYSTEM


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


_CHECK_KW = ("提交包", "检查", "规则", "要求", "未通过", "没过", "扣分", "这份", "这个包", "报告")


def _use_facts(session: dict, question: str, persona: str) -> bool:
    """只在问题确实和本次检查有关时才把检查事实塞进 prompt。

    泛泛的学习/写作问题塞进去只会把模型带偏，答得像只会念检查结果。
    """
    if persona == "default":
        return True
    if not session.get("findings"):
        return False
    low = question.lower()
    if ".zip" in low:
        return True
    if any(k in question for k in _CHECK_KW):
        return True
    names = [(p.get("zip_name") or "").lower() for p in (session.get("packages") or [])]
    names.append((session.get("zip_name") or "").lower())
    return any(n and n.rsplit(".", 1)[0] in low for n in names)


def _history_messages(session: dict, limit: int = 10) -> list[dict]:
    """把前面几轮对话还原成模型能用的上下文，让追问能接着上文。"""
    out: list[dict] = []
    for m in (session.get("messages") or [])[-limit:]:
        text = (m.get("text") or "").strip()
        if not text:
            continue
        role = "user" if m.get("role") == "me" else "assistant"
        out.append({"role": role, "content": text[:800]})
    return out


def _llm_answer(session: dict, question: str, persona: str = "default") -> str | None:
    try:
        from openai import OpenAI

        from .config import load_settings

        s = load_settings(None)
        if s.backend == "mock":
            return None
        if s.backend != "ollama" and not s.api_key:
            return None

        client = OpenAI(api_key=s.api_key or "local", base_url=s.base_url, timeout=30.0)
        if _use_facts(session, question, persona):
            user_msg = f"【本次检查的事实】\n{_facts(session)}\n\n【学生的问题】\n{question}"
        else:
            user_msg = question
        messages = [{"role": "system", "content": _persona_system(persona)}]
        messages += _history_messages(session)
        messages.append({"role": "user", "content": user_msg})
        resp = client.chat.completions.create(
            model=s.model,
            messages=messages,
            temperature=0.7 if persona != "default" else 0.3,
            max_tokens=900 if persona != "default" else 600,
        )
        return (resp.choices[0].message.content or "").strip() or None
    except Exception:  # noqa: BLE001 - 没网 / 没 key / 超时，一律降级
        return None


__all__ = ["answer", "build_session"]
