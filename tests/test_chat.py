"""对话层测试：多包会话的记忆、切换与对比。"""
from __future__ import annotations

from precheck.chat import answer, build_session

STATS = {"total": 19, "violated": 1, "critical": 1, "warning": 0,
         "suggestion": 0, "passed": 18, "skipped": 0}


def _pkg(name: str, violations: list[tuple[str, str]]) -> dict:
    findings = [
        {"rule_id": rid, "severity": "critical", "desc": desc,
         "evidence": "证据", "violated": True}
        for rid, desc in violations
    ]
    findings.append({"rule_id": "R05", "severity": "critical", "desc": "有源码",
                     "evidence": "ok", "violated": False})
    return build_session(findings, STATS, False, zip_name=name)


def _two_packages() -> dict:
    old = _pkg("case-01_mild.zip", [("R01", "缺 README"), ("R03", "依赖为空")])
    new = _pkg("case-07_secret.zip", [("R12", "硬编码密钥")])
    return {**new, "packages": [old, new], "current": 1}


def test_按文件名切到旧包():
    r = answer(_two_packages(), "case-01_mild.zip 有什么问题")
    assert "case-01_mild.zip" in r["text"]
    assert "README" in r["text"]
    assert "密钥" not in r["text"]


def test_上一份解析为前一个包():
    r = answer(_two_packages(), "上一份有什么问题")
    assert "case-01_mild.zip" in r["text"]
    assert "R01" in r["text"]


def test_问不存在的包如实说():
    r = answer(_two_packages(), "case-99.zip 呢")
    assert "没有" in r["text"]
    assert "case-01_mild.zip" in r["text"]
    assert "case-07_secret.zip" in r["text"]


def test_两份对比():
    r = answer(_two_packages(), "这两份哪份问题少")
    text = r["text"]
    assert "case-01_mild.zip" in text and "case-07_secret.zip" in text
    assert "未通过 2 条" in text   # case-01
    assert "未通过 1 条" in text   # case-07
    assert "问题最少的是 case-07_secret.zip" in text


def test_事实只包含目标包的违规():
    """回归：_facts 里遍历包历史时不能覆盖 bad，否则条目会串成另一份包。"""
    from precheck.chat import _facts

    s = _two_packages()
    old = s["packages"][0]
    target = {**s, **{k: old.get(k) for k in
                      ("findings", "stats", "ran_llm", "zip_name", "route_note")}}
    text = _facts(target)
    assert "R01" in text
    assert "R12" not in text
