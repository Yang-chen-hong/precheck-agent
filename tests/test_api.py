"""HTTP API 测试。

重点不是"接口能返回 200"，而是**三个入口结论必须一致**：
API 返回的违规集合 == pipeline.scan_zip 的违规集合。
"""
from pathlib import Path
import uuid

import pytest
from fastapi.testclient import TestClient

from precheck.api import app
from precheck.pipeline import scan_zip

client = TestClient(app)
CASES = Path(__file__).parent.parent / "bench" / "cases"


def _register() -> dict:
    """每次测试运行注册一个临时账号，拿到 Bearer token。"""
    name = "t_" + uuid.uuid4().hex[:8]
    r = client.post("/api/register", json={"username": name, "password": "test123456"})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


AUTH = _register()


def _post(zip_bytes: bytes, route: str = "fast", deep: str = "false"):
    return client.post(
        "/api/check",
        files={"file": ("submission.zip", zip_bytes, "application/zip")},
        data={"route": route, "deep": deep},
        headers=AUTH,
    )


def test_healthz():
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_index_page():
    r = client.get("/")
    assert r.status_code == 200
    assert "学生工作台" in r.text


def test_healthy_has_no_violation():
    r = _post((CASES / "healthy_submission.zip").read_bytes())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stats"]["violated"] == 0
    assert body["ran_llm"] is False


def test_bad_package_reports_violations():
    body = _post((CASES / "case-02_medium.zip").read_bytes()).json()
    assert body["stats"]["violated"] > 0
    violated = {f["rule_id"] for f in body["findings"] if f["violated"]}
    assert "R11" in violated


def test_api_matches_pipeline():
    """最关键的一条：API 与 CLI/流水线结论必须完全一致。"""
    data = (CASES / "case-03_severe.zip").read_bytes()
    body = _post(data).json()
    findings, _meta = scan_zip(CASES / "case-03_severe.zip")
    api_violated = {f["rule_id"] for f in body["findings"] if f["violated"]}
    core_violated = {f.rule_id for f in findings if f.violated}
    assert api_violated == core_violated


def test_report_roundtrip():
    body = _post((CASES / "case-01_mild.zip").read_bytes()).json()
    r = client.get(body["report_url"], headers=AUTH)
    assert r.status_code == 200
    assert "提交包预检报告" in r.text
    assert "R01" in r.text


def test_report_requires_login_and_ownership():
    """报告下载：未登录 401；别人拿到 ID 也读不到（404），不能靠猜 ID 越权。"""
    body = _post((CASES / "case-01_mild.zip").read_bytes()).json()
    url = body["report_url"]

    assert client.get(url).status_code == 401

    other = _register()
    assert client.get(url, headers=other).status_code == 404
    assert client.get(url, headers=AUTH).status_code == 200


def test_report_id_traversal_rejected():
    """ID 只接受 hex，防止 ../ 之类的路径穿越。"""
    for bad in ["..%2Fusers%2Fsecret", "abc/../../etc/passwd", "deadbeefdead"]:
        assert client.get("/api/report/" + bad, headers=AUTH).status_code in {404, 405}


def test_reject_non_zip_suffix():
    r = client.post(
        "/api/check",
        files={"file": ("a.txt", b"x", "text/plain")},
        data={"route": "fast"},
        headers=AUTH,
    )
    assert r.status_code == 400


def test_reject_broken_zip():
    r = _post(b"this is not a zip")
    assert r.status_code == 400
    assert "解包" in r.json()["detail"] or "扫描" in r.json()["detail"]


def test_reject_unknown_route():
    r = _post((CASES / "healthy_submission.zip").read_bytes(), route="nope")
    assert r.status_code == 400


def test_report_404():
    assert client.get("/api/report/deadbeefdead").status_code == 401
    assert client.get("/api/report/deadbeefdead", headers=AUTH).status_code == 404


def test_delete_session():
    """删历史：自己删得掉，删完列表里没有，重复删 404，别人的删不到。"""
    body = _post((CASES / "healthy_submission.zip").read_bytes()).json()
    sid = body["thread_id"]

    listed = {s["session_id"] for s in client.get("/api/sessions", headers=AUTH).json()}
    assert sid in listed

    assert client.delete("/api/session/" + sid, headers=AUTH).status_code == 200

    listed = {s["session_id"] for s in client.get("/api/sessions", headers=AUTH).json()}
    assert sid not in listed
    assert client.get("/api/session/" + sid + "/messages", headers=AUTH).status_code == 404

    # 重复删：已经不在了
    assert client.delete("/api/session/" + sid, headers=AUTH).status_code == 404

    # 别人的账号：删不到
    other = _register()
    mine = _post((CASES / "healthy_submission.zip").read_bytes()).json()["thread_id"]
    assert client.delete("/api/session/" + mine, headers=other).status_code == 404
    listed = {s["session_id"] for s in client.get("/api/sessions", headers=AUTH).json()}
    assert mine in listed


def _zip(files: dict[str, str]) -> bytes:
    """在内存里拼一个最小 zip，避免依赖 bench/cases 里的生成物。"""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def test_recheck_delta():
    """同一对话里再传一次：第一次没有 delta，第二次给出修好了哪几条，并随消息落盘。"""
    bad = _zip({"main.py": "print(1)\n"})
    first = _post(bad).json()
    assert first["delta"] is None
    tid = first["thread_id"]

    # 补上 README 再传，R01 应出现在“已修好”里
    better = _zip({"main.py": "print(1)\n", "README.md": "# 作业\n\n运行方式：python main.py\n"})
    r = client.post(
        "/api/check",
        files={"file": ("submission.zip", better, "application/zip")},
        data={"route": "fast", "deep": "false", "thread_id": tid},
        headers=AUTH,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    delta = body["delta"]
    assert delta["prev_violated"] == first["stats"]["violated"]
    assert delta["now_violated"] == body["stats"]["violated"]
    fixed = {x["rule_id"] for x in delta["fixed"]}
    assert "R01" in fixed
    assert all(x["title"] for x in delta["fixed"])

    # 历史消息里也应带着这次对比，刷新后还能看到
    msgs = client.get("/api/session/" + tid + "/messages", headers=AUTH).json()["messages"]
    results = [m for m in msgs if m["role"] == "result"]
    assert results[-1]["data"]["delta"]["prev_violated"] == delta["prev_violated"]
    assert results[-1]["data"]["zip"] == "submission.zip"


def test_session_not_readable_across_users():
    """会话归属：B 拿 A 的 session_id 不能读到 A 的会话（缓存不能当越权旁路）。"""
    a, b = _register(), _register()
    r = client.post(
        "/api/check",
        files={"file": ("submission.zip", (CASES / "case-02_medium.zip").read_bytes(), "application/zip")},
        data={"route": "fast", "deep": "false"},
        headers=a,
    )
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]

    # A 自己可以继续追问
    assert client.post("/api/chat", json={"session_id": sid, "question": "这份报告怎么说"}, headers=a).status_code == 200

    # B 用同一个 sid 走流式追问：应该 404，而不是拿到 A 的会话
    rb = client.post("/api/chat/stream", json={"session_id": sid, "question": "读一下"}, headers=b)
    assert rb.status_code == 404

    # B 也查不到 A 的会话消息
    assert client.get(f"/api/session/{sid}/messages", headers=b).status_code == 404


def test_teacher_api_requires_login():
    """教师端接口必须登录：未带 token 一律 401。"""
    assert client.get("/api/teacher/projects").status_code == 401
    assert client.post("/api/teacher/projects", data={"requirement_text": "x", "checks": "completeness"}).status_code == 401


def test_login_lockout_after_repeated_failures():
    """连续输错 5 次后锁定，即使密码正确也先拒绝。"""
    name = "lock_" + uuid.uuid4().hex[:6]
    client.post("/api/register", json={"username": name, "password": "test123456"})
    for _ in range(5):
        r = client.post("/api/login", json={"username": name, "password": "wrongpass"})
        assert r.status_code == 401, r.text
    r = client.post("/api/login", json={"username": name, "password": "test123456"})
    assert r.status_code == 429, r.text


def test_teacher_batch_requires_login():
    """旧批量接口会跑全班判定，必须登录。"""
    r = client.post(
        "/api/teacher/batch",
        data={"requirement_text": "要求", "answer_key": ""},
        files=[("submissions", ("a.md", b"# hi", "text/markdown"))],
    )
    assert r.status_code == 401


def test_assignment_upload_requires_login_but_demo_is_open():
    """作业检查：上传自己的稿件要登录；匿名只放行内置示例（示例这里不打模型，只验门禁）。"""
    r = client.post(
        "/api/assignment/check",
        data={"with_learning": "false"},
        files={
            "requirement": ("r.md", b"# \xe8\xa6\x81\xe6\xb1\x82", "text/markdown"),
            "submission": ("s.md", b"# \xe7\xa8\xbf\xe4\xbb\xb6", "text/markdown"),
        },
    )
    assert r.status_code == 401
    assert "登录" in r.json()["error"]


def test_assignment_session_requires_login():
    r = client.post("/api/assignment/session", data={"case_id": ""})
    assert r.status_code == 401


def test_llm_test_requires_login():
    assert client.post("/api/llm/test").status_code == 401

