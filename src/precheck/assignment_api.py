"""作业要求检查（Assignment Checker）在 precheck 平台里的 Web 入口。

与原有「提交包预检」并列的第二条能力线：
- 原有：上传 zip → 23 条规则 + 语义判定 → 报告 + 会话追问
- 新增：上传「要求 + 稿件」→ rubric 抽取 → 证据定位 → 逐条判定 → 报告 + 补练闭环

两条线共用同一套前端骨架与同一套判定内核（`precheck.assignment.*`），
DeepTutor 那边只是把这套内核换了个宿主，逻辑一份。
"""

from __future__ import annotations

import html
import io
import json
import re
import tempfile
import traceback
import zipfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from .assignment import DocumentParseError, parse_document, run_check
from .assignment.batch import check_batch, render_class_report, summarize
from .assignment.similarity import find_similar, render_similarity_md
from .assignment.hygiene import render_hygiene_md, summarize_hygiene
from . import teacher_store
from .assignment.learning_loop import run_learning_loop
from .assignment.reminders import parse_deadline

router = APIRouter()


def _current_user(authorization: str | None = Header(None)) -> str:
    """延迟导入 api.current_user，避免与 api.py 循环依赖。"""
    from .api import current_user

    return current_user(authorization)


def _optional_user(authorization: str | None = Header(None)) -> str | None:
    """可选登录：带有效 token 就返回用户名，没带/失效返回 None（匿名），不抛 401。"""
    if not authorization:
        return None
    try:
        return _current_user(authorization)
    except HTTPException:
        return None


def _teacher(user: str = Depends(_current_user)) -> str:
    """教师端准入：配置了 PRECHECK_TEACHERS 就只放行名单内的账号。

    为什么不是"注册即教师"：教师端能看全班稿件，任何自助注册的账号都不该自动获得。
    本地演示/课程作业不配这个变量时保持开放，部署时按需收紧。
    """
    import os

    allow = {x.strip() for x in os.environ.get("PRECHECK_TEACHERS", "").split(",") if x.strip()}
    if allow and user not in allow:
        raise HTTPException(status_code=403, detail="当前账号没有教师端权限")
    return user


# 匿名体验配额：内置示例可以直接试，但每个 IP 每小时有上限，避免匿名刷模型调用。
_ANON_WINDOW = 3600.0
_ANON_LIMIT = 10
_ANON_HITS: dict[str, list[float]] = {}


def _anon_wait(ip: str) -> int:
    """返回还需等待的秒数；0 表示这次可以用。"""
    import time

    now = time.time()
    hits = [t for t in _ANON_HITS.get(ip, ()) if now - t < _ANON_WINDOW]
    _ANON_HITS[ip] = hits
    if len(hits) >= _ANON_LIMIT:
        return int(_ANON_WINDOW - (now - hits[0])) + 1
    hits.append(now)
    return 0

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
    request: Request,
    case_id: str = Form(""),
    with_learning: str = Form("true"),
    requirement: UploadFile | None = File(None),
    submission: UploadFile | None = File(None),
    user: str | None = Depends(_optional_user),
) -> JSONResponse:
    """上传两份文档或选一个内置案例，返回报告与补练闭环。

    匿名只开放内置示例（有配额）；上传自己的稿件要求登录 ——
    否则谁都能匿名触发几十次模型调用。
    """
    if not case_id and not user:
        return JSONResponse(
            {"ok": False, "error": "上传自己的稿件需要先登录；内置示例可以直接体验"},
            status_code=401,
        )
    if not user:
        ip = request.client.host if request.client else "unknown"
        wait = _anon_wait(ip)
        if wait:
            return JSONResponse(
                {
                    "ok": False,
                    "error": f"匿名体验每小时 {_ANON_LIMIT} 次，请 {wait} 秒后再试；登录后不限次数",
                },
                status_code=429,
            )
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


MAX_UPLOAD_BYTES = 30 * 1024 * 1024        # 单个上传文件上限
MAX_ZIP_UNCOMPRESSED = 200 * 1024 * 1024   # zip 解压后总量上限
MAX_ZIP_RATIO = 200                        # 解压总量 / 压缩包大小，超过视为 zip 炸弹


def _read_upload(upload: UploadFile, limit: int = MAX_UPLOAD_BYTES) -> bytes:
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"文件过大：单个文件不能超过 {limit // (1024 * 1024)} MB")
    return data


def _save_and_parse(upload: UploadFile, tmpdir: Path, prefix: str) -> str:
    suffix = Path(upload.filename or "x.md").suffix or ".md"
    target = tmpdir / f"{prefix}{suffix}"
    target.write_bytes(_read_upload(upload))
    return parse_document(target)
_SUBMISSION_SUFFIXES = {".md", ".txt", ".docx", ".pdf"}
_ZIP_IGNORED_STEMS = {"requirement", "answer_key", "readme", "说明"}


def _collect_submission_pairs(
    submissions: list[UploadFile], tmpdir: Path, failures: list[dict[str, str]]
) -> list[tuple[str, str]]:
    """把上传的稿件展开：普通文件直接解析；zip 自动解压出里面的 docx/pdf/md/txt。

    跳过：目录、__MACOSX、隐藏文件、Office 临时文件、不支持的后缀，
    以及 requirement.* / answer_key.*（老师的要求/参考答案，不算学生稿件）。
    """
    pairs: list[tuple[str, str]] = []
    seq = 0

    def _add(name: str, data: bytes, suffix: str) -> None:
        nonlocal seq
        if len(pairs) >= 60:
            failures.append({"name": name, "error": "一次最多 60 份稿件，已忽略多余文件"})
            return
        seq += 1
        target = tmpdir / f"sub{seq}{suffix}"
        target.write_bytes(data)
        try:
            pairs.append((name, parse_document(target)))
        except DocumentParseError as exc:
            failures.append({"name": name, "error": str(exc)})

    for upload in submissions:
        name = upload.filename or f"submission_{len(pairs) + 1}"
        if Path(name).suffix.lower() == ".zip":
            raw = _read_upload(upload)
            try:
                zf = zipfile.ZipFile(io.BytesIO(raw))
            except zipfile.BadZipFile:
                failures.append({"name": name, "error": "不是有效的 zip 压缩包"})
                continue
            total = sum(i.file_size for i in zf.infolist() if not i.is_dir())
            if total > MAX_ZIP_UNCOMPRESSED:
                zf.close()
                failures.append({
                    "name": name,
                    "error": f"解压后超过 {MAX_ZIP_UNCOMPRESSED // (1024 * 1024)} MB，已拒绝",
                })
                continue
            if total and total / max(len(raw), 1) > MAX_ZIP_RATIO:
                zf.close()
                failures.append({"name": name, "error": "压缩比异常（疑似 zip 炸弹），已拒绝"})
                continue
            with zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    base = Path(info.filename).name
                    if (
                        not base
                        or base.startswith(".")
                        or base.startswith("~$")
                        or "__MACOSX" in info.filename
                    ):
                        continue
                    suffix = Path(base).suffix.lower()
                    if suffix not in _SUBMISSION_SUFFIXES:
                        continue
                    if Path(base).stem.lower() in _ZIP_IGNORED_STEMS:
                        continue
                    if info.file_size > 20 * 1024 * 1024:
                        failures.append({"name": base, "error": "文件超过 20 MB，已跳过"})
                        continue
                    _add(base, zf.read(info), suffix)
        else:
            _add(name, _read_upload(upload), Path(name).suffix or ".md")
    return pairs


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
    user: str = Depends(_current_user),
) -> JSONResponse:
    """在对话里发起一次作业检查：跑完建会话，之后走 /api/chat 追问。

    必须登录，会话按用户隔离 —— 这个接口会创建可被 /api/chat 读写的会话，
    匿名开放等于允许任何人往别人的对话里写东西。
    """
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

        # 复检：同一个对话里再传一次，和上一次比（只查当前用户自己的会话）
        previous = None
        if thread_id:
            previous = api_module._cache_get(user, thread_id) or api_module._load_session(
                user, thread_id
            )
        sid = thread_id if previous else uuid.uuid4().hex[:12]
        delta = _build_delta(previous, rows)

        api_module._write_report(sid, result.markdown, owner=user, name=submission_name)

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
        api_module._cache_put(user, sid, session)
        api_module._persist_session(user, sid, session)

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
body{margin:0;color:var(--fg);background-color:var(--bg);
  background-image:
    linear-gradient(180deg,rgba(15,17,21,.80) 0%,rgba(15,17,21,.70) 45%,rgba(15,17,21,.88) 100%),
    url("/static/bg-dark.jpg?v=2");
  background-size:cover;background-position:center;background-repeat:no-repeat;background-attachment:fixed;
  font:15px/1.7 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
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
  <div class="hint">示例可直接体验；上传自己的稿件需先登录（报告含原文定位，不对匿名开放）。</div>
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
    const h={}; const tk=localStorage.getItem('pk_token'); if(tk) h['Authorization']='Bearer '+tk;
    const r=await fetch('/api/assignment/check',{method:'POST',body:fd,headers:h});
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
    answer_key: str = Form(""),
    submissions: list[UploadFile] = File(...),
    user: str = Depends(_teacher),
):
    """教师端批量：一份要求 + 多份稿件 → 班级共性报告。

    要求文档只抽一次 rubric，全班复用（省调用，且条目编号一致才能横向统计）。
    必须登录：一次最多 60 份稿件 × 逐条判定，匿名开放等于白送算力。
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
            pairs = _collect_submission_pairs(submissions, tmp, failures)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"读取文件失败：{exc}"}, status_code=500)

    if not pairs:
        return JSONResponse(
            {"ok": False, "error": "没有可解析的稿件", "failures": failures}, status_code=400
        )

    try:
        rubric, results, dropped = await check_batch(req_text, pairs, answer_key_text=answer_key)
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


@router.get("/api/teacher/projects/{pid}/report.md")
def api_teacher_project_report(pid: str, user: str = Depends(_teacher)):
    """导出项目最近一次检查的 Markdown 报告（浏览器下载）。"""
    from urllib.parse import quote

    project = teacher_store.get_project(pid, owner=user)
    if project is None:
        return JSONResponse({"ok": False, "error": "项目不存在"}, status_code=404)
    runs = project.get("runs") or []
    if not runs:
        return JSONResponse({"ok": False, "error": "还没有检查记录，无法导出"}, status_code=404)
    md = (runs[-1].get("report_md") or "").strip()
    if not md:
        return JSONResponse({"ok": False, "error": "报告内容为空"}, status_code=404)
    filename = (project.get("name") or "检查报告") + "-检查报告.md"
    for ch in '\\/:*?"<>|':
        filename = filename.replace(ch, "_")
    return PlainTextResponse(
        md + "\n",
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/teacher", response_class=HTMLResponse)
def teacher_page() -> str:
    return TEACHER_PAGE




@router.post("/api/teacher/parse-document")
async def api_teacher_parse_document(
    file: UploadFile = File(...), user: str = Depends(_teacher)
):
    """把上传的要求/参考答案文件（docx/pdf/md/txt）解析成文本，回填到前端输入框。"""
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            text = _save_and_parse(file, Path(tmpdir), "doc")
    except DocumentParseError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"读取失败：{exc}"}, status_code=500)
    if not text.strip():
        return JSONResponse({"ok": False, "error": "文件里没有可读文字（扫描件请先做 OCR）"}, status_code=400)
    return {"ok": True, "text": text, "filename": file.filename or ""}


# ---------- 教师端：项目化管理（要求 + 检查历史） ----------


_TEACHER_CHECK_IDS = ("completeness", "answer", "similarity", "hygiene")


def _parse_checks(raw: str | None) -> list[str]:
    """把逗号分隔的模块列表规范化；None=未传（旧客户端，默认完整性），空串=一个都没选。"""
    if raw is None:
        return ["completeness"]
    picked = [x.strip() for x in raw.split(",") if x.strip()]
    return [x for x in picked if x in _TEACHER_CHECK_IDS]


@router.get("/api/teacher/projects")
def api_teacher_projects(user: str = Depends(_teacher)):
    return {"ok": True, "projects": teacher_store.list_projects(owner=user)}


@router.post("/api/teacher/projects")
async def api_teacher_project_create(
    name: str = Form(""),
    requirement_text: str = Form(""),
    answer_key: str = Form(""),
    checks: str | None = Form(None),
    plugin: str = Form(""),
    user: str = Depends(_teacher),
):
    if not requirement_text.strip():
        return JSONResponse({"ok": False, "error": "请填写老师的要求"}, status_code=400)
    picked = _parse_checks(checks)
    if not picked:
        return JSONResponse({"ok": False, "error": "请至少勾选一个检查模块"}, status_code=400)
    if "answer" in picked and not answer_key.strip():
        return JSONResponse({"ok": False, "error": "勾选了「对错」，请先填写或选择参考答案"}, status_code=400)
    if plugin:
        from .plugins import get_plugin

        if get_plugin(plugin) is None:
            return JSONResponse({"ok": False, "error": "未知的专业插件"}, status_code=400)
    project = teacher_store.create_project(
        name, requirement_text, answer_key, checks=picked, plugin=plugin, owner=user
    )
    return {"ok": True, "project": teacher_store._brief(project)}


@router.post("/api/teacher/projects/{pid}")
async def api_teacher_project_update(
    pid: str,
    name: str = Form(""),
    requirement_text: str = Form(""),
    answer_key: str = Form(""),
    checks: str | None = Form(None),
    plugin: str = Form(""),
    user: str = Depends(_teacher),
):
    current = teacher_store.get_project(pid, owner=user)
    if current is None:
        return JSONResponse({"ok": False, "error": "项目不存在"}, status_code=404)
    picked = _parse_checks(checks) if checks is not None else (current.get("checks") or ["completeness"])
    if not picked:
        return JSONResponse({"ok": False, "error": "请至少勾选一个检查模块"}, status_code=400)
    if "answer" in picked and not answer_key.strip():
        return JSONResponse({"ok": False, "error": "勾选了「对错」，请先填写或选择参考答案"}, status_code=400)
    if plugin:
        from .plugins import get_plugin

        if get_plugin(plugin) is None:
            return JSONResponse({"ok": False, "error": "未知的专业插件"}, status_code=400)
    fields: dict = {"answer_key": answer_key, "checks": picked, "plugin": plugin}
    if name.strip():
        fields["name"] = name
    if requirement_text.strip():
        fields["requirement_text"] = requirement_text
    project = teacher_store.update_project(pid, owner=user, **fields)
    return {"ok": True, "project": teacher_store._brief(project)}


@router.delete("/api/teacher/projects/{pid}")
def api_teacher_project_delete(pid: str, user: str = Depends(_teacher)):
    if not teacher_store.delete_project(pid, owner=user):
        return JSONResponse({"ok": False, "error": "项目不存在"}, status_code=404)
    return {"ok": True}


@router.get("/api/teacher/projects/{pid}")
def api_teacher_project_get(pid: str, user: str = Depends(_teacher)):
    project = teacher_store.get_project(pid, owner=user)
    if project is None:
        return JSONResponse({"ok": False, "error": "项目不存在"}, status_code=404)
    return {"ok": True, "project": project}


@router.post("/api/teacher/projects/{pid}/batch")
async def api_teacher_project_batch(
    pid: str,
    submissions: list[UploadFile] = File(...),
    user: str = Depends(_teacher),
):
    """在某个项目下跑一次班级检查，结果记入项目历史。"""
    project = teacher_store.get_project(pid, owner=user)
    if project is None:
        return JSONResponse({"ok": False, "error": "项目不存在"}, status_code=404)
    if not submissions:
        return JSONResponse({"ok": False, "error": "请至少上传一份稿件"}, status_code=400)
    if len(submissions) > 60:
        return JSONResponse({"ok": False, "error": "一次最多 60 份稿件"}, status_code=400)

    failures: list[dict[str, str]] = []
    pairs: list[tuple[str, str]] = []
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pairs = _collect_submission_pairs(submissions, tmp, failures)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"读取文件失败：{exc}"}, status_code=500)

    if not pairs:
        return JSONResponse(
            {"ok": False, "error": "没有可解析的稿件", "failures": failures}, status_code=400
        )

    checks = project.get("checks") or ["completeness"]
    use_requirement = "completeness" in checks
    answer_key_text = project.get("answer_key", "") if "answer" in checks else ""
    if "answer" in checks and not answer_key_text.strip():
        return JSONResponse({"ok": False, "error": "勾选了「对错」，但项目里没有参考答案"}, status_code=400)
    use_answer = bool(answer_key_text.strip())
    plugin_context, plugin_name = "", ""
    plugin_id = project.get("plugin") or ""
    if plugin_id:
        try:
            from .plugins import extra_tools, get_plugin  # noqa: F401

            plugin = get_plugin(plugin_id) or {}
            plugin_name = str(plugin.get("name") or plugin_id)
            knowledge_path = (plugin.get("components") or {}).get("knowledge", "")
            if knowledge_path:
                import pathlib as _pathlib

                kp = _pathlib.Path(knowledge_path)
                if kp.exists():
                    plugin_context = kp.read_text(encoding="utf-8")[:2500]
        except Exception:  # noqa: BLE001
            plugin_context, plugin_name = "", ""
    if use_requirement or use_answer:
        try:
            rubric, results, dropped = await check_batch(
                project.get("requirement_text", ""),
                pairs,
                answer_key_text=answer_key_text,
                use_requirement=use_requirement,
                plugin_context=plugin_context,
                plugin_name=plugin_name,
            )
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return JSONResponse({"ok": False, "error": f"批量检查失败：{exc}"}, status_code=500)
        summary = summarize(rubric, results)
        summary["failed"] = summary.get("failed", 0) + len(failures)
    else:
        dropped = []
        summary = {
            "students": len(pairs),
            "failed": len(failures),
            "requirement_count": 0,
            "avg_pass_rate": 0.0,
            "risk_counts": {},
            "items": [],
            "type_rows": [],
            "rows": [],
            "ranking": [],
            "answer_points": 0,
            "questions": [],
        }
    summary["checks"] = checks
    texts = dict(pairs)
    if "similarity" in checks:
        summary["similarity"] = find_similar(texts)
    if "hygiene" in checks:
        summary["hygiene"] = summarize_hygiene(texts)
    if use_requirement or use_answer:
        report_md = render_class_report(summary)
    else:
        report_md = "# 班级作业检查报告\n\n本次未勾选「完整性」或「对错」，仅做相似度/写作规范检查。\n"
    if "similarity" in checks:
        report_md += "\n\n" + render_similarity_md(summary["similarity"])
    if "hygiene" in checks:
        report_md += "\n\n" + render_hygiene_md(summary["hygiene"])
    report_html = _render_markdown(report_md)
    teacher_store.save_run(pid, summary, report_md, report_html)
    return {
        "ok": True,
        "summary": summary,
        "report": report_md,
        "report_html": report_html,
        "failures": failures,
        "dropped_items": dropped,
    }


TEACHER_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>教师端 · 作业检查管理</title>
<style>
:root{
  --bg:#0A0B0E; --bg2:#0D0F13; --panel:#12151A; --panel2:#171B21;
  --line:rgba(255,255,255,.07); --line2:rgba(255,255,255,.14);
  --fg:#E9EBEF; --dim:#98A0AA; --dim2:#6B7280;
  --accent:#E2B44B; --accent-bg:rgba(226,180,75,.10); --accent-line:rgba(226,180,75,.32);
  --amber:#E2B44B; --red:#F0645F; --green:#4FC79B; --blue:#6FB6DF;
  --top-bg:rgba(10,11,14,.82); --code-bg:#08090C; --code-fg:#C6D0DC;
  --shadow:0 20px 48px rgba(0,0,0,.55);
  --rail:64px; --side:250px;
}
html[data-theme="light"]{
  --bg:#F7F7F4; --bg2:#FCFCFA; --panel:#FFFFFF; --panel2:#F2F2EE;
  --line:rgba(22,24,28,.09); --line2:rgba(22,24,28,.18);
  --fg:#15181C; --dim:#5B626C; --dim2:#8B9099;
  --accent:#8A6212; --accent-bg:rgba(138,98,18,.08); --accent-line:rgba(138,98,18,.28);
  --amber:#8A6212; --red:#C0433E; --green:#1E7A5A; --blue:#1C6A8C;
  --top-bg:rgba(252,252,250,.86); --code-bg:#F3F3EF; --code-fg:#2B323A;
  --shadow:0 18px 44px rgba(30,35,45,.12);
}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;color:var(--fg);background-color:var(--bg);
  background-image:
    linear-gradient(180deg,rgba(10,11,14,.74) 0%,rgba(10,11,14,.60) 42%,rgba(10,11,14,.84) 100%),
    radial-gradient(1100px 520px at 88% -12%, var(--accent-bg), transparent 62%),
    url("/static/bg-dark.jpg?v=2");
  background-size:cover;background-position:center;background-repeat:no-repeat;background-attachment:fixed;
  font:14px/1.62 "Segoe UI Variable Text","Segoe UI",system-ui,"PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased}
html[data-theme="light"] body{
  background-image:
    linear-gradient(180deg,rgba(247,247,244,.76) 0%,rgba(247,247,244,.62) 42%,rgba(247,247,244,.88) 100%),
    radial-gradient(1100px 520px at 88% -12%, var(--accent-bg), transparent 62%),
    url("/static/bg-light.jpg?v=2");
}
body.over{outline:2px dashed var(--accent);outline-offset:-8px}
.shell{display:flex;height:100%;min-width:0}

/* rail */
.rail{width:var(--rail);flex:none;display:flex;flex-direction:column;align-items:center;padding:12px 0;
  border-right:1px solid var(--line);background:var(--bg2)}
/* 侧栏半透明玻璃：背景照片透出层次，正文卡片保持不透明保证可读 */
.rail,.side{background:rgba(13,15,19,.66);backdrop-filter:blur(18px)}
html[data-theme="light"] .rail,html[data-theme="light"] .side{background:rgba(252,252,250,.66)}
.logo{width:34px;height:34px;border-radius:10px;display:grid;place-items:center;background:var(--accent);color:#0A0B0E;font-weight:800;font-size:15px}
.rail h1{font-size:10.5px;color:var(--dim);margin-top:10px;letter-spacing:.06em;writing-mode:vertical-rl;text-orientation:upright;transform:rotate(180deg)}
.rail-foot{margin-top:auto;display:flex;flex-direction:column;gap:8px;align-items:center}
.tbtn{width:32px;height:32px;display:grid;place-items:center;border:0;background:transparent;color:var(--dim);border-radius:8px;cursor:pointer}
.tbtn:hover{color:var(--fg);background:var(--panel)}
.tbtn svg{width:17px;height:17px;stroke:currentColor;fill:none;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
.back{writing-mode:vertical-rl;text-orientation:upright;transform:rotate(180deg);font-size:11px;color:var(--dim);text-decoration:none;border:1px solid var(--line);border-radius:8px;padding:8px 4px;letter-spacing:.1em}
.back:hover{color:var(--accent);border-color:var(--accent-line);background:var(--accent-bg)}

/* project sidebar */
.side{width:var(--side);flex:none;display:flex;flex-direction:column;border-right:1px solid var(--line);background:var(--bg2);min-height:0}
.side-head{display:flex;align-items:center;justify-content:space-between;padding:14px 14px 10px}
.side-title{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--dim2);font-weight:600}
.newbtn{width:28px;height:28px;border-radius:8px;border:1px solid var(--line);background:var(--panel);color:var(--fg);font-size:17px;line-height:1;cursor:pointer}
.newbtn:hover{border-color:var(--accent-line);color:var(--accent);background:var(--accent-bg)}
.projects{flex:1;overflow-y:auto;padding:0 8px 12px;display:flex;flex-direction:column;gap:4px}
.pitem{position:relative;padding:9px 10px;border-radius:9px;cursor:pointer;border:1px solid transparent}
.pitem:hover{background:var(--panel);border-color:var(--line)}
.pitem.on{background:var(--panel);border-color:var(--accent-line);box-shadow:inset 0 0 0 1px var(--accent-bg)}
.pitem .pn{font-size:13px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-right:18px}
.pitem .pm{font-size:11px;color:var(--dim2);margin-top:2px}
.pitem .pdel{position:absolute;right:6px;top:8px;width:20px;height:20px;border:0;background:transparent;color:var(--dim2);cursor:pointer;border-radius:6px;font-size:14px;line-height:1;opacity:0}
.pitem:hover .pdel{opacity:1}
.pitem .pdel:hover{color:var(--red);background:rgba(240,100,95,.12)}
.pempty{color:var(--dim2);font-size:12px;padding:14px 10px;line-height:1.7}

/* main */
.main{flex:1;min-width:0;display:flex;flex-direction:column}
.top{flex:none;height:54px;padding:0 22px 0 26px;display:flex;align-items:center;gap:10px;border-bottom:1px solid var(--line);background:var(--top-bg);backdrop-filter:blur(10px)}
.top h1{margin:0;font-size:13.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.top .spacer{flex:1}
.top .who{color:var(--dim);font-size:12px}
.vbody{flex:1;min-height:0;overflow-y:auto;padding:22px 28px 60px}
.vbody > *{max-width:1120px;margin-left:auto;margin-right:auto}

/* project view */
.phead{display:flex;justify-content:space-between;align-items:flex-start;gap:14px}
.phead h2{margin:0;font-size:20px;font-weight:650;letter-spacing:-.02em}
.pmeta{color:var(--dim2);font-size:12px;margin-top:4px}
.pactions{display:flex;gap:8px;flex:none}
.btn{font-size:12.5px;padding:7px 12px;border-radius:9px;border:1px solid var(--line);background:var(--panel);color:var(--fg);cursor:pointer;font-family:inherit}
.btn:hover{border-color:var(--accent-line);color:var(--accent);background:var(--accent-bg)}
.btn.danger:hover{border-color:rgba(240,100,95,.35);color:var(--red);background:rgba(240,100,95,.1)}
.tabs{display:flex;gap:6px;margin:18px 0 14px;border-bottom:1px solid var(--line);padding-bottom:0}
.tabs button{background:transparent;border:0;border-bottom:2px solid transparent;color:var(--dim);padding:8px 14px;font-size:13.5px;cursor:pointer;font-family:inherit;margin-bottom:-1px}
.tabs button:hover{color:var(--fg)}
.tabs button.on{color:var(--fg);border-bottom-color:var(--accent);font-weight:600}

.panel{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px}
.panel h3{margin:0 0 10px;font-size:12px;color:var(--dim2);font-weight:600;letter-spacing:.08em;text-transform:uppercase}
.reqtext{font-size:13px;line-height:1.8;color:var(--dim);white-space:pre-wrap;max-height:170px;overflow:auto;border:1px solid var(--line);border-radius:10px;padding:12px 14px;background:var(--bg2)}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:14px}
@media(max-width:820px){.grid{grid-template-columns:1fr}}
.dropzone{border:1.5px dashed var(--line2);border-radius:11px;padding:22px;text-align:center;color:var(--dim);cursor:pointer;transition:.18s;background:var(--bg2)}
.dropzone:hover,.dropzone.hot{border-color:var(--accent-line);background:var(--accent-bg);color:var(--fg)}
.dropzone .dico{width:36px;height:36px;margin:0 auto 8px;border-radius:9px;display:grid;place-items:center;color:var(--accent);background:var(--accent-bg);border:1px solid var(--accent-line)}
.dropzone .dico svg{width:18px;height:18px;stroke:currentColor;fill:none;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
.dropzone .dt{font-size:12.5px;font-weight:600;color:var(--fg)}
.dropzone .ds{font-size:11px;margin-top:4px;color:var(--dim2)}
.file-list{margin-top:10px;display:flex;flex-direction:column;gap:4px;max-height:140px;overflow-y:auto}
.fitem{display:flex;align-items:center;gap:8px;padding:5px 9px;border-radius:6px;background:var(--panel2);border:1px solid var(--line);font-size:12px}
.fitem .fn{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.fitem .fs{color:var(--dim2);font-size:11px}
.fitem .fx{background:transparent;border:0;color:var(--dim2);cursor:pointer;font-size:14px;padding:2px 4px;border-radius:4px}
.fitem .fx:hover{color:var(--red);background:rgba(240,100,95,.12)}
.hint{color:var(--dim2);font-size:11.5px;margin-top:10px;line-height:1.75}
.go{display:block;margin:16px auto 0;min-width:280px;background:var(--accent);color:#0A0B0E;border:0;border-radius:10px;padding:12px 40px;font-size:14px;font-weight:650;cursor:pointer;font-family:inherit}
.go:hover:not(:disabled){filter:brightness(1.06)}
.go:disabled{opacity:.5;cursor:default}
.progress{margin-top:14px;padding:12px 16px;border-radius:10px;background:var(--panel);border:1px solid var(--line);display:none}
.progress.show{display:block}
.progress-bar{height:4px;background:var(--panel2);border-radius:3px;overflow:hidden;margin-top:8px}
.progress-fill{height:100%;background:var(--accent);border-radius:3px;width:0;transition:width .3s ease}
.progress-text{font-size:12px;color:var(--dim);margin-top:6px}
.err{color:var(--red);font-size:12.5px;margin-top:10px;white-space:pre-wrap;padding:10px 14px;background:rgba(240,100,95,.08);border:1px solid rgba(240,100,95,.25);border-radius:10px}
.err:empty{display:none}

/* result components */
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:14px 0}
@media(max-width:760px){.stats{grid-template-columns:repeat(2,1fr)}}
.stat-card{padding:14px 16px;border-radius:12px;background:var(--panel);border:1px solid var(--line)}
.stat-card .n{font-size:26px;font-weight:700;line-height:1;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.stat-card .l{font-size:11.5px;color:var(--dim);margin-top:5px}
.stat-card.loss .n{color:var(--red)}
.stat-card.warn .n{color:var(--amber)}
.stat-card.ok .n{color:var(--green)}
.stat-card.total .n{color:var(--blue)}
.res-grid{display:grid;grid-template-columns:1.15fr .85fr;gap:14px;margin-top:14px}
@media(max-width:900px){.res-grid{grid-template-columns:1fr}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px 20px}
.card h3{margin:0 0 14px;font-size:12px;color:var(--dim2);font-weight:600;letter-spacing:.08em;text-transform:uppercase}
.bars{display:flex;flex-direction:column;gap:12px}
.bar-row{display:grid;grid-template-columns:minmax(0,1fr) 110px 48px;gap:10px;align-items:center}
.bar-label{font-size:12.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar-label .tag{font-size:10.5px;color:var(--dim2);margin-left:6px}
.bar-track{height:7px;background:var(--panel2);border-radius:6px;overflow:hidden}
.bar-fill{height:100%;border-radius:6px;background:var(--red)}
.bar-fill.warn{background:var(--amber)}
.bar-fill.ok{background:var(--green)}
.bar-val{font-size:12px;font-variant-numeric:tabular-nums;color:var(--dim);text-align:right}
.advice-line{font-size:11.5px;color:var(--dim2);margin:-6px 0 4px 2px;line-height:1.55}
.type-row{display:grid;grid-template-columns:120px 1fr 56px;gap:10px;align-items:center;margin-bottom:10px;font-size:12.5px}
.rank-row{display:grid;grid-template-columns:30px minmax(0,1fr) 100px 64px;gap:10px;align-items:center;padding:8px 0;border-bottom:1px solid var(--line);font-size:12.5px}
.rank-row:last-child{border-bottom:0}
.rank-no{width:24px;height:24px;border-radius:50%;display:grid;place-items:center;font-size:11px;font-weight:700;background:var(--panel2);color:var(--dim)}
.rank-row.top1 .rank-no{background:var(--accent-bg);color:var(--accent);border:1px solid var(--accent-line)}
.rank-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;text-align:center}
.badge.high{background:rgba(240,100,95,.12);color:var(--red);border:1px solid rgba(240,100,95,.3)}
.badge.mid{background:rgba(226,180,75,.12);color:var(--amber);border:1px solid var(--accent-line)}
.badge.low{background:rgba(79,199,155,.12);color:var(--green);border:1px solid rgba(79,199,155,.3)}
.advice-cards{display:flex;flex-direction:column;gap:10px;margin-top:4px}
.advice-card{display:flex;gap:10px;align-items:flex-start;padding:10px 12px;border-radius:10px;background:var(--panel2);border:1px solid var(--line);font-size:12.3px;line-height:1.62}
.advice-card .ico{flex:none;width:20px;height:20px;border-radius:6px;background:var(--accent-bg);color:var(--accent);display:grid;place-items:center;font-size:11px;font-weight:700}
.fullreport{margin-top:14px;border:1px solid var(--line);border-radius:14px;background:var(--panel)}
.fullreport summary{padding:12px 18px;cursor:pointer;font-size:12.5px;color:var(--dim);list-style:none}
.fullreport summary::-webkit-details-marker{display:none}
.fullreport summary::before{content:"▸ ";color:var(--accent)}
.fullreport[open] summary::before{content:"▾ "}
.fullreport[open] summary{border-bottom:1px solid var(--line)}
.report{background:var(--panel);border:1px solid var(--line);border-radius:0 0 14px 14px;padding:20px 24px;overflow:auto}
.report table{border-collapse:collapse;width:100%;font-size:13px;margin:12px 0}
.report th,.report td{border:1px solid var(--line);padding:7px 10px;text-align:left;vertical-align:top}
.report th{background:var(--panel2);font-weight:600;font-size:12px;color:var(--dim)}
.report h1{font-size:18px;margin:0 0 12px}
.report h2{font-size:14px;margin-top:20px;border-bottom:1px solid var(--line);padding-bottom:6px}
.report p,.report li{color:var(--dim);line-height:1.8}
.report b{color:var(--fg)}
.report code{background:var(--code-bg);color:var(--code-fg);border:1px solid var(--line);border-radius:4px;padding:1px 5px;font-size:11.5px}
.sec-note{color:var(--dim2);font-size:11.5px;margin:-8px 0 14px}
.empty{margin-top:20px;padding:48px 20px;text-align:center;border:1px dashed var(--line);border-radius:14px;color:var(--dim2)}
.empty .eico{width:42px;height:42px;margin:0 auto 12px;border-radius:11px;display:grid;place-items:center;color:var(--accent);background:var(--accent-bg);border:1px solid var(--accent-line)}
.empty .eico svg{width:20px;height:20px;stroke:currentColor;fill:none;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
.empty .et{font-size:13px;color:var(--fg);font-weight:600}
.empty .es{font-size:12px;margin-top:6px;color:var(--dim2);line-height:1.7}

/* history table */
.hist{margin-top:14px}
.hist table{width:100%;border-collapse:collapse;font-size:12.5px}
.hist th,.hist td{border-bottom:1px solid var(--line);padding:8px 10px;text-align:left}
.hist th{color:var(--dim2);font-size:11px;text-transform:uppercase;letter-spacing:.06em;font-weight:600}
.hist tr:last-child td{border-bottom:0}

/* modal */
.modal{position:fixed;inset:0;background:rgba(0,0,0,.5);backdrop-filter:blur(3px);display:none;place-items:center;z-index:50}
.modal.on{display:grid}
.mcard{width:min(620px,92vw);background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:22px;box-shadow:var(--shadow)}
.mcard h3{margin:0 0 4px;font-size:16px}
.mcard p{margin:0 0 14px;color:var(--dim2);font-size:12px}
.mcard label{display:block;font-size:11.5px;color:var(--dim2);margin:12px 0 6px;text-transform:uppercase;letter-spacing:.04em;font-weight:600}
.mcard input,.mcard textarea{width:100%;background:var(--bg2);color:var(--fg);border:1px solid var(--line);border-radius:9px;padding:10px 12px;font:13.5px/1.7 inherit;outline:none}
.mcard input:focus,.mcard textarea:focus{border-color:var(--accent-line);box-shadow:0 0 0 3px var(--accent-bg)}
.mcard textarea{min-height:110px;resize:vertical}
.mcard select{width:100%;background:var(--bg2);color:var(--fg);border:1px solid var(--line);border-radius:9px;padding:10px 12px;font:13.5px/1.7 inherit;outline:none}
.mcard select:focus{border-color:var(--accent-line);box-shadow:0 0 0 3px var(--accent-bg)}
.mrow{display:flex;align-items:center;justify-content:space-between;margin:12px 0 6px;gap:8px}
.mrow label{margin:0 !important}
.mrow .btn{padding:5px 10px;font-size:12px;flex:none}
.mhint{font-size:11px;color:var(--dim2);margin-top:4px;min-height:15px}
.checks{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:6px 0 2px}
.checks label{display:flex;align-items:center;gap:7px;font-size:12.5px;color:var(--fg);
  padding:8px 10px;border:1px solid var(--line);border-radius:9px;background:var(--bg2);cursor:pointer}
.checks input{width:auto;margin:0}
@media(max-width:600px){.checks{grid-template-columns:1fr}}
.mfoot{display:flex;justify-content:flex-end;gap:8px;margin-top:18px}
.mfoot .primary{background:var(--accent);color:#0A0B0E;border:0;border-radius:9px;padding:10px 22px;font-weight:650;cursor:pointer;font-size:13.5px}
.mfoot .primary:disabled{opacity:.5}
.toast{position:fixed;left:50%;bottom:26px;transform:translate(-50%,12px);z-index:90;background:var(--panel2);border:1px solid var(--line2);color:var(--fg);padding:10px 16px;border-radius:10px;font-size:12.8px;opacity:0;pointer-events:none;transition:.22s;box-shadow:var(--shadow)}
.toast.on{opacity:1;transform:translate(-50%,0)}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-thumb{background:rgba(255,255,255,.09);border-radius:8px;border:3px solid transparent;background-clip:padding-box}
html[data-theme="light"] ::-webkit-scrollbar-thumb{background:rgba(20,25,35,.16);background-clip:padding-box}

.sev-legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:11.5px;color:var(--dim2);margin:8px 0 2px}
.sev-legend i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;vertical-align:middle}
.sev-legend i.bad{background:var(--red)}
.sev-legend i.mid{background:var(--amber)}
.sev-legend i.ok{background:var(--green)}
.bar-val.bad{color:var(--red);font-weight:600}
.bar-val.mid{color:var(--amber);font-weight:600}
.bar-val.ok{color:var(--green);font-weight:600}
.advice-card{border-left:3px solid var(--line)}
.advice-card.bad{border-left-color:var(--red);background:rgba(240,100,95,.05)}
.advice-card.mid{border-left-color:var(--amber);background:rgba(226,180,75,.05)}
.advice-card.ok{border-left-color:var(--green);background:rgba(79,199,155,.05)}
.advice-card.bad .ico{background:rgba(240,100,95,.14);color:var(--red)}
.advice-card.mid .ico{background:rgba(226,180,75,.14);color:var(--amber)}
.advice-card.ok .ico{background:rgba(79,199,155,.14);color:var(--green)}
.stat-card{border-top:2px solid transparent}
.stat-card.loss{border-top-color:var(--red)}
.stat-card.warn{border-top-color:var(--amber)}
.stat-card.ok{border-top-color:var(--green)}
.stat-card.total{border-top-color:var(--blue)}
</style>
</head>
<body>

<div class="shell">
  <aside class="rail">
    <div class="logo">师</div>
    <h1>作业检查管理</h1>
    <div class="rail-foot">
      <a class="back" href="/" onclick="localStorage.removeItem('pk_role');">← 学生工作台</a>
      <button class="tbtn" id="themeBtn" title="切换深色 / 浅色">
        <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.2 5.2l1.4 1.4M17.4 17.4l1.4 1.4M18.8 5.2l-1.4 1.4M6.6 17.4l-1.4 1.4"/></svg>
      </button>
    </div>
  </aside>

  <aside class="side">
    <div class="side-head">
      <span class="side-title">项目</span>
      <button class="newbtn" id="newBtn" title="新建项目">＋</button>
    </div>
    <div class="projects" id="projects"></div>
  </aside>

  <div class="main">
    <div class="top">
      <h1 id="topTitle">教师端 · 作业检查管理</h1>
      <div class="spacer"></div>
      <button class="btn" id="llmBtn" style="margin-right:8px">⚙ 模型设置</button>
      <span class="who">项目化管理 · 检查 / 分析</span>
    </div>

    <div class="vbody">
      <div id="noProject" class="empty">
        <div class="eico"><svg viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg></div>
        <div class="et">还没有选中项目</div>
        <div class="es">在左侧新建一个项目：一份老师要求 + 一个班稿件。<br>每次检查都会自动记在项目下，可回看历史与趋势。</div>
        <button class="go" id="newBtn2" style="margin-top:18px">新建项目</button>
      </div>

      <div id="projView" hidden>
        <div class="phead">
          <div>
            <h2 id="pName"></h2>
            <div class="pmeta" id="pMeta"></div>
          </div>
          <div class="pactions">
            <button class="btn" id="editBtn">编辑要求</button>
            <button class="btn danger" id="delBtn">删除项目</button>
          </div>
        </div>

        <div class="tabs">
          <button data-tab="check" class="on">检查</button>
          <button data-tab="analyze">分析</button>
        </div>

        <div id="tabCheck">
          <div class="panel">
            <h3>老师的要求</h3>
            <div class="reqtext" id="reqText"></div>
            <h3 style="margin-top:14px">参考答案 / 要点（可选）</h3>
            <div class="reqtext" id="keyText"></div>
          </div>

          <div class="grid">
            <div class="panel">
              <h3>全班稿件（可多选）</h3>
              <div class="dropzone" id="subDrop">
                <div class="dico"><svg viewBox="0 0 24 24"><path d="M12 16V4M7 9l5-5 5 5"/><path d="M5 21h14"/></svg></div>
                <div class="dt">拖文件到这里，或点击选择</div>
                <div class="ds">docx / pdf / md / txt，或直接传整班 zip（自动解压，最多 60 份）</div>
              </div>
              <input type="file" id="subs" accept=".docx,.pdf,.md,.txt,.zip" multiple style="display:none">
              <div class="file-list" id="subList"></div>
            </div>
            <div class="panel">
              <h3>说明</h3>
              <div class="hint" style="margin-top:0;line-height:1.9">
                要求文档只抽一次 rubric，全班复用（条目编号一致，可横向统计）。<br>
                每份稿件跑完整两段式判定：先定位证据、再只凭证据判定。<br>
                填了参考答案时，会拆成 K1..Kn 条要点一起判——答得对不对有依据。<br>
                一次 6 份约 1–2 分钟（并发 3）。
              </div>
            </div>
          </div>

          <button class="go" id="go">开始检查</button>
          <div class="progress" id="progress">
            <div><b id="progText">正在检查…</b></div>
            <div class="progress-bar"><div class="progress-fill" id="progFill"></div></div>
            <div class="progress-text" id="progHint">并发 3 份，要求抽取 1 次</div>
          </div>
          <div class="err" id="err"></div>
          <div id="out"></div>
        </div>

        <div id="tabAnalyze" hidden>
          <div id="anBody"></div>
        </div>
      </div>
    </div>
  </div>
</div>

<div class="modal" id="modal">
  <div class="mcard">
    <h3 id="mTitle">新建项目</h3>
    <p id="mSub">一份老师要求，下面可以反复做检查与历史对比</p>
    <label>项目名称</label>
    <input id="mName" placeholder="例：数据库系统 · 课程设计">
    <div class="mrow"><label>老师的要求</label><button type="button" class="btn" id="mReqPick">从文件选择</button><input type="file" id="mReqFile" accept=".docx,.pdf,.md,.txt" hidden></div>
    <textarea id="mReq" placeholder="例：报告不少于 1500 字，须包含需求分析、数据库设计、系统实现、测试与结果分析四节…"></textarea>
    <div class="mhint" id="mReqHint"></div>
    <div class="mrow"><label>参考答案 / 要点（可选）</label><button type="button" class="btn" id="mKeyPick">从文件选择</button><input type="file" id="mKeyFile" accept=".docx,.pdf,.md,.txt" hidden></div>
    <textarea id="mKey" placeholder="例：需求分析应包含功能需求与非功能需求；数据库设计要给出 E-R 图与主要表结构…"></textarea>
    <div class="mhint" id="mKeyHint"></div>
    <div class="mrow"><label>专业插件</label></div>
    <select id="mPlugin"></select>
    <div class="mhint" id="mPluginHint"></div>
    <div class="mrow"><label>检查模块</label></div>
    <div class="checks" id="mChecks">
      <label><input type="checkbox" id="chkComplete" checked> 完整性（要求条目逐条核对）</label>
      <label><input type="checkbox" id="chkAnswer"> 对错（参考答案要点对照）</label>
      <label><input type="checkbox" id="chkSim"> 班级相似度互查（开放式作业）</label>
      <label><input type="checkbox" id="chkHyg"> 写作规范（占位符 / 标点混用）</label>
    </div>
    <div class="mfoot">
      <button class="btn" id="mCancel">取消</button>
      <button class="primary" id="mOk">创建</button>
    </div>
  </div>
</div>

<div class="modal" id="llmModal">
  <div class="mcard">
    <h3>模型设置（API Key）</h3>
    <p>只保存在你的浏览器里，随请求发给本服务，不写入服务器。不填则使用服务器端统一配置。</p>
    <label>API Key</label>
    <input id="llmKey" type="password" placeholder="sk-...">
    <label>Base URL</label>
    <input id="llmBase" value="https://api.deepseek.com/v1">
    <label>模型</label>
    <input id="llmModel" value="deepseek-chat">
    <div class="mhint" id="llmMsg"></div>
    <div class="mfoot">
      <button class="btn" id="llmTest" type="button">测试连接</button>
      <button class="btn" id="llmCancel" type="button">取消</button>
      <button class="primary" id="llmSave" type="button">保存</button>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
// 教师端必须登录：没有 token 直接回首页登录，接口侧也会再校验一次
if (!localStorage.getItem('pk_token')) location.replace('/');
const $ = (id) => document.getElementById(id);
let PROJECTS = [], PLUGINS = [], CUR = null, TAB = 'check', DROP_FILES = [], PROGRESS = 0, EDITING = null;

const TYPE_LABEL = {content:'内容/论点', format:'格式/排版', quantity:'数量/字数', cite:'引用/参考文献', other:'其他'};

function esc(s){
  return String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}
function toast(text){
  const el = $('toast'); el.textContent = text; el.classList.add('on');
  clearTimeout(toast._t); toast._t = setTimeout(() => el.classList.remove('on'), 3000);
}
const THEME_KEY = 'teacher_theme';
const ICON_SUN = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.2 5.2l1.4 1.4M17.4 17.4l1.4 1.4M18.8 5.2l-1.4 1.4M6.6 17.4l-1.4 1.4"/></svg>';
const ICON_MOON = '<svg viewBox="0 0 24 24"><path d="M20.8 13.2A8.6 8.6 0 1 1 10.8 3.2a6.9 6.9 0 0 0 10 10Z"/></svg>';
function applyTheme(t){
  document.documentElement.dataset.theme = t;
  $('themeBtn').innerHTML = t === 'light' ? ICON_SUN : ICON_MOON;
  localStorage.setItem(THEME_KEY, t);
}
applyTheme(localStorage.getItem(THEME_KEY) ||
  ((window.matchMedia && matchMedia('(prefers-color-scheme: light)').matches) ? 'light' : 'dark'));
$('themeBtn').addEventListener('click', () => {
  applyTheme(document.documentElement.dataset.theme === 'light' ? 'dark' : 'light');
});

function llmH(extra){
  const h = Object.assign({}, extra || {});
  const t = localStorage.getItem('pk_token');
  if (t) h['Authorization'] = 'Bearer ' + t;
  const k = localStorage.getItem('pk_llm_key');
  if (k){
    h['X-LLM-Key'] = k;
    h['X-LLM-Base'] = localStorage.getItem('pk_llm_base') || 'https://api.deepseek.com/v1';
    h['X-LLM-Model'] = localStorage.getItem('pk_llm_model') || 'deepseek-chat';
  }
  return h;
}
async function api(url, opts){
  opts = opts || {};
  opts.headers = llmH(opts.headers);
  const r = await fetch(url, opts);
  let j = {};
  try { j = await r.json(); } catch(e){}
  if (r.status === 401){
    localStorage.removeItem('pk_token');
    localStorage.removeItem('pk_user');
    location.href = '/';
    throw new Error('登录已失效，请重新登录');
  }
  if (!r.ok || j.ok === false) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}

/* ---------- 专业插件 ---------- */
async function loadPlugins(){
  try { const j = await api('/api/plugins'); PLUGINS = j.plugins || []; } catch(e){ PLUGINS = []; }
  const sel = $('mPlugin');
  if (sel){
    sel.innerHTML = '<option value="">通用（只按老师要求检查）</option>' +
      PLUGINS.map(p => '<option value="' + esc(p.id) + '">' + esc(p.name) +
        (p.majors && p.majors.length ? '（' + esc(p.majors.join('、')) + '）' : '') + '</option>').join('');
  }
}
function pluginDefaults(pid){
  const p = PLUGINS.find(x => x.id === pid);
  return (p && p.default_checks && p.default_checks.length) ? p.default_checks : ['completeness'];
}
function applyChecks(checks){
  $('chkComplete').checked = checks.includes('completeness');
  $('chkAnswer').checked = checks.includes('answer');
  $('chkSim').checked = checks.includes('similarity');
  $('chkHyg').checked = checks.includes('hygiene');
}
function pluginHint(pid){
  const p = PLUGINS.find(x => x.id === pid);
  $('mPluginHint').textContent = p ? (p.description || '') : '不选插件：只按老师的要求抽取条目检查（通用）';
}
$('mPlugin').addEventListener('change', () => {
  pluginHint($('mPlugin').value);
  applyChecks(pluginDefaults($('mPlugin').value));
});

/* ---------- 项目列表 ---------- */
async function loadProjects(){
  const j = await api('/api/teacher/projects');
  PROJECTS = j.projects || [];
  renderProjects();
}
function renderProjects(){
  const box = $('projects');
  if (!PROJECTS.length){ box.innerHTML = '<div class="pempty">还没有项目<br>点右上角 ＋ 新建</div>'; return; }
  box.innerHTML = PROJECTS.map(p =>
    '<div class="pitem ' + (CUR && CUR.id === p.id ? 'on' : '') + '" data-id="' + p.id + '">' +
      '<div class="pn" title="' + esc(p.name) + '">' + esc(p.name) + '</div>' +
      '<div class="pm">' + (p.runs ? (p.runs + ' 次检查 · ' + p.latest.avg_pass_rate + '%') : '未检查') + '</div>' +
      '<button class="pdel" data-del="' + p.id + '" title="删除">×</button>' +
    '</div>'
  ).join('');
}
$('projects').addEventListener('click', async (e) => {
  const del = e.target.closest('[data-del]');
  if (del){
    if (!confirm('删除这个项目？历史检查也会一起删掉。')) return;
    try { await api('/api/teacher/projects/' + del.dataset.del, { method:'DELETE' }); }
    catch(err){ toast(err.message); return; }
    if (CUR && CUR.id === del.dataset.del) CUR = null;
    await loadProjects(); showMain(); return;
  }
  const item = e.target.closest('[data-id]');
  if (item){ await openProject(item.dataset.id); }
});

async function openProject(id){
  try {
    const j = await api('/api/teacher/projects/' + id);
    CUR = j.project; TAB = 'check';
    showMain();
    renderProject();
    renderProjects();
  } catch(err){ toast(err.message); }
}

function showMain(){
  const has = !!CUR;
  $('noProject').hidden = has;
  $('projView').hidden = !has;
  $('topTitle').textContent = has ? ('教师端 · ' + CUR.name) : '教师端 · 作业检查管理';
  if (has) renderProject(); 
}

function renderProject(){
  if (!CUR) return;
  $('pName').textContent = CUR.name;
  const runs = CUR.runs || [];
  $('pMeta').textContent = '创建于 ' + (CUR.created_at || '—') + ' · ' + runs.length + ' 次检查' +
    (runs.length ? ' · 最近 ' + runs[runs.length-1].at : '') +
    (CUR.plugin ? ' · 插件：' + ((PLUGINS.find(x => x.id === CUR.plugin) || {}).name || CUR.plugin) : '');
  $('reqText').textContent = CUR.requirement_text || '（空）';
  $('keyText').textContent = CUR.answer_key || '（没填参考答案；只判「符不符合要求」）';
  selectTab(TAB);
  renderAnalysis();
}

function selectTab(tab){
  TAB = tab;
  document.querySelectorAll('.tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === tab));
  $('tabCheck').hidden = tab !== 'check';
  $('tabAnalyze').hidden = tab !== 'analyze';
  if (tab === 'analyze') renderAnalysis();
}
document.querySelectorAll('.tabs button').forEach(b => b.addEventListener('click', () => selectTab(b.dataset.tab)));

/* ---------- 新建 / 编辑 ---------- */
function openModal(editing){
  EDITING = editing || null;
  const p = EDITING;
  $('mTitle').textContent = p ? '编辑要求' : '新建项目';
  $('mSub').textContent = p ? '改完只影响之后的检查；之前的检查结果保留' : '一份老师要求，下面可以反复做检查与历史对比';
  $('mName').value = p ? p.name : '';
  $('mReq').value = p ? (p.requirement_text || '') : '';
  $('mKey').value = p ? (p.answer_key || '') : '';
  $('mReqHint').textContent = '';
  $('mKeyHint').textContent = '';
  $('mPlugin').value = p ? (p.plugin || '') : '';
  pluginHint($('mPlugin').value);
  const checks = (p && p.checks) || pluginDefaults($('mPlugin').value);
  $('chkComplete').checked = checks.includes('completeness');
  $('chkAnswer').checked = checks.includes('answer');
  $('chkSim').checked = checks.includes('similarity');
  $('chkHyg').checked = checks.includes('hygiene');
  $('mOk').textContent = p ? '保存' : '创建';
  $('mOk').disabled = false;
  $('modal').classList.add('on');
  setTimeout(() => $('mName').focus(), 60);
}
$('newBtn').addEventListener('click', () => openModal(null));
$('newBtn2').addEventListener('click', () => openModal(null));
$('editBtn').addEventListener('click', () => CUR && openModal(CUR));
$('mCancel').addEventListener('click', () => $('modal').classList.remove('on'));
$('modal').addEventListener('click', (e) => { if (e.target === $('modal')) $('modal').classList.remove('on'); });

/* ---------- 从文件读取：要求 / 参考答案（docx/pdf/md/txt） ---------- */
function bindPicker(btnId, fileId, targetId, hintId){
  const btn = $(btnId), inp = $(fileId), target = $(targetId), hint = $(hintId);
  if (!btn || !inp) return;
  btn.addEventListener('click', () => inp.click());
  inp.addEventListener('change', async () => {
    const f = inp.files[0]; if (!f) return;
    hint.textContent = '正在读取：' + f.name + ' …';
    const fd = new FormData(); fd.append('file', f);
    try {
      const j = await api('/api/teacher/parse-document', { method: 'POST', body: fd });
      target.value = j.text || '';
      hint.textContent = '已从文件读取：' + (j.filename || f.name) + '（' + (j.text || '').length + ' 字）';
    } catch(err){ hint.textContent = '读取失败：' + err.message; }
    finally { inp.value = ''; }
  });
}
bindPicker('mReqPick', 'mReqFile', 'mReq', 'mReqHint');
bindPicker('mKeyPick', 'mKeyFile', 'mKey', 'mKeyHint');
$('delBtn').addEventListener('click', async () => {
  if (!CUR) return;
  if (!confirm('删除「' + CUR.name + '」？历史检查也会一起删掉。')) return;
  try { await api('/api/teacher/projects/' + CUR.id, { method:'DELETE' }); } catch(err){ toast(err.message); return; }
  CUR = null; await loadProjects(); showMain();
});
$('mOk').addEventListener('click', async () => {
  const name = $('mName').value.trim();
  const req = $('mReq').value;
  const key = $('mKey').value;
  if (!req.trim()){ toast('请填写老师的要求'); return; }
  $('mOk').disabled = true;
  const fd = new FormData();
  fd.append('name', name || '未命名项目');
  fd.append('requirement_text', req);
  fd.append('answer_key', key);
  fd.append('plugin', $('mPlugin').value);
  const picked = [];
  if ($('chkComplete').checked) picked.push('completeness');
  if ($('chkAnswer').checked) picked.push('answer');
  if ($('chkSim').checked) picked.push('similarity');
  if ($('chkHyg').checked) picked.push('hygiene');
  if (!picked.length){ toast('请至少勾选一个检查模块'); $('mOk').disabled = false; return; }
  if (picked.includes('answer') && !key.trim()){ toast('勾选了「对错」，请先填写或选择参考答案'); $('mOk').disabled = false; return; }
  fd.append('checks', picked.join(','));
  try {
    let j;
    if (EDITING){ j = await api('/api/teacher/projects/' + EDITING.id, { method:'POST', body: fd }); }
    else { j = await api('/api/teacher/projects', { method:'POST', body: fd }); }
    $('modal').classList.remove('on');
    await loadProjects();
    const id = EDITING ? EDITING.id : j.project.id;
    await openProject(id);
    toast(EDITING ? '已保存' : '项目已创建');
  } catch(err){ toast(err.message); }
  finally { $('mOk').disabled = false; }
});

/* ---------- 文件 ---------- */
function fmtSize(b){ return b < 1024 ? b + ' B' : (b < 1048576 ? (b/1024).toFixed(1) + ' KB' : (b/1048576).toFixed(1) + ' MB'); }
function renderSubList(){
  const box = $('subList');
  if (!DROP_FILES.length){ box.innerHTML = ''; return; }
  box.innerHTML = DROP_FILES.map((f, i) =>
    '<div class="fitem"><span class="fn" title="' + esc(f.name) + '">' + esc(f.name) + '</span>' +
    '<span class="fs">' + fmtSize(f.size) + '</span>' +
    '<button class="fx" data-ri="' + i + '" title="移除">×</button></div>'
  ).join('');
}
$('subDrop').addEventListener('click', () => $('subs').click());
$('subs').addEventListener('change', e => { DROP_FILES = [...e.target.files]; renderSubList(); });
['dragenter','dragover'].forEach(ev => $('subDrop').addEventListener(ev, e => { e.preventDefault(); $('subDrop').classList.add('hot'); }));
['dragleave','drop'].forEach(ev => $('subDrop').addEventListener(ev, e => { e.preventDefault(); $('subDrop').classList.remove('hot'); }));
$('subDrop').addEventListener('drop', e => { const f = e.dataTransfer.files; if (f && f.length){ DROP_FILES = [...f]; renderSubList(); } });
$('subList').addEventListener('click', e => { const x = e.target.closest('.fx'); if (x){ DROP_FILES.splice(+x.dataset.ri, 1); renderSubList(); } });

/* ---------- 运行检查 ---------- */
$('go').addEventListener('click', async () => {
  if (!CUR){ toast('先新建或选择项目'); return; }
  const files = DROP_FILES.length ? DROP_FILES : $('subs').files;
  if (!files.length){ $('err').textContent = '请先选择稿件文件（拖拽或点击上传区）'; return; }
  $('err').textContent = '';
  const fd = new FormData();
  for (const f of files) fd.append('submissions', f);
  const total = files.length;
  $('go').disabled = true;
  $('go').textContent = '检查中，约 ' + Math.max(1, Math.ceil(total * 20 / 60)) + ' 分钟…';
  $('progress').classList.add('show');
  const fill = $('progFill'), txt = $('progText'), hint = $('progHint');
  fill.style.width = '0'; txt.textContent = '正在抽取要求文档…'; hint.textContent = '共 ' + total + ' 份稿件';
  PROGRESS = 0;
  const timer = setInterval(() => {
    PROGRESS = Math.min(95, PROGRESS + (0.5 + Math.random() * 1.2));
    fill.style.width = PROGRESS + '%';
    txt.textContent = PROGRESS < 15 ? '正在抽取要求文档…' : (PROGRESS < 80 ? '检查中 ' + Math.floor(PROGRESS) + '% · 并发 3' : '即将完成…');
  }, 400);
  try {
    const j = await api('/api/teacher/projects/' + CUR.id + '/batch', { method:'POST', body: fd });
    clearInterval(timer); fill.style.width = '100%'; txt.textContent = '完成 ✓';
    setTimeout(() => $('progress').classList.remove('show'), 500);
    DROP_FILES = []; renderSubList();
    await loadProjects();
    const pj = await api('/api/teacher/projects/' + CUR.id);
    CUR = pj.project;
    renderProject();
    selectTab('analyze');
    if (j.failures && j.failures.length) $('err').textContent = '有 ' + j.failures.length + ' 份解析失败：' + j.failures.map(f => f.name).join('、');
    toast('完成！本次 ' + ((j.summary || {}).students || total) + ' 份');
  } catch(err){
    clearInterval(timer); $('progress').classList.remove('show');
    $('err').textContent = '检查失败：' + err.message;
  } finally {
    $('go').disabled = false; $('go').textContent = '开始检查';
  }
});

/* ---------- 分析渲染 ---------- */
function riskBadge(r){
  const cls = r === '高' ? 'high' : (r === '中' ? 'mid' : 'low');
  return '<span class="badge ' + cls + '">' + esc(r || '低') + '</span>';
}

function sevOf(rate){ return (rate >= 50) ? 'bad' : (rate >= 20) ? 'mid' : 'ok'; }
function passSev(rate){ return (rate >= 80) ? 'ok' : (rate >= 60) ? 'mid' : 'bad'; }
function adviceSev(it){
  const mr = it.missing_rate || 0, pr = it.partial_rate || 0;
  if (mr >= 50) return 'bad';
  if (pr >= 50 || mr + pr >= 30) return 'mid';
  return 'ok';
}
function colorOf(sev){ return sev === 'bad' ? 'var(--red)' : sev === 'mid' ? 'var(--amber)' : 'var(--green)'; }

function renderReportInto(box, j){
  const s = j.summary || {};
  const total = s.students || 0, failed = s.failed || 0, avg = s.avg_pass_rate || 0;
  const riskMap = s.risk_counts || {};
  const high = riskMap['高'] ?? 0, reqCount = s.requirement_count || 0, answerPoints = s.answer_points || 0;
  const items = s.items || [], types = s.type_rows || [], ranking = s.ranking || [];

  let html = '<div class="stats">' +
    '<div class="stat-card total"><div class="n">' + total + '</div><div class="l">参与检查稿件</div></div>' +
    '<div class="stat-card ' + (avg >= 80 ? 'ok' : avg >= 60 ? 'warn' : 'loss') + '"><div class="n">' + avg + '%</div><div class="l">平均达标率</div></div>' +
    '<div class="stat-card ' + (high > 0 ? 'loss' : 'ok') + '"><div class="n">' + high + '</div><div class="l">高风险（硬性缺失）</div></div>' +
    '<div class="stat-card ok"><div class="n">' + reqCount + '</div><div class="l">要求条目' + (answerPoints ? '（答案要点 ' + answerPoints + '）' : '') + '</div></div>' +
  '</div>';
  html += '<div class="sev-legend"><span><i class="bad"></i>红：需重点关注</span><span><i class="mid"></i>橙：需要留意</span><span><i class="ok"></i>绿：基本达标</span></div>';

  // 按题目：错误人数（对错模式）
  if (s.questions && s.questions.length){
    html += '<div class="card" style="margin-top:14px"><h3>按题目：错误人数</h3><div class="bars">';
    s.questions.forEach(q => {
      const rate = q.error_rate || 0;
      const qc = sevOf(rate);
      html += '<div class="bar-row"><div class="bar-label">' + esc(q.label) + '</div>' +
        '<div class="bar-track"><div class="bar-fill ' + qc + '" style="width:' + rate + '%"></div></div>' +
        '<div class="bar-val ' + qc + '">' + (q.wrong || 0) + '/' + (q.total || total) + '</div></div>';
    });
    html += '</div></div>';
  }
  html += '<div class="res-grid">';
  html += '<div class="card"><h3>错误排名 · 按「缺失 + 部分达标」人数</h3>';
  if (!items.length) html += '<div class="sec-note">没有可统计的条目</div>';
  else {
    html += '<div class="bars">';
    items.slice(0, 8).forEach((it, i) => {
      const rate = it.error_rate || 0;
      const cls = sevOf(rate);
      html += '<div class="bar-row"><div class="bar-label" title="' + esc(it.desc) + '">' + (i + 1) + '. ' + esc(it.desc) +
        '<span class="tag">' + esc(TYPE_LABEL[it.type] || it.type) + '</span></div>' +
        '<div class="bar-track"><div class="bar-fill ' + cls + '" style="width:' + rate + '%"></div></div>' +
        '<div class="bar-val ' + cls + '">' + rate + '%</div></div>';
      html += '<div class="advice-line">缺 ' + (it.missing || 0) + '/' + total + '，部分 ' + (it.partial || 0) + '/' + total + ' · ' + esc(it.advice || '') + '</div>';
    });
    html += '</div>';
  }
  html += '</div>';

  html += '<div class="card"><h3>按类型看薄弱环节</h3>';
  types.forEach(t => {
    const v = t.avg_error_rate || 0;
    const tc = sevOf(v);
    html += '<div class="type-row"><div>' + esc(TYPE_LABEL[t.type] || t.type) + ' <span style="color:var(--dim2)">(' + t.count + ')</span></div>' +
      '<div class="bar-track"><div class="bar-fill ' + tc + '" style="width:' + v + '%"></div></div>' +
      '<div class="bar-val ' + tc + '">' + v + '%</div></div>';
  });
  html += '<h3 style="margin-top:20px">学生排名（达标率）</h3>';
  ranking.slice(0, 10).forEach(st => {
    html += '<div class="rank-row ' + (st.rank === 1 ? 'top1' : '') + '"><div class="rank-no">' + st.rank + '</div>' +
      '<div class="rank-name" title="' + esc(st.name) + '">' + esc(st.name) + '</div>' +
      '<div class="bar-track"><div class="bar-fill ' + passSev(st.pass_rate || 0) + '" style="width:' + (st.pass_rate || 0) + '%"></div></div>' +
      '<div>' + riskBadge(st.risk) + '</div></div>';
  });
  html += '</div></div>';

  const weak = items.filter(it => (it.error_rate || 0) > 0).slice(0, 6);
  html += '<div class="card" style="margin-top:14px"><h3>教学建议（规则生成，可逐条核对）</h3>';
  if (weak.length){
    html += '<div class="advice-cards">';
    weak.forEach(it => {
      const ac = adviceSev(it);
      html += '<div class="advice-card ' + ac + '"><div class="ico">' + (ac === 'ok' ? '✓' : '!') + '</div><div><b>' + esc(it.desc) + '</b><br>错误率 ' + it.error_rate +
        '%（缺 ' + (it.missing || 0) + '/' + total + '） · ' + esc(it.advice || '') + '</div></div>';
    });
    html += '</div>';
  } else html += '<div class="sec-note" style="color:var(--green)">所有条目均达标。</div>';
  if (failed) html += '<div class="sec-note" style="margin-top:12px">有 ' + failed + ' 份解析失败，未计入统计。</div>';
  html += '</div>';
  // 相似度互查
  if (s.similarity){
    const sim = s.similarity;
    html += '<div class="card" style="margin-top:14px"><h3>班级相似度互查 · ' + esc(sim.note || '') + '</h3>';
    if (!(sim.pairs || []).length){
      html += '<div class="sec-note" style="margin:0;color:var(--green)">没有发现相似度超过 ' + (sim.threshold || 0.6) + ' 的作业对。</div>';
    } else {
      html += '<div class="sec-note">引擎：' + esc(sim.engine || '') + ' · 阈值 ' + sim.threshold + '（统计相似度只作线索，请人工复核）</div>';
      html += '<table style="width:100%;border-collapse:collapse;font-size:12.5px">';
      html += '<tr><th style="text-align:left;padding:6px 8px;color:var(--dim2)">学生 A</th><th style="text-align:left;padding:6px 8px;color:var(--dim2)">学生 B</th><th style="text-align:left;padding:6px 8px;color:var(--dim2)">相似度</th></tr>';
      sim.pairs.slice(0, 10).forEach(pr => {
        html += '<tr><td style="padding:6px 8px;border-top:1px solid var(--line)">' + esc(pr.a) + '</td><td style="padding:6px 8px;border-top:1px solid var(--line)">' + esc(pr.b) + '</td><td style="padding:6px 8px;border-top:1px solid var(--line)"><b style="color:' + colorOf(pr.similarity >= 0.8 ? 'bad' : pr.similarity >= 0.6 ? 'mid' : 'ok') + '">' + Math.round(pr.similarity * 100) + '%</b></td></tr>';
      });
      html += '</table>';
    }
    html += '</div>';
  }
  // 写作规范
  if (s.hygiene){
    const hyg = s.hygiene;
    html += '<div class="card" style="margin-top:14px"><h3>写作规范检查（确定性规则）</h3>';
    if (!(hyg.with_issues || []).length){
      html += '<div class="sec-note" style="margin:0;color:var(--green)">未发现占位符或明显标点混用。</div>';
    } else {
      hyg.with_issues.forEach(r => {
        const detail = (r.findings || []).map(f => f.kind + '：' + f.detail).join('；');
        html += '<div class="advice-card mid" style="margin-bottom:8px"><div class="ico">!</div><div><b>' + esc(r.name) + '</b><br>' + esc(detail) + '</div></div>';
      });
    }
    html += '</div>';
  }
  if (j.report_html){
    html += '<details class="fullreport"><summary>查看完整报告（Markdown 渲染版）</summary><div class="report">' + j.report_html + '</div></details>';
  }
  box.innerHTML = html;
}

function renderAnalysis(){
  const body = $('anBody');
  if (!CUR) { body.innerHTML = ''; return; }
  const runs = CUR.runs || [];
  if (!runs.length){
    body.innerHTML = '<div class="empty"><div class="eico"><svg viewBox="0 0 24 24"><path d="M4 19V5M4 19h16M8 15v-4M12 15V8M16 15v-6"/></svg></div>' +
      '<div class="et">还没有检查记录</div><div class="es">在「检查」里上传一个班的稿件，跑完这里会出现分析——<br>错误排名、薄弱类型、学生排名与教学建议。</div></div>';
    return;
  }
  const latest = runs[runs.length - 1];
  const s = latest.summary || {};
  let html = '';
  html += '<div class="card" style="margin-bottom:14px"><div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:6px"><h3 style="margin:0">分析 · ' + esc(CUR.name) + '</h3><button class="btn" id="exportBtn" type="button">导出报告（.md）</button></div>' +
    '<div class="sec-note" style="margin:0 0 6px">最近一次：' + esc(latest.at) + ' · ' + latest.students + ' 份 · 平均达标率 ' + latest.avg_pass_rate + '%</div>' +
    '<div class="hist"><table><thead><tr><th>时间</th><th>份数</th><th>平均达标率</th><th>高风险</th><th>较上次</th></tr></thead><tbody>';
  let prevAvg = null;
  runs.forEach(r => {
    let delta = '';
    if (prevAvg !== null){
      const d = Math.round((r.avg_pass_rate - prevAvg) * 10) / 10;
      delta = d > 0 ? '<span style="color:var(--green)">+' + d + ' 点</span>' : (d < 0 ? '<span style="color:var(--red)">' + d + ' 点</span>' : '持平');
    } else delta = '—';
    html += '<tr><td>' + esc(r.at) + '</td><td>' + r.students + '</td><td>' + r.avg_pass_rate + '%</td><td>' + (r.high_risk ?? 0) + '</td><td>' + delta + '</td></tr>';
    prevAvg = r.avg_pass_rate;
  });
  html += '</tbody></table></div></div>';
  html += '<div id="anDetail"></div>';
  body.innerHTML = html;
  renderReportInto($('anDetail'), { summary: s, report_html: latest.report_html || '' });
  const exportBtn = $('exportBtn');
  if (exportBtn) exportBtn.addEventListener('click', exportReportMd);
}

async function exportReportMd(){
  if (!CUR) return;
  try {
    const r = await fetch('/api/teacher/projects/' + CUR.id + '/report.md', { headers: llmH({}) });
    if (!r.ok){ const j = await r.json().catch(() => ({})); toast('导出失败：' + (j.error || ('HTTP ' + r.status))); return; }
    const txt = await r.text();
    const blob = new Blob([txt], { type: 'text/markdown;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (CUR.name || '检查报告').replace(/[\\/:*?"<>|]/g, '_') + '-检查报告.md';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    toast('已导出报告（.md）');
  } catch(e){ toast('导出失败：' + e.message); }
}

/* ---------- 模型设置 ---------- */
function llmOpenModal(){
  $('llmKey').value = localStorage.getItem('pk_llm_key') || '';
  $('llmBase').value = localStorage.getItem('pk_llm_base') || 'https://api.deepseek.com/v1';
  $('llmModel').value = localStorage.getItem('pk_llm_model') || 'deepseek-chat';
  $('llmMsg').textContent = '';
  $('llmModal').classList.add('on');
}
function llmSaveLocal(){
  localStorage.setItem('pk_llm_key', $('llmKey').value.trim());
  localStorage.setItem('pk_llm_base', $('llmBase').value.trim() || 'https://api.deepseek.com/v1');
  localStorage.setItem('pk_llm_model', $('llmModel').value.trim() || 'deepseek-chat');
}
$('llmBtn').addEventListener('click', llmOpenModal);
$('llmCancel').addEventListener('click', () => $('llmModal').classList.remove('on'));
$('llmModal').addEventListener('click', e => { if (e.target === $('llmModal')) $('llmModal').classList.remove('on'); });
$('llmSave').addEventListener('click', () => { llmSaveLocal(); $('llmModal').classList.remove('on'); toast('已保存到本浏览器'); });
$('llmTest').addEventListener('click', async () => {
  llmSaveLocal();
  const m = $('llmMsg'); m.textContent = '正在测试…'; m.style.color = 'var(--dim2)';
  try {
    const r = await fetch('/api/llm/test', { method: 'POST', headers: llmH({}) });
    const j = await r.json();
    m.textContent = j.ok ? ('连接成功：' + (j.reply || 'OK')) : ('失败：' + (j.error || '未知错误'));
    m.style.color = j.ok ? 'var(--green)' : 'var(--red)';
  } catch(err){ m.textContent = '失败：' + err.message; m.style.color = 'var(--red)'; }
});

loadPlugins().then(() => loadProjects()).then(() => showMain());
</script>
</body></html>
"""
