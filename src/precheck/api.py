"""HTTP API + Web 入口。

与 CLI 共用 `pipeline.scan_zip`：同一个提交包，命令行和网页必须得到同一份结论。

端点：
  GET  /                 Web 页面（上传 → 预检 → 看报告）
  POST /api/check        上传 zip，跑确定性规则；可选 deep=true 跑语义层
  GET  /api/report/{id}  取 markdown 报告
  GET  /healthz          健康检查
"""
from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse

from . import __version__
from .pipeline import findings_to_dict, scan_zip, stats_of
from .report import render_markdown
from .router import decide

app = FastAPI(title="Precheck Agent", version=__version__)
REPORT_DIR = Path("reports")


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

    return {
        "report_id": rid,
        "report_url": f"/api/report/{rid}",
        "verdicts": verdicts,
        "route": route,
        "route_note": note,
        "ran_llm": ran_llm,
        "stats": stats_of(findings),
        "findings": findings_to_dict(findings),
    }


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
<title>提交包预检 · 交之前先自己查一遍</title>
<style>
  :root{
    --bg:#0B0F14; --panel:#141B24; --panel2:#1B232E; --line:#26303D;
    --fg:#F2F5F8; --dim:#8A96A3; --dim2:#5F6B7A;
    --red:#FF5C5C; --amber:#FFB020; --blue:#4CC9F0; --green:#3DDC97;
    --r:14px;
  }
  *{box-sizing:border-box}
  html,body{height:100%}
  body{
    margin:0; color:var(--fg);
    background:
      radial-gradient(1000px 460px at 50% -140px, rgba(255,176,32,.11), transparent 72%),
      radial-gradient(700px 320px at 88% 4%, rgba(76,201,240,.07), transparent 70%),
      var(--bg);
    font:15px/1.65 "Segoe UI","Microsoft YaHei",system-ui,-apple-system,sans-serif;
    -webkit-font-smoothing:antialiased;
  }
  .wrap{max-width:900px;margin:0 auto;padding:56px 22px 90px}

  /* ---------- 顶部 ---------- */
  .kicker{
    display:inline-block;font-size:12px;letter-spacing:.14em;color:var(--amber);
    text-transform:uppercase;margin-bottom:14px;font-weight:600;
  }
  h1{font-size:34px;line-height:1.25;margin:0 0 12px;letter-spacing:.5px;font-weight:700}
  .lead{margin:0;color:var(--dim);font-size:15.5px;max-width:640px}
  .lead b{color:var(--fg);font-weight:600}

  /* ---------- 上传区 ---------- */
  .drop{
    display:block;margin-top:32px;padding:38px 24px;text-align:center;cursor:pointer;
    background:linear-gradient(180deg,rgba(255,255,255,.022),rgba(255,255,255,0)) ,var(--panel);
    border:1.5px dashed var(--line);border-radius:var(--r);
    transition:border-color .18s, background .18s, transform .18s;
  }
  .drop:hover{border-color:#3a4757;background:var(--panel2)}
  .drop.over{border-color:var(--amber);background:rgba(255,176,32,.07);transform:translateY(-1px)}
  .drop-ico{
    width:46px;height:46px;margin:0 auto 14px;border-radius:50%;
    display:grid;place-items:center;font-size:20px;color:var(--amber);
    background:rgba(255,176,32,.12);border:1px solid rgba(255,176,32,.25);
  }
  .drop-t{font-size:16px;font-weight:600}
  .drop-t .link{color:var(--amber);text-decoration:underline;text-underline-offset:3px}
  .drop-s{color:var(--dim2);font-size:12.5px;margin-top:6px}
  .drop-file{
    display:none;margin-top:14px;font-size:13.5px;color:var(--green);font-weight:600;
    word-break:break-all;
  }
  .drop.has .drop-file{display:block}
  .drop.has .drop-ico{color:var(--green);background:rgba(61,220,151,.12);border-color:rgba(61,220,151,.3)}

  /* ---------- 按钮 / 高级 ---------- */
  .actions{display:flex;align-items:center;gap:14px;margin-top:18px;flex-wrap:wrap}
  .btn{
    appearance:none;border:0;border-radius:10px;padding:13px 30px;font-size:15px;font-weight:700;
    color:#0B0F14;background:linear-gradient(180deg,#FFC24D,#FFA80A);cursor:pointer;
    letter-spacing:.03em;box-shadow:0 6px 18px rgba(255,176,32,.22);
    transition:filter .16s, transform .16s;
  }
  .btn:hover:not(:disabled){filter:brightness(1.06);transform:translateY(-1px)}
  .btn:disabled{opacity:.55;cursor:default;box-shadow:none}
  details.adv{color:var(--dim);font-size:13.5px}
  details.adv summary{cursor:pointer;user-select:none;list-style:none;color:var(--dim2)}
  details.adv summary::-webkit-details-marker{display:none}
  details.adv summary:before{content:"＋ ";color:var(--dim2)}
  details.adv[open] summary:before{content:"－ ";}
  details.adv[open] summary{color:var(--dim)}
  .adv-body{
    margin-top:12px;padding:16px 18px;background:var(--panel);border:1px solid var(--line);
    border-radius:12px;display:grid;gap:14px;
  }
  .adv-row{display:flex;gap:10px;align-items:flex-start}
  .adv-row input[type=checkbox]{margin-top:4px;accent-color:var(--amber);width:16px;height:16px}
  .adv-row label{color:var(--fg);font-size:13.5px;cursor:pointer}
  .adv-row .hint{display:block;color:var(--dim2);font-size:12px;margin-top:2px}
  select{
    background:var(--panel2);color:var(--fg);border:1px solid var(--line);
    border-radius:8px;padding:9px 12px;font-size:13.5px;font-family:inherit;width:100%;
  }

  /* ---------- 加载 ---------- */
  .loading{display:none;margin-top:26px;color:var(--dim);font-size:14px}
  .loading.on{display:block}
  .bar{height:3px;border-radius:99px;background:var(--line);overflow:hidden;margin-top:10px}
  .bar i{
    display:block;height:100%;width:38%;border-radius:99px;
    background:linear-gradient(90deg,transparent,var(--amber),transparent);
    animation:sweep 1.1s infinite ease-in-out;
  }
  @keyframes sweep{0%{transform:translateX(-110%)}100%{transform:translateX(320%)}}

  /* ---------- 结论横幅 ---------- */
  .verdict{
    margin-top:34px;padding:22px 24px;border-radius:var(--r);border:1px solid var(--line);
    display:flex;gap:18px;align-items:center;background:var(--panel);
  }
  .verdict .vic{font-size:30px;line-height:1;flex:none}
  .verdict h2{margin:0 0 3px;font-size:19px;font-weight:700;letter-spacing:.4px}
  .verdict p{margin:0;color:var(--dim);font-size:13.5px}
  .verdict.bad{border-color:rgba(255,92,92,.38);background:linear-gradient(180deg,rgba(255,92,92,.09),var(--panel))}
  .verdict.bad h2{color:var(--red)}
  .verdict.mid{border-color:rgba(255,176,32,.38);background:linear-gradient(180deg,rgba(255,176,32,.09),var(--panel))}
  .verdict.mid h2{color:var(--amber)}
  .verdict.good{border-color:rgba(61,220,151,.35);background:linear-gradient(180deg,rgba(61,220,151,.08),var(--panel))}
  .verdict.good h2{color:var(--green)}

  /* ---------- 数字卡 ---------- */
  .cards{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:14px}
  .card{
    padding:16px 18px;border-radius:12px;background:var(--panel);
    border:1px solid var(--line);border-left:3px solid var(--line);
  }
  .card.c1{border-left-color:var(--red)}
  .card.c2{border-left-color:var(--amber)}
  .card.c3{border-left-color:var(--blue)}
  .card .n{font-size:28px;font-weight:800;line-height:1.1}
  .card.c1 .n{color:var(--red)}
  .card.c2 .n{color:var(--amber)}
  .card.c3 .n{color:var(--blue)}
  .card .l{font-size:13px;color:var(--dim);margin-top:4px}
  .card .h{font-size:11.5px;color:var(--dim2);margin-top:2px}

  .summary{margin-top:14px;color:var(--dim);font-size:13px}

  /* ---------- 问题卡片 ---------- */
  .issues{margin-top:30px;display:grid;gap:12px}
  .sec-t{font-size:13px;letter-spacing:.1em;color:var(--dim2);text-transform:uppercase;font-weight:700}
  .issue{
    padding:18px 20px;border-radius:12px;background:var(--panel);
    border:1px solid var(--line);border-left:3px solid var(--line);
  }
  .issue.critical{border-left-color:var(--red)}
  .issue.warning{border-left-color:var(--amber)}
  .issue.suggestion{border-left-color:var(--blue)}
  .issue-top{display:flex;align-items:center;gap:10px;margin-bottom:8px;flex-wrap:wrap}
  .badge{
    font-size:11.5px;font-weight:700;padding:3px 10px;border-radius:99px;letter-spacing:.05em;
  }
  .badge.critical{background:rgba(255,92,92,.15);color:var(--red)}
  .badge.warning{background:rgba(255,176,32,.15);color:var(--amber)}
  .badge.suggestion{background:rgba(76,201,240,.15);color:var(--blue)}
  .rid{font-size:11.5px;color:var(--dim2);font-family:ui-monospace,Consolas,monospace}
  .issue-title{font-size:15.5px;font-weight:600;line-height:1.5}
  .kv{margin-top:10px;font-size:13.5px;color:var(--dim);display:grid;gap:5px}
  .kv b{color:var(--fg);font-weight:600}
  .kv code{
    font-family:ui-monospace,Consolas,monospace;font-size:12.5px;color:#C9D4E2;
    background:#0D131A;border:1px solid var(--line);border-radius:5px;
    padding:1px 6px;word-break:break-all;
  }
  .fix{margin-top:10px;padding:10px 12px;border-radius:8px;background:rgba(61,220,151,.06);
       border:1px solid rgba(61,220,151,.16);font-size:13px;color:#BFE9D6}
  .fix b{color:var(--green)}

  /* ---------- 提示 ---------- */
  .tip{
    margin-top:12px;padding:14px 16px;border-radius:10px;font-size:13.5px;
    background:rgba(76,201,240,.06);border:1px solid rgba(76,201,240,.18);color:#BFE4F2;
  }
  .tip b{color:var(--blue)}

  /* ---------- 完整报告 ---------- */
  details.raw{margin-top:26px;color:var(--dim);font-size:13px}
  details.raw summary{cursor:pointer;color:var(--dim2)}
  pre{
    margin-top:12px;background:#080C11;border:1px solid var(--line);border-radius:10px;
    padding:16px;overflow:auto;max-height:440px;font-size:12px;line-height:1.7;
    font-family:ui-monospace,Consolas,monospace;color:#B9C6D6;
  }

  .foot{margin-top:44px;text-align:center;color:var(--dim2);font-size:12px}

  @media(max-width:620px){
    .wrap{padding:36px 16px 70px}
    h1{font-size:26px}
    .cards{grid-template-columns:1fr}
    .verdict{padding:18px}
  }
</style>
</head>
<body>
<div class="wrap">

  <div class="kicker">课程设计提交包</div>
  <h1>交之前，先自己检查一遍</h1>
  <p class="lead">把提交包拖进来，<b>2 秒</b>告诉你哪几条不符合老师的要求、问题出在哪个文件，以及怎么改。</p>

  <label class="drop" id="drop">
    <input type="file" id="file" accept=".zip" hidden>
    <div class="drop-ico">↑</div>
    <div class="drop-t">把 zip 拖到这里，或 <span class="link">点击选择文件</span></div>
    <div class="drop-s">只支持 .zip · 文件在本机解析，不会上传保存</div>
    <div class="drop-file" id="fname"></div>
  </label>

  <div class="actions">
    <button id="go" class="btn" type="button">开始检查</button>
    <details class="adv">
      <summary>高级设置</summary>
      <div class="adv-body">
        <div class="adv-row">
          <input type="checkbox" id="deep">
          <label for="deep">同时做「深入检查」
            <span class="hint">用 AI 读报告正文，判断有没有写实验目的、原理、过程、结果。约 7 秒。</span>
          </label>
        </div>
        <div>
          <select id="route">
            <option value="fast">省时间模式（基础检查全过时，跳过 AI）—— 推荐</option>
            <option value="safe">省时间模式（没有报告文件时，跳过 AI）</option>
            <option value="off">每次都完整检查，不做任何跳过</option>
          </select>
        </div>
      </div>
    </details>
  </div>

  <div class="loading" id="loading">
    <span>正在检查，请稍等…</span>
    <div class="bar"><i></i></div>
  </div>

  <section id="out" hidden>
    <div class="verdict" id="verdict"></div>
    <div class="cards" id="cards"></div>
    <div class="summary" id="summary"></div>
    <div class="issues" id="issues"></div>
    <div id="tipbox"></div>
    <details class="raw">
      <summary>查看完整检查报告（Markdown）</summary>
      <pre id="raw"></pre>
    </details>
  </section>

  <div class="foot">提交包预检 Agent v__VER__ · 23 条规则（19 条基础检查 + 4 条深入检查）</div>
</div>

<script>
const $ = (id) => document.getElementById(id);
const SEV = {
  critical:   {label:'必须改', cls:'critical'},
  warning:    {label:'需要改', cls:'warning'},
  suggestion: {label:'可选',   cls:'suggestion'}
};
const ADVICE = {
  critical:   '这条不改，老师很可能会直接退回。改完重新检查一次。',
  warning:    '这条会扣分，建议改掉。',
  suggestion: '这条属于锦上添花，时间紧可以先跳过。'
};

function esc(s){
  return String(s == null ? '' : s)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

/* ---------- 拖拽 ---------- */
const drop = $('drop');
['dragenter','dragover'].forEach(ev => drop.addEventListener(ev, e => {
  e.preventDefault(); drop.classList.add('over');
}));
['dragleave','drop'].forEach(ev => drop.addEventListener(ev, e => {
  e.preventDefault(); drop.classList.remove('over');
}));
drop.addEventListener('drop', e => {
  const f = e.dataTransfer.files[0];
  if (f) { $('file').files = e.dataTransfer.files; pick(); }
});
$('file').addEventListener('change', pick);
function pick(){
  const f = $('file').files[0];
  if (!f) return;
  $('fname').textContent = '已选择：' + f.name;
  drop.classList.add('has');
}

/* ---------- 提交 ---------- */
$('go').addEventListener('click', async () => {
  const file = $('file').files[0];
  if (!file) {
    $('loading').classList.add('on');
    $('loading').querySelector('span').textContent = '请先选择一个 .zip 提交包';
    setTimeout(() => $('loading').classList.remove('on'), 2200);
    return;
  }
  $('go').disabled = true;
  $('out').hidden = true;
  $('loading').querySelector('span').textContent = '正在检查，请稍等…';
  $('loading').classList.add('on');

  const fd = new FormData();
  fd.append('file', file);
  fd.append('route', $('route').value);
  fd.append('deep', $('deep').checked ? 'true' : 'false');

  try {
    const r = await fetch('/api/check', { method:'POST', body: fd });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    render(j);
    fetch(j.report_url).then(x => x.text()).then(t => { $('raw').textContent = t; });
  } catch (err) {
    $('out').hidden = false;
    $('verdict').className = 'verdict bad';
    $('verdict').innerHTML =
      '<div class="vic">!</div><div><h2>检查失败</h2><p>' + esc(err.message) + '</p></div>';
    $('cards').innerHTML = ''; $('issues').innerHTML = ''; $('summary').textContent = '';
    $('tipbox').innerHTML = '';
  } finally {
    $('go').disabled = false;
    $('loading').classList.remove('on');
  }
});

/* ---------- 渲染 ---------- */
function render(j){
  const s = j.stats;
  const bad  = j.findings.filter(f => f.violated);
  const must = s.critical, warn = s.warning, sug = s.suggestion;

  /* 结论横幅 */
  let cls, ic, h, p;
  if (must > 0) {
    cls='bad'; ic='✕'; h='不建议直接提交';
    p = '有 ' + must + ' 个必须改的问题，老师很可能会直接退回。下面每一条都写了问题在哪、怎么改。';
  } else if (warn > 0) {
    cls='mid'; ic='!'; h='可以提交，但会扣分';
    p = '没有致命问题，但有 ' + warn + ' 条需要改。改完再交更稳。';
  } else if (sug > 0) {
    cls='good'; ic='✓'; h='可以提交';
    p = '没有会影响评分的问题，只剩 ' + sug + ' 条可选优化。';
  } else {
    cls='good'; ic='✓'; h='全部通过';
    p = '这次检查没有发现问题，可以放心提交。';
  }
  $('verdict').className = 'verdict ' + cls;
  $('verdict').innerHTML =
    '<div class="vic">' + ic + '</div><div><h2>' + h + '</h2><p>' + esc(p) + '</p></div>';

  /* 数字卡 */
  $('cards').innerHTML =
    card('c1', must, '必须改', '不改会被退回') +
    card('c2', warn, '需要改', '影响分数') +
    card('c3', sug,  '可选建议', '有余力再改');

  function card(c, n, l, h2){
    return '<div class="card ' + c + '"><div class="n">' + n + '</div>' +
           '<div class="l">' + l + '</div><div class="h">' + h2 + '</div></div>';
  }

  /* 汇总行 */
  let sm;
  if (j.ran_llm) {
    sm = '共 23 条规则：通过 ' + s.passed + ' 条，未通过 ' + s.violated + ' 条';
    if (s.skipped) sm += '，跳过 ' + s.skipped + ' 条';
  } else {
    sm = '共 23 条规则：本次检查了 ' + s.total + ' 条（通过 ' + s.passed +
         '、未通过 ' + s.violated + '），另外 4 条需要勾选「深入检查」';
  }
  $('summary').textContent = sm;

  /* 问题卡片 */
  const order = {critical:0, warning:1, suggestion:2};
  bad.sort((a,b) => (order[a.severity] ?? 3) - (order[b.severity] ?? 3));
  if (!bad.length) {
    $('issues').innerHTML = '';
  } else {
    $('issues').innerHTML = '<div class="sec-t">需要处理的问题</div>' +
      bad.map(f => issue(f)).join('');
  }

  function issue(f){
    const sev = SEV[f.severity] || {label:f.severity, cls:'suggestion'};
    const ev = (f.evidence || '').trim();
    const title = f.plain || f.desc;
    const advice = f.fix || ADVICE[f.severity];
    return '<div class="issue ' + sev.cls + '">' +
      '<div class="issue-top"><span class="badge ' + sev.cls + '">' + sev.label + '</span>' +
      '<span class="rid">' + esc(f.rule_id) + '</span></div>' +
      '<div class="issue-title">' + esc(title) + '</div>' +
      (ev ? '<div class="kv"><div><b>问题在哪：</b><code>' + esc(ev) + '</code></div></div>' : '') +
      '<div class="fix"><b>怎么改：</b>' + esc(advice) + '</div>' +
      '</div>';
  }

  /* 深入检查（语义）结果 */
  const SEMDESC = {
    R07:'报告写了「实验目的」（为什么做这个实验）',
    R08:'报告写了「实验原理」（依据什么原理）',
    R09:'报告写了「实现过程」（具体怎么做的）',
    R10:'报告做了「结果分析」（得出了什么结论）'
  };
  if (j.ran_llm && (j.verdicts || []).length) {
    const sem = j.verdicts;
    const fails = sem.filter(v => v.verdict === 'fail');
    if (fails.length) {
      $('issues').innerHTML +=
        '<div class="sec-t" style="margin-top:8px">深入检查发现的问题（AI 读报告内容）</div>' +
        fails.map(v => {
          const d = SEMDESC[v.rule] || v.desc || '报告章节检查';
          const ev = (v.evidence || '').trim();
          const conf = (typeof v.confidence === 'number') ? Math.round(v.confidence * 100) : null;
          return '<div class="issue critical">' +
            '<div class="issue-top"><span class="badge critical">必须改</span>' +
            '<span class="rid">' + esc(v.rule) +
            (conf !== null ? ' · 置信度 ' + conf + '%' : '') + '</span></div>' +
            '<div class="issue-title">' + esc(d) + '</div>' +
            (ev ? '<div class="kv"><div><b>问题在哪：</b><code>' + esc(ev) + '</code></div></div>' : '') +
            '<div class="fix"><b>怎么改：</b>在报告里补上这一节，写清你做了什么、为什么这样做、结果如何。</div>' +
            '</div>';
        }).join('');
    } else {
      $('issues').innerHTML +=
        '<div class="tip"><b>深入检查通过：</b>实验目的、原理、过程、结果四个部分都写到了。</div>';
    }
  }

  /* 深入检查提示 */
  let tip = '';
  if (!j.ran_llm) {
    tip = '<div class="tip"><b>提示：</b>本次只做了基础检查（文件在不在、字数、代码语法）。' +
          '「报告内容写得好不好」（实验目的 / 原理 / 过程 / 结果）还没有检查 —— ' +
          '勾选高级设置里的「同时做深入检查」，可以再跑一次。</div>';
  }
  $('tipbox').innerHTML = tip;

  $('out').hidden = false;
  $('out').scrollIntoView({behavior:'smooth', block:'start'});
}
</script>
</body>
</html>
"""
