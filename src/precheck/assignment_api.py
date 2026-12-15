"""作业要求检查（Assignment Checker）在 precheck 平台里的 Web 入口。

与原有「提交包预检」并列的第二条能力线：
- 原有：上传 zip → 23 条规则 + 语义判定 → 报告 + 会话追问
- 新增：上传「要求 + 稿件」→ rubric 抽取 → 证据定位 → 逐条判定 → 报告 + 补练闭环

两条线共用同一套前端骨架与同一套判定内核（`precheck.assignment.*`），
DeepTutor 那边只是把这套内核换了个宿主，逻辑一份。
"""

from __future__ import annotations

import html
import json
import re
import tempfile
import traceback
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse

from .assignment import DocumentParseError, parse_document, run_check
from .assignment.batch import check_batch, render_class_report, summarize
from .assignment.learning_loop import run_learning_loop
from .assignment.reminders import parse_deadline

router = APIRouter()

BENCH_DIR = Path(__file__).resolve().parent.parent.parent / "bench" / "assignment" / "data_real"


# ---------- 渲染 ----------


def _render_markdown(text: str) -> str:
    """把报告 Markdown 渲染成 HTML（标题/表格/列表/引用/粗体），零依赖。"""
    lines = (text or "").splitlines()
    out: list[str] = []
    index = 0
    in_list = False

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    while index < len(lines):
        line = lines[index].rstrip()
        if not line.strip():
            close_list()
            index += 1
            continue

        if (
            line.startswith("|")
            and index + 1 < len(lines)
            and set(lines[index + 1].replace("|", "").strip()) <= {"-", " ", ":"}
        ):
            close_list()
            header = [c.strip() for c in line.strip("|").split("|")]
            out.append(
                "<table><thead><tr>"
                + "".join(f"<th>{_inline(c)}</th>" for c in header)
                + "</tr></thead><tbody>"
            )
            index += 2
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = [c.strip() for c in lines[index].strip().strip("|").split("|")]
                out.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in cells) + "</tr>")
                index += 1
            out.append("</tbody></table>")
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            close_list()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            index += 1
            continue

        if line.startswith("> "):
            close_list()
            out.append(f"<blockquote>{_inline(line[2:])}</blockquote>")
            index += 1
            continue

        item = re.match(r"^\s*(?:[-*]|\d+\.)\s+(.*)$", line)
        if item:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(item.group(1))}</li>")
            index += 1
            continue

        if line.strip() == "---":
            close_list()
            out.append("<hr>")
            index += 1
            continue

        close_list()
        out.append(f"<p>{_inline(line)}</p>")
        index += 1

    close_list()
    return "\n".join(out)


def _inline(text: str) -> str:
    escaped = html.escape(text)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"`(.+?)`", r"<code>\1</code>", escaped)
    return escaped


# ---------- 接口 ----------


def _list_cases() -> list[dict[str, str]]:
    cases: list[dict[str, str]] = []
    if not BENCH_DIR.is_dir():
        return cases
    for case_dir in sorted(p for p in BENCH_DIR.iterdir() if p.is_dir()):
        gold_path = case_dir / "gold.json"
        if not gold_path.exists():
            continue
        try:
            gold = json.loads(gold_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        cases.append(
            {
                "id": case_dir.name,
                "label": f"{gold.get('major') or '示例'} · {case_dir.name}",
                "count": str(len(gold.get("items", []))),
            }
        )
    return cases


@router.get("/api/assignment/cases")
def api_assignment_cases() -> dict[str, Any]:
    return {"cases": _list_cases()}


@router.post("/api/assignment/check")
async def api_assignment_check(
    case_id: str = Form(""),
    with_learning: str = Form("true"),
    requirement: UploadFile | None = File(None),
    submission: UploadFile | None = File(None),
) -> JSONResponse:
    """上传两份文档或选一个内置案例，返回报告与补练闭环。"""
    tmpdir = Path(tempfile.mkdtemp(prefix="assign-"))
    try:
        if case_id:
            base = BENCH_DIR / case_id
            if not (base / "gold.json").exists():
                return JSONResponse({"ok": False, "error": f"找不到案例：{case_id}"}, status_code=404)
            requirement_text = (base / "requirement.md").read_text(encoding="utf-8")
            submission_text = (base / "submission.md").read_text(encoding="utf-8")
            gold = json.loads((base / "gold.json").read_text(encoding="utf-8"))
            submission_name = gold.get("submission_name") or "submission.md"
            source = f"内置案例 · {case_id}"
        else:
            if requirement is None or submission is None:
                return JSONResponse(
                    {"ok": False, "error": "请选择一个示例，或同时上传「要求」与「稿件」"},
                    status_code=400,
                )
            requirement_text = _save_and_parse(requirement, tmpdir, "requirement")
            submission_text = _save_and_parse(submission, tmpdir, "submission")
            submission_name = submission.filename or "submission"
            source = "上传文件"

        result = await run_check(
            requirement_text,
            submission_text,
            submission_name=submission_name,
            assignment_id=case_id or "upload",
        )
        payload = result.to_dict()
        rows = payload["rows"]
        missing_mandatory = [r for r in rows if r["verdict"] == "缺失" and r["mandatory"]]
        passed = [r for r in rows if r["verdict"] == "达标"]
        total = len(rows)

        body: dict[str, Any] = {
            "ok": True,
            "source": source,
            "summary": {
                "total": total,
                "pass_rate": round(len(passed) / total, 3) if total else 0,
                "missing_mandatory": len(missing_mandatory),
                "risk": "高" if missing_mandatory else ("中" if total - len(passed) >= 2 else "低"),
                "deadline": result.rubric.deadline,
            },
            "html": _render_markdown(result.markdown),
            "markdown": result.markdown,
            "rows": rows,
        }

        if with_learning == "true":
            try:
                loop = await run_learning_loop(result.report, user_id="web")
                body["learning"] = loop.to_dict()
            except Exception as exc:  # noqa: BLE001 - 闭环失败不影响报告
                body["learning"] = {"error": str(exc)}

        if result.rubric.deadline:
            due = parse_deadline(result.rubric.deadline)
            body["reminder"] = {
                "deadline": result.rubric.deadline,
                "parsed": due.strftime("%Y-%m-%d %H:%M") if due else None,
            }
        return JSONResponse(body)
    except DocumentParseError as exc:
        return JSONResponse({"ok": False, "error": f"文档解析失败：{exc}"}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return JSONResponse({"ok": False, "error": f"检查失败：{exc}"}, status_code=500)
    finally:
        try:
            for item in tmpdir.glob("*"):
                item.unlink(missing_ok=True)
            tmpdir.rmdir()
        except OSError:
            pass


def _save_and_parse(upload: UploadFile, tmpdir: Path, prefix: str) -> str:
    suffix = Path(upload.filename or "x.md").suffix or ".md"
    target = tmpdir / f"{prefix}{suffix}"
    target.write_bytes(upload.file.read())
    return parse_document(target)


def _build_delta(previous: dict | None, rows: list[dict]) -> dict | None:
    """和上一次检查比：修好了哪些、新出现哪些、还要改哪些。

    比较键用条目编号；如果两次抽取的编号完全对不上（编号漂移），
    就返回 None，前端不显示对比块，而不是给一个错的结论。
    """
    if not previous:
        return None
    old_rows = previous.get("rows") or []
    if not old_rows:
        return None

    old_bad = {r["item_id"]: r for r in old_rows if r.get("verdict") in ("缺失", "部分达标")}
    new_bad = {r["item_id"]: r for r in rows if r.get("verdict") in ("缺失", "部分达标")}
    if not old_bad and not new_bad:
        return None
    overlap = set(old_bad) & set(new_bad) | set(old_bad) & {r["item_id"] for r in rows}
    if not overlap:
        return None

    fixed = [{"rule_id": i, "title": old_bad[i].get("desc", "")} for i in old_bad if i not in new_bad]
    added = [{"rule_id": i, "title": new_bad[i].get("desc", "")} for i in new_bad if i not in old_bad]
    still = [{"rule_id": i, "title": new_bad[i].get("desc", "")} for i in new_bad if i in old_bad]
    return {
        "prev_violated": len(old_bad),
        "now_violated": len(new_bad),
        "fixed": fixed,
        "added": added,
        "still": still,
    }


def _stats_of(findings: list[dict]) -> dict[str, int]:
    """与原有 /api/check 同构的统计，供前端复用同一套渲染。"""
    bad = [f for f in findings if f.get("violated")]
    return {
        "critical": sum(1 for f in bad if f["severity"] == "critical"),
        "warning": sum(1 for f in bad if f["severity"] == "warning"),
        "suggestion": sum(1 for f in bad if f["severity"] == "suggestion"),
    }


@router.post("/api/assignment/session")
async def api_assignment_session(
    requirement: UploadFile | None = File(None),
    submission: UploadFile | None = File(None),
    case_id: str = Form(""),
    thread_id: str = Form(""),
) -> JSONResponse:
    """在对话里发起一次作业检查：跑完建会话，之后走 /api/chat 追问。"""
    import uuid

    from . import api as api_module  # 延迟导入，避免与 api.py 循环依赖
    from .assignment_chat import build_session as build_assignment_session
    from .assignment_chat import to_findings

    tmpdir = Path(tempfile.mkdtemp(prefix="assign-"))
    try:
        if case_id:
            base = BENCH_DIR / case_id
            if not (base / "gold.json").exists():
                return JSONResponse({"ok": False, "error": f"找不到案例：{case_id}"}, status_code=404)
            requirement_text = (base / "requirement.md").read_text(encoding="utf-8")
            submission_text = (base / "submission.md").read_text(encoding="utf-8")
            gold = json.loads((base / "gold.json").read_text(encoding="utf-8"))
            submission_name = gold.get("submission_name") or "submission.md"
            requirement_name = f"{case_id}/requirement.md"
        else:
            if requirement is None or submission is None:
                return JSONResponse(
                    {"ok": False, "error": "请先选「老师的要求」，再选「你的稿件」"}, status_code=400
                )
            requirement_text = _save_and_parse(requirement, tmpdir, "requirement")
            submission_text = _save_and_parse(submission, tmpdir, "submission")
            submission_name = submission.filename or "submission"
            requirement_name = requirement.filename or "requirement"

        result = await run_check(
            requirement_text,
            submission_text,
            submission_name=submission_name,
            assignment_id=case_id or "upload",
        )
        rows = result.to_dict()["rows"]
        findings = to_findings(rows)
        stats = _stats_of(findings)
        passed = [r for r in rows if r.get("verdict") == "达标"]
        missing_mandatory = [r for r in rows if r.get("verdict") == "缺失" and r.get("mandatory")]
        summary = {
            "total": len(rows),
            "pass_rate": round(len(passed) / len(rows), 3) if rows else 0,
            "missing_mandatory": len(missing_mandatory),
            "risk": "高" if missing_mandatory else ("中" if len(rows) - len(passed) >= 2 else "低"),
            "deadline": result.rubric.deadline,
        }

        learning: dict | None = None
        try:
            loop = await run_learning_loop(result.report, user_id="web")
            learning = loop.to_dict()
        except Exception as exc:  # noqa: BLE001 - 闭环失败不影响检查
            learning = {"error": str(exc)}

        # 复检：同一个对话里再传一次，和上一次比
        previous = api_module.SESSIONS.get(thread_id) if thread_id else None
        sid = thread_id if previous else uuid.uuid4().hex[:12]
        delta = _build_delta(previous, rows)

        report_dir = api_module.REPORT_DIR
        report_dir.mkdir(exist_ok=True)
        (report_dir / f"{sid}.md").write_text(result.markdown, encoding="utf-8")

        session = build_assignment_session(
            rows,
            summary,
            learning,
            requirement_name,
            submission_name,
            f"/api/report/{sid}",
            requirement_text=requirement_text,
            submission_text=submission_text,
        )
        history = (previous or {}).get("messages", []) if previous else []
        history = history + [
            {"role": "me", "text": f"📄 {requirement_name} + {submission_name}"},
            {"role": "result", "data": {"stats": stats, "findings": findings, "summary": summary}},
        ]
        session["messages"] = history
        session["checks"] = int((previous or {}).get("checks", 0)) + 1
        api_module.SESSIONS[sid] = session

        return JSONResponse(
            {
                "ok": True,
                "session_id": sid,
                "thread_id": sid,
                "report_id": sid,
                "report_url": f"/api/report/{sid}",
                "stats": stats,
                "findings": findings,
                "summary": summary,
                "learning": learning,
                "delta": delta,
                "source": requirement_name,
            }
        )
    except DocumentParseError as exc:
        return JSONResponse({"ok": False, "error": f"文档解析失败：{exc}"}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return JSONResponse({"ok": False, "error": f"检查失败：{exc}"}, status_code=500)
    finally:
        try:
            for item in tmpdir.glob("*"):
                item.unlink(missing_ok=True)
            tmpdir.rmdir()
        except OSError:
            pass


@router.get("/assignment", response_class=HTMLResponse)
def assignment_page() -> str:
    return PAGE

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>作业要求检查 · Precheck Agent</title>
<style>
:root{--bg:#0f1115;--card:#181b22;--line:#2a2f3a;--fg:#e6e8ee;--dim:#9aa4b2;--ok:#3ddc84;--warn:#ffb020;--bad:#ff5c5c;--acc:#5b8cff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.7 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1100px;margin:0 auto;padding:32px 20px 80px}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}
h1{font-size:23px;margin:0}
a.back{color:var(--dim);text-decoration:none;font-size:13px;border:1px solid var(--line);padding:7px 12px;border-radius:9px}
a.back:hover{color:var(--fg)}
.sub{color:var(--dim);font-size:13px;margin:6px 0 22px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px}
.row{display:flex;gap:14px;flex-wrap:wrap;align-items:flex-end}
label{display:block;font-size:12px;color:var(--dim);margin-bottom:6px}
select,input[type=file]{background:#0d0f13;color:var(--fg);border:1px solid var(--line);border-radius:9px;padding:9px 11px;font-size:13px;min-width:230px}
button{background:var(--acc);color:#fff;border:0;border-radius:9px;padding:11px 20px;font-size:14px;cursor:pointer}
button:disabled{opacity:.5;cursor:default}
.hint{color:var(--dim);font-size:12px;margin-top:10px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}
.card{flex:1;min-width:150px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.card .k{font-size:12px;color:var(--dim)}
.card .v{font-size:24px;font-weight:600;margin-top:4px}
.report{background:#fff;color:#111;border-radius:12px;padding:26px 30px;margin-top:8px;overflow:auto}
.report table{border-collapse:collapse;width:100%;font-size:13px;margin:12px 0}
.report th,.report td{border:1px solid #d5d9e0;padding:7px 9px;text-align:left;vertical-align:top}
.report th{background:#f2f4f8}
.report h1{font-size:21px;color:#111}
.report h2{font-size:17px;margin-top:22px;border-bottom:1px solid #e3e6ec;padding-bottom:5px}
.report code{background:#f2f4f8;padding:1px 4px;border-radius:4px}
.err{color:var(--bad);white-space:pre-wrap}
.spin{display:inline-block;width:12px;height:12px;border:2px solid #fff6;border-top-color:#fff;border-radius:50%;animation:s .7s linear infinite;margin-right:6px}
@keyframes s{to{transform:rotate(360deg)}}
</style></head><body><div class="wrap">
<div class="top">
  <h1>作业要求检查</h1>
  <a class="back" href="/">← 回到提交包预检</a>
</div>
<div class="sub">上传「老师的要求 + 你的完成稿」，逐条对照，出带原文定位的检查报告，并把薄弱项接回补练</div>

<div class="panel">
  <div class="row">
    <div>
      <label>选择示例（12 个专业）</label>
      <select id="case"><option value="">— 不用示例，我自己上传 —</option></select>
    </div>
    <div>
      <label>要求文件（docx / pdf / md / txt）</label>
      <input type="file" id="req" accept=".docx,.pdf,.md,.txt">
    </div>
    <div>
      <label>我的稿件</label>
      <input type="file" id="sub" accept=".docx,.pdf,.md,.txt">
    </div>
    <button id="go">开始检查</button>
  </div>
  <div class="hint">示例自带人工标注真值；上传模式会用真实文件名参与「命名规范」判定。</div>
</div>

<div id="status" class="hint"></div>
<div id="cards" class="cards"></div>
<div id="extra" class="panel" style="display:none;margin-bottom:16px"></div>
<div id="out" class="report" style="display:none"></div>
</div>
<script>
const $ = id => document.getElementById(id);
fetch('/api/assignment/cases').then(r=>r.json()).then(d=>{
  const sel=$('case');
  (d.cases||[]).forEach(c=>{const o=document.createElement('option');o.value=c.id;o.textContent=c.label+`（${c.count} 条要求）`;sel.appendChild(o);});
});
$('go').onclick = async () => {
  const btn=$('go'); btn.disabled=true; btn.innerHTML='<span class="spin"></span>检查中…';
  $('status').textContent='正在解析与判定，约 20–60 秒…';
  $('out').style.display='none'; $('cards').innerHTML=''; $('extra').style.display='none';
  try{
    const fd=new FormData();
    fd.append('case_id',$('case').value);
    fd.append('with_learning','true');
    if($('req').files[0]) fd.append('requirement',$('req').files[0]);
    if($('sub').files[0]) fd.append('submission',$('sub').files[0]);
    const r=await fetch('/api/assignment/check',{method:'POST',body:fd});
    const j=await r.json();
    if(!j.ok){ $('status').innerHTML='<span class="err">'+j.error+'</span>'; return; }
    const s=j.summary;
    $('cards').innerHTML=`
      <div class="card"><div class="k">检查条目</div><div class="v">${s.total}</div></div>
      <div class="card"><div class="k">达标率</div><div class="v">${Math.round(s.pass_rate*100)}%</div></div>
      <div class="card"><div class="k">硬性要求缺失</div><div class="v" style="color:${s.missing_mandatory?'var(--bad)':'var(--ok)'}">${s.missing_mandatory}</div></div>
      <div class="card"><div class="k">风险等级</div><div class="v">${s.risk}</div></div>`;
    $('out').innerHTML=j.html; $('out').style.display='block';
    const L=j.learning||{};
    if((L.questions||[]).length){
      const qs=L.questions.map((q,i)=>`<li style="margin:8px 0"><b>补练 ${i+1}.</b> ${q.question}<div class="hint">参考答案要点：${q.answer_hint||'—'}　知识点：${q.knowledge_point||'—'}</div></li>`).join('');
      const days=[...new Set((L.review_queue||[]).map(r=>r.offset_days))].sort((a,b)=>a-b).join(' / ');
      $('extra').innerHTML=`<div style="font-size:13px;color:var(--dim);margin-bottom:8px">检查结果已接回学习闭环：${L.weak_points.length} 个薄弱项 → ${L.questions.length} 道补练题 → 复习队列（第 ${days} 天）</div><ul style="margin:0;padding-left:18px">${qs}</ul>`;
      $('extra').style.display='block';
    }
    $('status').textContent='来源：'+j.source+(s.deadline?`　截止：${s.deadline}`:'');
  }catch(e){ $('status').innerHTML='<span class="err">'+e+'</span>'; }
  finally{ btn.disabled=false; btn.textContent='开始检查'; }
};
</script></body></html>"""


# ---------- 教师端：一个班批量检查 ----------


@router.post("/api/teacher/batch")
async def api_teacher_batch(
    requirement: UploadFile | None = File(None),
    requirement_text: str = Form(""),
    submissions: list[UploadFile] = File(...),
):
    """教师端批量：一份要求 + 多份稿件 → 班级共性报告。

    要求文档只抽一次 rubric，全班复用（省调用，且条目编号一致才能横向统计）。
    """
    if not submissions:
        return JSONResponse({"ok": False, "error": "请至少上传一份稿件"}, status_code=400)
    if len(submissions) > 60:
        return JSONResponse({"ok": False, "error": "一次最多 60 份稿件"}, status_code=400)
    if requirement is None and not requirement_text.strip():
        return JSONResponse(
            {"ok": False, "error": "请上传老师的要求文档，或直接粘贴要求文字"}, status_code=400
        )

    failures: list[dict[str, str]] = []
    pairs: list[tuple[str, str]] = []
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            if requirement is not None:
                req_text = _save_and_parse(requirement, tmp, "requirement")
            else:
                req_text = requirement_text
            for index, upload in enumerate(submissions):
                name = upload.filename or f"submission_{index + 1}"
                try:
                    pairs.append((name, _save_and_parse(upload, tmp, f"sub{index}")))
                except DocumentParseError as exc:
                    failures.append({"name": name, "error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"读取文件失败：{exc}"}, status_code=500)

    if not pairs:
        return JSONResponse(
            {"ok": False, "error": "没有可解析的稿件", "failures": failures}, status_code=400
        )

    try:
        rubric, results, dropped = await check_batch(req_text, pairs)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return JSONResponse({"ok": False, "error": f"批量检查失败：{exc}"}, status_code=500)

    summary = summarize(rubric, results)
    summary["failed"] = summary.get("failed", 0) + len(failures)
    report_md = render_class_report(summary)
    return {
        "ok": True,
        "summary": summary,
        "report": report_md,
        "report_html": _render_markdown(report_md),
        "failures": failures,
        "dropped_items": dropped,
    }


@router.get("/teacher", response_class=HTMLResponse)
def teacher_page() -> str:
    return TEACHER_PAGE


TEACHER_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>教师端 · 班级批量检查</title>
<style>
:root{--bg:#0f1115;--card:#181b22;--line:#2a2f3a;--fg:#e6e8ee;--dim:#9aa4b2;--acc:#5b8cff;--bad:#ff5c5c}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.7 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1150px;margin:0 auto;padding:32px 20px 80px}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}
h1{font-size:23px;margin:0}
a.back{color:var(--dim);text-decoration:none;font-size:13px;border:1px solid var(--line);padding:7px 12px;border-radius:9px}
.sub{color:var(--dim);font-size:13px;margin:6px 0 22px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px}
label{display:block;font-size:12px;color:var(--dim);margin:10px 0 6px}
textarea,input[type=file]{background:#0d0f13;color:var(--fg);border:1px solid var(--line);border-radius:9px;padding:9px 11px;font-size:13px;width:100%}
textarea{min-height:90px;font-family:inherit}
button{background:var(--acc);color:#fff;border:0;border-radius:9px;padding:11px 22px;font-size:14px;cursor:pointer;margin-top:14px}
button:disabled{opacity:.5;cursor:default}
.hint{color:var(--dim);font-size:12px;margin-top:10px}
.report{background:#fff;color:#111;border-radius:12px;padding:26px 30px;margin-top:18px;overflow:auto}
.report table{border-collapse:collapse;width:100%;font-size:13px;margin:12px 0}
.report th,.report td{border:1px solid #d5d9e0;padding:7px 9px;text-align:left;vertical-align:top}
.report th{background:#f2f4f8}
.report h1{font-size:21px;color:#111}
.report h2{font-size:17px;margin-top:22px;border-bottom:1px solid #e3e6ec;padding-bottom:5px}
.err{color:var(--bad);white-space:pre-wrap;margin-top:10px}
</style></head><body><div class="wrap">
<div class="top">
  <h1>教师端 · 班级批量检查</h1>
  <a class="back" href="/" onclick="localStorage.removeItem('pk_role');">← 学生工作台</a>
</div>
<div class="sub">一次上传一个班的稿件 + 一份老师要求 → 出班级共性缺失（要求只抽一次，条目编号全班可比）</div>

<div class="panel">
  <label>老师的要求（可粘贴文字，或上传文件——二选一）</label>
  <textarea id="reqText" placeholder="例：报告不少于 1500 字，须包含需求分析、数据库设计、系统实现、测试与结果分析四节，参考文献不少于 3 篇，文件名写成「学号_姓名_课设报告.docx」"></textarea>
  <input type="file" id="reqFile" accept=".docx,.pdf,.md,.txt" style="margin-top:8px">
  <label>全班的稿件（可多选，docx / pdf / md / txt；一次最多 60 份）</label>
  <input type="file" id="subs" accept=".docx,.pdf,.md,.txt" multiple>
  <div class="hint">每份稿件会跑完整的两段式判定（先证据、后判定）；要求文档只抽取一次。</div>
  <button id="go">开始批量检查</button>
  <div class="hint">一次 6 份大约 1–2 分钟（并发 3）。</div>
  <div id="err" class="err"></div>
</div>
<div id="out"></div>

<script>
const $ = (id) => document.getElementById(id);
$('go').addEventListener('click', async () => {
  const files = $('subs').files;
  if (!files.length) { $('err').textContent = '请先选择稿件文件'; return; }
  const fd = new FormData();
  fd.append('requirement_text', $('reqText').value);
  if ($('reqFile').files[0]) fd.append('requirement', $('reqFile').files[0]);
  for (const f of files) fd.append('submissions', f);
  $('go').disabled = true; $('go').textContent = '检查中，请稍候…'; $('err').textContent = '';
  $('out').innerHTML = '';
  try {
    const r = await fetch('/api/teacher/batch', { method: 'POST', body: fd });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || ('HTTP ' + r.status));
    $('out').innerHTML = '<div class="report">' + j.report_html + '</div>';
    if (j.failures && j.failures.length) {
      $('err').textContent = '有 ' + j.failures.length + ' 份解析失败：' + j.failures.map(f => f.name).join('、');
    }
  } catch (e) {
    $('err').textContent = '批量检查失败：' + e.message;
  } finally {
    $('go').disabled = false; $('go').textContent = '开始批量检查';
  }
});
</script>
</div></body></html>"""

