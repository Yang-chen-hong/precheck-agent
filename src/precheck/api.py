"""HTTP API + Web 入口。

与 CLI 共用 `pipeline.scan_zip`：同一个提交包，命令行和网页必须得到同一份结论。

端点：
  GET  /                 Web 页面（上传 → 预检 → 看报告）
  POST /api/check        上传 zip，跑确定性规则；可选 deep=true 跑语义层
  GET  /api/report/{id}  取 markdown 报告
  GET  /healthz          健康检查
"""
from __future__ import annotations

import json
import tempfile
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from . import __version__
from .chat import answer as chat_answer
from .chat import build_session
from .pipeline import findings_to_dict, scan_zip, stats_of
from .report import render_markdown
from .router import decide

app = FastAPI(title="Precheck Agent", version=__version__)
REPORT_DIR = Path("reports")
SESSION_DIR = REPORT_DIR / "sessions"

# 会话：一次检查一份，供追问使用。内存缓存 + 磁盘落盘，重启后历史会话仍可继续追问。
SESSIONS: dict[str, dict] = {}


def _persist_session(sid: str, session: dict) -> None:
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    (SESSION_DIR / f"{sid}.json").write_text(
        json.dumps(session, ensure_ascii=False), encoding="utf-8"
    )


def _load_session(sid: str) -> dict | None:
    path = SESSION_DIR / f"{sid}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------- 端点 ----------

@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok", "version": __version__}


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return INDEX_HTML.replace("__VER__", __version__)


@app.post("/api/check")
def api_check(
    file: UploadFile = File(...),
    route: str = Form("fast"),
    deep: bool = Form(False),
) -> dict:
    """上传一个提交包做预检。

    - route=off/safe/fast：自适应路由策略（见 precheck.router）
    - deep=false（默认）：只跑确定性层，秒回；deep=true 才调用 LLM 判语义
    """
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="只接受 .zip 提交包")
    if route not in {"off", "safe", "fast"}:
        raise HTTPException(status_code=400, detail="route 只能是 off / safe / fast")

    with tempfile.TemporaryDirectory(prefix="precheck-api-") as tmp:
        zip_path = Path(tmp) / "submission.zip"
        zip_path.write_bytes(file.file.read())
        try:
            findings, meta = scan_zip(zip_path)
        except Exception as exc:  # noqa: BLE001 - 坏 zip 是常见输入，返回 400 而不是 500
            raise HTTPException(status_code=400, detail=f"解包/扫描失败：{type(exc).__name__}: {exc}") from exc

        decision = decide(findings, route) if route != "off" else None
        verdicts: list[dict] = []
        ran_llm = False

        if deep and (decision is None or decision.run_llm):
            try:
                verdicts = _run_agent(zip_path)
            except Exception as exc:  # noqa: BLE001 - 没配 key / 模型不可用
                raise HTTPException(
                    status_code=400,
                    detail=f"语义层不可用：{type(exc).__name__}: {exc}（可先用 deep=false 只跑规则层）",
                ) from exc
            ran_llm = True

        if decision is not None and not decision.run_llm:
            note = decision.reason
        elif ran_llm:
            note = "已运行语义层（deep=true）"
        else:
            note = "未运行语义层（deep=false），R07–R10 未判定"

        semantic_total = 4 if (ran_llm or (decision is not None and decision.semantic_applicable)) else 0
        rid = uuid.uuid4().hex[:12]
        markdown = render_markdown(
            findings, meta,
            zip_name=file.filename or "submission.zip",
            semantic_notes=verdicts,
            semantic_total=semantic_total,
        )
        REPORT_DIR.mkdir(exist_ok=True)
        (REPORT_DIR / f"{rid}.md").write_text(markdown, encoding="utf-8")

        # 建会话：后续追问都基于这一份结果，避免重复解包
        stats = stats_of(findings)
        items = findings_to_dict(findings)
        session_id = uuid.uuid4().hex[:12]
        session = build_session(
            items, stats, ran_llm,
            zip_name=file.filename or "submission.zip",
            route_note=note,
        )
        session["created_at"] = time.time()
        session["report_id"] = rid
        SESSIONS[session_id] = session
        _persist_session(session_id, session)

    return {
        "report_id": rid,
        "report_url": f"/api/report/{rid}",
        "verdicts": verdicts,
        "route": route,
        "route_note": note,
        "ran_llm": ran_llm,
        "session_id": session_id,
        "stats": stats,
        "findings": items,
    }


class ChatIn(BaseModel):
    session_id: str
    question: str


@app.get("/api/sessions")
def api_sessions() -> list[dict]:
    """历史会话列表（磁盘上的，重启也在）。"""
    if not SESSION_DIR.exists():
        return []
    out: list[dict] = []
    for p in SESSION_DIR.glob("*.json"):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        st = s.get("stats", {})
        out.append({
            "session_id": p.stem,
            "zip_name": s.get("zip_name", ""),
            "created_at": s.get("created_at", 0),
            "report_id": s.get("report_id", ""),
            "critical": st.get("critical", 0),
            "warning": st.get("warning", 0),
            "suggestion": st.get("suggestion", 0),
        })
    out.sort(key=lambda x: x["created_at"], reverse=True)
    return out


@app.post("/api/chat")
def api_chat(payload: ChatIn) -> dict:
    """对本次检查结果追问。规则类问题走检索，开放问题走模型（失败自动降级）。"""
    session = SESSIONS.get(payload.session_id) or _load_session(payload.session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在，请重新上传提交包")
    SESSIONS[payload.session_id] = session
    return chat_answer(session, payload.question)


@app.get("/api/report/{report_id}", response_class=PlainTextResponse)
def api_report(report_id: str) -> str:
    path = REPORT_DIR / f"{report_id}.md"
    if not path.exists():
        raise HTTPException(status_code=404, detail="报告不存在")
    return path.read_text(encoding="utf-8")


# ---------- 语义层（按需延迟导入，没装 key 也不影响规则层） ----------

def _run_agent(zip_path: Path) -> list[dict]:
    from .cli import TASK_TEMPLATE
    from .config import load_settings
    from .kernel.budget import Budget
    from .kernel.loop import AgentLoop
    from .llm.client import build_provider
    from .tools.base import LocalToolbox
    from .trace.recorder import TraceRecorder

    toolbox = LocalToolbox()
    try:
        provider = build_provider(load_settings(None))
        loop = AgentLoop(provider, toolbox, recorder=TraceRecorder(), budget=Budget(max_steps=14))
        loop.run(TASK_TEMPLATE.format(zip_path=str(zip_path)))
        return toolbox.get_semantic_verdicts()
    finally:
        toolbox.close()


INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>提交包预检助手 · 交之前先聊一遍</title>
<style>
  :root{
    --bg:#0B0F14; --panel:#141B24; --panel2:#1B232E; --line:#26303D;
    --fg:#F2F5F8; --dim:#8A96A3; --dim2:#5F6B7A;
    --red:#FF5C5C; --amber:#FFB020; --blue:#4CC9F0; --green:#3DDC97;
  }
  *{box-sizing:border-box}
  html,body{height:100%}
  body{
    margin:0;color:var(--fg);background:
      radial-gradient(900px 420px at 60% -180px, rgba(255,176,32,.09), transparent 70%),
      var(--bg);
    font:15px/1.65 "Segoe UI","Microsoft YaHei",system-ui,-apple-system,sans-serif;
    -webkit-font-smoothing:antialiased;
  }
  body.over{outline:2px dashed var(--amber);outline-offset:-10px}
  .shell{display:flex;height:100%}

  /* ---------- 侧栏 ---------- */
  .side{
    width:252px;flex:none;border-right:1px solid var(--line);
    background:rgba(15,20,27,.72);display:flex;flex-direction:column;padding:16px 12px;
  }
  .side-head{display:flex;align-items:center;gap:9px;padding:2px 6px 14px}
  .logo{
    width:32px;height:32px;border-radius:9px;display:grid;place-items:center;flex:none;
    background:linear-gradient(180deg,#FFC24D,#FFA80A);color:#0B0F14;font-weight:800;font-size:16px;
  }
  .side-head b{font-size:14px;font-weight:700;letter-spacing:.2px}
  .side-head span{display:block;color:var(--dim2);font-size:11px;font-weight:400;margin-top:1px}
  .newbtn{
    width:100%;border:1px solid var(--line);background:var(--panel);color:var(--fg);
    border-radius:10px;padding:9px 12px;font-size:13.5px;font-weight:600;cursor:pointer;
    font-family:inherit;transition:.15s;text-align:left;
  }
  .newbtn:hover{border-color:var(--amber);color:var(--amber);background:rgba(255,176,32,.06)}
  .convs{flex:1;overflow-y:auto;margin-top:14px;display:flex;flex-direction:column;gap:4px}
  .conv{
    border:1px solid transparent;background:transparent;color:var(--dim);
    border-radius:9px;padding:9px 11px;cursor:pointer;text-align:left;font-family:inherit;
    transition:.15s;width:100%;
  }
  .conv:hover{background:var(--panel);color:var(--fg)}
  .conv.on{background:var(--panel2);border-color:var(--line);color:var(--fg)}
  .conv .ct{
    font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
  }
  .conv .cm{font-size:11px;color:var(--dim2);margin-top:3px;display:flex;align-items:center;gap:6px}
  .cb{font-size:10.5px;padding:0 6px;border-radius:99px;line-height:1.6}
  .cb.crit{background:rgba(255,92,92,.16);color:var(--red)}
  .cb.ok{background:rgba(61,220,151,.14);color:var(--green)}
  .cb.warn{background:rgba(255,176,32,.15);color:var(--amber)}
  .side-foot{font-size:10.5px;color:var(--dim2);padding:10px 6px 0;line-height:1.5}

  /* ---------- 主区 ---------- */
  .main{flex:1;min-width:0;display:flex;flex-direction:column}
  .top{
    flex:none;padding:14px 24px;border-bottom:1px solid var(--line);
    display:flex;align-items:center;gap:10px;background:rgba(11,15,20,.72);
    backdrop-filter:blur(8px);
  }
  .menu{display:none;background:transparent;border:1px solid var(--line);color:var(--dim);
    border-radius:8px;width:32px;height:32px;cursor:pointer;font-size:15px}
  .top h1{margin:0;font-size:14.5px;font-weight:600;letter-spacing:.2px;
    overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .top .spacer{flex:1}
  .report-link{
    color:var(--dim);font-size:12.5px;text-decoration:none;border:1px solid var(--line);
    padding:5px 11px;border-radius:8px;transition:.15s;display:none;flex:none;
  }
  .report-link:hover{color:var(--fg);border-color:#3a4757}
  .report-link.on{display:inline-block}

  /* ---------- 对话 ---------- */
  .chat{flex:1;overflow-y:auto;padding:24px}
  .inner{max-width:860px;margin:0 auto;display:flex;flex-direction:column;gap:18px}
  .row{display:flex;gap:12px;align-items:flex-start}
  .row.me{flex-direction:row-reverse}
  .avatar{
    width:30px;height:30px;border-radius:9px;flex:none;display:grid;place-items:center;
    font-size:13px;font-weight:700;background:var(--panel2);border:1px solid var(--line);color:var(--dim);
  }
  .row.me .avatar{background:rgba(255,176,32,.14);border-color:rgba(255,176,32,.3);color:var(--amber)}
  .body{min-width:0;max-width:100%}
  .body.wide{flex:1}
  .bubble{
    background:var(--panel);border:1px solid var(--line);border-radius:14px;
    padding:14px 16px;font-size:14.5px;line-height:1.7;white-space:pre-wrap;word-break:break-word;
  }
  .row.me .bubble{
    background:linear-gradient(180deg,#FFC24D,#FFAC14);color:#0B0F14;border:0;
    font-weight:600;border-bottom-right-radius:5px;
  }
  .codeblock{
    margin:10px 0 0;background:#080C11;border:1px solid var(--line);border-radius:10px;
    padding:12px 14px;overflow:auto;font-family:ui-monospace,Consolas,monospace;
    font-size:12.5px;line-height:1.65;color:#C3D0DE;position:relative;white-space:pre;
  }
  .copy{
    position:absolute;top:8px;right:8px;background:#1B232E;color:var(--dim);
    border:1px solid var(--line);border-radius:6px;font-size:11px;padding:3px 8px;
    cursor:pointer;font-family:inherit;
  }
  .copy:hover{color:var(--fg)}
  .src{font-size:11px;color:var(--dim2);margin-top:6px}

  .verdict{display:flex;gap:14px;align-items:center;padding:16px 18px;border-radius:12px;
    border:1px solid var(--line);background:var(--panel2)}
  .verdict .vic{font-size:24px;line-height:1;flex:none}
  .verdict h2{margin:0 0 2px;font-size:16.5px;font-weight:700}
  .verdict p{margin:0;color:var(--dim);font-size:12.5px}
  .verdict.bad{border-color:rgba(255,92,92,.38);background:rgba(255,92,92,.08)}
  .verdict.bad h2{color:var(--red)}
  .verdict.mid{border-color:rgba(255,176,32,.38);background:rgba(255,176,32,.08)}
  .verdict.mid h2{color:var(--amber)}
  .verdict.good{border-color:rgba(61,220,151,.35);background:rgba(61,220,151,.07)}
  .verdict.good h2{color:var(--green)}

  .cards{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:10px}
  .card{padding:12px 14px;border-radius:10px;background:var(--panel);
    border:1px solid var(--line);border-left:3px solid var(--line)}
  .card.c1{border-left-color:var(--red)}
  .card.c2{border-left-color:var(--amber)}
  .card.c3{border-left-color:var(--blue)}
  .card .n{font-size:24px;font-weight:800;line-height:1.1}
  .card.c1 .n{color:var(--red)} .card.c2 .n{color:var(--amber)} .card.c3 .n{color:var(--blue)}
  .card .l{font-size:12px;color:var(--dim);margin-top:2px}

  .issues{display:grid;gap:10px;margin-top:12px}
  .issue{padding:14px 16px;border-radius:10px;background:var(--panel);
    border:1px solid var(--line);border-left:3px solid var(--line)}
  .issue.critical{border-left-color:var(--red)}
  .issue.warning{border-left-color:var(--amber)}
  .issue.suggestion{border-left-color:var(--blue)}
  .issue-top{display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap}
  .badge{font-size:11px;font-weight:700;padding:2px 9px;border-radius:99px}
  .badge.critical{background:rgba(255,92,92,.15);color:var(--red)}
  .badge.warning{background:rgba(255,176,32,.15);color:var(--amber)}
  .badge.suggestion{background:rgba(76,201,240,.15);color:var(--blue)}
  .rid{font-size:11px;color:var(--dim2);font-family:ui-monospace,Consolas,monospace}
  .issue-title{font-size:14.5px;font-weight:600;line-height:1.55}
  .kv{margin-top:8px;font-size:13px;color:var(--dim)}
  .kv b{color:var(--fg);font-weight:600}
  .kv code{font-family:ui-monospace,Consolas,monospace;font-size:12px;color:#C9D4E2;
    background:#0D131A;border:1px solid var(--line);border-radius:5px;padding:1px 5px;word-break:break-all}
  .summary{color:var(--dim2);font-size:12px;margin-top:10px}

  .empty{margin-top:6px;padding:42px 20px;text-align:center;border:1.5px dashed var(--line);
    border-radius:16px;color:var(--dim2);transition:.18s}
  .empty .eico{width:44px;height:44px;margin:0 auto 12px;border-radius:50%;display:grid;
    place-items:center;font-size:19px;color:var(--amber);background:rgba(255,176,32,.11);
    border:1px solid rgba(255,176,32,.24)}
  .empty .et{font-size:14.5px;color:var(--dim)}
  .empty .es{font-size:12px;margin-top:6px}
  body.over .empty{border-color:var(--amber);background:rgba(255,176,32,.06)}

  .chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
  .chip{background:transparent;border:1px solid var(--line);color:var(--dim);
    padding:6px 13px;border-radius:99px;font-size:12.5px;cursor:pointer;
    font-family:inherit;transition:.15s}
  .chip:hover{border-color:var(--amber);color:var(--amber);background:rgba(255,176,32,.06)}

  /* ---------- 输入区 ---------- */
  .composer{flex:none;border-top:1px solid var(--line);background:rgba(11,15,20,.9);padding:12px 24px 16px}
  .composer .inner{max-width:860px;margin:0 auto}
  .inputbar{display:flex;align-items:flex-end;gap:8px;background:var(--panel);
    border:1px solid var(--line);border-radius:14px;padding:8px 8px 8px 10px;transition:.15s}
  .inputbar:focus-within{border-color:#3c4a5a}
  #msg{flex:1;background:transparent;border:0;outline:none;resize:none;color:var(--fg);
    font:15px/1.5 inherit;max-height:120px;padding:8px 4px}
  #msg::placeholder{color:var(--dim2)}
  .ibtn{border:0;background:transparent;color:var(--dim);cursor:pointer;font-size:17px;
    width:34px;height:34px;border-radius:9px;display:grid;place-items:center;flex:none}
  .ibtn:hover{background:var(--panel2);color:var(--fg)}
  .send{border:0;background:linear-gradient(180deg,#FFC24D,#FFA80A);color:#0B0F14;
    font-weight:700;font-size:13.5px;padding:9px 18px;border-radius:9px;cursor:pointer;flex:none}
  .send:disabled{opacity:.5;cursor:default}
  .meta-row{display:flex;align-items:center;gap:14px;margin-top:8px;font-size:11.5px;color:var(--dim2)}
  .meta-row label{display:flex;align-items:center;gap:6px;cursor:pointer}
  .meta-row input{accent-color:var(--amber);width:13px;height:13px}
  .meta-row .fname{color:var(--green);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

  .dots{display:inline-flex;gap:4px;align-items:center;height:18px}
  .dots i{width:5px;height:5px;border-radius:50%;background:var(--dim);display:block;animation:blink 1.2s infinite}
  .dots i:nth-child(2){animation-delay:.18s} .dots i:nth-child(3){animation-delay:.36s}
  @keyframes blink{0%,80%,100%{opacity:.25}40%{opacity:1}}

  @media(max-width:820px){
    .side{position:fixed;left:0;top:0;bottom:0;z-index:30;transform:translateX(-100%);
      transition:transform .2s;box-shadow:0 0 40px rgba(0,0,0,.5)}
    .side.open{transform:none}
    .menu{display:grid;place-items:center}
    .chat{padding:18px 14px}
    .composer{padding:10px 14px 14px}
    .cards{grid-template-columns:1fr 1fr}
  }
</style>
</head>
<body>

<div class="shell">
  <aside class="side" id="side">
    <div class="side-head">
      <div class="logo">检</div>
      <div><b>提交包预检</b><span>每个包一次对话</span></div>
    </div>
    <button class="newbtn" id="newChat">＋ 新对话</button>
    <div class="convs" id="convs"></div>
    <div class="side-foot">历史记录保存在本机浏览器，换包检查请点「新对话」</div>
  </aside>

  <div class="main">
    <div class="top">
      <button class="menu" id="menu">☰</button>
      <h1 id="title">新对话</h1>
      <div class="spacer"></div>
      <a class="report-link" id="reportLink" href="#" target="_blank">完整报告</a>
    </div>

    <main class="chat" id="chat">
      <div class="inner" id="inner"></div>
    </main>

    <footer class="composer">
      <div class="inner">
        <div class="inputbar">
          <button class="ibtn" id="attach" title="上传提交包（.zip）">＋</button>
          <input type="file" id="file" accept=".zip" hidden>
          <textarea id="msg" rows="1" placeholder="问我：先改哪个？R02 是什么意思？README 怎么写？"></textarea>
          <button class="send" id="send">发送</button>
        </div>
        <div class="meta-row">
          <label><input type="checkbox" id="deep"> 深入检查（让 AI 读报告正文，约 7 秒）</label>
          <span class="fname" id="fname"></span>
        </div>
      </div>
    </footer>
  </div>
</div>

<script>
const $ = (id) => document.getElementById(id);
const inner = $('inner');
const STORE = 'precheck_convs_v1';

let convs = [];
let cur = null;

const SEV = {
  critical:{label:'必须改', cls:'critical'},
  warning:{label:'需要改', cls:'warning'},
  suggestion:{label:'可选', cls:'suggestion'}
};
const SEMDESC = {
  R07:'报告写了「实验目的」（为什么做这个实验）',
  R08:'报告写了「实验原理」（依据什么原理）',
  R09:'报告写了「实现过程」（具体怎么做的）',
  R10:'报告做了「结果分析」（得出了什么结论）'
};

function esc(s){
  return String(s == null ? '' : s)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
function fmt(t){ return esc(t).replace(/\\n/g,'<br>'); }

/* ---------- 存储 ---------- */
function loadStore(){
  try { convs = JSON.parse(localStorage.getItem(STORE) || '[]'); } catch(e){ convs = []; }
  if (!Array.isArray(convs)) convs = [];
}
function saveStore(){
  try {
    localStorage.setItem(STORE, JSON.stringify(convs));
    if (cur) localStorage.setItem('precheck_active_v1', cur.id);
  } catch(e){ /* 超出配额就算了 */ }
}
function uid(){ return 'c' + Date.now().toString(36) + Math.random().toString(36).slice(2,5); }

/* ---------- 渲染消息 ---------- */
function renderRow(m){
  const row = document.createElement('div');
  row.className = 'row' + (m.role === 'me' ? ' me' : '');
  row.innerHTML =
    '<div class="avatar">' + (m.role === 'me' ? '我' : '检') + '</div>' +
    '<div class="body' + (m.wide ? ' wide' : '') + '">' + m.html + '</div>';
  inner.appendChild(row);
  return row;
}
function push(m){
  if (!cur) return null;
  cur.messages.push(m);
  saveStore();
  const row = renderRow(m);
  scrollBottom();
  return row;
}
function say(html, wide){ return push({role:'bot', html:html, wide:!!wide}); }
function me(html){ return push({role:'me', html:html}); }
function temp(html){
  const row = document.createElement('div');
  row.className = 'row';
  row.innerHTML = '<div class="avatar">检</div><div class="body">' + html + '</div>';
  inner.appendChild(row); scrollBottom();
  return row;
}
function scrollBottom(){
  const c = $('chat');
  requestAnimationFrame(() => { c.scrollTop = c.scrollHeight; });
}

/* ---------- 内容片段 ---------- */
function textBubble(text, opts){
  opts = opts || {};
  let h = '<div class="bubble">' + fmt(text) + (opts.code ? codeBlock(opts.code) : '') + '</div>';
  if (opts.source && opts.source !== '检索') h += '<div class="src">由模型生成 · 仅供参考</div>';
  if (opts.chips && opts.chips.length) h += chipRow(opts.chips);
  return h;
}
function codeBlock(code){
  return '<div class="codeblock">' + esc(code) + '<button class="copy">复制</button></div>';
}
function chipRow(list){
  return '<div class="chips">' +
    list.map(t => '<button class="chip">' + esc(t) + '</button>').join('') + '</div>';
}

/* ---------- 会话 ---------- */
function newConv(){
  cur = {id: uid(), sid:'', report:'', zip:'', ts: Date.now(), crit:0, messages: []};
  convs.unshift(cur);
  saveStore();
  inner.innerHTML = '';
  renderSide();
  updateHead();
  say(textBubble(
    '把提交包（.zip）拖进来，或者点左下角 ＋ 选文件。\\n' +
    '我检查完会把问题逐条列出来，你还可以继续问我「这条为什么没过」「先改哪个」。',
    {chips:['有哪些规则？','要检查哪些东西？']}
  ));
  addEmpty();
  $('msg').focus();
}

function switchConv(id){
  const c = convs.find(x => x.id === id);
  if (!c || c === cur) return;
  cur = c;
  inner.innerHTML = '';
  (c.messages || []).forEach(renderRow);
  if (!c.sid) addEmpty();
  renderSide();
  updateHead();
  scrollBottom();
  if (window.innerWidth <= 820) $('side').classList.remove('open');
}

function renderSide(){
  $('convs').innerHTML = convs.map(c => {
    const d = new Date(c.ts || Date.now());
    const t = (d.getMonth()+1) + '/' + d.getDate() + ' ' +
              String(d.getHours()).padStart(2,'0') + ':' + String(d.getMinutes()).padStart(2,'0');
    const badge = !c.sid ? ''
      : (c.crit > 0 ? '<span class="cb crit">必须改 ' + c.crit + '</span>'
        : (c.warn > 0 ? '<span class="cb warn">需改 ' + c.warn + '</span>'
                      : '<span class="cb ok">通过</span>'));
    return '<button class="conv' + (c === cur ? ' on' : '') + '" data-id="' + c.id + '">' +
      '<div class="ct">' + esc(c.zip || '新对话') + '</div>' +
      '<div class="cm">' + t + ' ' + badge + '</div></button>';
  }).join('');
}

function updateHead(){
  $('title').textContent = (cur && cur.zip) ? cur.zip : '新对话';
  const link = $('reportLink');
  if (cur && cur.report){
    link.href = cur.report;
    link.classList.add('on');
  } else {
    link.classList.remove('on');
  }
  $('fname').textContent = (cur && cur.zip) ? cur.zip : '';
}

function addEmpty(){
  const el = document.createElement('div');
  el.className = 'empty';
  el.id = 'empty';
  el.innerHTML =
    '<div class="eico">↓</div>' +
    '<div class="et">把 .zip 提交包拖进来</div>' +
    '<div class="es">也可以点左下角 ＋ 选择文件</div>';
  inner.appendChild(el);
}

/* ---------- 检查 ---------- */
async function doCheck(file){
  if (!cur) newConv();
  const e = $('empty');
  if (e) e.remove();

  cur.zip = file.name; cur.ts = Date.now(); saveStore();
  updateHead(); renderSide();

  me('<div class="bubble">📦 ' + esc(file.name) + '</div>');
  const pending = temp('<div class="bubble"><span class="dots"><i></i><i></i><i></i></span> 正在检查…</div>');

  const fd = new FormData();
  fd.append('file', file);
  fd.append('route', 'fast');
  fd.append('deep', $('deep').checked ? 'true' : 'false');

  try{
    const r = await fetch('/api/check', { method:'POST', body: fd });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    pending.remove();
    cur.sid = j.session_id;
    cur.report = j.report_url;
    cur.crit = j.stats.critical;
    cur.warn = j.stats.warning;
    saveStore(); renderSide(); updateHead();
    renderResult(j);
    setTimeout(() => ask('先改哪个？', true), 350);
  }catch(err){
    pending.remove();
    say('<div class="bubble">检查没能完成：' + esc(err.message) + '</div>');
  }
}

function card(c, n, l){
  return '<div class="card ' + c + '"><div class="n">' + n + '</div><div class="l">' + l + '</div></div>';
}
function issueHtml(f){
  const sev = SEV[f.severity] || {label:f.severity, cls:'suggestion'};
  const ev = (f.evidence || '').trim();
  const title = f.plain || f.desc;
  return '<div class="issue ' + sev.cls + '">' +
    '<div class="issue-top"><span class="badge ' + sev.cls + '">' + sev.label + '</span>' +
    '<span class="rid">' + esc(f.rule_id) + '</span></div>' +
    '<div class="issue-title">' + esc(title) + '</div>' +
    (ev ? '<div class="kv"><b>问题在哪：</b><code>' + esc(ev) + '</code></div>' : '') +
    '</div>';
}

function renderResult(j){
  const s = j.stats;
  const bad = j.findings.filter(f => f.violated);
  const must = s.critical, warn = s.warning, sug = s.suggestion;

  let cls, ic, h, p;
  if (must > 0){ cls='bad'; ic='✕'; h='不建议直接提交'; p='有 ' + must + ' 个必须改的问题，老师很可能会退回。'; }
  else if (warn > 0){ cls='mid'; ic='!'; h='可以提交，但会扣分'; p='没有致命问题，还有 ' + warn + ' 条需要改。'; }
  else if (sug > 0){ cls='good'; ic='✓'; h='可以提交'; p='只剩 ' + sug + ' 条可选建议。'; }
  else { cls='good'; ic='✓'; h='全部通过'; p='这次没有发现问题。'; }

  let html = '<div class="verdict ' + cls + '"><div class="vic">' + ic + '</div>' +
    '<div><h2>' + h + '</h2><p>' + esc(p) + '</p></div></div>';
  html += '<div class="cards">' + card('c1', must, '必须改') + card('c2', warn, '需要改') +
          card('c3', sug, '可选建议') + '</div>';

  const order = {critical:0, warning:1, suggestion:2};
  bad.sort((a,b) => (order[a.severity] ?? 3) - (order[b.severity] ?? 3));
  if (bad.length) html += '<div class="issues">' + bad.map(issueHtml).join('') + '</div>';

  let sm = '检查了 ' + s.total + ' 条规则，通过 ' + s.passed + '、未通过 ' + s.violated;
  if (!j.ran_llm) sm += '；另有 4 条内容检查需要勾选「深入检查」';
  html += '<div class="summary">' + esc(sm) + '</div>';
  html += chipRow(['先改哪个？','有哪些规则？','我能交了吗？']);

  say('<div class="bubble" style="padding:14px 16px">' + html + '</div>', true);

  if (j.verdicts && j.verdicts.length){
    const fails = j.verdicts.filter(v => v.verdict === 'fail');
    if (fails.length){
      const items = fails.map(v => {
        const d = SEMDESC[v.rule] || v.desc || '报告内容';
        const ev = (v.evidence || '').trim();
        return '<div class="issue critical"><div class="issue-top">' +
          '<span class="badge critical">必须改</span><span class="rid">' + esc(v.rule) + '</span></div>' +
          '<div class="issue-title">' + esc(d) + '</div>' +
          (ev ? '<div class="kv"><b>问题在哪：</b><code>' + esc(ev) + '</code></div>' : '') +
          '</div>';
      }).join('');
      say('<div class="bubble"><div style="margin-bottom:8px">深入检查还发现：</div>' +
          '<div class="issues">' + items + '</div></div>');
    } else {
      say('<div class="bubble">深入检查通过：实验目的、原理、过程、结果四部分都写到了。</div>');
    }
  }
}

/* ---------- 追问 ---------- */
async function ask(q, silent){
  if (!cur || !cur.sid){
    if (silent) return;
    me('<div class="bubble">' + esc(q) + '</div>');
    say(textBubble('先把提交包传上来（左下角 ＋），我检查完才能回答。', {chips:['有哪些规则？']}));
    return;
  }
  if (!silent) me('<div class="bubble">' + esc(q) + '</div>');
  const pending = temp('<div class="bubble"><span class="dots"><i></i><i></i><i></i></span></div>');

  try{
    const r = await fetch('/api/chat', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({session_id: cur.sid, question: q})
    });
    const j = await r.json();
    pending.remove();
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    say('<div class="bubble">' + fmt(j.text) +
        (j.code ? codeBlock(j.code) : '') + '</div>' +
        (j.source && j.source !== '检索' ? '<div class="src">由模型生成 · 仅供参考</div>' : '') +
        (j.chips && j.chips.length ? chipRow(j.chips) : ''));
  }catch(err){
    pending.remove();
    say('<div class="bubble">没回答上来：' + esc(err.message) + '</div>');
  }
}

/* ---------- 事件（委托，历史消息里的按钮也能用） ---------- */
inner.addEventListener('click', e => {
  const chip = e.target.closest('.chip');
  if (chip){ ask(chip.textContent); return; }
  const cp = e.target.closest('.copy');
  if (cp){
    const box = cp.parentElement;
    const code = box.childNodes[0] ? box.childNodes[0].textContent : '';
    navigator.clipboard.writeText(code).then(() => {
      cp.textContent = '已复制';
      setTimeout(() => { cp.textContent = '复制'; }, 1400);
    });
  }
});

$('convs').addEventListener('click', e => {
  const b = e.target.closest('.conv');
  if (b) switchConv(b.dataset.id);
});

$('newChat').addEventListener('click', () => {
  newConv();
  if (window.innerWidth <= 820) $('side').classList.remove('open');
});
$('menu').addEventListener('click', () => $('side').classList.toggle('open'));

$('attach').addEventListener('click', () => $('file').click());
$('file').addEventListener('change', e => {
  const f = e.target.files[0];
  if (f) doCheck(f);
  e.target.value = '';
});

$('send').addEventListener('click', () => {
  const v = $('msg').value.trim();
  if (!v) return;
  $('msg').value = '';
  $('msg').style.height = 'auto';
  ask(v);
});
$('msg').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey){ e.preventDefault(); $('send').click(); }
});
$('msg').addEventListener('input', e => {
  e.target.style.height = 'auto';
  e.target.style.height = Math.min(e.target.scrollHeight, 120) + 'px';
});

['dragenter','dragover'].forEach(ev => document.addEventListener(ev, e => {
  e.preventDefault(); document.body.classList.add('over');
}));
['dragleave','drop'].forEach(ev => document.addEventListener(ev, e => {
  e.preventDefault();
  if (ev === 'drop' || e.target === document.documentElement) document.body.classList.remove('over');
}));
document.addEventListener('drop', e => {
  const f = e.dataTransfer && e.dataTransfer.files[0];
  if (f && f.name.toLowerCase().endsWith('.zip')) doCheck(f);
});

/* ---------- 启动 ---------- */
loadStore();
if (convs.length){
  const aid = localStorage.getItem('precheck_active_v1');
  cur = convs.find(c => c.id === aid) || convs[0];
  inner.innerHTML = '';
  (cur.messages || []).forEach(renderRow);
  if (!cur.sid) addEmpty();
  renderSide();
  updateHead();
  scrollBottom();
} else {
  newConv();
}
</script>
</body>
</html>
"""
