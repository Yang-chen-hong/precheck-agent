"""原文快照与定位。

核心不是"接口 200"，而是两条底线：
1. 定位到的偏移必须真的指向证据那句话（quote 与原文逐字相等）；
2. 找不到就**不给** span —— 宁可空着，也不指向无关内容。
"""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from precheck import source_store
from precheck.api import app
from precheck.source_store import locate_doc_hints, locate_spans

CASES = Path(__file__).parent.parent / "bench" / "cases"
client = TestClient(app)


# ---------- 定位算法 ----------


def test_exact_quote_points_at_the_sentence():
    text = "一、实验目的\n验证排序算法在 1e6 数据下的性能。\n二、结论\n略。"
    docs = [{"name": "报告.docx", "text": text}]
    spans = locate_spans(docs, [{"rule_id": "R07", "evidence": "验证排序算法在 1e6 数据下的性能。"}])
    span = spans["R07"]
    assert span["doc"] == 0
    assert text[span["start"]:span["end"]] == "验证排序算法在 1e6 数据下的性能。"


def test_match_ignores_whitespace_difference():
    text = "运行方法：\n\n    先安装依赖，再执行 main.py。"
    docs = [{"name": "README.md", "text": text}]
    spans = locate_spans(docs, [{"rule_id": "R02", "evidence": "运行方法： 先安装依赖，再执行 main.py。"}])
    assert "运行方法" in spans["R02"]["quote"]
    assert "main.py" in spans["R02"]["quote"]


def test_quoted_segment_inside_evidence_is_matched():
    text = "第三章 实验结果\n准确率达到 92.4%。"
    docs = [{"name": "报告.docx", "text": text}]
    spans = locate_spans(docs, [{"rule_id": "R10", "evidence": "报告中有「准确率达到 92.4%」的说法"}])
    assert spans["R10"]["quote"] == "准确率达到 92.4%"


def test_missing_evidence_gives_no_span_instead_of_guessing():
    docs = [{"name": "报告.docx", "text": "完全无关的一段正文。"}]
    spans = locate_spans(docs, [{"rule_id": "R07", "evidence": "实验目的：验证排序算法的性能。"}])
    assert spans == {}


def test_too_short_evidence_is_refused():
    docs = [{"name": "a.txt", "text": "结论：很好"}]
    assert locate_spans(docs, [{"rule_id": "R07", "evidence": "结论"}]) == {}


def test_file_line_evidence_jumps_to_that_line():
    text = "import os\n\nAPI_KEY = 'sk-abcdefghijklmnop'\n"
    docs = [{"name": "src/config.py", "text": text}]
    spans = locate_spans(docs, [{"rule_id": "R12", "evidence": "疑似密钥：config.py:3: API_***"}])
    span = spans["R12"]
    assert span["doc"] == 0
    assert text[span["start"]:span["end"]] == "API_KEY = 'sk-abcdefghijklmnop'"


def test_file_line_beyond_end_is_ignored():
    docs = [{"name": "config.py", "text": "a = 1\n"}]
    assert locate_spans(docs, [{"rule_id": "R12", "evidence": "密钥：config.py:99"}]) == {}


def test_doc_hint_matches_chinese_filename():
    docs = [{"name": "report/实验报告.docx", "text": "x"}, {"name": "README.md", "text": "y"}]
    hints = locate_doc_hints(docs, [{"rule_id": "R06", "evidence": "文件名/目录不含学号：实验报告.docx"}])
    assert hints["R06"] == 0


# ---------- 落盘与读回 ----------


def test_save_and_load_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(source_store, "SOURCE_DIR", tmp_path / "source")
    source_store.save_sources(
        "abc12345",
        [{"name": "a.txt", "text": "hello world"}],
        spans={"R01": {"doc": 0, "start": 0, "end": 5, "quote": "hello"}},
        hints={"R02": 0},
    )
    data = source_store.load_sources("abc12345")
    assert data["documents"][0]["text"] == "hello world"
    assert data["spans"]["R01"]["quote"] == "hello"
    assert data["hints"]["R02"] == 0


def test_load_missing_source_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(source_store, "SOURCE_DIR", tmp_path / "nope")
    assert source_store.load_sources("deadbeef") == {"documents": [], "spans": {}, "hints": {}}


# ---------- HTTP 接口 ----------


def _auth() -> str:
    name = "s_" + uuid.uuid4().hex[:8]
    r = client.post("/api/register", json={"username": name, "password": "test123456"})
    assert r.status_code == 200, r.text
    return "Bearer " + r.json()["token"]


@pytest.fixture(autouse=True)
def _clear_rate_hits():
    from precheck import api as api_module

    api_module._RATE_HITS.clear()
    yield
    api_module._RATE_HITS.clear()


def _check(auth: str, case: str = "case-02_medium.zip") -> dict:
    r = client.post(
        "/api/check",
        files={"file": ("submission.zip", (CASES / case).read_bytes(), "application/zip")},
        data={"route": "fast", "deep": "false"},
        headers={"Authorization": auth},
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_check_saves_sources_and_window_contains_quote():
    auth = _auth()
    rid = _check(auth)["report_id"]

    r = client.get(f"/api/report/{rid}/source", headers={"Authorization": auth})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["documents"], "检查完应该存下原文快照"
    # 目录只给元信息，不把全文塞进列表接口
    assert all("text" not in d for d in body["documents"])

    if body["spans"]:
        rule_id, span = next(iter(body["spans"].items()))
        w = client.get(
            f"/api/report/{rid}/source/{span['doc']}",
            params={"start": span["start"], "end": span["end"]},
            headers={"Authorization": auth},
        )
        assert w.status_code == 200, w.text
        win = w.json()
        assert span["quote"] in win["text"]
        assert win["quote"] == span["quote"]


def test_source_requires_login():
    rid = _check(_auth())["report_id"]
    assert client.get(f"/api/report/{rid}/source").status_code == 401


def test_other_user_cannot_read_source():
    owner = _auth()
    rid = _check(owner)["report_id"]
    other = _auth()
    assert client.get(f"/api/report/{rid}/source", headers={"Authorization": other}).status_code == 404
    assert client.get(
        f"/api/report/{rid}/source/0", headers={"Authorization": other}
    ).status_code == 404


def test_bad_index_and_missing_report():
    auth = _auth()
    rid = _check(auth)["report_id"]
    assert client.get(
        f"/api/report/{rid}/source/999", headers={"Authorization": auth}
    ).status_code == 404
    assert client.get(
        "/api/report/ffffffffffff/source", headers={"Authorization": auth}
    ).status_code == 404
