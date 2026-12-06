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
    return INDEX_HTML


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
<title>Precheck Agent · 提交包预检</title>
<style>
  :root { --bg:#0f1115; --card:#171a21; --line:#262b36; --fg:#e6e9ef; --dim:#9aa3b2;
          --red:#ff6b6b; --yellow:#f5c451; --blue:#6aa9ff; --green:#57d38c; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--fg);
         font:14px/1.6 -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; }
  .wrap { max-width: 980px; margin: 0 auto; padding: 40px 20px 80px; }
  h1 { font-size: 22px; margin: 0 0 6px; }
  .sub { color: var(--dim); margin-bottom: 24px; }
  .card { background: var(--card); border:1px solid var(--line); border-radius:10px; padding:18px; }
  form { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
  input[type=file] { color: var(--dim); }
  select, button { background:#20242e; color:var(--fg); border:1px solid var(--line);
                   border-radius:6px; padding:8px 12px; font-size:13px; }
  button { cursor:pointer; background:#2b6cb0; border-color:#2b6cb0; }
  button:disabled { opacity:.5; cursor:default; }
  table { width:100%; border-collapse: collapse; margin-top:14px; font-size:13px; }
  th, td { text-align:left; padding:8px 10px; border-bottom:1px solid var(--line); vertical-align:top; }
  th { color: var(--dim); font-weight:500; }
  .pill { display:inline-block; padding:2px 8px; border-radius:99px; font-size:12px; }
  .critical { background: rgba(255,107,107,.15); color: var(--red); }
  .warning  { background: rgba(245,196,81,.15); color: var(--yellow); }
  .suggestion { background: rgba(106,169,255,.15); color: var(--blue); }
  .ok { color: var(--green); }
  pre { background:#0b0d11; border:1px solid var(--line); border-radius:8px; padding:14px;
        overflow:auto; max-height:420px; font-size:12px; }
  .stats { display:flex; gap:18px; margin-top:14px; color:var(--dim); }
  .stats b { color: var(--fg); }
</style>
</head>
<body>
<div class="wrap">
  <h1>提交包预检</h1>
  <div class="sub">上传课程设计提交包（zip），按 24 条交付规则逐条检查。默认只跑确定性规则层，秒出结果。</div>

  <div class="card">
    <form id="f">
      <input type="file" id="file" accept=".zip" required>
      <select id="route">
        <option value="fast">路由：fast（确定性全过就跳过 LLM）</option>
        <option value="safe">路由：safe（有报告才上 LLM）</option>
        <option value="off">路由：off（不路由）</option>
      </select>
      <button id="go" type="submit">开始预检</button>
    </form>
    <div class="stats" id="stats"></div>
    <div id="result"></div>
  </div>
</div>

<script>
const $ = (id) => document.getElementById(id);
$('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const file = $('file').files[0];
  if (!file) return;
  $('go').disabled = true;
  $('stats').textContent = '检查中…';
  $('result').innerHTML = '';
  const fd = new FormData();
  fd.append('file', file);
  fd.append('route', $('route').value);
  try {
    const r = await fetch('/api/check', { method: 'POST', body: fd });
    const j = await r.json();
    if (!r.ok) { $('stats').textContent = '失败：' + (j.detail || r.status); return; }
    render(j);
  } catch (err) {
    $('stats').textContent = '请求失败：' + err;
  } finally {
    $('go').disabled = false;
  }
});

function render(j) {
  const s = j.stats;
  $('stats').innerHTML =
    `文件 ${s.total} 条规则 · 通过 <b>${s.passed}</b> · 未通过 <b>${s.violated}</b>` +
    `（致命 <b>${s.critical}</b> / 警告 <b>${s.warning}</b> / 建议 <b>${s.suggestion}</b>）` +
    ` · 跳过 ${s.skipped}`;
  const violated = j.findings.filter(f => f.violated);
  if (!violated.length) {
    $('result').innerHTML = '<p class="ok">✅ 确定性规则全部通过。</p>' +
      `<p class="sub">${j.route_note}</p>`;
  } else {
    const rows = violated.map(f =>
      `<tr><td>${f.rule_id}</td>
           <td><span class="pill ${f.severity}">${f.severity}</span></td>
           <td>${f.desc}</td><td>${(f.evidence || '').replace(/</g,'&lt;')}</td></tr>`).join('');
    $('result').innerHTML =
      `<table><thead><tr><th>规则</th><th>严重度</th><th>说明</th><th>依据</th></tr></thead>
       <tbody>${rows}</tbody></table><p class="sub">${j.route_note}</p>`;
  }
  fetch(j.report_url).then(r => r.text()).then(t => {
    const pre = document.createElement('pre');
    pre.textContent = t;
    $('result').appendChild(pre);
  });
}
</script>
</body>
</html>
"""
