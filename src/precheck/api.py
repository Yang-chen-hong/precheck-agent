"""HTTP API + Web 入口。

与 CLI 共用 `pipeline.scan_zip`：同一个提交包，命令行和网页必须得到同一份结论。

端点：
  GET  /                 Web 页面（上传 → 预检 → 看报告）
  POST /api/check        上传 zip，跑确定性规则；可选 deep=true 跑语义层
  GET  /api/report/{id}  取 markdown 报告
  GET  /healthz          健康检查
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .assignment_api import router as assignment_router
from .chat import answer as chat_answer
from .chat import build_session
from .pipeline import findings_to_dict, scan_zip, stats_of
from .report import render_markdown
from .router import decide

app = FastAPI(title="Precheck Agent", version=__version__)

# 全站背景图等静态资源：src/precheck/web/ → /static/…
app.mount(
    "/static",
    StaticFiles(directory=Path(__file__).resolve().parent / "web"),
    name="static",
)

# ---- 新前端（web/）：Vite 构建产物旁路挂载 ----
# 旧单页仍由 GET / 提供；只有显式设置 PRECHECK_WEB=next 才把 / 切到新前端。
# 构建产物不进仓库（.gitignore 忽略 dist/），所以没构建时这里整体跳过，/app 返回 404。
WEB_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"
HAS_WEB = (WEB_DIST / "index.html").exists()

if HAS_WEB:
    app.mount("/app/assets", StaticFiles(directory=WEB_DIST / "assets"), name="app-assets")

    @app.get("/app", include_in_schema=False)
    @app.get("/app/{path:path}", include_in_schema=False)
    def app_spa(path: str = "") -> FileResponse:
        """SPA 兜底：/app/* 全部交给前端路由，刷新子路由不会 404。"""
        return FileResponse(WEB_DIST / "index.html")

    if os.environ.get("PRECHECK_WEB") == "next":
        # 门户在根路径下只多两个入口；其余根路径（/teacher、/static、/api）保持原样。
        @app.get("/login", include_in_schema=False)
        @app.get("/settings", include_in_schema=False)
        @app.get("/settings/{path:path}", include_in_schema=False)
        def web_shell(path: str = "") -> FileResponse:
            return FileResponse(WEB_DIST / "index.html")


@app.middleware("http")
async def _llm_request_middleware(request, call_next):
    """把请求头里的用户 API 配置（X-LLM-Key/Base/Model）绑到本次请求。"""
    from .request_llm import config_from_headers, reset_config, set_config

    cfg = config_from_headers(request.headers)
    token = set_config(cfg) if cfg else None
    try:
        return await call_next(request)
    finally:
        if token is not None:
            reset_config(token)
# 教师端新前端：灰度开关打开时接管 /teacher。
# 必须注册在 include_router 之前 —— 新版 FastAPI 会把整个子路由包成一个匹配项，
# 子路由里的旧 /teacher 一旦先被匹配到，后面再注册也覆盖不了。
# 旧页仍在 assignment_api 里，不设 PRECHECK_WEB=next 或删掉构建产物即可原样回退。
if HAS_WEB and os.environ.get("PRECHECK_WEB") == "next":

    @app.get("/teacher", include_in_schema=False)
    def teacher_spa() -> FileResponse:
        return FileResponse(WEB_DIST / "index.html")


app.include_router(assignment_router)  # 第二条能力线：作业要求检查（/assignment）


# ---- 限流：每个 IP 每分钟最多 N 次 /api 请求（防刷、防误用） ----
# 分级限流：不同接口的代价差两个数量级，不能共用一个额度。
# 默认 300 次/分钟；登录/注册/改密码最严；AI 检查次之；普通查询最松。
_RATE_WINDOW = 60.0
_RATE_DEFAULT = 300
_RATE_TIERS: dict[str, tuple[int, float]] = {
    "/api/login": (10, 60.0),          # 配合下面的失败锁定，防撞库
    "/api/register": (10, 300.0),      # 5 分钟 10 个号，防批量注册
    "/api/password": (5, 300.0),
    "/api/check": (20, 60.0),          # 会跑规则 + 模型
    "/api/material": (20, 60.0),
    "/api/schedule/ocr": (20, 60.0),
    "/api/chat": (30, 60.0),
    "/api/chat/stream": (30, 60.0),
    "/api/assignment/check": (10, 60.0),
    "/api/assignment/session": (10, 60.0),
    "/api/teacher/batch": (10, 60.0),
}
_RATE_HITS: dict[str, list[float]] = {}


def _rate_hit(ip: str, path: str) -> bool:
    """记账并判断是否超限；False = 应拒绝。

    计数器按 (IP, 接口) 分开：登录刷爆了不影响读会话列表。
    进程内计数是"单实例够用"的方案，多副本部署要换 Redis（见 README）。
    """
    limit, window = _RATE_TIERS.get(path, (_RATE_DEFAULT, _RATE_WINDOW))
    key = f"{ip}|{path}" if path in _RATE_TIERS else f"{ip}|all"
    now = time.time()
    hits = [t for t in _RATE_HITS.get(key, ()) if now - t < window]
    if len(hits) >= limit:
        _RATE_HITS[key] = hits
        return False
    hits.append(now)
    _RATE_HITS[key] = hits
    return True


@app.middleware("http")
async def _rate_limit_middleware(request, call_next):
    if request.url.path.startswith("/api/"):
        ip = request.client.host if request.client else "unknown"
        if not _rate_hit(ip, request.url.path):
            return JSONResponse({"detail": "请求过于频繁，请稍后再试"}, status_code=429)
    return await call_next(request)


# ---- 登录失败锁定：同一 IP + 用户名连续失败 5 次，锁 10 分钟 ----
LOGIN_MAX_FAILS = 5
LOGIN_FAIL_WINDOW = 600.0
LOGIN_FAILS: dict[str, list[float]] = {}


def _login_key(request: Request, username: str) -> str:
    ip = request.client.host if request.client else "unknown"
    return f"{ip}:{(username or '').strip().lower()}"


def _login_retry_after(key: str) -> int:
    now = time.time()
    fails = [t for t in LOGIN_FAILS.get(key, ()) if now - t < LOGIN_FAIL_WINDOW]
    LOGIN_FAILS[key] = fails
    if len(fails) >= LOGIN_MAX_FAILS:
        return int(LOGIN_FAIL_WINDOW - (now - fails[0])) + 1
    return 0
REPORT_DIR = Path("reports")
SESSION_DIR = REPORT_DIR / "sessions"
MATERIAL_DIR = Path("materials")
USER_DIR = Path("users")

# 登录态：token -> 用户名。落盘到 users/.tokens.json，重启后不用重新登录。
TOKENS: dict[str, str] = {}
TOKEN_EXP: dict[str, float] = {}
TOKEN_FILE = USER_DIR / ".tokens.json"
TOKEN_TTL = 7 * 24 * 3600  # 7 天
# 会话内存缓存：按 (用户, 会话ID) 分桶。
# 缓存只是加速，不能成为绕过归属校验的旁路 —— 不同用户拿同一个 session_id 取不到彼此的会话。
SESSIONS: dict[tuple[str, str], dict] = {}


def _cache_get(user: str, sid: str) -> dict | None:
    return SESSIONS.get((user, sid))


def _cache_put(user: str, sid: str, session: dict) -> None:
    SESSIONS[(user, sid)] = session


def _cache_drop(user: str, sid: str) -> None:
    SESSIONS.pop((user, sid), None)


# 单个上传文件的大小上限。压缩包解压后的总量在 assignment_api 里另外限制。
MAX_UPLOAD_BYTES = 30 * 1024 * 1024


def _read_upload(file: UploadFile, limit: int = MAX_UPLOAD_BYTES) -> bytes:
    """限制读取量，避免超大盘一次性读进内存。"""
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(
            status_code=413, detail=f"文件过大：单个文件不能超过 {limit // (1024 * 1024)} MB"
        )
    return data


def _safe_name(name: str) -> str:
    """用户名映射成安全文件名；原始名称存在文件里，用于核对是否重名。"""
    return re.sub(r"[^0-9A-Za-z_\u4e00-\u9fa5-]", "_", name)


def _hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()
    return salt, digest


def _user_key(name: str) -> str:
    """用户名归一化：大小写不敏感，避免 "Potato" 和 "potato" 变成两个账号。"""
    return _safe_name(name.strip()).casefold()


def _user_path(name: str) -> Path:
    return USER_DIR / f"{_user_key(name)}.json"


def _find_user_file(name: str) -> Path | None:
    """找已有账号文件；兼容历史上按原始大小写落盘的文件。"""
    path = _user_path(name)
    if path.exists():
        return path
    legacy = USER_DIR / f"{_safe_name(name.strip())}.json"
    return legacy if legacy.exists() else None


def _seed_demo_user() -> None:
    """首次启动时可创建演示账号 potato / 123456。

    默认**关闭**：只有显式设置 PRECHECK_SEED_DEMO=1 才创建，避免公网部署出现默认弱口令。
    """
    if os.environ.get("PRECHECK_SEED_DEMO", "0") != "1":
        return
    try:
        USER_DIR.mkdir(exist_ok=True)
        if any(USER_DIR.glob("*.json")):
            return
        salt, digest = _hash_password("123456")
        _user_path("potato").write_text(
            json.dumps({"username": "potato", "salt": salt, "hash": digest}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


_seed_demo_user()


def _load_tokens() -> None:
    """启动时恢复未过期的登录态。"""
    try:
        raw = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    now = time.time()
    for token, item in (raw or {}).items():
        if isinstance(item, dict) and item.get("user") and float(item.get("exp", 0)) > now:
            TOKENS[token] = item["user"]
            TOKEN_EXP[token] = float(item["exp"])


def _save_tokens() -> None:
    try:
        USER_DIR.mkdir(exist_ok=True)
        data = {
            token: {"user": user, "exp": TOKEN_EXP.get(token, time.time() + TOKEN_TTL)}
            for token, user in TOKENS.items()
        }
        TOKEN_FILE.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


_load_tokens()


def _issue_token(name: str) -> str:
    token = secrets.token_urlsafe(24)
    TOKENS[token] = name
    TOKEN_EXP[token] = time.time() + TOKEN_TTL
    _save_tokens()
    return token


def current_user(authorization: str | None = Header(None)) -> str:
    """从 Authorization: Bearer <token> 取当前用户。"""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="请先登录")
    token = authorization[7:].strip()
    name = TOKENS.get(token)
    if not name:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    exp = TOKEN_EXP.get(token, 0)
    if exp and exp < time.time():
        TOKENS.pop(token, None)
        TOKEN_EXP.pop(token, None)
        _save_tokens()
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    return name


def _user_session_dir(user: str) -> Path:
    d = SESSION_DIR / _safe_name(user)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _persist_session(user: str, sid: str, session: dict) -> None:
    (_user_session_dir(user) / f"{sid}.json").write_text(
        json.dumps(session, ensure_ascii=False), encoding="utf-8"
    )


def _load_session(user: str, sid: str) -> dict | None:
    path = _user_session_dir(user) / f"{sid}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_REPORT_ID = re.compile(r"^[0-9a-f]{8,32}$")


def _write_report(rid: str, markdown: str, *, owner: str, name: str = "") -> None:
    """报告落盘，并写一份归属元信息。

    下载接口靠这份元信息判断"这份报告是不是你的"：只知道 ID 不足以读到内容。
    """
    REPORT_DIR.mkdir(exist_ok=True)
    (REPORT_DIR / f"{rid}.md").write_text(markdown, encoding="utf-8")
    (REPORT_DIR / f"{rid}.json").write_text(
        json.dumps({"owner": owner, "name": name, "at": time.time()}, ensure_ascii=False),
        encoding="utf-8",
    )


def _report_owner(rid: str) -> str:
    try:
        meta = json.loads((REPORT_DIR / f"{rid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str((meta or {}).get("owner") or "")


# ---------- 端点 ----------

@app.get("/healthz")
def healthz() -> dict:
    """健康检查；顺便告诉运维「模型有没有配好」（不泄露 key 本身）。"""
    llm = {}
    try:
        from .assignment.llm import _override

        llm = _override()
    except Exception:  # noqa: BLE001
        pass
    return {
        "status": "ok",
        "version": __version__,
        "llm_configured": bool(llm),
        "model": llm.get("model", ""),
    }


@app.post("/api/llm/test")
async def api_llm_test(user: str = Depends(current_user)) -> dict:
    """用当前配置（请求头里的用户 Key，或服务端环境变量）试调一次模型。

    必须登录：这个接口会按请求头里的 base_url 外连，匿名开放等于给了一个可探测内网的出口。
    """
    try:
        from .assignment.llm import call_llm

        reply = await call_llm("只回复 OK", "你是测试助手，只需回复 OK")
        return {"ok": True, "reply": (reply or "")[:80]}
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=400)


@app.get("/api/plugins")
def api_plugins() -> dict:
    """列出专业插件（内核 + 各专业：知识库/规则/工具/评测/报告模板）。"""
    from .plugins import list_plugins

    return {"ok": True, "plugins": list_plugins()}


@app.get("/", response_class=HTMLResponse)
def index():
    # 灰度开关：PRECHECK_WEB=next 且已构建时走新前端，否则原样返回旧单页（可一键回退）
    if HAS_WEB and os.environ.get("PRECHECK_WEB") == "next":
        return FileResponse(WEB_DIST / "index.html")
    return INDEX_HTML.replace("__VER__", __version__)


class AuthIn(BaseModel):
    username: str
    password: str


_NAME_RE = re.compile(r"^[0-9A-Za-z_\u4e00-\u9fa5-]{2,20}$")


@app.post("/api/register")
def api_register(p: AuthIn) -> dict:
    name = p.username.strip()
    if not _NAME_RE.match(name):
        raise HTTPException(status_code=400, detail="用户名 2–20 位，仅限中文、字母、数字、下划线")
    if len(p.password) < 6:
        raise HTTPException(status_code=400, detail="密码至少 6 位")

    USER_DIR.mkdir(exist_ok=True)
    if _find_user_file(name):
        # 大小写不同也算重名：避免 "Potato" / "potato" 两个账号互相冒充
        raise HTTPException(status_code=409, detail="用户名已被占用")

    salt, digest = _hash_password(p.password)
    _user_path(name).write_text(
        json.dumps({"username": name, "salt": salt, "hash": digest}, ensure_ascii=False),
        encoding="utf-8",
    )
    return {"token": _issue_token(name), "username": name}


@app.post("/api/login")
def api_login(p: AuthIn, request: Request) -> dict:
    key = _login_key(request, p.username)
    wait = _login_retry_after(key)
    if wait > 0:
        raise HTTPException(
            status_code=429, detail=f"密码错误次数过多，请 {wait // 60 + 1} 分钟后再试"
        )

    path = _find_user_file(p.username)
    if path is None:
        LOGIN_FAILS.setdefault(key, []).append(time.time())
        raise HTTPException(status_code=401, detail="用户名或密码不对")
    info = json.loads(path.read_text(encoding="utf-8"))
    _, digest = _hash_password(p.password, info["salt"])
    if digest != info["hash"]:
        LOGIN_FAILS.setdefault(key, []).append(time.time())
        raise HTTPException(status_code=401, detail="用户名或密码不对")
    LOGIN_FAILS.pop(key, None)
    return {"token": _issue_token(info["username"]), "username": info["username"]}


@app.get("/api/me")
def api_me(user: str = Depends(current_user)) -> dict:
    return {"username": user}


def _revoke_user_tokens(user: str) -> int:
    """吊销某个用户的全部 token，返回吊销数量。"""
    doomed = [t for t, name in TOKENS.items() if name == user]
    for token in doomed:
        TOKENS.pop(token, None)
        TOKEN_EXP.pop(token, None)
    if doomed:
        _save_tokens()
    return len(doomed)


@app.post("/api/logout")
def api_logout(authorization: str | None = Header(None)) -> dict:
    """退出登录：服务端吊销当前 token。

    只清 localStorage 是不够的 —— 抓到的 token 在 7 天内仍然能用。
    """
    user = current_user(authorization)
    token = (authorization or "")[7:].strip()
    TOKENS.pop(token, None)
    TOKEN_EXP.pop(token, None)
    _save_tokens()
    return {"ok": True, "username": user}


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


@app.post("/api/password")
def api_password(p: PasswordIn, authorization: str | None = Header(None)) -> dict:
    """修改密码：校验旧密码 → 换 salt/hash → 吊销该账号所有旧 token。"""
    user = current_user(authorization)
    if len(p.new_password) < 6:
        raise HTTPException(status_code=400, detail="新密码至少 6 位")
    path = _find_user_file(user)
    if path is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    info = json.loads(path.read_text(encoding="utf-8"))
    _, digest = _hash_password(p.old_password, info["salt"])
    if digest != info["hash"]:
        raise HTTPException(status_code=401, detail="原密码不对")

    salt, new_digest = _hash_password(p.new_password)
    path.write_text(
        json.dumps({"username": info["username"], "salt": salt, "hash": new_digest}, ensure_ascii=False),
        encoding="utf-8",
    )
    # 改密码后所有设备都要重新登录：旧 token 一律作废
    _revoke_user_tokens(user)
    return {"ok": True, "token": _issue_token(user), "username": user}


def _validate_check_input(filename: str | None, route: str) -> None:
    """上传前的入参校验：流式与非流式共用，保证 400 在建立流之前返回。"""
    if not (filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="只接受 .zip 提交包")
    if route not in {"off", "safe", "fast"}:
        raise HTTPException(status_code=400, detail="route 只能是 off / safe / fast")


def _sse(obj: dict) -> str:
    """SSE 帧：data + JSON + 两个换行。"""
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def _check_steps(
    *,
    upload_bytes: bytes,
    filename: str,
    route: str,
    deep: bool,
    thread_id: str,
    user: str,
) -> Iterator[dict]:
    """一次检查的全过程：阶段边界 yield 事件，最后 yield {"done": True, "result": {...}}。

    /api/check 只取最后结果，/api/check/stream 把事件直接推给前端——检查逻辑只有这一份。
    """
    with tempfile.TemporaryDirectory(prefix="precheck-api-") as tmp:
        yield {"stage": "parse", "status": "start", "detail": "解包并扫描提交包"}
        zip_path = Path(tmp) / "submission.zip"
        zip_path.write_bytes(upload_bytes)
        try:
            findings, meta = scan_zip(zip_path)
        except Exception as exc:  # noqa: BLE001 - 坏 zip 是常见输入，返回 400 而不是 500
            raise HTTPException(status_code=400, detail=f"解包/扫描失败：{type(exc).__name__}: {exc}") from exc
        yield {"stage": "parse", "status": "done", "detail": f"扫描完成，{len(findings)} 条规则有结论"}

        yield {"stage": "requirements", "status": "start", "detail": "判定任务适用性"}
        decision = decide(findings, route) if route != "off" else None
        verdicts: list[dict] = []
        ran_llm = False
        req_detail = decision.reason if decision is not None else "route=off，跳过适用性判断"
        yield {"stage": "requirements", "status": "done", "detail": req_detail}

        yield {
            "stage": "evidence",
            "status": "start",
            "detail": "调用模型做语义判定" if deep else "只跑确定性规则层",
        }
        if deep and (decision is None or decision.run_llm):
            try:
                verdicts = _run_agent(zip_path)
            except Exception as exc:  # noqa: BLE001 - 没配 key / 模型不可用
                raise HTTPException(
                    status_code=400,
                    detail=f"语义层不可用：{type(exc).__name__}: {exc}（可先用 deep=false 只跑规则层）",
                ) from exc
            ran_llm = True
            yield {"stage": "evidence", "status": "done", "detail": f"语义层返回 {len(verdicts)} 条判定"}
        else:
            yield {"stage": "evidence", "status": "done", "detail": "未调用模型"}

        yield {"stage": "judge", "status": "start", "detail": "生成报告并保存原文快照"}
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
            zip_name=filename,
            semantic_notes=verdicts,
            semantic_total=semantic_total,
        )
        REPORT_DIR.mkdir(exist_ok=True)
        _write_report(rid, markdown, owner=user, name=filename)

        # 建会话：后续追问都基于这一份结果，避免重复解包
        stats = stats_of(findings)
        items = findings_to_dict(findings)

        # 原文快照：报告写完后解包目录就删了，这里另存一份文本层，供前端"跳到原文那一句"
        try:
            from .source_store import (
                collect_sources,
                locate_doc_hints,
                locate_spans,
                save_sources,
            )

            docs = collect_sources(zip_path)
            # 语义层的证据才常带原文引用，一起参与定位，抽屉里的 R07–R10 也就能跳原文
            semantic_items = [
                {"rule_id": str(v.get("rule") or ""), "evidence": str(v.get("evidence") or "")}
                for v in verdicts
            ]
            targets = items + semantic_items
            save_sources(
                rid, docs,
                spans=locate_spans(docs, targets),
                hints=locate_doc_hints(docs, targets),
            )
        except Exception:  # noqa: BLE001 - 快照失败不该让检查失败
            logging.getLogger(__name__).warning("原文快照失败 report_id=%s", rid, exc_info=True)

        # 同一个对话里可以反复传包（改完再审），只有显式新建才另起一个对话
        thread = _load_session(user, thread_id) if thread_id else None
        if thread is None:
            tid = uuid.uuid4().hex[:12]
            thread = {
                "created_at": time.time(),
                "title": filename,
                "messages": [],
            }
        else:
            tid = thread_id
            thread.setdefault("messages", [])

        # 复检对比：同一对话里上一次的未通过项 vs 这一次
        prev_items = thread.get("findings") or []
        delta = None
        if prev_items:
            prev_failed = {f.get("rule_id") for f in prev_items if f.get("violated")}
            now_failed = {f.get("rule_id") for f in items if f.get("violated")}
            prev_map = {f.get("rule_id"): f for f in prev_items}
            now_map = {f.get("rule_id"): f for f in items}

            def brief(f: dict) -> dict:
                return {"rule_id": f.get("rule_id"), "title": f.get("plain") or f.get("desc") or ""}

            delta = {
                "prev_violated": len(prev_failed),
                "now_violated": len(now_failed),
                "prev_stats": thread.get("stats") or {},
                "fixed": [brief(prev_map[r]) for r in sorted(prev_failed - now_failed)],
                "added": [brief(now_map[r]) for r in sorted(now_failed - prev_failed)],
                "still": [brief(now_map[r]) for r in sorted(prev_failed & now_failed)],
            }

        pkg = build_session(
            items, stats, ran_llm,
            zip_name=filename,
            route_note=note,
        )
        pkg["report_id"] = rid
        pkg["at"] = time.time()
        history = thread.setdefault("packages", [])
        history.append(pkg)
        thread["current"] = len(history) - 1
        # 顶层字段仍指向"最新一份"，兼容旧逻辑；历史在 packages 里
        thread.update(pkg)
        thread["report_id"] = rid
        thread["updated_at"] = time.time()
        thread["title"] = filename
        thread["messages"].append({"role": "me", "text": "📦 " + (filename)})
        thread["messages"].append({"role": "result", "data": {
            "stats": stats, "findings": items, "verdicts": verdicts,
            "ran_llm": ran_llm, "report_url": f"/api/report/{rid}",
            "zip": filename, "delta": delta,
        }})

        session_id = tid
        _cache_put(user, tid, thread)
        _persist_session(user, tid, thread)

        yield {"stage": "judge", "status": "done", "detail": f"报告 {rid} 已生成"}
        yield {
            "done": True,
            "result": {
                "report_id": rid,
                "report_url": f"/api/report/{rid}",
                "verdicts": verdicts,
                "route": route,
                "route_note": note,
                "ran_llm": ran_llm,
                "session_id": session_id,
                "thread_id": session_id,
                "stats": stats,
                "findings": items,
                "zip": filename,
                "delta": delta,
            },
        }


@app.post("/api/check")
def api_check(
    file: UploadFile = File(...),
    route: str = Form("fast"),
    deep: bool = Form(False),
    thread_id: str = Form(""),
    user: str = Depends(current_user),
) -> dict:
    """上传一个提交包做预检。

    - route=off/safe/fast：自适应路由策略（见 precheck.router）
    - deep=false（默认）：只跑确定性层，秒回；deep=true 才调用 LLM 判语义
    - thread_id：传了就把这次结果追加到该对话，不传则新建一个对话
    """
    _validate_check_input(file.filename, route)
    result: dict | None = None
    for event in _check_steps(
        upload_bytes=_read_upload(file),
        filename=file.filename or "submission.zip",
        route=route,
        deep=deep,
        thread_id=thread_id,
        user=user,
    ):
        if event.get("done"):
            result = event["result"]
    if result is None:
        raise HTTPException(status_code=500, detail="检查流程没有返回结果")
    return result


@app.post("/api/check/stream")
def api_check_stream(
    file: UploadFile = File(...),
    route: str = Form("fast"),
    deep: bool = Form(False),
    thread_id: str = Form(""),
    user: str = Depends(current_user),
) -> StreamingResponse:
    """同一份检查逻辑的 SSE 版本：阶段事件 + 最终 done。

    事件：{stage: parse|requirements|evidence|judge, status: start|done, detail}
    结束：{done: true, report_id, report_url, session_id, stats, ran_llm, route_note}
    失败：{error: {status, detail}}，前端据此显示原因与重试入口。
    """
    _validate_check_input(file.filename, route)
    upload_bytes = _read_upload(file)
    filename = file.filename or "submission.zip"
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

    def gen():
        try:
            for event in _check_steps(
                upload_bytes=upload_bytes,
                filename=filename,
                route=route,
                deep=deep,
                thread_id=thread_id,
                user=user,
            ):
                if not event.get("done"):
                    yield _sse(event)
                    continue
                result = event["result"]
                yield _sse({
                    "done": True,
                    "report_id": result["report_id"],
                    "report_url": result["report_url"],
                    "session_id": result["session_id"],
                    "stats": result["stats"],
                    "ran_llm": result["ran_llm"],
                    "route_note": result["route_note"],
                })
        except HTTPException as exc:
            yield _sse({"error": {"status": exc.status_code, "detail": exc.detail}})
        except Exception as exc:  # noqa: BLE001 - 流里只能以事件报错
            yield _sse({"error": {"status": 500, "detail": f"{type(exc).__name__}: {exc}"}})

    return StreamingResponse(gen(), media_type="text/event-stream", headers=headers)


class ChatIn(BaseModel):
    session_id: str
    question: str
    mode: str = "chat"  # chat / focus

@app.get("/api/sessions")
def api_sessions(user: str = Depends(current_user)) -> list[dict]:
    """当前账号的历史会话列表（落盘，重启/换浏览器都在）。"""
    d = _user_session_dir(user)
    out: list[dict] = []
    for p in d.glob("*.json"):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        st = s.get("stats", {})
        out.append({
            "session_id": p.stem,
            "zip_name": s.get("title") or s.get("zip_name", ""),
            "created_at": s.get("updated_at") or s.get("created_at", 0),
            "report_id": s.get("report_id", ""),
            "checks": len([m for m in s.get("messages", []) if m.get("role") == "result"]),
            "critical": st.get("critical", 0),
            "warning": st.get("warning", 0),
            "suggestion": st.get("suggestion", 0),
        })
    out.sort(key=lambda x: x["created_at"], reverse=True)
    return out


@app.delete("/api/session/{sid}")
def api_delete_session(sid: str, user: str = Depends(current_user)) -> dict:
    """删除一条历史对话。只删自己目录下的，别人的删不到。"""
    path = _user_session_dir(user) / f"{sid}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="会话不存在")
    path.unlink()
    _cache_drop(user, sid)
    return {"ok": True}


@app.get("/api/session/{sid}/messages")
def api_session_messages(sid: str, user: str = Depends(current_user)) -> dict:
    """取一条历史会话的完整聊天记录。"""
    session = _load_session(user, sid)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {
        "session_id": sid,
        "zip_name": session.get("zip_name", ""),
        "messages": session.get("messages", []),
    }


@app.post("/api/chat")
def api_chat(payload: ChatIn, user: str = Depends(current_user)) -> dict:
    """对话。带提交包就围绕检查结果回答，不带也能纯聊天/答疑。"""
    # 只认当前用户自己的会话（缓存按 (user, sid) 分桶，磁盘再按用户目录隔离）。
    # 匿名桶（/assignment 页面）不在这里兜底：登录接口不能读匿名会话，否则跨用户可越权。
    session = _cache_get(user, payload.session_id) or _load_session(user, payload.session_id)
    if session is None:
        # 还没上传提交包：建一个空会话，支持知识点答疑、工具问答、闲聊
        session = build_session([], {"critical": 0, "warning": 0, "suggestion": 0}, False, "", "")
        session["title"] = "日常问答"
    session.setdefault("messages", [])
    _cache_put(user, payload.session_id, session)

    if session.get("assignment"):
        import asyncio

        from .assignment_chat import answer as assignment_answer

        reply = asyncio.run(assignment_answer(session, payload.question))
    else:
        reply = chat_answer(session, payload.question, mode=payload.mode)
    session["messages"].append({"role": "me", "text": payload.question})
    session["messages"].append({"role": "bot", **reply})
    _persist_session(user, payload.session_id, session)
    return reply


@app.post("/api/chat/stream")
async def api_chat_stream(payload: ChatIn, user: str = Depends(current_user)):
    """流式追问（SSE）。作业检查会话走模型+工具，逐字吐出；其他会话一次性输出。"""
    session = _cache_get(user, payload.session_id) or _load_session(user, payload.session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    session.setdefault("messages", [])
    _cache_put(user, payload.session_id, session)

    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

    def sse(obj):
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

    if not session.get("assignment"):
        reply = chat_answer(session, payload.question, mode=payload.mode)

        async def gen_plain():
            yield sse({"delta": reply.get("text", "")})
            yield sse({"done": True, "chips": reply.get("chips"), "source": reply.get("source")})
            session["messages"].append({"role": "me", "text": payload.question})
            session["messages"].append({"role": "bot", **reply})
            _persist_session(user, payload.session_id, session)

        return StreamingResponse(gen_plain(), media_type="text/event-stream", headers=headers)

    from .assignment_chat import stream_answer

    async def gen_assign():
        chunks: list[str] = []
        async for piece in stream_answer(session, payload.question):
            if piece.get("delta"):
                chunks.append(piece["delta"])
            yield sse(piece)
        text = "".join(chunks)
        session["messages"].append({"role": "me", "text": payload.question})
        session["messages"].append(
            {
                "role": "bot",
                "text": text,
                "chips": ["先改哪个？", "R3 为什么不合格？", "帮我补一段结论"],
                "source": "模型",
            }
        )
        _persist_session(user, payload.session_id, session)

    return StreamingResponse(gen_assign(), media_type="text/event-stream", headers=headers)


@app.get("/api/report/{report_id}", response_class=PlainTextResponse)
def api_report(report_id: str, user: str = Depends(current_user)) -> str:
    """下载报告：必须登录，且只能读自己的。

    没有归属信息的报告（历史文件、匿名检查）一律按"不存在"处理 ——
    之前这里不校验身份，任何人拿到 ID 都能读别人的报告。
    """
    if not _REPORT_ID.match(report_id or ""):
        raise HTTPException(status_code=404, detail="报告不存在")
    path = REPORT_DIR / f"{report_id}.md"
    if not path.exists() or _report_owner(report_id) != user:
        raise HTTPException(status_code=404, detail="报告不存在")
    return path.read_text(encoding="utf-8")


def _own_report(report_id: str, user: str) -> str:
    """报告的归属校验：只知道 ID 不足以读别人报告里的原文。"""
    if not _REPORT_ID.match(report_id or ""):
        raise HTTPException(status_code=404, detail="报告不存在")
    if not (REPORT_DIR / f"{report_id}.md").exists() or _report_owner(report_id) != user:
        raise HTTPException(status_code=404, detail="报告不存在")
    return report_id


@app.get("/api/report/{report_id}/source")
def api_report_source(report_id: str, user: str = Depends(current_user)) -> dict:
    """报告原文快照的目录 + 每条检查项的定位偏移。

    前端拿 spans 里的 doc/start/end 去 /source/{index} 取窗口正文。
    没有快照（老报告、纯图片提交）时 documents 为空，前端据此显示兜底文案。
    """
    from .source_store import load_sources

    _own_report(report_id, user)
    data = load_sources(report_id)
    docs = data["documents"]
    total = sum(len(d.get("text") or "") for d in docs)
    return {
        "documents": [
            {
                "index": i,
                "name": d.get("name") or f"文档 {i + 1}",
                "length": len(d.get("text") or ""),
                "preview": " ".join((d.get("text") or "")[:90].split()),
            }
            for i, d in enumerate(docs)
        ],
        "spans": data["spans"],
        "hints": data["hints"],
        "total_chars": total,
    }


@app.get("/api/report/{report_id}/source/{index}")
def api_report_source_doc(
    report_id: str,
    index: int,
    start: int = -1,
    end: int = -1,
    context: int = 600,
    user: str = Depends(current_user),
) -> dict:
    """取某份原文的一个窗口。

    start/end 是证据在原文里的绝对偏移（来自 spans），context 是前后各带多少字。
    不给 start/end 就返回开头一段，用于"只看文档"。
    """
    from .source_store import load_sources

    _own_report(report_id, user)
    docs = load_sources(report_id)["documents"]
    if index < 0 or index >= len(docs):
        raise HTTPException(status_code=404, detail="文档不存在")
    text = str(docs[index].get("text") or "")
    ctx = max(0, min(int(context), 5000))

    if start < 0 or end <= start:
        head = min(len(text), max(ctx * 2, 1200))
        return {
            "index": index,
            "name": docs[index].get("name") or f"文档 {index + 1}",
            "text": text[:head],
            "start": 0,
            "end": 0,
            "total": len(text),
            "quote": "",
        }

    s = min(max(start, 0), len(text))
    e = min(max(end, s), len(text))
    lo = max(0, s - ctx)
    hi = min(len(text), e + ctx)
    return {
        "index": index,
        "name": docs[index].get("name") or f"文档 {index + 1}",
        "text": text[lo:hi],
        "start": lo,
        "end": hi,
        "total": len(text),
        "quote": text[s:e],
    }


# ---------- 资料总结：课件 / 通知 → 笔记 ----------

def _user_material_dir(user: str) -> Path:
    d = MATERIAL_DIR / _safe_name(user)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clean_course(name: str) -> str:
    """课程名去掉尖括号引号等会破坏前端属性的字符，并限长。"""
    return re.sub(r"[\"'<>&\\]", "", str(name or "")).strip()[:40]


@app.post("/api/material")
def api_material_upload(
    file: UploadFile = File(...),
    course: str = Form(""),
    user: str = Depends(current_user),
) -> dict:
    """上传课件或通知，抽出文字并生成重点笔记。course 是所属课程，可留空。"""
    from .materials import make_note

    name = file.filename or "资料"
    suffix = Path(name).suffix.lower()
    allowed = {".pdf", ".docx", ".pptx", ".txt", ".md", ".csv"}
    if suffix not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"暂不支持 {suffix or '该格式'}，可用：PDF / Word / PPT / txt / md",
        )

    mid = uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix="precheck-mat-") as tmp:
        path = Path(tmp) / f"upload{suffix}"
        path.write_bytes(_read_upload(file))
        try:
            note = make_note(path, name)
        except Exception as exc:  # noqa: BLE001 - 坏文件当输入错误
            raise HTTPException(status_code=400, detail=f"解析失败：{type(exc).__name__}: {exc}") from exc

    note["id"] = mid
    note["course"] = _clean_course(course)
    note["ts"] = int(time.time() * 1000)
    (_user_material_dir(user) / f"{mid}.json").write_text(
        json.dumps(note, ensure_ascii=False), encoding="utf-8"
    )
    return note


@app.get("/api/materials")
def api_materials(user: str = Depends(current_user)) -> dict:
    out = []
    for p in _user_material_dir(user).glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({
            "id": d.get("id") or p.stem,
            "title": d.get("title", ""),
            "summary": d.get("summary", ""),
            "points": len(d.get("points") or []),
            "chars": d.get("chars", 0),
            "engine": d.get("engine", ""),
            "course": d.get("course", ""),
            "ts": d.get("ts", 0),
        })
    out.sort(key=lambda x: -x.get("ts", 0))
    return {"items": out}


@app.post("/api/course/rename")
def api_course_rename(payload: dict, user: str = Depends(current_user)) -> dict:
    """课程改名 / 删除：把该用户下所有属于旧课程名的资料改成新名字，新名字为空即取消归类。"""
    old = _clean_course(payload.get("old")) if isinstance(payload, dict) else ""
    new = _clean_course(payload.get("new")) if isinstance(payload, dict) else ""
    if not old:
        raise HTTPException(status_code=400, detail="缺少原课程名")

    updated = 0
    for p in _user_material_dir(user).glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if _clean_course(d.get("course", "")) != old:
            continue
        d["course"] = new
        p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        updated += 1
    return {"ok": True, "updated": updated}


@app.get("/api/material/{mid}")
def api_material_get(mid: str, user: str = Depends(current_user)) -> dict:
    path = _user_material_dir(user) / f"{mid}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="笔记不存在")
    return json.loads(path.read_text(encoding="utf-8"))


@app.delete("/api/material/{mid}")
def api_material_delete(mid: str, user: str = Depends(current_user)) -> dict:
    path = _user_material_dir(user) / f"{mid}.json"
    if path.exists():
        path.unlink()
    return {"ok": True}


@app.get("/api/material/{mid}/md", response_class=PlainTextResponse)
def api_material_md(mid: str, user: str = Depends(current_user)) -> str:
    from .materials import note_to_md

    path = _user_material_dir(user) / f"{mid}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="笔记不存在")
    return note_to_md(json.loads(path.read_text(encoding="utf-8")))


# ---------- 课表截图识别 ----------

@app.post("/api/schedule/ocr")
def api_schedule_ocr(
    file: UploadFile = File(...),
    user: str = Depends(current_user),
) -> dict:
    """识别课表截图，返回课程列表供前端确认后导入。"""
    from .timetable import recognize

    suffix = Path(file.filename or "tt.png").suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
        raise HTTPException(status_code=400, detail="请上传图片：png / jpg")

    with tempfile.TemporaryDirectory(prefix="precheck-tt-") as tmp:
        path = Path(tmp) / f"tt{suffix}"
        path.write_bytes(_read_upload(file, limit=10 * 1024 * 1024))
        return recognize(path, file.filename or "课表")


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
        verdicts = toolbox.get_semantic_verdicts()

        from .rules.engine import RuleEngine

        done = {v.get("rule") for v in verdicts}
        missing = [r["id"] for r in RuleEngine().semantic_rules if r["id"] not in done]
        if missing:
            from .cli import TASK_FOLLOWUP

            retry = AgentLoop(provider, toolbox, recorder=TraceRecorder(), budget=Budget(max_steps=6))
            retry.run(TASK_FOLLOWUP.format(missing="、".join(missing)))
            verdicts = toolbox.get_semantic_verdicts()
        return verdicts
    finally:
        toolbox.close()


INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PrecheckAgent · AI 作业预检与证据定位</title>
<style>
/* ================= 设计令牌 ================= */
:root{
  --bg:#0A0B0E; --bg2:#0D0F13; --panel:#12151A; --panel2:#171B21;
  --line:rgba(255,255,255,.07); --line2:rgba(255,255,255,.14);
  --fg:#E9EBEF; --dim:#98A0AA; --dim2:#6B7280;
  --accent:#E2B44B; --accent-bg:rgba(226,180,75,.10); --accent-line:rgba(226,180,75,.32);
  --amber:#E2B44B; --red:#F0645F; --green:#4FC79B; --blue:#6FB6DF;
  --top-bg:rgba(10,11,14,.82); --code-bg:#08090C; --code-fg:#C6D0DC;
  --shadow:0 20px 48px rgba(0,0,0,.55);
  --rail:76px; --sub:248px; --content:1000px;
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

/* ================= 基础 ================= */
*{box-sizing:border-box}
html,body{height:100%}
body{
  margin:0;color:var(--fg);background-color:var(--bg);
  background-image:
    linear-gradient(180deg,rgba(10,11,14,.74) 0%,rgba(10,11,14,.60) 42%,rgba(10,11,14,.84) 100%),
    radial-gradient(1100px 520px at 88% -12%, var(--accent-bg), transparent 62%),
    url("/static/bg-dark.jpg?v=2");
  background-size:cover;background-position:center;background-repeat:no-repeat;background-attachment:fixed;
  font:14px/1.62 "Inter","Segoe UI Variable Text","Segoe UI",system-ui,"PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;
}
/* 浅色主题：同一张教室照片"洗白"版，只留空间感 */
html[data-theme="light"] body{
  background-image:
    linear-gradient(180deg,rgba(247,247,244,.76) 0%,rgba(247,247,244,.62) 42%,rgba(247,247,244,.88) 100%),
    radial-gradient(1100px 520px at 88% -12%, var(--accent-bg), transparent 62%),
    url("/static/bg-light.jpg?v=2");
}
body.over{outline:2px dashed var(--accent);outline-offset:-8px}
::selection{background:var(--accent-line);color:var(--fg)}
:focus-visible{outline:2px solid var(--accent-line);outline-offset:2px;border-radius:6px}
.chat::-webkit-scrollbar,.vbody::-webkit-scrollbar,.convs::-webkit-scrollbar,
.msgs::-webkit-scrollbar,.codeblock::-webkit-scrollbar{width:10px;height:10px}
.chat::-webkit-scrollbar-thumb,.vbody::-webkit-scrollbar-thumb,.convs::-webkit-scrollbar-thumb,
.msgs::-webkit-scrollbar-thumb,.codeblock::-webkit-scrollbar-thumb{
  background:rgba(255,255,255,.09);border-radius:8px;border:3px solid transparent;background-clip:padding-box;
}
.chat::-webkit-scrollbar-track,.vbody::-webkit-scrollbar-track,.convs::-webkit-scrollbar-track,
.msgs::-webkit-scrollbar-track{background:transparent}
html[data-theme="light"] .chat::-webkit-scrollbar-thumb,
html[data-theme="light"] .vbody::-webkit-scrollbar-thumb,
html[data-theme="light"] .convs::-webkit-scrollbar-thumb,
html[data-theme="light"] .msgs::-webkit-scrollbar-thumb{background:rgba(20,25,35,.16);background-clip:padding-box}

.shell{display:flex;height:100%;min-width:0}
svg{flex:none}

/* ================= 侧栏：图标条 + 会话列表 ================= */
.side{display:flex;flex:none;min-height:0}
.rail{
  width:var(--rail);flex:none;display:flex;flex-direction:column;align-items:center;
  padding:14px 0 12px;border-right:1px solid var(--line);background:var(--bg2);
}
.logo{
  width:36px;height:36px;border-radius:11px;display:grid;place-items:center;flex:none;
  background:var(--accent);color:#0A0B0E;font-weight:800;font-size:16px;letter-spacing:-.02em;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.35);
}
.nav{display:flex;flex-direction:column;gap:4px;margin-top:16px;width:100%;align-items:center}
.nv{
  width:60px;display:flex;flex-direction:column;align-items:center;gap:5px;
  border:1px solid transparent;background:transparent;color:var(--dim);
  border-radius:10px;padding:9px 0 7px;font:inherit;font-size:10.5px;letter-spacing:.02em;
  cursor:pointer;transition:background .16s,color .16s,border-color .16s;
}
.nv svg{width:19px;height:19px;stroke:currentColor;fill:none;stroke-width:1.6;
  stroke-linecap:round;stroke-linejoin:round}
.nv:hover{color:var(--fg);background:var(--panel)}
.nv.on{color:var(--accent);background:var(--accent-bg);border-color:var(--accent-line)}
.rail-foot{margin-top:auto;padding-top:10px;display:flex;flex-direction:column;align-items:center;gap:8px}

.sl{
  width:var(--sub);flex:none;min-height:0;flex-direction:column;
  border-right:1px solid var(--line);background:var(--bg2);display:none;
}
/* 侧栏做成半透明玻璃，让背景照片透出一点层次（不透会影响可读性） */
.rail,.sl{background:rgba(13,15,19,.66);backdrop-filter:blur(18px)}
html[data-theme="light"] .rail,html[data-theme="light"] .sl{background:rgba(252,252,250,.66)}
body[data-view="chat"] .sl{display:flex}
.sub-head{
  display:flex;align-items:center;justify-content:space-between;
  padding:16px 12px 10px 16px;font-size:11px;letter-spacing:.09em;text-transform:uppercase;
  color:var(--dim2);font-weight:600;
}
.newbtn{
  width:28px;height:28px;flex:none;display:grid;place-items:center;border-radius:8px;
  border:1px solid var(--line);background:var(--panel);color:var(--dim);cursor:pointer;
  font:inherit;font-size:16px;line-height:1;transition:.16s;
}
.newbtn:hover{color:var(--accent);border-color:var(--accent-line);background:var(--accent-bg)}
.convs{flex:1;overflow-y:auto;padding:0 10px 10px;display:flex;flex-direction:column;gap:2px}
.conv{
  position:relative;width:100%;border:1px solid transparent;background:transparent;color:var(--dim);
  border-radius:8px;padding:8px 10px;cursor:pointer;text-align:left;font-family:inherit;
  transition:background .14s,color .14s,border-color .14s;
}
.conv:hover{background:var(--panel);color:var(--fg)}
.conv.on{background:var(--panel);border-color:var(--line2);color:var(--fg)}
.conv.on::before{
  content:"";position:absolute;left:0;top:9px;bottom:9px;width:2px;border-radius:2px;background:var(--accent);
}
.conv .ct{font-size:12.8px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-right:18px}
.del{
  position:absolute;top:6px;right:5px;width:18px;height:18px;border:0;border-radius:5px;
  background:transparent;color:var(--dim2);font-size:14px;line-height:1;cursor:pointer;
  font-family:inherit;display:grid;place-items:center;opacity:0;transition:.14s;
}
.conv:hover .del,.conv.on .del{opacity:1}
.del:hover{background:rgba(240,100,95,.14);color:var(--red)}
@media (hover:none){ .del{opacity:1} }
.conv .cm{font-size:10.5px;color:var(--dim2);margin-top:3px;display:flex;align-items:center;gap:6px}
.cb{font-size:10px;padding:1px 6px;border-radius:5px;line-height:1.6;border:1px solid transparent}
.cb.crit{background:rgba(240,100,95,.13);color:var(--red);border-color:rgba(240,100,95,.25)}
.cb.ok{background:rgba(79,199,155,.12);color:var(--green);border-color:rgba(79,199,155,.24)}
.cb.chat{background:var(--accent-bg);color:var(--dim);border-color:var(--line)}
.cb.warn{background:rgba(226,180,75,.12);color:var(--amber);border-color:rgba(226,180,75,.24)}
.cn{color:var(--dim2)}
.side-foot{font-size:10.5px;color:var(--dim2);padding:10px 14px 14px;line-height:1.6;
  border-top:1px solid var(--line)}

/* ================= 主区顶栏 ================= */
.main{flex:1;min-width:0;display:flex;flex-direction:column;min-height:0}
.top{
  flex:none;height:56px;padding:0 18px 0 22px;display:flex;align-items:center;gap:8px;
  border-bottom:1px solid var(--line);background:var(--top-bg);backdrop-filter:blur(10px);
}
.menu{display:none;width:30px;height:30px;border:1px solid var(--line);border-radius:8px;
  background:transparent;color:var(--dim);cursor:pointer;place-items:center}
.menu svg,.tbtn svg{width:16px;height:16px;stroke:currentColor;fill:none;stroke-width:1.7;
  stroke-linecap:round;stroke-linejoin:round}
.top h1{margin:0;font-size:13.5px;font-weight:600;letter-spacing:-.005em;color:var(--fg);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.top .spacer{flex:1}
.tbtn{
  position:relative;width:30px;height:30px;flex:none;display:grid;place-items:center;
  border:1px solid transparent;background:transparent;color:var(--dim);
  border-radius:8px;cursor:pointer;transition:.15s;
}
.tbtn:hover{color:var(--fg);background:var(--panel);border-color:var(--line)}
.tbtn.on{color:var(--accent);background:var(--accent-bg);border-color:var(--accent-line)}
.tbtn .dot{position:absolute;top:5px;right:6px;width:5px;height:5px;border-radius:50%;
  background:var(--amber);display:none;box-shadow:0 0 0 2px var(--bg)}
.tbtn .dot.on{display:block}
.who{color:var(--dim);font-size:12px;display:flex;align-items:center;gap:7px;margin-left:6px;
  padding-left:10px;border-left:1px solid var(--line)}
.logout{background:transparent;border:1px solid var(--line);color:var(--dim2);
  border-radius:7px;font-size:11px;padding:3px 9px;cursor:pointer;font-family:inherit;transition:.15s}
.logout:hover{color:var(--fg);border-color:var(--line2)}
.report-link{
  color:var(--dim);font-size:12px;text-decoration:none;border:1px solid var(--line);
  padding:5px 11px;border-radius:7px;transition:.15s;display:none;flex:none;
}
.report-link:hover{color:var(--accent);border-color:var(--accent-line)}
.report-link.on{display:inline-block}

/* ================= 对话 ================= */
.chat{flex:1;overflow-y:auto;padding:26px 24px 6px}
.inner{max-width:768px;margin:0 auto;display:flex;flex-direction:column;gap:20px}
.row{display:flex;gap:11px;align-items:flex-start}
.row.me{flex-direction:row-reverse}
.avatar{
  width:26px;height:26px;border-radius:7px;flex:none;display:grid;place-items:center;
  font-size:11px;font-weight:600;background:var(--panel);border:1px solid var(--line);color:var(--dim);
}
.row.me .avatar{background:var(--accent-bg);border-color:var(--accent-line);color:var(--accent)}
.body{min-width:0;max-width:100%}
.body.wide{flex:1}
.bubble{
  font-size:14.5px;line-height:1.75;white-space:pre-wrap;word-break:break-word;
  padding:1px 0;color:var(--fg);
}
.row.me .bubble{
  background:var(--accent-bg);border:1px solid var(--accent-line);color:var(--fg);
  border-radius:12px 12px 4px 12px;padding:9px 13px;font-weight:500;
}
.codeblock{
  margin:12px 0 0;background:var(--code-bg);border:1px solid var(--line);border-radius:10px;
  padding:13px 15px;overflow:auto;font-family:ui-monospace,"SF Mono",Consolas,monospace;
  font-size:12.5px;line-height:1.7;color:var(--code-fg);position:relative;white-space:pre;
}
.copy{
  position:absolute;top:8px;right:8px;background:var(--panel2);color:var(--dim);
  border:1px solid var(--line);border-radius:6px;font-size:11px;padding:3px 8px;
  cursor:pointer;font-family:inherit;transition:.15s;
}
.copy:hover{color:var(--fg);border-color:var(--line2)}
.src{font-size:11px;color:var(--dim2);margin-top:7px}

.verdict{display:flex;gap:13px;align-items:center;padding:15px 17px;border-radius:12px;
  border:1px solid var(--line);background:var(--panel)}
.verdict .vic{font-size:20px;line-height:1;flex:none;filter:grayscale(.15)}
.verdict h2{margin:0 0 2px;font-size:15.5px;font-weight:650;letter-spacing:-.01em}
.verdict p{margin:0;color:var(--dim);font-size:12.5px}
.verdict.bad{border-color:rgba(240,100,95,.32);background:rgba(240,100,95,.06)}
.verdict.bad h2{color:var(--red)}
.verdict.mid{border-color:rgba(226,180,75,.32);background:rgba(226,180,75,.06)}
.verdict.mid h2{color:var(--amber)}
.verdict.good{border-color:rgba(79,199,155,.3);background:rgba(79,199,155,.05)}
.verdict.good h2{color:var(--green)}

.cards{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:12px}
.card{
  padding:13px 15px;border-radius:12px;background:var(--panel);
  border:1px solid var(--line);border-left:2px solid var(--line);
  transition:border-color .16s,background .16s;
}
.card.c1{border-left-color:var(--red)}
.card.c2{border-left-color:var(--amber)}
.card.c3{border-left-color:var(--blue)}
.card .n{font-size:24px;font-weight:700;line-height:1.1;letter-spacing:-.02em;
  font-variant-numeric:tabular-nums}
.card.c1 .n{color:var(--red)} .card.c2 .n{color:var(--amber)} .card.c3 .n{color:var(--blue)}
.card .l{font-size:12px;color:var(--dim);margin-top:3px}

.issues{display:grid;gap:9px;margin-top:12px}
.issue{padding:14px 16px;border-radius:12px;background:var(--panel);
  border:1px solid var(--line);border-left:2px solid var(--line)}
.issue.critical{border-left-color:var(--red)}
.issue.warning{border-left-color:var(--amber)}
.issue.suggestion{border-left-color:var(--blue)}
.issue-top{display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap}
.badge{font-size:10.5px;font-weight:600;padding:2px 8px;border-radius:5px;border:1px solid transparent}
.badge.critical{background:rgba(240,100,95,.13);color:var(--red);border-color:rgba(240,100,95,.24)}
.badge.warning{background:rgba(226,180,75,.12);color:var(--amber);border-color:rgba(226,180,75,.24)}
.badge.suggestion{background:rgba(111,182,223,.12);color:var(--blue);border-color:rgba(111,182,223,.24)}
.rid{font-size:11px;color:var(--dim2);font-family:ui-monospace,Consolas,monospace}
.issue-title{font-size:14px;font-weight:600;line-height:1.55;letter-spacing:-.005em}
.kv{margin-top:8px;font-size:13px;color:var(--dim)}
.kv b{color:var(--fg);font-weight:600}
.kv code{font-family:ui-monospace,Consolas,monospace;font-size:11.5px;color:var(--code-fg);
  background:var(--code-bg);border:1px solid var(--line);border-radius:5px;padding:1px 5px;word-break:break-all}
.summary{color:var(--dim2);font-size:12px;margin-top:10px}
.delta{margin-top:12px;border:1px solid var(--line);border-radius:11px;padding:12px 14px;background:var(--panel2)}
.delta .dh{font-size:13px;font-weight:650;margin-bottom:5px}
.delta .dh span{font-weight:400;color:var(--dim);margin-left:6px;font-size:11.5px}
.delta .dl{font-size:12.5px;color:var(--dim);margin-top:4px;line-height:1.65;word-break:break-word}
.delta .dl b{color:var(--fg)}
.delta .dl.ok b{color:var(--green)}
.delta .dl.new b{color:var(--amber)}
.racts{display:flex;gap:8px;flex-wrap:wrap;margin-top:13px}
.ract{background:transparent;border:1px solid var(--line);color:var(--dim);border-radius:8px;
  padding:7px 12px;font-size:12.5px;cursor:pointer;font-family:inherit;transition:.15s}
.ract:hover{color:var(--fg);border-color:var(--line2);background:var(--panel)}
.ract.go{background:var(--accent);color:#0A0B0E;border-color:var(--accent);font-weight:600}
.ract.go:hover{filter:brightness(1.06);color:#0A0B0E}

.empty{margin-top:4px;padding:46px 24px;text-align:center;border:1px dashed var(--line);
  border-radius:14px;color:var(--dim2);transition:.18s}
.empty .eico{width:42px;height:42px;margin:0 auto 14px;border-radius:11px;display:grid;
  place-items:center;color:var(--accent);background:var(--accent-bg);border:1px solid var(--accent-line)}
.empty .eico svg{width:20px;height:20px;stroke:currentColor;fill:none;stroke-width:1.6;
  stroke-linecap:round;stroke-linejoin:round}
.empty .et{font-size:14px;color:var(--fg);font-weight:600}
.empty .es{font-size:12.5px;margin-top:6px;color:var(--dim2);line-height:1.75}
body.over .empty{border-color:var(--accent);background:var(--accent-bg)}

/* ================= 输入区 ================= */
.composer{flex:none;border-top:1px solid var(--line);background:var(--top-bg);
  backdrop-filter:blur(10px);padding:14px 24px 16px}
.composer .inner{max-width:768px;margin:0 auto;gap:0}
.inputbar{display:flex;align-items:flex-end;gap:6px;background:var(--panel);
  border:1px solid var(--line);border-radius:13px;padding:7px 7px 7px 8px;transition:.16s}
.inputbar:focus-within{border-color:var(--accent-line);box-shadow:0 0 0 3px var(--accent-bg)}
#msg{flex:1;background:transparent;border:0;outline:none;resize:none;color:var(--fg);
  font:14.5px/1.55 inherit;max-height:132px;padding:8px 4px}
#msg::placeholder{color:var(--dim2)}
.ibtn{border:0;background:transparent;color:var(--dim);cursor:pointer;
  width:32px;height:32px;border-radius:8px;display:grid;place-items:center;flex:none;
  font-size:17px;line-height:1;transition:.15s}
.ibtn:hover{background:var(--panel2);color:var(--fg)}
.send{border:0;background:var(--accent);color:#0A0B0E;font-weight:600;font-size:13px;
  padding:8px 16px;border-radius:8px;cursor:pointer;flex:none;transition:.15s;font-family:inherit}
.send:hover{filter:brightness(1.06)}
.send:disabled{opacity:.45;cursor:default;filter:none}
.meta-row{display:flex;align-items:center;gap:14px;margin-top:9px;font-size:11.5px;color:var(--dim2)}
.meta-row label{display:flex;align-items:center;gap:6px;cursor:pointer}
.meta-row input{accent-color:var(--accent);width:13px;height:13px}
.meta-row .fname{color:var(--green);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

.dots{display:inline-flex;gap:4px;align-items:center;height:18px}
.dots i{width:4px;height:4px;border-radius:50%;background:var(--dim);display:block;animation:blink 1.2s infinite}
.dots i:nth-child(2){animation-delay:.18s} .dots i:nth-child(3){animation-delay:.36s}
@keyframes blink{0%,80%,100%{opacity:.25}40%{opacity:1}}

/* ================= 视图容器 ================= */
.view{flex:1;min-height:0;display:none;flex-direction:column}
.view.on{display:flex;animation:fade .20s ease both}
@keyframes fade{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
.vhead{width:100%;max-width:var(--content);margin:0 auto;padding:26px 30px 12px;flex:none}
.vhead h2{margin:0;font-size:19px;font-weight:650;letter-spacing:-.02em}
.vhead p{margin:6px 0 0;color:var(--dim);font-size:12.8px;line-height:1.65}
.vbody{flex:1;min-height:0;overflow-y:auto;padding:0 30px 44px}
.vbody > *{width:100%;max-width:var(--content);margin-left:auto;margin-right:auto}

.drop{border:1px dashed var(--line2);border-radius:13px;padding:26px;text-align:center;
  color:var(--dim);cursor:pointer;transition:.18s;background:var(--panel)}
.drop:hover,.drop.hot{border-color:var(--accent-line);background:var(--accent-bg)}
.drop .dico{font-size:22px;margin-bottom:8px;opacity:.9}
.drop .dt{font-size:13.5px;font-weight:600;color:var(--fg)}
.drop .ds{font-size:11.5px;margin-top:5px;color:var(--dim2);line-height:1.7}

/* 视图里的卡片列表（不是对话里的统计卡） */
.vbody .cards{display:flex;flex-direction:column;gap:9px;margin-top:14px}
.vbody .card{padding:15px 17px;border-left:1px solid var(--line);border-radius:12px}
.vbody .card:hover{border-color:var(--line2);background:var(--panel2)}
.vbody .card h3{margin:0;font-size:13.8px;font-weight:600;display:flex;align-items:center;gap:9px;
  justify-content:space-between;line-height:1.5;letter-spacing:-.005em}
.vbody .card ul{margin:10px 0 0;padding-left:17px;font-size:13px;line-height:1.85;color:var(--dim)}
.vbody .card .sub{color:var(--dim);font-size:12.5px;margin-top:6px;line-height:1.7;
  display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.vbody .card .acts{display:flex;gap:7px;margin-top:12px;flex-wrap:wrap;align-items:center}

.lb{border:1px solid var(--line);background:var(--panel2);color:var(--dim);border-radius:8px;
  padding:6px 12px;font:inherit;font-size:12.3px;cursor:pointer;transition:.15s;white-space:nowrap}
.lb:hover{color:var(--fg);border-color:var(--line2);background:var(--panel)}
.lb.danger:hover{color:var(--red);border-color:rgba(240,100,95,.4);background:rgba(240,100,95,.07)}
.tag{font-size:10.5px;padding:2px 8px;border-radius:6px;background:var(--panel2);color:var(--dim2);
  border:1px solid var(--line);white-space:nowrap;font-weight:400;font-variant-numeric:tabular-nums}

.chips{display:flex;flex-wrap:wrap;gap:7px;margin-top:10px}
.chip{background:transparent;border:1px solid var(--line);color:var(--dim);
  padding:6px 12px;border-radius:8px;font-size:12.3px;cursor:pointer;
  font-family:inherit;transition:.15s;font-variant-numeric:tabular-nums}
.chip:hover{border-color:var(--line2);color:var(--fg);background:var(--panel)}
.chip.on{border-color:var(--accent-line);color:var(--accent);background:var(--accent-bg)}
.chip .cx{font-style:normal;margin-left:5px;color:var(--dim2);font-size:12px}
.chip .cx:hover{color:var(--red)}

.mrow{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:4px;align-items:center}

/* ================= 课表 ================= */
.sc-form{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}
.sc-form input,.sc-form select,.sc-edit input,.sc-edit select{
  background:var(--panel);border:1px solid var(--line);color:var(--fg);
  border-radius:9px;padding:8px 11px;font:inherit;font-size:12.8px;outline:none;transition:.15s;
}
.sc-form input:focus,.sc-form select:focus,.sc-edit input:focus,.sc-edit select:focus{
  border-color:var(--accent-line);box-shadow:0 0 0 3px var(--accent-bg)}
.sc-form input[type=time],.sc-edit input[type=time]{width:112px;font-variant-numeric:tabular-nums}
.sc-form input[id=scName]{min-width:200px;flex:1}
.sc-free,.sc-day-card{border:1px solid var(--line);background:var(--panel);border-radius:12px;
  padding:14px 16px;margin-bottom:12px}
.sc-free h4,.sc-day h4{margin:0 0 9px;font-size:12px;color:var(--dim2);font-weight:600;
  letter-spacing:.06em;text-transform:uppercase}
.slots{display:flex;flex-wrap:wrap;gap:7px}
.slot{font-size:12px;padding:4px 10px;border-radius:7px;background:rgba(79,199,155,.1);
  color:var(--green);border:1px solid rgba(79,199,155,.22);font-variant-numeric:tabular-nums}
.slot.none{background:rgba(240,100,95,.09);color:var(--red);border-color:rgba(240,100,95,.22)}
.sc-day{margin-bottom:14px}
.sc-day h4{color:var(--dim);padding-left:2px}
.sc-course{display:flex;justify-content:space-between;gap:12px;font-size:13px;align-items:center;
  padding:9px 13px;border-radius:10px;background:var(--panel);border:1px solid var(--line);
  margin-bottom:6px;transition:.15s}
.sc-course:hover{border-color:var(--line2);background:var(--panel2)}
.sc-course b{font-weight:600;font-size:13px;letter-spacing:-.005em}
.sc-course span{color:var(--dim);font-size:12px;font-variant-numeric:tabular-nums;
  display:flex;align-items:center;gap:4px}
.sc-course .sc-ops{display:flex;gap:6px;flex:none}
.sc-course.editing{display:block;background:var(--panel2)}
.sc-edit{display:flex;gap:7px;flex-wrap:wrap;align-items:center}
.sc-edit .ed-name{min-width:150px;flex:1}

/* ================= 抽屉 ================= */
.drawer{
  position:fixed;top:0;right:0;bottom:0;width:346px;max-width:94vw;z-index:60;
  background:var(--bg2);border-left:1px solid var(--line);
  display:flex;flex-direction:column;transform:translateX(103%);
  transition:transform .22s ease;box-shadow:var(--shadow);
}
.drawer.on{transform:none}
.dhead{display:flex;align-items:center;gap:10px;padding:14px 15px;border-bottom:1px solid var(--line)}
.dava{width:34px;height:34px;border-radius:9px;display:grid;place-items:center;flex:none;
  background:var(--accent-bg);border:1px solid var(--accent-line);color:var(--accent);font-weight:700;font-size:13px}
.dhead .nm{font-size:13.5px;font-weight:650;line-height:1.3}
.dhead .st{font-size:11px;color:var(--green)}
.dclose{margin-left:auto;background:transparent;border:0;color:var(--dim);font-size:18px;
  cursor:pointer;line-height:1;padding:4px 6px;border-radius:6px}
.dclose:hover{background:var(--panel2);color:var(--fg)}
.msgs{flex:1;overflow-y:auto;padding:14px;display:flex;flex-direction:column;gap:8px}
.msg{max-width:92%;background:var(--panel);border:1px solid var(--line);
  border-radius:11px;border-top-left-radius:4px;padding:10px 12px;font-size:12.8px;line-height:1.6}
.msg .tt{font-weight:600;word-break:break-word;font-size:13px}
.msg .due{font-size:11.5px;color:var(--dim);margin-top:3px;font-variant-numeric:tabular-nums}
.msg.late{border-color:rgba(240,100,95,.4);background:rgba(240,100,95,.07)}
.msg.late .due{color:var(--red);font-weight:600}
.msg.done{opacity:.45}
.msg.done .tt{text-decoration:line-through}
.msg .ops{display:flex;gap:7px;margin-top:8px}
.msg .ops button{background:transparent;border:1px solid var(--line);color:var(--dim);
  border-radius:6px;font-size:11px;padding:2px 8px;cursor:pointer;font-family:inherit;transition:.15s}
.msg .ops button:hover{color:var(--fg);border-color:var(--line2)}
.msg .x{margin-left:6px;background:transparent;border:1px solid var(--line);color:var(--dim2);
  border-radius:5px;width:20px;height:20px;flex:none;cursor:pointer;font-size:12px;line-height:1}
.msg .x:hover{color:var(--red);border-color:rgba(240,100,95,.45)}
.msg .tag{display:inline-block;font-size:10px;padding:1px 6px;border-radius:5px;
  background:rgba(111,182,223,.12);color:var(--blue);margin-left:6px;vertical-align:1px;border:0}
.msg .tag.rep{background:rgba(79,199,155,.12);color:var(--green)}
.empty2{color:var(--dim2);font-size:12.3px;text-align:center;padding:32px 12px;line-height:1.9}
.ntask{border-top:1px solid var(--line);padding:13px 14px 10px;display:grid;gap:9px;background:var(--bg2)}
.ntask input{width:100%;background:var(--panel);border:1px solid var(--line);border-radius:8px;
  padding:8px 10px;color:var(--fg);font:13px/1.4 inherit;outline:none;transition:.15s}
.ntask input:focus{border-color:var(--accent-line);box-shadow:0 0 0 3px var(--accent-bg)}
.ntask .row2{display:flex;gap:8px}
.ntask .row2 input{flex:1;min-width:0}
.ntask .row3{display:flex;gap:8px}
.ntask select{flex:1;min-width:0;background:var(--panel);border:1px solid var(--line);
  color:var(--fg);border-radius:8px;padding:7px 8px;font:12px/1.4 inherit;font-family:inherit;
  cursor:pointer;outline:none}
.chips2{display:flex;gap:6px;flex-wrap:wrap}
.chips2 button{background:transparent;border:1px solid var(--line);color:var(--dim2);
  border-radius:7px;padding:4px 9px;font-size:11px;cursor:pointer;font-family:inherit;transition:.15s}
.chips2 button:hover{color:var(--accent);border-color:var(--accent-line);background:var(--accent-bg)}
.dstats{display:flex;gap:16px;padding:8px 15px;border-bottom:1px solid var(--line);
  font-size:11.5px;color:var(--dim2);background:var(--bg2)}
.dstats b{color:var(--fg);font-weight:650;font-variant-numeric:tabular-nums}
.dstats .warn b{color:var(--amber)}
.ntask .add{border:0;background:var(--accent);color:#0A0B0E;
  font-weight:600;font-size:12.5px;padding:8px 13px;border-radius:8px;cursor:pointer;flex:none;font-family:inherit}
.ntask .add:hover{filter:brightness(1.06)}
.dhint{font-size:10.5px;color:var(--dim2);padding:2px 15px 14px;line-height:1.7}

/* ================= 首页（未登录）：产品介绍 + 登录 ================= */
.login{
  position:fixed;inset:0;z-index:100;display:none;overflow-y:auto;overscroll-behavior:contain;
  background-color:var(--bg);
  background-image:
    radial-gradient(860px 440px at 12% -10%, var(--accent-bg), transparent 62%),
    linear-gradient(180deg,rgba(10,11,14,.80) 0%,rgba(10,11,14,.93) 100%),
    url("/static/bg-dark.jpg?v=2");
  background-size:cover;background-position:center;background-attachment:fixed;
}
html[data-theme="light"] .login{
  background-image:
    radial-gradient(860px 440px at 12% -10%, var(--accent-bg), transparent 62%),
    linear-gradient(180deg,rgba(247,247,244,.86) 0%,rgba(247,247,244,.95) 100%),
    url("/static/bg-light.jpg?v=2");
}
.login.on{display:block}
.lp{max-width:1120px;margin:0 auto;padding:0 28px 64px}
.lp-top{display:flex;align-items:center;gap:10px;padding:22px 0}
.lp-brand{display:flex;align-items:center;gap:9px;font-size:14px;font-weight:650;letter-spacing:-.01em}
.lp-brand .logo{width:30px;height:30px;border-radius:9px;font-size:14px}
.lp-brand b{color:var(--accent);font-weight:700}
.lp-pill{
  margin-left:auto;font-size:11px;color:var(--dim2);border:1px solid var(--line);
  border-radius:99px;padding:5px 11px;letter-spacing:.04em;background:rgba(255,255,255,.02);
}
.lp-hero{display:grid;grid-template-columns:1.06fr .94fr;gap:54px;align-items:center;padding:40px 0 54px}
.lp-eyebrow{font-size:10.8px;letter-spacing:.17em;color:var(--accent);font-weight:650;margin-bottom:15px}
.lp-hero h1{margin:0 0 15px;font-size:38px;line-height:1.24;letter-spacing:-.035em;font-weight:700}
.lp-hero h1 em{font-style:normal;color:var(--accent)}
.lp-lead{margin:0;color:var(--dim);font-size:14.4px;line-height:1.85;max-width:47ch}
.lp-steps{list-style:none;margin:26px 0 0;padding:0;display:grid;gap:12px;max-width:442px}
.lp-steps li{display:flex;gap:12px;align-items:flex-start}
.lp-steps .sn{
  width:22px;height:22px;flex:none;border-radius:7px;display:grid;place-items:center;
  font-size:11.5px;font-weight:700;color:var(--accent);
  border:1px solid var(--accent-line);background:var(--accent-bg);
}
.lp-steps b{display:block;font-size:13px;font-weight:600}
.lp-steps em{display:block;font-style:normal;font-size:12.2px;color:var(--dim2);line-height:1.68;margin-top:2px}
.lp-auth{display:flex;flex-direction:column;gap:10px}
.lp-auth .lcard{width:100%;max-width:none}
.lp-trust{text-align:center;font-size:11px;color:var(--dim2);line-height:1.7}
.lp-feats{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-top:6px}
.lp-feat{border:1px solid var(--line);background:var(--panel);border-radius:14px;padding:18px 18px 20px}
.lp-feat .fi{
  width:30px;height:30px;border-radius:9px;display:grid;place-items:center;
  background:var(--accent-bg);color:var(--accent);border:1px solid var(--accent-line);
}
.lp-feat .fi svg{width:15px;height:15px;stroke:currentColor;fill:none;stroke-width:1.7;
  stroke-linecap:round;stroke-linejoin:round}
.lp-feat h4{margin:11px 0 6px;font-size:13.4px;font-weight:650}
.lp-feat p{margin:0;font-size:12.3px;color:var(--dim2);line-height:1.76}
@media(max-width:900px){
  .lp-hero{grid-template-columns:1fr;gap:32px;padding:24px 0 34px}
  .lp-hero h1{font-size:30px}
  .lp-feats{grid-template-columns:1fr}
  .lp{padding:0 20px 48px}
}
.lcard{
  width:352px;max-width:92vw;background:var(--panel);border:1px solid var(--line);
  border-radius:16px;padding:30px 26px 24px;text-align:center;box-shadow:var(--shadow);
}
.lcard .logo{width:44px;height:44px;margin:0 auto 15px;font-size:19px;border-radius:12px}
.lcard h2{margin:0 0 6px;font-size:18px;font-weight:650;letter-spacing:-.02em}
.lsub{margin:0 0 18px;color:var(--dim2);font-size:12.3px}
.ltabs{display:flex;gap:4px;background:var(--bg2);border:1px solid var(--line);
  border-radius:9px;padding:4px;margin-bottom:14px}
.ltabs button{
  flex:1;border:0;background:transparent;color:var(--dim);font-family:inherit;
  font-size:12.5px;padding:7px 0;border-radius:6px;cursor:pointer;transition:.15s;
}
.ltabs button.on{background:var(--panel2);color:var(--fg);font-weight:600;border:1px solid var(--line)}
.roles{display:flex;gap:6px;margin:0 0 14px}
.roles button{flex:1;padding:10px 8px;border-radius:10px;border:1px solid var(--line);background:var(--bg2);color:var(--dim);font-size:13px;cursor:pointer;font-family:inherit}
.roles button:hover{color:var(--fg)}
.roles button.on{background:var(--accent-bg);border-color:var(--accent-line);color:var(--fg);font-weight:600}
.lcard input{
  width:100%;margin-bottom:10px;background:var(--bg2);border:1px solid var(--line);
  border-radius:9px;padding:11px 13px;color:var(--fg);font:13.5px inherit;outline:none;transition:.15s;
}
.lcard input:focus{border-color:var(--accent-line);box-shadow:0 0 0 3px var(--accent-bg)}
.lerr{min-height:18px;color:var(--red);font-size:12px;margin-bottom:6px}
.lbtn{
  width:100%;border:0;border-radius:9px;padding:11px 0;cursor:pointer;
  background:var(--accent);color:#0A0B0E;font-weight:650;font-size:14px;font-family:inherit;
  transition:.15s;
}
.lbtn:hover{filter:brightness(1.06)}
.lbtn:disabled{opacity:.55;cursor:default;filter:none}
.lhint{margin-top:14px;color:var(--dim2);font-size:10.8px;line-height:1.7}

/* ================= 提示条 ================= */
.toast{
  position:fixed;left:50%;bottom:28px;transform:translate(-50%,14px);z-index:90;
  background:var(--panel2);border:1px solid var(--line2);color:var(--fg);
  padding:10px 16px;border-radius:10px;font-size:12.8px;opacity:0;pointer-events:none;
  transition:.22s;box-shadow:var(--shadow);max-width:86vw;
}
.toast.on{opacity:1;transform:translate(-50%,0)}

/* ================= 导航分组 ================= */
.nsep{width:30px;height:1px;background:var(--line);margin:9px 0 8px}

/* ================= 工作台 ================= */
.vhead-row{display:flex;align-items:flex-start;gap:14px}
.vhead-row>div:first-child{min-width:0}
.vbadge{flex:none;margin-left:auto;font-size:11.5px;color:var(--dim2);border:1px solid var(--line);
  border-radius:99px;padding:5px 11px;background:var(--panel);white-space:nowrap}
.newcheck{
  position:relative;border:1px dashed var(--line2);border-radius:16px;background:var(--panel);
  padding:32px 22px 26px;text-align:center;transition:border-color .16s,background .16s;
}
.newcheck:hover,.newcheck.hot{border-color:var(--accent-line);background:var(--accent-bg)}
.newcheck .nc-ico{
  width:46px;height:46px;margin:0 auto 14px;border-radius:13px;display:grid;place-items:center;
  background:var(--accent-bg);border:1px solid var(--accent-line);color:var(--accent);
  font-size:20px;line-height:1;
}
.newcheck h3{margin:0 0 6px;font-size:16px;font-weight:650;letter-spacing:-.01em}
.newcheck p{margin:0 0 18px;color:var(--dim2);font-size:12.8px}
.nc-acts{display:flex;align-items:center;justify-content:center;gap:14px;flex-wrap:wrap}
.nc-deep{font-size:12.3px;color:var(--dim);display:inline-flex;align-items:center;gap:6px;cursor:pointer}
.nc-hint{margin-top:13px;font-size:11.2px;color:var(--dim2)}
.sect-head{display:flex;align-items:center;justify-content:space-between;margin:26px 0 10px}
.sect-head h3{margin:0;font-size:13.5px;font-weight:650;letter-spacing:-.01em}
.flowline{display:flex;align-items:center;gap:8px;margin-top:22px;font-size:11.6px;color:var(--dim2);flex-wrap:wrap}
.flowline b{color:var(--dim);font-weight:600}
.flowline .ar{color:var(--line2)}
.rp-list{display:flex;flex-direction:column;gap:2px}
.rp{
  display:flex;align-items:center;gap:12px;width:100%;text-align:left;font-family:inherit;
  padding:12px 13px;border:1px solid transparent;border-radius:10px;background:transparent;
  color:inherit;cursor:pointer;transition:background .14s,border-color .14s;
}
.rp:hover{background:var(--panel);border-color:var(--line)}
.rp-t{flex:1;min-width:0}
.rp-t b{display:block;font-size:13.2px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rp-t span{font-size:11.5px;color:var(--dim2)}
.rp-s{flex:none;font-size:11.5px;font-variant-numeric:tabular-nums}

/* ================= 检查过程（分阶段） ================= */
.prog{min-width:252px;max-width:330px}
.prog-h{font-size:13.2px;font-weight:600;margin-bottom:3px}
.prog-sub{font-size:11.6px;color:var(--dim2);margin-bottom:15px}
.prog-steps{list-style:none;margin:0;padding:0;display:grid;gap:13px}
.prog-steps li{display:flex;gap:11px;align-items:flex-start;opacity:.42;transition:opacity .22s}
.prog-steps li.on,.prog-steps li.done{opacity:1}
.pd{
  width:17px;height:17px;flex:none;margin-top:2px;border-radius:50%;
  border:1.5px solid var(--line2);position:relative;transition:border-color .2s,background .2s;
}
.prog-steps li.on .pd{border-color:var(--accent);animation:pdPulse 1.3s ease-in-out infinite}
.prog-steps li.done .pd{border-color:var(--green);background:rgba(79,199,155,.14)}
.prog-steps li.done .pd::after{
  content:"✓";position:absolute;inset:0;display:grid;place-items:center;
  font-size:9px;line-height:1;color:var(--green);
}
@keyframes pdPulse{
  0%,100%{box-shadow:0 0 0 0 rgba(226,180,75,.20)}
  50%{box-shadow:0 0 0 5px rgba(226,180,75,.10)}
}
.prog-steps b{display:block;font-size:12.6px;font-weight:600}
.prog-steps em{display:block;font-style:normal;font-size:11.4px;color:var(--dim2);line-height:1.6;margin-top:1px}

/* ================= 报告审阅抽屉 ================= */
.rep{width:min(1240px,96vw);max-width:96vw}
.rep-body{flex:1;display:grid;grid-template-columns:250px 340px 1fr;min-height:0;position:relative}
.rep-nav{overflow-y:auto;border-right:1px solid var(--line);padding:8px;background:var(--bg2)}
.rep-nav .rg{
  font-size:10.3px;letter-spacing:.1em;color:var(--dim2);text-transform:uppercase;
  padding:11px 8px 6px;font-weight:650;
}
.rep-item{
  display:flex;gap:9px;width:100%;text-align:left;border:1px solid transparent;
  background:transparent;border-radius:9px;padding:9px 10px;cursor:pointer;
  color:var(--dim);font-family:inherit;transition:.14s;
}
.rep-item:hover{background:var(--panel);color:var(--fg)}
.rep-item.on{background:var(--panel2);border-color:var(--line2);color:var(--fg)}
.rep-item i{width:6px;height:6px;flex:none;margin-top:7px;border-radius:50%;background:var(--dim2)}
.rep-item i.c1{background:var(--red)}
.rep-item i.c2{background:var(--amber)}
.rep-item i.ok{background:var(--green)}
.rep-item span{font-size:12.4px;line-height:1.55;min-width:0}
.rep-main{overflow-y:auto;padding:22px 24px 28px}
.rep-main .rm-tag{
  display:inline-flex;align-items:center;gap:6px;font-size:11px;border-radius:99px;
  padding:4px 10px;border:1px solid var(--line2);color:var(--dim2);margin-bottom:12px;
}
.rep-main h3{margin:0 0 6px;font-size:16px;font-weight:650;letter-spacing:-.01em;line-height:1.45}
.rep-main .rm-rid{font-size:11.5px;color:var(--dim2);margin-bottom:16px}
.rm-block{border:1px solid var(--line);border-radius:11px;background:var(--panel);padding:13px 15px;margin-bottom:11px}
.rm-block h5{margin:0 0 7px;font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--dim2);font-weight:650}
.rm-block p{margin:0;font-size:13px;line-height:1.75;color:var(--fg)}
.rm-block q{
  display:block;font-size:12.6px;line-height:1.8;color:var(--code-fg);background:var(--code-bg);
  border-left:2px solid var(--accent-line);border-radius:6px;padding:9px 11px;font-style:normal;
  quotes:none;white-space:pre-wrap;word-break:break-word;
}
.rm-block .rm-empty{color:var(--dim2);font-size:12.4px}
.rm-acts{display:flex;gap:8px;margin-top:6px;flex-wrap:wrap}
.rm-acts button{
  border:1px solid var(--line);background:var(--panel);color:var(--fg);border-radius:8px;
  padding:7px 12px;font-size:12px;font-family:inherit;cursor:pointer;transition:.14s;
}
.rm-acts button:hover{border-color:var(--accent-line);color:var(--accent);background:var(--accent-bg)}

/* 第三栏：原文 + 命中高亮 */
.rep-src{
  position:relative;overflow-y:auto;border-left:1px solid var(--line);
  background:var(--code-bg);padding:14px 16px 40px;min-width:0;
}
.rs-head{position:sticky;top:-14px;z-index:2;display:flex;align-items:center;gap:8px;
  padding:6px 0 10px;margin:-6px 0 4px;background:var(--code-bg)}
.rs-name{font-size:11.5px;color:var(--dim2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:0}
.rs-badge{font-size:10.5px;padding:1px 7px;border-radius:99px;flex:none;
  border:1px solid var(--accent-line);color:var(--accent);background:var(--accent-bg)}
.rs-badge.mute{border-color:var(--line2);color:var(--dim2);background:transparent}
.rep-src pre{margin:0;font:12.4px/1.95 "JetBrains Mono","SF Mono",Consolas,monospace;
  color:var(--code-fg);white-space:pre-wrap;word-break:break-word}
.rep-src mark{background:rgba(226,180,75,.34);color:var(--fg);border-radius:3px;padding:0 1px;
  box-shadow:0 0 0 2px rgba(226,180,75,.18)}
html[data-theme="light"] .rep-src mark{background:rgba(138,98,18,.24)}
.rs-empty{font-size:12.3px;color:var(--dim2);line-height:1.9}
.rs-docs{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 12px}
.rs-docs button{border:1px solid var(--line);background:var(--panel);color:var(--dim);
  border-radius:7px;padding:4px 9px;font:11.5px/1.4 inherit;font-family:inherit;
  cursor:pointer;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;transition:.14s}
.rs-docs button:hover{color:var(--fg);border-color:var(--line2)}
.rs-docs button.on{color:var(--accent);border-color:var(--accent-line);background:var(--accent-bg)}
.rs-back{display:none;border:1px solid var(--line);background:var(--panel);color:var(--dim);
  border-radius:7px;padding:3px 9px;font-size:11px;font-family:inherit;cursor:pointer;flex:none}
.rep-src-btn{display:none}

/* ================= 响应式 ================= */
@media(max-width:1280px){ .rep-body{grid-template-columns:220px 300px 1fr} }
@media(max-width:1100px){
  /* 窄屏放不下三栏：原文改成"整块切换"，不压缩到看不清 */
  .rep-body{grid-template-columns:200px 1fr}
  .rep-src{position:absolute;inset:0;z-index:3;display:none;border-left:0}
  .rep-body.src-on .rep-src{display:block}
  .rep-src-btn{display:inline-block}
  .rs-back{display:inline-block}
}
@media(max-width:1040px){ :root{--content:100%} }
@media(max-width:900px){
  .side{position:fixed;left:0;top:0;bottom:0;z-index:40;transform:translateX(-102%);
    transition:transform .22s ease;box-shadow:var(--shadow)}
  .side.open{transform:none}
  .sl{display:flex;flex-direction:column;width:232px}
  .menu{display:grid}
  .chat{padding:18px 14px 4px}
  .composer{padding:10px 14px 14px}
  .vhead{padding:18px 16px 10px}
  .vbody{padding:0 16px 32px}
  .cards{grid-template-columns:1fr 1fr}
}
@media(prefers-reduced-motion:reduce){
  *{animation:none!important;transition:none!important}
}
</style>
</head>
<body data-view="home">

<div class="login" id="login">
  <div class="lp">
    <header class="lp-top">
      <div class="lp-brand"><span class="logo">预</span><span>Precheck<b>Agent</b></span></div>
      <span class="lp-pill">AI 学术作业预检 · 证据可追溯</span>
    </header>

    <div class="lp-hero">
      <div>
        <div class="lp-eyebrow">PRECHECK WORKSPACE</div>
        <h1>提交之前，<br>先让 AI <em>检查一遍</em></h1>
        <p class="lp-lead">
          理解老师要求、分析文档内容、定位原文证据，生成可追溯的检查报告。
          不是给你一句“建议完善”，而是告诉你缺在哪一句、该怎么补。
        </p>
        <ol class="lp-steps">
          <li><span class="sn">1</span><div><b>上传提交包</b>
            <em>支持 .zip 提交包，自动解包识别 PDF / DOCX / 源码 / 图片</em></div></li>
          <li><span class="sn">2</span><div><b>要求解析</b>
            <em>把老师的要求拆成可独立核对的条目，复合要求按要素拆分</em></div></li>
          <li><span class="sn">3</span><div><b>证据定位</b>
            <em>逐条在原文中定位支撑段落，超出原文的结论一律不算</em></div></li>
          <li><span class="sn">4</span><div><b>质量报告</b>
            <em>给出判定理由、原文引文与修改建议，可直接导出修复清单</em></div></li>
        </ol>
      </div>

      <div class="lp-auth">
        <div class="lcard">
          <div class="logo">学</div>
          <h2 id="lTitle">学生工作台</h2>
          <p class="lsub" id="lSub">登录后查看自己的检查记录</p>
          <div class="roles" id="roles">
            <button class="on" data-role="student">我是学生</button>
            <button data-role="teacher">我是老师</button>
          </div>
          <div class="ltabs">
            <button class="on" data-mode="login">登录</button>
            <button data-mode="reg">注册</button>
          </div>
          <input id="lu" placeholder="用户名" autocomplete="username">
          <input id="lp" type="password" placeholder="密码（至少 6 位）" autocomplete="current-password">
          <div class="lerr" id="lerr"></div>
          <button class="lbtn" id="lgo">登录</button>
          <div class="lhint">首次使用请先注册。密码经 PBKDF2 加盐哈希保存，服务端不存明文。</div>
        </div>
        <div class="lp-trust">登录后进入工作台 · 未登录不能查看任何检查记录</div>
      </div>
    </div>

    <section class="lp-feats">
      <div class="lp-feat">
        <div class="fi"><svg viewBox="0 0 24 24"><path d="M4 6h16M4 12h10M4 18h7"/><circle cx="18.5" cy="16.5" r="3"/><path d="m20.8 18.8 1.7 1.7"/></svg></div>
        <h4>证据可追溯</h4>
        <p>每条结论都附原文引文与字符位置，能直接跳回报告核对，不是模型自说自话。</p>
      </div>
      <div class="lp-feat">
        <div class="fi"><svg viewBox="0 0 24 24"><path d="M12 3 4.5 6v6c0 4.3 3.1 7.7 7.5 9 4.4-1.3 7.5-4.7 7.5-9V6Z"/><path d="m9 12 2 2 4-4"/></svg></div>
        <h4>规则 + 模型双通道</h4>
        <p>格式、命名、数量这类能用程序判的走确定性规则；语义内容才交给模型，两边结论对不上会标出来复核。</p>
      </div>
      <div class="lp-feat">
        <div class="fi"><svg viewBox="0 0 24 24"><path d="M4 19V5"/><path d="M4 19h16"/><path d="m7 15 4-5 3 3 5-7"/></svg></div>
        <h4>复检只比变化</h4>
        <p>改完再传同一份包，只告诉你哪些修好了、哪些新出现、哪些还要改，不用重新读一遍全部问题。</p>
      </div>
    </section>
  </div>
</div>

<div id="llmModal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:120;align-items:center;justify-content:center">
  <div style="width:440px;max-width:92vw;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px">
    <div style="font-weight:700;font-size:15px;margin-bottom:6px">模型设置（API Key）</div>
    <div style="color:var(--dim);font-size:12px;margin-bottom:12px;line-height:1.7">只保存在你的浏览器里，随请求发给本服务，不写入服务器。<br>不填则使用服务器端统一配置。</div>
    <input id="llmKey" type="password" placeholder="sk-..." style="width:100%;margin-bottom:8px;padding:9px 11px;border:1px solid var(--line);border-radius:9px;background:var(--bg2);color:var(--fg)">
    <input id="llmBase" placeholder="Base URL" value="https://api.deepseek.com/v1" style="width:100%;margin-bottom:8px;padding:9px 11px;border:1px solid var(--line);border-radius:9px;background:var(--bg2);color:var(--fg)">
    <input id="llmModel" placeholder="模型名" value="deepseek-chat" style="width:100%;margin-bottom:10px;padding:9px 11px;border:1px solid var(--line);border-radius:9px;background:var(--bg2);color:var(--fg)">
    <div id="llmMsg" style="font-size:12px;color:var(--dim);min-height:16px;margin-bottom:8px"></div>
    <div style="display:flex;justify-content:flex-end;gap:8px">
      <button id="llmTest" style="padding:8px 14px;border-radius:9px;border:1px solid var(--line);background:transparent;color:var(--fg);cursor:pointer;font-size:13px">测试连接</button>
      <button id="llmCancel" style="padding:8px 14px;border-radius:9px;border:1px solid var(--line);background:transparent;color:var(--fg);cursor:pointer;font-size:13px">取消</button>
      <button id="llmSave" style="padding:8px 18px;border-radius:9px;border:0;background:var(--accent);color:#0A0B0E;font-weight:600;cursor:pointer;font-size:13px">保存</button>
    </div>
  </div>
</div>

<div class="shell">
  <aside class="side" id="side">
    <div class="rail">
      <div class="logo">预</div>
      <nav class="nav" id="nav">
        <button class="nv on" data-view="home" title="工作台">
          <svg viewBox="0 0 24 24"><rect x="3.5" y="3.5" width="7" height="7" rx="2"/><rect x="13.5" y="3.5" width="7" height="7" rx="2"/><rect x="3.5" y="13.5" width="7" height="7" rx="2"/><rect x="13.5" y="13.5" width="7" height="7" rx="2"/></svg>
          <span>工作台</span>
        </button>
        <div class="nsep"></div>
        <button class="nv" data-view="chat" title="检查历史">
          <svg viewBox="0 0 24 24"><path d="M20.5 11.8a8.2 8.2 0 0 1-8.3 8.2 8.7 8.7 0 0 1-3.7-.8L4 20.5l1.3-4.4a8.2 8.2 0 0 1-.8-3.6 8.2 8.2 0 0 1 8.2-8.2 8.2 8.2 0 0 1 7.8 7.5Z"/></svg>
          <span>检查历史</span>
        </button>
        <button class="nv" data-view="reports" title="我的报告">
          <svg viewBox="0 0 24 24"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/><path d="M9 13h6M9 17h4"/></svg>
          <span>我的报告</span>
        </button>
        <div class="nsep"></div>
        <button class="nv" data-view="notes" title="资料库">
          <svg viewBox="0 0 24 24"><path d="M4.5 5.5A2 2 0 0 1 6.5 4H19v16H6.5a2 2 0 0 0-2 2Z"/><path d="M4.5 18V5.5"/><path d="M8 9h7"/></svg>
          <span>资料库</span>
        </button>
        <button class="nv" data-view="schedule" title="课程表">
          <svg viewBox="0 0 24 24"><rect x="3.5" y="5" width="17" height="15.5" rx="2.5"/><path d="M8 3v4M16 3v4M3.5 10h17"/></svg>
          <span>课程表</span>
        </button>
        <button class="nv" data-view="mistakes" title="错题复盘">
          <svg viewBox="0 0 24 24"><path d="M10.4 4.1 3 17a2 2 0 0 0 1.7 3h14.6a2 2 0 0 0 1.7-3L13.6 4.1a2 2 0 0 0-3.2 0Z"/><path d="M12 9v4"/><path d="M12 16.4h.01"/></svg>
          <span>错题复盘</span>
        </button>
      </nav>
      <div class="rail-foot">
        <button class="tbtn" id="llmBtn" title="模型设置（API Key）">⚙</button>
        <button class="tbtn" id="focusBtn" title="专注模式（只处理学习相关）">
          <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3.2"/></svg>
        </button>
        <button class="tbtn" id="themeBtn" title="切换深色 / 浅色"></button>
      </div>
    </div>
    <div class="sl">
      <div class="sub-head">
        <span>最近对话</span>
        <button class="newbtn" id="newChat" title="新对话">＋</button>
      </div>
      <div class="convs" id="convs"></div>
      <div class="side-foot">记录保存在账号下，换个浏览器登录也能看到</div>
    </div>
  </aside>

  <div class="main">
    <div class="top">
      <button class="menu" id="menu" title="菜单">
        <svg viewBox="0 0 24 24"><path d="M4 7h16M4 12h16M4 17h16"/></svg>
      </button>
      <h1 id="title">学生工作台</h1>
      <div class="spacer"></div>
      <a class="report-link" id="reportLink" href="#" target="_blank">完整报告</a>
      <button class="tbtn" id="noteBtn" title="错题本">
        <svg viewBox="0 0 24 24"><path d="M4.5 5A2.5 2.5 0 0 1 7 2.5h12.5v17.7H7A2.5 2.5 0 0 0 4.5 22Z"/><path d="M4.5 19.5V5"/><path d="M9 7h6"/></svg>
      </button>
      <button class="tbtn" id="taskBtn" title="任务提醒">
        <svg viewBox="0 0 24 24"><path d="M18 15.5V10a6 6 0 1 0-12 0v5.5L4.5 18h15Z"/><path d="M10 21a2 2 0 0 0 4 0"/></svg>
        <i class="dot" id="taskDot"></i>
      </button>
      <span class="who"><span id="whoami"></span>
        <button class="logout" id="logout">退出</button></span>
    </div>

    <!-- 工作台 -->
    <section class="view on" id="view-home">
      <div class="vhead">
        <div class="vhead-row">
          <div>
            <h2>工作台</h2>
            <p>提交之前，先让 AI 帮你检查一遍</p>
          </div>
          <span class="vbadge" id="homeWho">学生账户</span>
        </div>
      </div>
      <div class="vbody">
        <div class="newcheck" id="newCheck">
          <div class="nc-ico">↑</div>
          <h3>新建检查</h3>
          <p>把提交包拖到这里，或点下面的按钮选择文件</p>
          <div class="nc-acts">
            <button class="lb" id="homePick" style="background:var(--accent);color:#0A0B0E;border:0;font-weight:650;padding:10px 18px">选择文件并开始检查</button>
            <label class="nc-deep"><input type="checkbox" id="homeDeep"> 深入检查（AI 读正文，需在设置里配置模型）</label>
          </div>
          <div class="nc-hint">支持 .zip 提交包（内含 PDF / DOCX / 源码 / 图片）</div>
        </div>

        <div class="sect-head">
          <h3>最近检查</h3>
          <button class="lb" id="homeAll">查看全部</button>
        </div>
        <div class="rp-list" id="homeRecent"></div>

        <div class="flowline">
          <b>要求解析</b><span class="ar">→</span><b>证据定位</b><span class="ar">→</span>
          <b>要素判定</b><span class="ar">→</span><b>质量报告</b>
          <span>· 每条结论都能回到原文</span>
        </div>
      </div>
    </section>

    <!-- 我的报告 -->
    <section class="view" id="view-reports">
      <div class="vhead">
        <h2>我的报告</h2>
        <p>每次检查都会生成一份可追溯的报告，随时回来核对或重新下载</p>
      </div>
      <div class="vbody">
        <div class="rp-list" id="reportList"></div>
      </div>
    </section>

    <section class="view" id="view-chat">
      <main class="chat" id="chat">
        <div class="inner" id="inner"></div>
      </main>

      <footer class="composer">
        <div class="inner">
          <div class="inputbar">
            <button class="ibtn" id="attach" title="上传提交包（.zip）">＋</button>
            <input type="file" id="file" accept=".zip" hidden>
            <textarea id="msg" rows="1" placeholder="问我任何问题，或拖个 .zip 让我检查提交包"></textarea>
            <button class="send" id="send">发送</button>
          </div>
          <div class="meta-row">
            <label><input type="checkbox" id="deep"> 深入检查（让 AI 读报告正文，需在设置里配置模型）</label>
            <span class="fname" id="fname"></span>
          </div>
        </div>
      </footer>
    </section>

    <!-- 资料总结 -->
    <section class="view" id="view-notes">
      <div class="vhead">
        <h2>资料库</h2>
        <p>传课件、通知、讲义，自动提炼重点和待办，可导出 Markdown</p>
      </div>
      <div class="vbody">
        <div class="mrow" style="align-items:center">
          <span style="font-size:12.5px;color:var(--dim2)">课程</span>
          <div class="chips" id="matChips" style="margin-top:0"></div>
          <button class="lb" id="matCourseAdd">＋ 新增课程</button>
        </div>
        <div class="drop" id="matDrop" style="margin-top:12px">
          <div class="dico">📄</div>
          <div class="dt">拖文件到这里，或点击选择</div>
          <div class="ds" id="matDropTip">支持 PDF / Word / PPT / txt / md</div>
        </div>
        <input type="file" id="matFile" hidden accept=".pdf,.docx,.pptx,.txt,.md,.csv">
        <div class="cards" id="matCards"></div>
      </div>
    </section>

    <!-- 课表 -->
    <section class="view" id="view-schedule">
      <div class="vhead">
        <h2>课程表</h2>
        <p>录入或截图导入课程，点「改」可以修正识别不准的名称 / 星期 / 时间 / 地点</p>
      </div>
      <div class="vbody">
        <div class="mrow" style="margin-bottom:12px">
          <button class="lb" id="scOcrBtn">📷 截图导入课表</button>
          <span style="font-size:12px;color:var(--dim2);align-self:center">
            传一张教务系统的课表截图，自动识别成课程，确认后导入
          </span>
          <input type="file" id="scOcrFile" hidden accept="image/png,image/jpeg,image/webp,image/bmp">
        </div>
        <div id="scPreview"></div>
        <div class="sc-form">
          <input id="scName" placeholder="课程名，如 数据结构">
          <select id="scDay">
            <option value="1">周一</option><option value="2">周二</option>
            <option value="3">周三</option><option value="4">周四</option>
            <option value="5">周五</option><option value="6">周六</option>
            <option value="7">周日</option>
          </select>
          <input id="scStart" type="time" value="08:00">
          <input id="scEnd" type="time" value="09:40">
          <input id="scPlace" placeholder="地点">
          <button class="lb" id="scAdd">添加课程</button>
        </div>
        <div class="sc-free" id="scFree"></div>
        <div id="scList"></div>
      </div>
    </section>

    <!-- 错题本 -->
    <section class="view" id="view-mistakes">
      <div class="vhead">
        <h2>错题复盘</h2>
        <p>每次检查没过的地方自动收进来，可以生成复盘清单或导出复习</p>
      </div>
      <div class="vbody">
        <div class="mrow">
          <button class="lb" id="mkReview">生成复盘清单</button>
          <button class="lb" id="mkExport">导出 Markdown</button>
          <button class="lb danger" id="mkClear">清空</button>
        </div>
        <div class="cards" id="mkList"></div>
      </div>
    </section>
  </div>

  <!-- 任务提醒：微信好友式抽屉 -->
  <aside class="drawer" id="drawer">
    <div class="dhead">
      <div class="dava">预</div>
      <div>
        <div class="nm">小预</div>
        <div class="st" id="dstate">在线 · 到点会喊你</div>
      </div>
      <button class="dclose" id="dClose" title="收起">×</button>
    </div>
    <div class="dstats" id="dstats"></div>
    <div class="msgs" id="msgs"></div>
    <div class="ntask">
      <input id="tTitle" placeholder="要交什么？例如：交提交包给老师">
      <div class="chips2">
        <button data-quick="tonight">今天 20:00</button>
        <button data-quick="t8">明早 8:00</button>
        <button data-quick="t20">明天 20:00</button>
        <button data-quick="p1h">+1 小时</button>
      </div>
      <div class="row2">
        <input id="tWhen" type="datetime-local">
        <button class="add" id="tAdd">提醒我</button>
      </div>
      <div class="row3">
        <select id="tPre" title="提前多久先喊一次">
          <option value="0">不提前</option>
          <option value="10" selected>提前 10 分</option>
          <option value="30">提前 30 分</option>
          <option value="60">提前 1 小时</option>
        </select>
        <select id="tRep" title="重复">
          <option value="none">不重复</option>
          <option value="daily">每天</option>
          <option value="weekly">每周</option>
        </select>
      </div>
    </div>
    <div class="dhint">到点会弹系统通知（首次使用请点允许）。提醒只保存在这台浏览器。</div>
  </aside>

  <!-- 错题本：自动收集每次检查未通过的规则 -->
  <aside class="drawer" id="noteDrawer">
    <div class="dhead">
      <div class="dava">错</div>
      <div>
        <div class="nm">错题本</div>
        <div class="st" id="noteState">自动记录 · 按规则号汇总</div>
      </div>
      <button class="dclose" id="noteClose" title="收起">×</button>
    </div>
    <div class="dstats" id="noteStats"></div>
    <div class="msgs" id="noteMsgs"></div>
    <div class="dhint">每次检查出的「未通过」会自动进这里，方便复盘。点 × 可单条删除。</div>
  </aside>

  <!-- 报告审阅：左列逐条导航，中列判定理由 / 证据，右列原文与高亮定位 -->
  <aside class="drawer rep" id="repDrawer">
    <div class="dhead">
      <div class="dava">报</div>
      <div>
        <div class="nm">检查报告</div>
        <div class="st" id="repState">逐条核对</div>
      </div>
      <button class="dclose rep-src-btn" id="repSrcBtn" title="查看原文">原文</button>
      <button class="dclose" id="repClose" title="收起">×</button>
    </div>
    <div class="rep-body" id="repBody">
      <div class="rep-nav" id="repNav"></div>
      <div class="rep-main" id="repMain"></div>
      <div class="rep-src" id="repSrc"></div>
    </div>
  </aside>
</div>

<div class="toast" id="toast"></div>

<script>
const $ = (id) => document.getElementById(id);
const inner = $('inner');

let TOKEN = localStorage.getItem('pk_token') || '';
let ME = localStorage.getItem('pk_user') || '';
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
function fmt(t){ return esc(t).replace(/\n/g,'<br>'); }

/* 报告下载现在要带登录头：普通 <a> 打不开，改成 fetch + Blob 另存 */
async function openReport(url){
  try{
    const r = await fetch(url, {headers: TOKEN ? {Authorization:'Bearer ' + TOKEN} : {}});
    if (!r.ok){
      toast(r.status === 401 ? '登录已过期，请重新登录' : '报告读取失败（' + r.status + '）');
      return;
    }
    const name = 'report-' + (url.split('/').pop() || 'download') + '.md';
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([await r.text()], {type:'text/markdown;charset=utf-8'}));
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  }catch(e){ toast('报告读取失败：' + e); }
}
document.addEventListener('click', e => {
  const a = e.target && e.target.closest ? e.target.closest('a[href^="/api/report/"]') : null;
  if (a){ e.preventDefault(); openReport(a.getAttribute('href')); }
});

/* ---------- 网络（带登录） ---------- */
function authH(extra){
  const h = Object.assign({}, extra || {});
  if (TOKEN) h['Authorization'] = 'Bearer ' + TOKEN;
  // 浏览器里配置的模型 Key 随请求头带上（不落盘）
  const k = localStorage.getItem('pk_llm_key');
  if (k){
    h['X-LLM-Key'] = k;
    h['X-LLM-Base'] = localStorage.getItem('pk_llm_base') || 'https://api.deepseek.com/v1';
    h['X-LLM-Model'] = localStorage.getItem('pk_llm_model') || 'deepseek-chat';
  }
  return h;
}
async function api(path, opts){
  opts = opts || {};
  opts.headers = authH(opts.headers);
  const r = await fetch(path, opts);
  if (r.status === 401){ doLogout('登录已失效，请重新登录'); throw new Error('未登录'); }
  return r;
}

/* ---------- 模型设置（用户自己的 API Key，存浏览器） ---------- */
function llmOpen(){
  $('llmKey').value = localStorage.getItem('pk_llm_key') || '';
  $('llmBase').value = localStorage.getItem('pk_llm_base') || 'https://api.deepseek.com/v1';
  $('llmModel').value = localStorage.getItem('pk_llm_model') || 'deepseek-chat';
  $('llmMsg').textContent = '';
  $('llmModal').style.display = 'flex';
}
function llmSave(){
  localStorage.setItem('pk_llm_key', $('llmKey').value.trim());
  localStorage.setItem('pk_llm_base', $('llmBase').value.trim() || 'https://api.deepseek.com/v1');
  localStorage.setItem('pk_llm_model', $('llmModel').value.trim() || 'deepseek-chat');
}
$('llmBtn').addEventListener('click', llmOpen);
$('llmCancel').addEventListener('click', () => $('llmModal').style.display = 'none');
$('llmSave').addEventListener('click', () => { llmSave(); $('llmModal').style.display = 'none'; toast('已保存到本浏览器'); });
$('llmTest').addEventListener('click', async () => {
  llmSave();
  $('llmMsg').textContent = '正在测试…';
  try {
    const r = await fetch('/api/llm/test', { method: 'POST', headers: authH({}) });
    const j = await r.json();
    $('llmMsg').textContent = j.ok ? ('连接成功：' + (j.reply || 'OK')) : ('失败：' + (j.error || '未知错误'));
    $('llmMsg').style.color = j.ok ? 'var(--green)' : 'var(--red)';
  } catch (e) {
    $('llmMsg').textContent = '失败：' + e.message;
    $('llmMsg').style.color = 'var(--red)';
  }
});

/* ---------- 渲染消息 ---------- */
function renderRow(m){
  const row = document.createElement('div');
  row.className = 'row' + (m.role === 'me' ? ' me' : '');
  row.innerHTML =
    '<div class="avatar">' + (m.role === 'me' ? '我' : '学') + '</div>' +
    '<div class="body' + (m.wide ? ' wide' : '') + '">' + m.html + '</div>';
  inner.appendChild(row);
  return row;
}
function push(m){
  const row = renderRow(m);
  scrollBottom();
  return row;
}
function say(html, wide){ return push({role:'bot', html:html, wide:!!wide}); }
function me(html){ return push({role:'me', html:html}); }
function temp(html){
  const row = document.createElement('div');
  row.className = 'row';
  row.innerHTML = '<div class="avatar">学</div><div class="body">' + html + '</div>';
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
function newChat(){
  cur = null;
  localStorage.removeItem('pk_chat_sid');
  inner.innerHTML = '';
  showView('chat');
  renderSide();
  updateHead();
  addEmpty();
  $('msg').focus();
}

async function loadConvs(){
  const r = await api('/api/sessions');
  const rows = await r.json();
  convs = rows.map(s => ({
    sid: s.session_id,
    zip: s.zip_name,
    ts: (s.created_at || 0) * 1000,
    checks: s.checks || 1,
    crit: s.critical,
    warn: s.warning,
    report: s.report_id ? ('/api/report/' + s.report_id) : ''
  }));
}

async function openConv(sid){
  const c = convs.find(x => x.sid === sid);
  if (!c) return;
  cur = c;
  showView('chat');
  inner.innerHTML = '';
  renderSide();
  updateHead();
  try{
    const r = await api('/api/session/' + sid + '/messages');
    const data = await r.json();
    (data.messages || []).forEach(renderMsg);
  }catch(e){
    say('<div class="bubble">这条历史打不开：' + esc(e.message) + '</div>');
  }
  scrollBottom();
  if (window.innerWidth <= 820) $('side').classList.remove('open');
}

function renderMsg(m){
  if (m.role === 'me'){
    renderRow({role:'me', html:'<div class="bubble">' + fmt(m.text) + '</div>'});
  } else if (m.role === 'result'){
    renderRow({role:'bot', wide:true, html:'<div class="bubble" style="padding:14px 16px">' +
      buildResult(m.data) + '</div>'});
  } else {
    renderRow({role:'bot', html:textBubble(m.text || '',
      {code:m.code, chips:m.chips, source:m.source})});
  }
}

function renderSide(){
  if (!convs.length){
    $('convs').innerHTML = '<div style="color:var(--dim2);font-size:12px;padding:8px 10px">还没有对话</div>';
    return;
  }
  $('convs').innerHTML = convs.map(c => {
    const d = new Date(c.ts || Date.now());
    const t = (d.getMonth()+1) + '/' + d.getDate() + ' ' +
              String(d.getHours()).padStart(2,'0') + ':' + String(d.getMinutes()).padStart(2,'0');
    const isChat = !c.checks && (c.crit === undefined || c.crit === 0) && !/\.zip$/i.test(c.zip || '');
    const badge = isChat ? '<span class="cb chat">对话</span>'
      : (c.crit > 0 ? '<span class="cb crit">必须改 ' + c.crit + '</span>'
      : (c.warn > 0 ? '<span class="cb warn">需改 ' + c.warn + '</span>'
                    : '<span class="cb ok">通过</span>'));
    const n = c.checks || 1;
    return '<div class="conv' + (cur && c.sid === cur.sid ? ' on' : '') +
      '" data-id="' + c.sid + '" role="button" tabindex="0">' +
      '<div class="ct">' + esc(c.zip || '未命名') + '</div>' +
      '<div class="cm">' + t + ' ' + badge +
      (n > 1 ? ' <span class="cn">' + n + ' 次</span>' : '') + '</div>' +
      '<button class="del" data-del="' + c.sid + '" title="删除这条记录">×</button></div>';
  }).join('');
}

function updateHead(){
  $('title').textContent = (typeof VIEW_TITLE !== 'undefined' && VIEW_TITLE[VIEW]) || '学生工作台';
  const link = $('reportLink');
  if (cur && cur.report){
    link.href = cur.report;
    link.classList.add('on');
  } else {
    link.classList.remove('on');
  }
  $('fname').textContent = (cur && cur.zip) ? cur.zip : '';
  $('whoami').textContent = ME || '';
}

function addEmpty(){
  const el = document.createElement('div');
  el.className = 'empty';
  el.id = 'empty';
  el.innerHTML =
    '<div class="eico"><svg viewBox="0 0 24 24"><path d="M20.5 11.8a8.2 8.2 0 0 1-8.3 8.2 8.7 8.7 0 0 1-3.7-.8L4 20.5l1.3-4.4a8.2 8.2 0 0 1-.8-3.6 8.2 8.2 0 0 1 8.2-8.2 8.2 8.2 0 0 1 7.8 7.5Z"/></svg></div>' +
    '<div class="et">随便问，什么都能聊</div>' +
    '<div class="es">学习、写作、算题、生活都行；拖个 .zip 进来也能帮你检查提交包</div>';
  inner.appendChild(el);
}

/* ---------- 检查 ---------- */
async function doCheck(file){
  const e = $('empty');
  if (e) e.remove();
  if (VIEW !== 'chat') showView('chat');

  me('<div class="bubble">📦 ' + esc(file.name) + '</div>');
  const prog = progressCard();

  const fd = new FormData();
  fd.append('file', file);
  fd.append('route', 'fast');
  fd.append('deep', ($('deep').checked || $('homeDeep').checked) ? 'true' : 'false');
  if (cur && cur.sid) fd.append('thread_id', cur.sid);

  try{
    const r = await api('/api/check', { method:'POST', body: fd });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    prog.finish('检查完成 · ' + j.stats.total + ' 条规则，未通过 ' + j.stats.violated + ' 条');

    const tid = j.thread_id || j.session_id;
    let c = convs.find(x => x.sid === tid);
    if (!c){
      c = {sid: tid, zip: file.name, ts: Date.now(),
           crit: j.stats.critical, warn: j.stats.warning,
           report: j.report_url, checks: 1};
      convs.unshift(c);
    } else {
      c.crit = j.stats.critical;
      c.warn = j.stats.warning;
      c.ts = Date.now();
      c.report = j.report_url;
      c.checks = (c.checks || 1) + 1;
    }
    cur = c;
    renderSide(); updateHead();
    renderResult(j);
    recordNotebook(j, file.name);
    renderHome(); renderReports();
    setTimeout(() => ask('先改哪个？', true), 350);
  }catch(err){
    prog.fail('检查没能完成：' + err.message);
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

const RESULT_CACHE = {};

function buildResult(j){
  const s = j.stats;
  if (j.report_id || j.report_url) RESULT_CACHE[j.report_id || j.report_url] = j;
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

  if (j.delta){
    const d = j.delta;
    const nm = (arr) => arr.map(x => x.rule_id + ' ' + x.title).join('、');
    let dh = '<div class="delta"><div class="dh">复检对比<span>上次 ' + d.prev_violated +
      ' 个未通过 → 这次 ' + d.now_violated + ' 个</span></div>';
    if (d.fixed.length) dh += '<div class="dl ok"><b>已修好 ' + d.fixed.length + ' 条：</b>' + esc(nm(d.fixed)) + '</div>';
    if (d.added.length) dh += '<div class="dl new"><b>新出现 ' + d.added.length + ' 条：</b>' + esc(nm(d.added)) + '</div>';
    if (d.still.length) dh += '<div class="dl"><b>还需改 ' + d.still.length + ' 条：</b>' + esc(nm(d.still)) + '</div>';
    if (!d.fixed.length && !d.added.length && !d.still.length) dh += '<div class="dl ok">和上次一样，没有变化。</div>';
    html += dh + '</div>';
  }

  const order = {critical:0, warning:1, suggestion:2};
  bad.sort((a,b) => (order[a.severity] ?? 3) - (order[b.severity] ?? 3));
  if (bad.length) html += '<div class="issues">' + bad.map(issueHtml).join('') + '</div>';

  let sm = '检查了 ' + s.total + ' 条规则，通过 ' + s.passed + '、未通过 ' + s.violated;
  if (!j.ran_llm) sm += '；另有 4 条内容检查需要勾选「深入检查」';
  html += '<div class="summary">' + esc(sm) + '</div>';
  const key = j.report_id || j.report_url || '';
  if (bad.length){
    html += '<div class="racts">' +
      '<button class="ract go" data-rem="' + esc(j.zip || '') + '">⏰ 今晚 22:00 提醒我改完再传</button>' +
      '<button class="ract" data-rep="' + esc(key) + '">📋 打开完整报告</button>' +
      '<button class="ract" data-exp="' + esc(key) + '">⬇ 导出修复清单</button></div>';
  } else {
    html += '<div class="racts">' +
      '<button class="ract" data-rep="' + esc(key) + '">📋 打开完整报告</button>' +
      '<button class="ract" data-exp="' + esc(key) + '">⬇ 导出检查结果</button></div>';
  }
  html += chipRow(['先改哪个？','有哪些规则？','我能交了吗？']);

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
      html += '<div style="margin:16px 0 8px;color:var(--dim);font-size:13px">深入检查还发现：</div>' +
              '<div class="issues">' + items + '</div>';
    } else {
      html += '<div style="margin-top:12px;color:var(--green);font-size:13px">' +
              '深入检查通过：实验目的、原理、过程、结果四部分都写到了。</div>';
    }
  }
  return html;
}

function renderResult(j){
  say('<div class="bubble" style="padding:14px 16px">' + buildResult(j) + '</div>', true);
}

/* 出结果后一键建提醒：今晚 22:00 改完再传 */
function addReminderFor(zip){
  const d = new Date(); d.setHours(22, 0, 0, 0);
  if (d.getTime() <= Date.now()) d.setDate(d.getDate() + 1);
  TASKS.push({
    id: Math.random().toString(36).slice(2, 8),
    title: '改完再传：' + (zip || '提交包'),
    dueAt: d.getTime(), done: false, notified: false, preNotified: false,
    preMin: 10, repeat: 'none', createdAt: Date.now()
  });
  saveTasks(); renderTasks(); toggleDrawer(true);
  toast('好，' + fmtDue(d.getTime()) + ' 我喊你改完再传');
}

/* 导出修复清单 markdown，直接下载 */
function exportChecklist(j){
  if (!j) return;
  const rank = {critical:0, warning:1, suggestion:2};
  const bad = j.findings.filter(f => f.violated)
    .sort((a, b) => (rank[a.severity] ?? 3) - (rank[b.severity] ?? 3));
  let md = '# 修复清单 · ' + (j.zip || '提交包') + '\n\n';
  md += '生成时间：' + new Date().toLocaleString() + '\n\n';
  if (!bad.length) md += '全部通过，没有需要修的问题。\n';
  bad.forEach((f, i) => {
    const sev = (SEV[f.severity] || {}).label || f.severity;
    md += '## ' + (i + 1) + '. [' + sev + '] ' + f.rule_id + ' ' + (f.plain || f.desc || '') + '\n';
    if (f.evidence) md += '- 问题在哪：`' + f.evidence + '`\n';
    if (f.fix) md += '- 怎么改：' + f.fix + '\n';
    md += '\n';
  });
  const blob = new Blob([md], {type: 'text/markdown;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '修复清单_' + String(j.zip || '提交包').split('.zip')[0] + '.md';
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  toast('修复清单已下载');
}

/* ---------- 追问 ---------- */
/* 没上传提交包时，用一个固定的通用会话，纯答疑/闲聊也能用 */
function generalSid(){
  let sid = localStorage.getItem('pk_chat_sid');
  if (!sid){
    sid = 'chat-' + Math.random().toString(36).slice(2, 10);
    localStorage.setItem('pk_chat_sid', sid);
  }
  return sid;
}

async function ask(q, silent){
  const sid = (cur && cur.sid) ? cur.sid : generalSid();
  if (!silent) me('<div class="bubble">' + esc(q) + '</div>');
  const pending = temp('<div class="bubble"><span class="dots"><i></i><i></i><i></i></span></div>');

  try{
    const r = await api('/api/chat', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({session_id: sid, question: q, mode: FOCUS ? 'focus' : 'chat'})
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
  const rem = e.target.closest('[data-rem]');
  if (rem){ addReminderFor(rem.dataset.rem); return; }
  const rep = e.target.closest('[data-rep]');
  if (rep){ openRepDrawer(RESULT_CACHE[rep.dataset.rep]); return; }
  const exp = e.target.closest('[data-exp]');
  if (exp){ exportChecklist(RESULT_CACHE[exp.dataset.exp]); return; }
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
  const del = e.target.closest('.del');
  if (del){ delConv(del.dataset.del); return; }
  const b = e.target.closest('.conv');
  if (b) openConv(b.dataset.id);
});
$('convs').addEventListener('keydown', e => {
  const b = e.target.closest('.conv');
  if (b && (e.key === 'Enter' || e.key === ' ')){ e.preventDefault(); openConv(b.dataset.id); }
});

async function delConv(sid){
  const c = convs.find(x => x.sid === sid);
  const name = (c && c.zip) || '这条记录';
  if (!confirm('确定删除「' + name + '」吗？删除后无法恢复。')) return;
  try{
    const r = await api('/api/session/' + sid, { method:'DELETE' });
    if (!r.ok){
      const j = await r.json().catch(() => ({}));
      throw new Error(j.detail || ('HTTP ' + r.status));
    }
  }catch(err){
    alert('删除失败：' + err.message);
    return;
  }
  convs = convs.filter(x => x.sid !== sid);
  if (cur && cur.sid === sid){ cur = null; newChat(); return; }
  renderSide(); updateHead();
}

$('newChat').addEventListener('click', () => {
  newChat();
  if (window.innerWidth <= 820) $('side').classList.remove('open');
});
$('menu').addEventListener('click', () => $('side').classList.toggle('open'));

$('attach').addEventListener('click', () => $('file').click());
$('file').addEventListener('change', e => {
  const f = e.target.files[0];
  if (f) doCheck(f);
  e.target.value = '';
});

/* ---------- 工作台 / 报告页 交互 ---------- */
$('homePick').addEventListener('click', () => $('file').click());
$('homeDeep').addEventListener('change', () => { $('deep').checked = $('homeDeep').checked; });
$('deep').addEventListener('change', () => { $('homeDeep').checked = $('deep').checked; });
$('homeAll').addEventListener('click', () => showView('reports'));

const newCheck = $('newCheck');
['dragenter', 'dragover'].forEach(t => newCheck.addEventListener(t, e => {
  e.preventDefault(); newCheck.classList.add('hot');
}));
['dragleave', 'drop'].forEach(t => newCheck.addEventListener(t, e => {
  e.preventDefault(); newCheck.classList.remove('hot');
}));
newCheck.addEventListener('drop', e => {
  const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
  if (!f) return;
  if (!/\.zip$/i.test(f.name)){ toast('只接受 .zip 提交包'); return; }
  doCheck(f);
});

$('homeRecent').addEventListener('click', e => {
  const b = e.target.closest('[data-home]');
  if (!b) return;
  showView('chat');
  openConv(b.dataset.home);
});

$('reportList').addEventListener('click', e => {
  const o = e.target.closest('[data-openrep]');
  if (o){
    if (!o.dataset.openrep){ toast('这份记录还没有生成报告'); return; }
    openReport(o.dataset.openrep);
    return;
  }
  const c = e.target.closest('[data-openconv]');
  if (c){ showView('chat'); openConv(c.dataset.openconv); }
});

$('repNav').addEventListener('click', e => {
  const b = e.target.closest('[data-rid]');
  if (b) showRepItem(b.dataset.rid);
});
$('repClose').addEventListener('click', () => $('repDrawer').classList.remove('on'));
$('repSrcBtn').addEventListener('click', () => {
  $('repBody').classList.toggle('src-on');
});
$('repSrc').addEventListener('click', e => {
  const back = e.target.closest('[data-src-back]');
  if (back){ $('repBody').classList.remove('src-on'); return; }
  const d = e.target.closest('[data-src-doc]');
  if (d) loadSrcDoc(Number(d.dataset.srcDoc), null);
});
$('repMain').addEventListener('click', e => {
  const cp = e.target.closest('[data-copy]');
  if (cp){
    navigator.clipboard.writeText(cp.dataset.copy || '').then(() => {
      cp.textContent = '已复制';
      setTimeout(() => { cp.textContent = '复制原文证据'; }, 1400);
    });
    return;
  }
  const q = e.target.closest('[data-ask]');
  if (q){
    $('repDrawer').classList.remove('on');
    showView('chat');
    ask(q.dataset.ask);
  }
});

$('send').addEventListener('click', () => {
  const v = $('msg').value.trim();
  if (!v) return;
  $('msg').value = '';
  $('msg').style.height = 'auto';
  tryQuickTask(v);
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

/* ---------- 登录 ---------- */
let LMODE = 'login';
let ROLE = localStorage.getItem('pk_role') === 'teacher' ? 'teacher' : 'student';

function applyRole(){
  const isTeacher = ROLE === 'teacher';
  $('lTitle').textContent = isTeacher ? '教师端 · 班级批量检查' : '学生工作台';
  $('lSub').textContent = isTeacher
    ? '登录后一次上传一个班的稿件，出班级共性缺失'
    : '登录后查看自己的检查记录';
  document.querySelectorAll('#roles button').forEach(x => x.classList.toggle('on', x.dataset.role === ROLE));
  $('lgo').textContent = LMODE === 'login' ? '登录' : '注册并登录';
}

document.querySelectorAll('#roles button').forEach(b => {
  b.addEventListener('click', () => { ROLE = b.dataset.role; applyRole(); $('lerr').textContent = ''; });
});

document.querySelectorAll('.ltabs button').forEach(b => {
  b.addEventListener('click', () => {
    LMODE = b.dataset.mode;
    document.querySelectorAll('.ltabs button').forEach(x => x.classList.toggle('on', x === b));
    $('lgo').textContent = LMODE === 'login' ? '登录' : '注册并登录';
    $('lerr').textContent = '';
  });
});

/* 登录页不预填任何账号密码：公网首页出现演示凭据既是安全风险，也影响产品观感 */
function showLogin(msg){
  $('login').classList.add('on');
  $('lerr').textContent = msg || '';
  setTimeout(() => $('lu').focus(), 60);
}
function hideLogin(){ $('login').classList.remove('on'); }

function doLogout(msg){
  if (TOKEN) fetch('/api/logout', {method:'POST', headers:{Authorization:'Bearer ' + TOKEN}}).catch(() => {});
  TOKEN = ''; ME = '';
  localStorage.removeItem('pk_token');
  localStorage.removeItem('pk_user');
  localStorage.removeItem('pk_role');
  convs = []; cur = null;
  inner.innerHTML = '';
  // 回到登录模式，避免停在"注册"页再点一次变成重复注册
  LMODE = 'login';
  document.querySelectorAll('.ltabs button').forEach(x => x.classList.toggle('on', x.dataset.mode === 'login'));
  $('lgo').textContent = '登录';
  $('login').classList.add('on');
  $('lerr').textContent = msg || '';
  $('lp').value = '';
}

async function submitAuth(){
  const u = $('lu').value.trim();
  const p = $('lp').value;
  if (!u || !p){ $('lerr').textContent = '用户名和密码都要填'; return; }
  $('lgo').disabled = true;
  $('lerr').textContent = '';
  try{
    const r = await fetch(LMODE === 'login' ? '/api/login' : '/api/register', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({username: u, password: p})
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    TOKEN = j.token; ME = j.username;
    localStorage.setItem('pk_token', TOKEN);
    localStorage.setItem('pk_user', ME);
    localStorage.setItem('pk_role', ROLE);
    $('lp').value = '';
    if (ROLE === 'teacher'){
      location.href = '/teacher';
      return;
    }
    hideLogin();
    await boot();
  }catch(err){
    $('lerr').textContent = err.message;
  }finally{
    $('lgo').disabled = false;
  }
}

$('lgo').addEventListener('click', submitAuth);
$('lp').addEventListener('keydown', e => { if (e.key === 'Enter') submitAuth(); });
$('lu').addEventListener('keydown', e => { if (e.key === 'Enter') $('lp').focus(); });
$('logout').addEventListener('click', () => doLogout(''));

/* ---------- 主题：深色 / 浅色 ---------- */
const THEME_KEY = 'pk_theme';

const ICON_SUN = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.2 5.2l1.4 1.4M17.4 17.4l1.4 1.4M18.8 5.2l-1.4 1.4M6.6 17.4l-1.4 1.4"/></svg>';
const ICON_MOON = '<svg viewBox="0 0 24 24"><path d="M20.8 13.2A8.6 8.6 0 1 1 10.8 3.2a6.9 6.9 0 0 0 10 10Z"/></svg>';

function applyTheme(t){
  document.documentElement.dataset.theme = t;
  const btn = $('themeBtn');
  btn.innerHTML = t === 'light' ? ICON_SUN : ICON_MOON;
  btn.title = t === 'light' ? '切到深色' : '切到浅色';
  localStorage.setItem(THEME_KEY, t);
}

applyTheme(localStorage.getItem(THEME_KEY) ||
  ((window.matchMedia && matchMedia('(prefers-color-scheme: light)').matches) ? 'light' : 'dark'));

$('themeBtn').addEventListener('click', () => {
  applyTheme(document.documentElement.dataset.theme === 'light' ? 'dark' : 'light');
});

/* ---------- 专注模式 ---------- */
let FOCUS = localStorage.getItem('pk_focus') === '1';
function applyFocus(v, silent){
  FOCUS = v;
  localStorage.setItem('pk_focus', v ? '1' : '0');
  const btn = $('focusBtn');
  btn.classList.toggle('on', v);
  btn.title = v ? '专注模式开（再点关闭）' : '专注模式（只处理学习相关）';
  if (!silent) toast(v ? '专注模式开 · 只回学习相关问题' : '专注模式关');
}
applyFocus(FOCUS, true);
$('focusBtn').addEventListener('click', () => applyFocus(!FOCUS));

/* ---------- 错题本：自动收集未通过规则 ---------- */
let NOTES = [];
const noteKey = () => 'pk_notes_' + (ME || 'guest');
function loadNotebook(){
  try { NOTES = JSON.parse(localStorage.getItem(noteKey()) || '[]'); }
  catch (e) { NOTES = []; }
}
function saveNotebook(){ localStorage.setItem(noteKey(), JSON.stringify(NOTES)); }

function recordNotebook(j, zip){
  const bad = (j.findings || []).filter(f => f.violated);
  if (!bad.length) return;
  let added = 0;
  bad.forEach(f => {
    const existed = NOTES.find(n => n.rule_id === f.rule_id);
    if (existed){
      existed.count = (existed.count || 1) + 1;
      existed.lastAt = Date.now();
      existed.lastZip = zip;
    } else {
      NOTES.unshift({
        id: Math.random().toString(36).slice(2, 8),
        rule_id: f.rule_id, title: f.plain || f.desc || '',
        severity: f.severity, evidence: f.evidence || '', fix: f.fix || '',
        count: 1, firstAt: Date.now(), lastAt: Date.now(), lastZip: zip
      });
      added++;
    }
  });
  saveNotebook();
  if (added) toast('错题本 +' + added + ' 条（点 📕 查看）');
}

function renderNotebook(){
  const box = $('noteMsgs');
  const stats = $('noteStats');
  if (!NOTES.length){
    box.innerHTML = '<div class="msg" style="justify-content:center;text-align:center;color:var(--dim2)">还没有错题，检查一次就会自动记录。</div>';
    stats.innerHTML = '';
    return;
  }
  const bySev = {critical:0, warning:0, suggestion:0};
  NOTES.forEach(n => { if (bySev[n.severity] != null) bySev[n.severity]++; });
  stats.innerHTML = '<span>共 ' + NOTES.length + ' 条</span>' +
    '<span style="color:var(--red)">必须改 ' + bySev.critical + '</span>' +
    '<span style="color:var(--amber)">需要改 ' + bySev.warning + '</span>';
  box.innerHTML = NOTES.map(n =>
    '<div class="msg">' +
      '<div class="bubble" style="padding:11px 13px">' +
        '<div style="display:flex;justify-content:space-between;gap:8px">' +
          '<b>' + n.rule_id + '</b>' +
          '<span style="font-size:11px;color:var(--dim2)">出现 ' + n.count + ' 次</span>' +
        '</div>' +
        '<div style="font-size:12.5px;margin-top:3px">' + esc(n.title) + '</div>' +
        (n.evidence ? '<div style="font-size:11.5px;color:var(--dim);margin-top:4px">位置：' + esc(n.evidence) + '</div>' : '') +
        (n.fix ? '<div style="font-size:11.5px;color:var(--dim);margin-top:2px">怎么改：' + esc(n.fix) + '</div>' : '') +
        '<div style="font-size:10.5px;color:var(--dim2);margin-top:5px">最近：' + esc(n.lastZip || '') + ' · ' + new Date(n.lastAt).toLocaleDateString() + '</div>' +
      '</div>' +
      '<button class="x" data-ndel="' + n.id + '" title="删除">×</button>' +
    '</div>'
  ).join('');
}

function toggleNoteDrawer(open){
  const d = $('noteDrawer');
  const next = (open === undefined) ? !d.classList.contains('on') : open;
  d.classList.toggle('on', next);
  if (next) renderNotebook();
}
$('noteBtn').addEventListener('click', () => toggleNoteDrawer());
$('noteClose').addEventListener('click', () => toggleNoteDrawer(false));
$('noteMsgs').addEventListener('click', e => {
  const del = e.target.closest('[data-ndel]');
  if (del){
    NOTES = NOTES.filter(n => n.id !== del.dataset.ndel);
    saveNotebook(); renderNotebook();
  }
});

/* ---------- 待办快速录入：随口说一句自动建任务 ---------- */
function tryQuickTask(q){
  /* 匹配：明天/后天/下周一/12月15日/周五 要交/交 XX */
  const m = q.match(/(明天|后天|大后天|今天|今晚|明早|下周[一二三四五六日天]|周[一二三四五六日天]|本周五|\d{1,2}月\d{1,2}[日号]|\d{1,2}\/\d{1,2})[^\n，。]*(?:要交|交|完成|做|写|交作业)([^\n，。]+)/);
  if (!m) return false;
  const when = m[1], what = (m[2] || '').trim();
  if (!what) return false;
  const ts = parseWhen(when);
  if (!ts) return false;
  TASKS.push({
    id: Math.random().toString(36).slice(2, 8), title: '交 ' + what, dueAt: ts,
    done: false, notified: false, preNotified: false, preMin: 10, repeat: 'none', createdAt: Date.now()
  });
  saveTasks();
  toast('已加到小预：' + fmtDue(ts) + ' 交 ' + what);
  return true;
}
function parseWhen(when){
  const d = new Date();
  if (when === '今天' || when === '今晚'){ d.setHours(22,0,0,0); if (d.getTime() <= Date.now()) d.setDate(d.getDate()+1); }
  else if (when === '明天' || when === '明早'){ d.setDate(d.getDate()+1); d.setHours(when==='明早'?8:20,0,0,0); }
  else if (when === '后天'){ d.setDate(d.getDate()+2); d.setHours(20,0,0,0); }
  else if (when === '大后天'){ d.setDate(d.getDate()+3); d.setHours(20,0,0,0); }
  else {
    const wm = when.match(/下周?([一二三四五六日天])/);
    if (wm){
      const map = {'一':1,'二':2,'三':3,'四':4,'五':5,'六':6,'日':0,'天':0};
      const target = map[wm[1]];
      let diff = (target - d.getDay() + 7) % 7;
      if (diff === 0) diff = 7;
      if (when.startsWith('下周')) diff += 7;
      d.setDate(d.getDate() + diff); d.setHours(20,0,0,0);
    } else {
      const dm = when.match(/(\d{1,2})[月\/](\d{1,2})/);
      if (dm){
        d.setMonth(parseInt(dm[1])-1, parseInt(dm[2])); d.setHours(20,0,0,0);
        if (d.getTime() < Date.now()) d.setFullYear(d.getFullYear()+1);
      } else return null;
    }
  }
  return d.getTime();
}

/* ---------- 任务提醒：小预 ---------- */
let TASKS = [];
const taskKey = () => 'pk_tasks_' + (ME || 'guest');

function loadTasks(){
  try { TASKS = JSON.parse(localStorage.getItem(taskKey()) || '[]'); }
  catch (e) { TASKS = []; }
}

function saveTasks(){ localStorage.setItem(taskKey(), JSON.stringify(TASKS)); }

function pad2(n){ return String(n).length < 2 ? '0' + n : String(n); }

function fmtDue(ts){
  const d = new Date(ts);
  return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
}

function human(ms){
  const m = Math.max(1, Math.round(ms / 60000));
  if (m < 60) return m + ' 分钟';
  const h = Math.floor(m / 60);
  if (h < 24) return h + ' 小时 ' + (m % 60 ? (m % 60) + ' 分' : '');
  return Math.floor(h / 24) + ' 天';
}

function leftText(t){
  if (t.done) return '已完成';
  const diff = t.dueAt - Date.now();
  return diff <= 0 ? '已超时 ' + human(-diff) : '还有 ' + human(diff);
}

function statLine(){
  const now = Date.now();
  const d0 = new Date(); d0.setHours(0, 0, 0, 0);
  const t0 = d0.getTime(), t1 = t0 + 86400e3;
  const todo = TASKS.filter(t => !t.done).length;
  const today = TASKS.filter(t => !t.done && t.dueAt >= t0 && t.dueAt < t1).length;
  const over = TASKS.filter(t => !t.done && now >= t.dueAt).length;
  const doneWeek = TASKS.filter(t => t.done && (t.doneAt || 0) >= now - 7 * 86400e3).length;
  let html = '<span>待办 <b>' + todo + '</b></span>';
  html += '<span' + (today ? ' class="warn"' : '') + '>今日到期 <b>' + today + '</b></span>';
  html += over
    ? '<span class="warn">已超时 <b>' + over + '</b></span>'
    : '<span>本周完成 <b>' + doneWeek + '</b></span>';
  return html;
}

const REP_LABEL = { daily: '每天', weekly: '每周' };

function renderTasks(){
  const box = $('msgs');
  $('dstats').innerHTML = statLine();
  if (!TASKS.length){
    box.innerHTML = '<div class="empty2">还没有提醒。<br>在下面写“交提交包”，选个时间，到点我喊你。</div>';
  } else {
    const list = TASKS.slice().sort((a, b) => a.dueAt - b.dueAt);
    let html = '';
    list.forEach(t => {
      const late = !t.done && Date.now() >= t.dueAt;
      let tags = '';
      if (t.preMin) tags += '<span class="tag">提前' + t.preMin + ' 分</span>';
      if (t.repeat && t.repeat !== 'none') tags += '<span class="tag rep">' + REP_LABEL[t.repeat] + '</span>';
      html += '<div class="msg' + (t.done ? ' done' : '') + (late ? ' late' : '') + '">' +
        '<div class="tt">' + esc(t.title) + tags + '</div>' +
        '<div class="due">' + fmtDue(t.dueAt) + ' · ' + leftText(t) + '</div>' +
        '<div class="ops">' +
          (t.done ? '' : '<button data-done="' + t.id + '">标记完成</button>' +
                       '<button data-snooze="' + t.id + '">顺延 1 小时</button>') +
          '<button data-del="' + t.id + '">删除</button>' +
        '</div></div>';
    });
    box.innerHTML = html;
  }
  const soon = TASKS.some(t => !t.done && t.dueAt - Date.now() <= 3600e3);
  $('taskDot').classList.toggle('on', soon);
}

let toastTimer = 0;
function toast(text){
  const el = $('toast');
  el.textContent = text;
  el.classList.add('on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('on'), 4200);
}

function notify(title, line){
  if (window.Notification && Notification.permission === 'granted'){
    try {
      new Notification(title, {
        body: line + ' · 来自学生工作台',
        requireInteraction: false
      });
    } catch (e) {}
  }
  toast(line);
}

function fireDue(){
  const now = Date.now();
  let changed = false;
  TASKS.forEach(t => {
    if (t.done) return;
    if (t.preMin && !t.preNotified && now >= t.dueAt - t.preMin * 60000 && now < t.dueAt){
      t.preNotified = true;
      changed = true;
      const left = Math.max(1, Math.round((t.dueAt - now) / 60000));
      notify('⏳ 还有 ' + left + ' 分钟：' + t.title, '⏳ 还有 ' + left + ' 分钟：' + t.title);
      return;
    }
    if (!t.notified && now >= t.dueAt){
      t.notified = true;
      changed = true;
      notify('⏰ 该交了：' + t.title, '⏰ 该交了：' + t.title);
    }
  });
  if (changed) saveTasks();
}

function addTask(){
  const title = $('tTitle').value.trim();
  const when = $('tWhen').value;
  if (!title){ $('tTitle').focus(); return; }
  const ts = when ? new Date(when).getTime() : Date.now() + 3600e3;
  if (isNaN(ts)){ toast('时间格式不对'); return; }
  const preMin = Number($('tPre').value) || 0;
  const repeat = $('tRep').value || 'none';
  TASKS.push({
    id: Math.random().toString(36).slice(2, 8), title: title, dueAt: ts,
    done: false, notified: false, preNotified: false,
    preMin: preMin, repeat: repeat, createdAt: Date.now()
  });
  saveTasks();
  $('tTitle').value = '';
  $('tWhen').value = '';
  renderTasks();
  if (window.Notification && Notification.permission === 'default'){
    Notification.requestPermission();
  }
  toast('好，' + fmtDue(ts) + ' 我提醒你' + (repeat === 'none' ? '' : '（' + REP_LABEL[repeat] + '）'));
}

function toInput(ts){
  const d = new Date(ts);
  return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) +
    'T' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
}

function toggleDrawer(open){
  const d = $('drawer');
  const next = (open === undefined) ? !d.classList.contains('on') : open;
  d.classList.toggle('on', next);
  if (next){ renderTasks(); fireDue(); }
}

$('taskBtn').addEventListener('click', () => toggleDrawer());
$('dClose').addEventListener('click', () => toggleDrawer(false));
$('tAdd').addEventListener('click', addTask);
$('tTitle').addEventListener('keydown', e => { if (e.key === 'Enter') addTask(); });

/* 快捷时间：今天 20:00 / 明早 8:00 / 明天 20:00 / +1 小时 */
$('drawer').addEventListener('click', e => {
  const q = e.target.closest('[data-quick]');
  if (!q) return;
  const now = Date.now();
  let ts = 0, note = '';
  if (q.dataset.quick === 'tonight'){
    const d = new Date(); d.setHours(20, 0, 0, 0);
    ts = d.getTime();
    if (ts <= now){ ts += 86400e3; note = '（今天 20:00 已过，设为明天）'; }
  } else if (q.dataset.quick === 't8'){
    const d = new Date(); d.setDate(d.getDate() + 1); d.setHours(8, 0, 0, 0);
    ts = d.getTime();
  } else if (q.dataset.quick === 't20'){
    const d = new Date(); d.setDate(d.getDate() + 1); d.setHours(20, 0, 0, 0);
    ts = d.getTime();
  } else {
    ts = now + 3600e3;
  }
  $('tWhen').value = toInput(ts);
  toast('时间设为 ' + fmtDue(ts) + note);
});

$('msgs').addEventListener('click', e => {
  const del = e.target.closest('[data-del]');
  if (del){
    const t = TASKS.find(x => x.id === del.dataset.del);
    if (t && confirm('删除提醒「' + t.title + '」？')) {
      TASKS = TASKS.filter(x => x.id !== del.dataset.del);
      saveTasks();
      renderTasks();
    }
    return;
  }
  const sn = e.target.closest('[data-snooze]');
  if (sn){
    const t = TASKS.find(x => x.id === sn.dataset.snooze);
    if (t){
      t.dueAt += 3600e3;
      t.notified = false;
      t.preNotified = false;
      saveTasks();
      renderTasks();
      toast('往后推 1 小时 → ' + fmtDue(t.dueAt));
    }
    return;
  }
  const done = e.target.closest('[data-done]');
  if (done){
    const t = TASKS.find(x => x.id === done.dataset.done);
    if (t && !t.done){
      t.done = true;
      t.doneAt = Date.now();
      if (t.repeat === 'daily' || t.repeat === 'weekly'){
        const step = t.repeat === 'daily' ? 86400e3 : 7 * 86400e3;
        let next = t.dueAt;
        while (next <= Date.now()) next += step;
        TASKS.push({
          id: Math.random().toString(36).slice(2, 8), title: t.title, dueAt: next,
          done: false, notified: false, preNotified: false,
          preMin: t.preMin, repeat: t.repeat, createdAt: Date.now()
        });
        toast('已完成 ✓ 下次 ' + fmtDue(next));
      } else {
        toast('已完成 ✓ 辛苦啦');
      }
      saveTasks();
      renderTasks();
    }
  }
});

setInterval(() => { fireDue(); renderTasks(); }, 20000);

/* ---------- 工作台 ---------- */
function statusOf(c){
  if ((c.crit || 0) > 0) return {t:'不建议提交', c:'var(--red)'};
  if ((c.warn || 0) > 0) return {t:'可以提交，会扣分', c:'var(--amber)'};
  return {t:'可以提交', c:'var(--green)'};
}

function renderHome(){
  if ($('homeWho')) $('homeWho').textContent = (ME || '学生') + ' · 学生账户';
  const box = $('homeRecent');
  if (!box) return;
  if (!convs.length){
    box.innerHTML = '<div class="empty2">还没有检查记录。<br>把 .zip 提交包拖进上面的区域开始第一次检查。</div>';
    return;
  }
  box.innerHTML = convs.slice(0, 5).map(c => {
    const s = statusOf(c);
    return '<button class="rp" data-home="' + esc(c.sid) + '">' +
      '<span class="rp-t"><b>' + esc(c.zip || '提交包') + '</b>' +
      '<span>' + fmtDT(c.ts) + ' · 必须改 ' + (c.crit || 0) + ' · 需要改 ' + (c.warn || 0) + '</span></span>' +
      '<span class="rp-s" style="color:' + s.c + '">' + s.t + '</span></button>';
  }).join('');
}

function renderReports(){
  const box = $('reportList');
  if (!box) return;
  if (!convs.length){
    box.innerHTML = '<div class="empty2">还没有报告。<br>先在工作台做一次检查，报告会自动收进这里。</div>';
    return;
  }
  box.innerHTML = convs.map(c => {
    const s = statusOf(c);
    return '<div class="rp">' +
      '<span class="rp-t"><b>' + esc(c.zip || '提交包') + '</b>' +
      '<span>' + fmtDT(c.ts) + ' · 已检查 ' + (c.checks || 1) + ' 次</span></span>' +
      '<span class="rp-s" style="color:' + s.c + '">' + s.t + '</span>' +
      '<button class="lb" data-openrep="' + esc(c.report || '') + '">打开报告</button>' +
      '<button class="lb" data-openconv="' + esc(c.sid) + '">看详情</button>' +
      '</div>';
  }).join('');
}

/* ---------- 检查过程：分阶段展示 Agent 在做什么 ---------- */
const PROG_STEPS = [
  ['文档解析', '解包提交包，抽取正文与文件名'],
  ['要求拆分', '把老师的要求拆成可核对条目'],
  ['证据定位', '在原文中查找支撑段落'],
  ['综合判定', '汇总规则与模型结论']
];

function progressCard(){
  const items = PROG_STEPS.map((pair, i) =>
    '<li' + (i === 0 ? ' class="on"' : '') + '><span class="pd"></span>' +
    '<span><b>' + pair[0] + '</b><em>' + pair[1] + '</em></span></li>').join('');
  const row = temp('<div class="bubble">' +
    '<div class="prog"><div class="prog-h">正在检查你的提交包</div>' +
    '<div class="prog-sub" id="progSub">已用时 0 秒</div>' +
    '<ul class="prog-steps" id="progSteps">' + items + '</ul></div></div>');

  const steps = row.querySelectorAll('#progSteps li');
  const sub = row.querySelector('#progSub');
  const started = Date.now();
  let index = 0;
  // 后端一次请求里没有逐阶段事件，这里只做「进行到哪一步」的过程提示，
  // 不编造页数、条目数这类具体数字；真实数字在检查完成后回填。
  const timer = setInterval(() => {
    const sec = Math.round((Date.now() - started) / 1000);
    if (sub) sub.textContent = '已用时 ' + sec + ' 秒';
    if (index < steps.length - 1 && sec >= [0, 1, 3, 6][index + 1]){
      steps[index].className = 'done';
      index += 1;
      steps[index].className = 'on';
    }
  }, 400);

  return {
    row: row,
    finish: function(label){
      clearInterval(timer);
      steps.forEach(s => { s.className = 'done'; });
      if (sub) sub.textContent = label || '检查完成';
    },
    fail: function(msg){
      clearInterval(timer);
      if (sub) sub.textContent = msg || '检查失败';
    }
  };
}

/* ---------- 报告审阅抽屉 ---------- */
let REP = null;
let REP_CUR = '';
/* 原文快照：docs 是文档目录，spans 是"证据 → 文档内偏移"，hints 只定位到文件 */
let REPSRC = {rid:'', docs:[], spans:{}, hints:{}, cache:{}};
const escAttr = s => esc(s).replace(/"/g, '&quot;');

function openRepDrawer(j){
  if (!j || !j.findings) return;
  REP = j; REP_CUR = '';
  REPSRC = {rid:'', docs:[], spans:{}, hints:{}, cache:{}};
  $('repBody').classList.remove('src-on');
  $('repSrc').innerHTML = '<div class="rs-empty">正在读取原文快照…</div>';
  const stats = j.stats || {total: j.findings.length};
  /* 深度检查的语义判定（R07–R10）不在 findings 里：补成条目，否则抽屉里根本看不到、也就无从跳到原文 */
  const vmap = {};
  (j.verdicts || []).forEach(v => { if (v && v.rule) vmap[v.rule] = v; });
  const synth = Object.keys(vmap)
    .filter(r => !j.findings.some(f => f.rule_id === r))
    .map(r => {
      const v = vmap[r];
      const label = SEMDESC[r] || '报告内容';
      return {
        rule_id: r, severity: 'critical', plain: label, desc: label, fix: '',
        evidence: v.evidence || '', violated: v.verdict === 'fail', semantic: true
      };
    });
  REP.vmap = vmap;
  REP.list = j.findings.concat(synth);
  $('repState').textContent = (j.zip || '提交包') + ' · ' + stats.total + ' 条规则' +
    (synth.length ? ' · 语义 ' + synth.length : '');
  const isBad = f => f.violated || (vmap[f.rule_id] && vmap[f.rule_id].verdict === 'fail');
  const bad = REP.list.filter(isBad);
  const good = REP.list.filter(f => !isBad(f));
  let html = '';
  if (bad.length){
    html += '<div class="rg">需要改 · ' + bad.length + '</div>' + bad.map(f => {
      const cls = f.severity === 'critical' ? 'c1' : 'c2';
      return '<button class="rep-item" data-rid="' + esc(f.rule_id) + '">' +
        '<i class="' + cls + '"></i><span>' + esc(f.rule_id) + ' ' +
        esc(f.plain || f.desc || '') + '</span></button>';
    }).join('');
  }
  if (good.length){
    html += '<div class="rg">已通过 · ' + good.length + '</div>' + good.map(f =>
      '<button class="rep-item" data-rid="' + esc(f.rule_id) + '"><i class="ok"></i><span>' +
      esc(f.rule_id) + ' ' + esc(f.plain || f.desc || '') + '</span></button>').join('');
  }
  $('repNav').innerHTML = html || '<div class="empty2">这份报告没有条目</div>';
  const first = bad[0] || good[0];
  if (first) showRepItem(first.rule_id);
  else $('repMain').innerHTML = '<div class="empty2">没有可显示的条目</div>';
  $('repDrawer').classList.add('on');
  /* 历史消息里只有 report_url，没有 report_id；从 URL 里取回来才能查到原文快照 */
  const rid = j.report_id || (j.report_url ? String(j.report_url).split('/').pop() : '');
  loadRepSource(rid || '');
}

async function loadRepSource(rid){
  if (!rid){ renderSrcEmpty('这份结果没有报告 ID，看不到原文快照。'); return; }
  try{
    const r = await api('/api/report/' + encodeURIComponent(rid) + '/source', {});
    if (!r.ok) throw new Error(String(r.status));
    const d = await r.json();
    REPSRC = {rid, docs:d.documents || [], spans:d.spans || {}, hints:d.hints || {}, cache:{}};
  }catch(err){
    REPSRC = {rid, docs:[], spans:{}, hints:{}, cache:{}};
  }
  if (REP_CUR) showRepSource(REP_CUR);
}

function showRepSource(rid){
  if (!REPSRC.rid) return;                       // 还在加载，面板保持"读取中"
  const sp = REPSRC.spans[rid];
  if (sp && typeof sp.doc === 'number'){ loadSrcDoc(sp.doc, sp); return; }
  const hint = REPSRC.hints[rid];
  const idx = typeof hint === 'number' ? hint : (REPSRC.docs.length ? 0 : -1);
  if (idx < 0){ renderSrcEmpty('这份报告没有保存原文快照（提交包里没有可读取的文字）。'); return; }
  loadSrcDoc(idx, null);
}

async function loadSrcDoc(index, span){
  const docs = REPSRC.docs || [];
  const doc = docs.find(d => d.index === index);
  if (!doc){ renderSrcEmpty('找不到这份文档。'); return; }
  const start = span ? span.start : -1;
  const end = span ? span.end : -1;
  const key = index + ':' + start + ':' + end;
  let data = REPSRC.cache[key];
  if (!data){
    try{
      const qs = span ? ('?start=' + start + '&end=' + end) : '';
      const r = await api('/api/report/' + encodeURIComponent(REPSRC.rid) + '/source/' + index + qs, {});
      if (!r.ok) throw new Error(String(r.status));
      data = await r.json();
      REPSRC.cache[key] = data;
    }catch(err){
      renderSrcEmpty('原文读取失败，请稍后重试。');
      return;
    }
  }
  renderSrcWindow(data, span, index);
}

function renderSrcWindow(data, span, index){
  const text = data.text || '';
  let body = esc(text);
  let hit = false;
  if (span && span.end > span.start && span.start >= data.start && span.end <= data.end){
    const a = span.start - data.start;
    const b = span.end - data.start;
    body = esc(text.slice(0, a)) + '<mark id="repMark">' + esc(text.slice(a, b)) + '</mark>' +
           esc(text.slice(b));
    hit = true;
  }
  const docs = REPSRC.docs || [];
  const list = docs.length > 1 ? '<div class="rs-docs">' + docs.map(d =>
    '<button data-src-doc="' + d.index + '" class="' + (d.index === index ? 'on' : '') + '" title="' +
    escAttr(d.name) + '">' + esc(d.name) + '</button>').join('') + '</div>' : '';
  const head = '<div class="rs-head">' +
    '<span class="rs-name" title="' + escAttr(data.name || '') + '">' + esc(data.name || '') + '</span>' +
    '<span class="rs-badge' + (hit ? '' : ' mute') + '">' + (hit ? '已定位' : '原文') + '</span>' +
    '<button class="rs-back" data-src-back="1">返回判定</button>' +
    '</div>';
  const note = hit ? '' : '<div class="rs-empty" style="margin:2px 0 10px">' +
    '这条没有可直接定位的原文，已打开最相关的一份文档。' +
    '证据能在原文里精确定位时，这一栏会自动高亮并滚动到那一句。</div>';
  $('repSrc').innerHTML = head + list + note + '<pre>' + body + '</pre>';
  const box = $('repSrc');
  box.scrollTop = 0;
  const mk = $('repMark');
  if (mk) box.scrollTop = Math.max(0, mk.offsetTop - box.clientHeight / 2);
}

function renderSrcEmpty(msg){
  $('repSrc').innerHTML = '<div class="rs-head"><span class="rs-name">原文</span>' +
    '<button class="rs-back" data-src-back="1">返回判定</button></div>' +
    '<div class="rs-empty">' + esc(msg) + '</div>';
}

function showRepItem(rid){
  if (!REP) return;
  REP_CUR = rid;
  const f = (REP.list || REP.findings || []).find(x => x.rule_id === rid);
  document.querySelectorAll('#repNav .rep-item')
    .forEach(b => b.classList.toggle('on', b.dataset.rid === rid));
  if (!f) return;
  const sev = SEV[f.severity] || SEV.suggestion;
  const v = (REP.vmap || {})[f.rule_id];
  const vFail = !!(v && v.verdict === 'fail');
  const ok = !f.violated && !vFail;
  const title = f.plain || f.desc || f.rule_id;
  const ev = ((v && (v.evidence || '').trim()) || f.evidence || '').trim();
  const vtag = v
    ? ' · 语义层' + (vFail ? '未通过' : '通过') +
      (typeof v.confidence === 'number' ? ' · 置信度 ' + v.confidence.toFixed(2) : '')
    : '';
  $('repMain').innerHTML =
    '<div class="rm-tag">' + (ok ? '已通过' : sev.label) + '</div>' +
    '<h3>' + esc(title) + '</h3>' +
    '<div class="rm-rid">' + esc(f.rule_id) + (f.title ? ' · ' + esc(f.title) : '') + esc(vtag) + '</div>' +
    '<div class="rm-block"><h5>问题在哪（原文证据）</h5>' +
      (ev ? '<q>' + esc(ev) + '</q>'
          : '<p class="rm-empty">这条没有定位到具体原文' + (ok ? '，判定为通过。' : '，按缺失处理。') + '</p>') +
    '</div>' +
    '<div class="rm-block"><h5>怎么改</h5><p>' +
      (f.fix ? esc(f.fix) : '按这条要求补齐对应内容。') + '</p></div>' +
    '<div class="rm-acts">' +
      (ev ? '<button data-copy="' + escAttr(ev) + '">复制原文证据</button>' : '') +
      '<button data-ask="' + escAttr(title) + ' 这条我该怎么改？">问问怎么改</button>' +
    '</div>';
  showRepSource(rid);
}

/* ---------- 平台视图切换 ---------- */
const VIEW_TITLE = {
  home:'工作台', chat:'检查历史', reports:'我的报告',
  notes:'资料库', schedule:'课程表', mistakes:'错题复盘'
};
let VIEW = 'home';

function showView(v){
  VIEW = v;
  document.body.dataset.view = v;
  document.querySelectorAll('.view').forEach(s => s.classList.toggle('on', s.id === 'view-' + v));
  document.querySelectorAll('#nav .nv').forEach(b => b.classList.toggle('on', b.dataset.view === v));
  if (v === 'chat'){
    if (!inner.children.length) addEmpty();
    updateHead();
  } else {
    $('title').textContent = VIEW_TITLE[v] || '学生工作台';
    $('reportLink').classList.remove('on');
  }
  if (v === 'home') renderHome();
  if (v === 'reports') renderReports();
  if (v === 'notes') loadMaterials();
  if (v === 'schedule') renderSchedule();
  if (v === 'mistakes') renderMistakes();
}
$('nav').addEventListener('click', e => {
  const b = e.target.closest('.nv');
  if (b) showView(b.dataset.view);
});

function downloadMd(name, text){
  const blob = new Blob([text], {type:'text/markdown;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
}
function fmtDT(ts){
  const d = new Date(ts || Date.now());
  return (d.getMonth()+1) + '/' + d.getDate() + ' ' +
         String(d.getHours()).padStart(2,'0') + ':' + String(d.getMinutes()).padStart(2,'0');
}

/* ---------- 资料总结 ---------- */
let MATS = [];
let COURSES = [];
let MAT_FILTER = '*';

const courseKey = () => 'pk_courses_' + (ME || 'guest');
const matCourse = m => String(m.course || '').trim();

function cleanCourse(v){
  return String(v || '').replace(/["'<>&\\]/g, '').trim().slice(0, 40);
}
function loadCourses(){
  let arr = [];
  try{ arr = JSON.parse(localStorage.getItem(courseKey()) || '[]'); }catch(e){ arr = []; }
  COURSES = (Array.isArray(arr) ? arr : []).map(cleanCourse).filter(Boolean);
}
function saveCourses(){
  localStorage.setItem(courseKey(), JSON.stringify(COURSES));
}
function allCourses(){
  const out = COURSES.slice();
  MATS.forEach(m => { const c = matCourse(m); if (c && !out.includes(c)) out.push(c); });
  return out;
}
function courseCount(name){
  return MATS.filter(m => matCourse(m) === name).length;
}

async function loadMaterials(){
  loadCourses();
  try{
    const r = await api('/api/materials');
    const j = await r.json();
    MATS = j.items || [];
  }catch(e){ MATS = []; }
  renderMaterials();
}

function renderMatChips(){
  let h = '<button class="chip' + (MAT_FILTER === '*' ? ' on' : '') + '" data-course="*">全部 ' + MATS.length + '</button>';
  h += '<button class="chip' + (MAT_FILTER === '' ? ' on' : '') + '" data-course="">未分类 ' + courseCount('') + '</button>';
  allCourses().forEach(c => {
    h += '<button class="chip' + (MAT_FILTER === c ? ' on' : '') + '" data-course="' + esc(c) + '" title="双击可改名">' +
         esc(c) + ' ' + courseCount(c) +
         '<i class="cx" data-cdel="' + esc(c) + '" title="删除课程">×</i></button>';
  });
  $('matChips').innerHTML = h;
  $('matDropTip').textContent = (MAT_FILTER && MAT_FILTER !== '*' ? '上传后归入《' + MAT_FILTER + '》' : '未指定课程的资料会放进「未分类」') +
    ' · 支持 PDF / Word / PPT / txt / md，长文档自动分块提炼';
}

function renderMaterials(){
  renderMatChips();
  const box = $('matCards');
  const list = MAT_FILTER === '*' ? MATS : MATS.filter(m => matCourse(m) === MAT_FILTER);
  if (!list.length){
    box.innerHTML = '<div class="empty" style="margin-top:14px">' +
      '<div class="eico"><svg viewBox="0 0 24 24"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/><path d="M9 13h6M9 17h4"/></svg></div>' +
      '<div class="et">' + (MAT_FILTER === '*' ? '还没有资料' : '这门课下还没有资料') + '</div>' +
      '<div class="es">把课件、讲义、通知拖到上面的框里，我会自动分块提炼重点和待办</div></div>';
    return;
  }
  box.innerHTML = list.map(m =>
    '<div class="card">' +
      '<h3><span>' + esc(m.title || '未命名') + '</span>' +
        '<span class="tag">' + (matCourse(m) ? esc(matCourse(m)) + ' · ' : '') +
          (m.points || 0) + ' 条重点</span></h3>' +
      '<div class="sub">' + esc(m.summary || '') + '</div>' +
      '<div class="acts">' +
        '<button class="lb" data-mview="' + m.id + '">查看重点</button>' +
        '<button class="lb" data-mmd="' + m.id + '">导出 Markdown</button>' +
        '<button class="lb danger" data-mdel="' + m.id + '">删除</button>' +
        '<span class="tag">' + esc(m.engine || '') + ' · ' + fmtDT(m.ts) + '</span>' +
      '</div>' +
      '<div id="det-' + m.id + '" style="display:none"></div>' +
    '</div>'
  ).join('');
}

function guessCourse(fileName){
  const n = String(fileName || '').toLowerCase();
  const hit = allCourses().find(c => n.includes(c.toLowerCase()));
  return hit || '';
}

async function uploadMaterial(file){
  let course = MAT_FILTER === '*' ? '' : MAT_FILTER;
  if (MAT_FILTER === '*'){
    const g = guessCourse(file.name);
    if (g){
      course = g;
      MAT_FILTER = g;
      toast('识别到课程《' + g + '》');
    }
  }
  const fd = new FormData();
  fd.append('file', file);
  if (course) fd.append('course', course);
  $('matCards').innerHTML = '<div style="color:var(--dim);font-size:13px;padding:10px 2px">正在解析并提炼重点，长文档和扫描版会慢一些…</div>';
  try{
    const r = await api('/api/material', {method:'POST', body: fd});
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || '解析失败');
    toast('已生成笔记：' + (j.points || []).length + ' 条重点');
  }catch(e){
    toast('失败：' + e.message);
  }
  await loadMaterials();
}

async function toggleMatDetail(id){
  const d = $('det-' + id);
  if (!d) return;
  if (d.style.display !== 'none'){ d.style.display = 'none'; return; }
  d.style.display = 'block';
  d.innerHTML = '<div style="color:var(--dim);font-size:12.5px">读取中…</div>';
  try{
    const r = await api('/api/material/' + id);
    const n = await r.json();
    let html = '';
    if (n.summary) html += '<div class="sub" style="margin-top:10px">' + esc(n.summary) + '</div>';
    if ((n.points || []).length)
      html += '<ul>' + n.points.map(p => '<li>' + esc(p) + '</li>').join('') + '</ul>';
    if ((n.keywords || []).length)
      html += '<div style="margin-top:9px;font-size:12px;color:var(--dim)">关键词：' +
              esc(n.keywords.join(' · ')) + '</div>';
    if ((n.todos || []).length)
      html += '<div style="margin-top:9px;font-size:12.5px">待办：<ul>' +
              n.todos.map(t => '<li>' + esc(t) + '</li>').join('') + '</ul></div>';
    d.innerHTML = html;
  }catch(e){
    d.innerHTML = '<div style="color:var(--red);font-size:12.5px">读取失败：' + esc(e.message) + '</div>';
  }
}

async function renameCourse(oldName){
  const v = prompt('课程改名（留空则取消）', oldName);
  if (v === null) return;
  const name = cleanCourse(v);
  if (name === oldName) return;
  if (name && allCourses().includes(name)){ toast('已经有同名课程'); return; }
  try{
    const r = await api('/api/course/rename', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({old: oldName, new: name})
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || '改名失败');
    COURSES = COURSES.map(c => c === oldName ? name : c).filter(Boolean);
    saveCourses();
    if (MAT_FILTER === oldName) MAT_FILTER = name || '*';
    toast(name ? '已改名为《' + name + '》' : '已取消归类，资料移到未分类');
  }catch(e){
    toast('改名失败：' + e.message);
  }
  loadMaterials();
}

function addCourse(){
  const v = prompt('新课程名字，例如：高等数学');
  if (v === null) return;
  const name = cleanCourse(v);
  if (!name){ toast('课程名不能为空'); return; }
  if (!COURSES.includes(name)){ COURSES.push(name); saveCourses(); }
  MAT_FILTER = name;
  renderMaterials();
  toast('已添加课程《' + name + '》，接下来上传的资料会归到这里');
}

$('matCourseAdd').addEventListener('click', addCourse);
$('matChips').addEventListener('click', e => {
  const x = e.target.closest('[data-cdel]');
  if (x){
    e.stopPropagation();
    renameCourse(x.dataset.cdel);
    return;
  }
  const c = e.target.closest('[data-course]');
  if (c){
    MAT_FILTER = c.dataset.course;
    renderMaterials();
  }
});
$('matChips').addEventListener('dblclick', e => {
  const c = e.target.closest('[data-course]');
  if (c && c.dataset.course && c.dataset.course !== '*') renameCourse(c.dataset.course);
});
$('matDrop').addEventListener('click', () => $('matFile').click());
$('matFile').addEventListener('change', e => {
  if (e.target.files[0]) uploadMaterial(e.target.files[0]);
  e.target.value = '';
});
['dragenter','dragover'].forEach(ev => $('matDrop').addEventListener(ev, e => {
  e.preventDefault(); $('matDrop').classList.add('hot');
}));
['dragleave','drop'].forEach(ev => $('matDrop').addEventListener(ev, e => {
  e.preventDefault(); $('matDrop').classList.remove('hot');
}));
$('matDrop').addEventListener('drop', e => {
  const f = e.dataTransfer.files[0];
  if (f) uploadMaterial(f);
});
$('matCards').addEventListener('click', async e => {
  const v = e.target.closest('[data-mview]');
  const m = e.target.closest('[data-mmd]');
  const d = e.target.closest('[data-mdel]');
  if (v) return toggleMatDetail(v.dataset.mview);
  if (m){
    const r = await api('/api/material/' + m.dataset.mmd + '/md');
    downloadMd('笔记_' + m.dataset.mmd + '.md', await r.text());
    return;
  }
  if (d){
    await api('/api/material/' + d.dataset.mdel, {method:'DELETE'});
    toast('已删除');
    loadMaterials();
  }
});

/* ---------- 课表 ---------- */
const DAY_NAME = ['', '周一', '周二', '周三', '周四', '周五', '周六', '周日'];
let SC = [];
let SC_EDIT = '';   // 正在编辑的课程 id，空串表示没有在编辑
const scKey = () => 'pk_schedule_' + (ME || 'guest');

function loadSchedule(){
  try{ SC = JSON.parse(localStorage.getItem(scKey()) || '[]'); }
  catch(e){ SC = []; }
}
function saveSchedule(){ localStorage.setItem(scKey(), JSON.stringify(SC)); }

function toMin(t){
  const p = String(t || '00:00').split(':');
  return (parseInt(p[0], 10) || 0) * 60 + (parseInt(p[1], 10) || 0);
}
function toHM(m){ return String(Math.floor(m / 60)).padStart(2,'0') + ':' + String(m % 60).padStart(2,'0'); }

function freeSlots(day){
  const DAY_START = 8 * 60, DAY_END = 22 * 60;
  const busy = SC.filter(c => +c.day === day)
                 .map(c => [toMin(c.start), toMin(c.end)])
                 .sort((a, b) => a[0] - b[0]);
  const gaps = [];
  let cur = DAY_START;
  busy.forEach(([s, e]) => {
    if (s - cur >= 60) gaps.push([cur, s]);
    cur = Math.max(cur, e);
  });
  if (DAY_END - cur >= 60) gaps.push([cur, DAY_END]);
  return gaps;
}

const escA = v => esc(v).replace(/"/g, '&quot;');

function scDayOptions(cur){
  return DAY_NAME.slice(1).map((n, i) =>
    '<option value="' + (i + 1) + '"' + (+cur === i + 1 ? ' selected' : '') + '>' + n + '</option>').join('');
}

function scEditRow(c){
  return '<div class="sc-course editing" data-row="' + c.id + '">' +
    '<div class="sc-edit">' +
      '<input class="ed-name" value="' + escA(c.name) + '" placeholder="课程名">' +
      '<select class="ed-day">' + scDayOptions(c.day) + '</select>' +
      '<input class="ed-start" type="time" value="' + escA(c.start) + '">' +
      '<input class="ed-end" type="time" value="' + escA(c.end) + '">' +
      '<input class="ed-place" value="' + escA(c.place || '') + '" placeholder="地点">' +
      '<button class="lb" data-scsave="' + c.id + '">保存</button>' +
      '<button class="lb" data-sccancel="1">取消</button>' +
    '</div>' +
  '</div>';
}

function renderSchedule(){
  const today = new Date().getDay() || 7;   // 1=周一 … 7=周日
  const slots = freeSlots(today);
  $('scFree').innerHTML =
    '<h4>今天（' + DAY_NAME[today] + '）的空闲时段</h4>' +
    (slots.length
      ? '<div class="slots">' + slots.map(([a, b]) =>
          '<span class="slot">' + toHM(a) + ' – ' + toHM(b) + '</span>').join('') + '</div>'
      : '<div class="slots"><span class="slot none">今天排满了，早点睡</span></div>');

  const box = $('scList');
  if (!SC.length){
    box.innerHTML = '<div class="empty">' +
      '<div class="eico"><svg viewBox="0 0 24 24"><rect x="3.5" y="5" width="17" height="15.5" rx="2.5"/><path d="M8 3v4M16 3v4M3.5 10h17"/></svg></div>' +
      '<div class="et">还没有课程</div>' +
      '<div class="es">可以用上面的表单手动添加，也可以传一张教务系统截图自动识别</div></div>';
    return;
  }
  let html = '';
  for (let d = 1; d <= 7; d++){
    const items = SC.filter(c => +c.day === d).sort((a, b) => toMin(a.start) - toMin(b.start));
    if (!items.length) continue;
    html += '<div class="sc-day"><h4>' + DAY_NAME[d] + '</h4>' +
      items.map(c => SC_EDIT === c.id ? scEditRow(c) :
        '<div class="sc-course"><b>' + esc(c.name) + '</b>' +
          '<span>' + esc(c.start) + '–' + esc(c.end) +
            (c.place ? ' · ' + esc(c.place) : '') + '　' +
            '<span class="sc-ops">' +
              '<button class="lb" data-scedit="' + c.id + '" style="padding:1px 8px">改</button>' +
              '<button class="lb danger" data-scdel="' + c.id + '" style="padding:1px 8px">删</button>' +
            '</span>' +
          '</span></div>'
      ).join('') + '</div>';
  }
  box.innerHTML = html;
}

$('scAdd').addEventListener('click', () => {
  const name = $('scName').value.trim();
  if (!name) return toast('先填课程名');
  const start = $('scStart').value || '08:00';
  const end = $('scEnd').value || '09:40';
  if (toMin(end) <= toMin(start)) return toast('下课时间要晚于上课时间');
  SC.push({
    id: Math.random().toString(36).slice(2, 8),
    name, day: +$('scDay').value, start, end, place: $('scPlace').value.trim()
  });
  saveSchedule();
  $('scName').value = ''; $('scPlace').value = '';
  renderSchedule();
  toast('已添加');
});
$('scList').addEventListener('click', e => {
  const del = e.target.closest('[data-scdel]');
  if (del){
    SC = SC.filter(c => c.id !== del.dataset.scdel);
    if (SC_EDIT === del.dataset.scdel) SC_EDIT = '';
    saveSchedule();
    renderSchedule();
    return;
  }
  const ed = e.target.closest('[data-scedit]');
  if (ed){ SC_EDIT = ed.dataset.scedit; renderSchedule(); return; }
  if (e.target.closest('[data-sccancel]')){ SC_EDIT = ''; renderSchedule(); return; }
  const sv = e.target.closest('[data-scsave]');
  if (sv) saveScEdit(sv.dataset.scsave);
});

function saveScEdit(id){
  const c = SC.find(x => x.id === id);
  const row = document.querySelector('.sc-course.editing');
  if (!c || !row) return;
  const name = row.querySelector('.ed-name').value.trim();
  const start = row.querySelector('.ed-start').value || c.start;
  const end = row.querySelector('.ed-end').value || c.end;
  if (!name) return toast('课程名不能为空');
  if (toMin(end) <= toMin(start)) return toast('下课时间要晚于上课时间');
  c.name = name;
  c.day = +row.querySelector('.ed-day').value;
  c.start = start;
  c.end = end;
  c.place = row.querySelector('.ed-place').value.trim();
  SC_EDIT = '';
  saveSchedule();
  renderSchedule();
  toast('已保存修改');
}
$('scList').addEventListener('keydown', e => {
  if (e.key !== 'Enter' || !e.target.closest('.sc-edit')) return;
  const row = e.target.closest('.sc-course');
  if (row) saveScEdit(row.dataset.row);
});

/* 课表截图识别 */
let OCR_ITEMS = [];

$('scOcrBtn').addEventListener('click', () => $('scOcrFile').click());
$('scOcrFile').addEventListener('change', e => {
  const f = e.target.files[0];
  e.target.value = '';
  if (f) ocrSchedule(f);
});

async function ocrSchedule(file){
  const box = $('scPreview');
  box.innerHTML = '<div style="color:var(--dim);font-size:12.5px;margin-bottom:10px">正在识别图片…（首次加载 OCR 模型会慢一点）</div>';
  const fd = new FormData();
  fd.append('file', file);
  try{
    const r = await api('/api/schedule/ocr', {method:'POST', body: fd});
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || '识别失败');
    if (!j.ok){
      box.innerHTML = '<div style="color:var(--amber);font-size:12.5px;margin-bottom:10px">' + esc(j.error || '没识别出课程') + '</div>';
      return;
    }
    OCR_ITEMS = j.items || [];
    box.innerHTML =
      '<div class="card" style="margin-bottom:12px">' +
        '<h3><span>识别到 ' + OCR_ITEMS.length + ' 门课</span>' +
          '<span class="tag">' + esc(j.engine) + '</span></h3>' +
        '<ul>' + OCR_ITEMS.map((c, i) =>
          '<li><label style="cursor:pointer">' +
            '<input type="checkbox" class="ocrCk" data-i="' + i + '" checked> ' +
            DAY_NAME[c.day] + ' ' + c.start + '–' + c.end + ' · ' + esc(c.name) +
            (c.place ? ' · ' + esc(c.place) : '') +
          '</label></li>').join('') +
        '</ul>' +
        '<div class="acts">' +
          '<button class="lb" id="ocrImport">导入勾选的课程</button>' +
          '<button class="lb" id="ocrCancel">取消</button>' +
        '</div>' +
        '<div style="font-size:11.5px;color:var(--dim2);margin-top:8px">识别可能有误，导入后可以在下面的课程列表里点「改」修正名称、星期、时间和地点。</div>' +
      '</div>';
  }catch(err){
    box.innerHTML = '<div style="color:var(--red);font-size:12.5px">识别失败：' + esc(err.message) + '</div>';
  }
}

$('scPreview').addEventListener('click', e => {
  if (e.target.id === 'ocrCancel'){ $('scPreview').innerHTML = ''; return; }
  if (e.target.id !== 'ocrImport') return;
  const picked = [...document.querySelectorAll('.ocrCk')]
    .filter(c => c.checked)
    .map(c => OCR_ITEMS[+c.dataset.i])
    .filter(Boolean);
  picked.forEach(c => SC.push({
    id: Math.random().toString(36).slice(2, 8),
    name: c.name, day: +c.day, start: c.start, end: c.end, place: c.place || ''
  }));
  saveSchedule();
  $('scPreview').innerHTML = '';
  renderSchedule();
  toast('已导入 ' + picked.length + ' 门课');
});

/* ---------- 错题本（复盘） ---------- */
function renderMistakes(){
  const box = $('mkList');
  if (!NOTES.length){
    box.innerHTML = '<div class="empty">' +
      '<div class="eico"><svg viewBox="0 0 24 24"><path d="M10.4 4.1 3 17a2 2 0 0 0 1.7 3h14.6a2 2 0 0 0 1.7-3L13.6 4.1a2 2 0 0 0-3.2 0Z"/><path d="M12 9v4"/><path d="M12 16.4h.01"/></svg></div>' +
      '<div class="et">错题本还是空的</div>' +
      '<div class="es">回「对话」上传一次提交包，检查没过的地方会自动收进来</div></div>';
    return;
  }
  box.innerHTML = NOTES.map(n =>
    '<div class="card">' +
      '<h3><span>' + esc(n.rule_id) + ' · ' + esc(n.title) + '</span>' +
        '<span class="tag">出现 ' + (n.count || 1) + ' 次</span></h3>' +
      (n.evidence ? '<div class="sub">位置：' + esc(n.evidence) + '</div>' : '') +
      (n.fix ? '<div class="sub">怎么改：' + esc(n.fix) + '</div>' : '') +
      '<div class="acts"><span class="tag">最近：' + esc(n.lastZip || '') + ' · ' +
        new Date(n.lastAt).toLocaleDateString() + '</span></div>' +
    '</div>'
  ).join('');
}

function mistakesMd(review){
  let md = review ? '# 错题复盘清单\n\n' : '# 错题本\n\n';
  NOTES.forEach((n, i) => {
    md += '## ' + (i + 1) + '. ' + n.rule_id + ' ' + (n.title || '') + '\n';
    md += '- 出现次数：' + (n.count || 1) + '\n';
    if (n.evidence) md += '- 上次位置：`' + n.evidence + '`\n';
    if (n.fix) md += '- 正确做法：' + n.fix + '\n';
    if (review){
      md += '- [ ] 这条为什么没过？\n';
      md += '- [ ] 下次怎么避免？\n';
      md += '- [ ] 自己复述一遍正确的做法：\n';
    }
    md += '\n';
  });
  return md;
}

$('mkReview').addEventListener('click', () => {
  if (!NOTES.length) return toast('还没有错题');
  downloadMd('错题复盘清单.md', mistakesMd(true));
  toast('复盘清单已下载');
});
$('mkExport').addEventListener('click', () => {
  if (!NOTES.length) return toast('还没有错题');
  downloadMd('错题本.md', mistakesMd(false));
  toast('已导出');
});
$('mkClear').addEventListener('click', () => {
  if (!NOTES.length) return toast('本来就是空的');
  if (!confirm('清空全部错题记录？不可恢复。')) return;
  NOTES = [];
  saveNotebook();
  renderMistakes();
  toast('已清空');
});

/* ---------- 启动 ---------- */
async function boot(){
  updateHead();
  loadTasks();
  loadNotebook();
  loadSchedule();
  renderTasks();
  try{
    await loadConvs();
  }catch(e){
    doLogout('');
    return;
  }
  renderSide();
  renderHome();
  showView('home');
}

// 未登录访客一律按学生展示：老师端要主动切换，避免上次登录的角色残留到落地页
if (!TOKEN){
  ROLE = 'student';
  localStorage.removeItem('pk_role');
}
applyRole();

if (!TOKEN){
  showLogin('');
} else {
  boot();
}
</script>
</body>
</html>
"""
