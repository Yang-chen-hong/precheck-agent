"""对话层测试：规则类问题必须走确定性检索，不受模型影响。"""
from __future__ import annotations

import pytest

from precheck.chat import answer, build_session


def _f(rid, sev, plain, violated=True, evidence="", fix="", check_type="deterministic"):
    return {
        "rule_id": rid, "severity": sev, "desc": plain, "status": "violated" if violated else "passed",
        "evidence": evidence, "check_type": check_type, "plain": plain, "fix": fix,
        "violated": violated,
    }


@pytest.fixture()
def session():
    findings = [
        _f("R02", "critical", "README 里写了“怎么运行”", evidence="README.md 中未找到关键词",
           fix="在 README 里加一节「## 运行方法」"),
        _f("R11", "critical", "代码没有语法错误", evidence="main.py:1: expected an indented block",
           fix="按提示的行号改"),
        _f("R03", "warning", "有依赖清单 requirements.txt", evidence="requirements.txt 存在但内容为空",
           fix="pip freeze > requirements.txt"),
        _f("R23", "suggestion", "代码里有一个明确的启动入口", evidence="无 __main__", fix="加 if __name__"),
        _f("R07", "warning", "报告写了「为什么做这个实验」", violated=False,
           check_type="semantic"),
    ]
    stats = {"total": 5, "passed": 1, "violated": 4, "critical": 2, "warning": 1,
             "suggestion": 1, "skipped": 0}
    return build_session(findings, stats, ran_llm=False, zip_name="case-02.zip")


def test_rule_question_returns_plain_and_fix(session):
    r = answer(session, "R02 是什么意思？")
    assert "README 里写了“怎么运行”" in r["text"]
    assert "怎么改" in r["text"]
    assert "README.md 中未找到关键词" in r["text"]
    assert r["source"] == "检索"


def test_rule_question_accepts_chinese_numbering(session):
    r = answer(session, "第 3 条是什么")
    assert "R03" in r["text"]


def test_passed_rule_says_no_need(session):
    r = answer(session, "R07 是干嘛的")
    assert "已经过了" in r["text"]


def test_priority_puts_critical_first(session):
    r = answer(session, "先改哪个？")
    lines = [x for x in r["text"].split("\n") if x.strip().startswith("1.")]
    assert lines and ("R02" in lines[0] or "R11" in lines[0])


def test_overview_lists_everything(session):
    r = answer(session, "有哪些规则？")
    assert "5 条" in r["text"]
    assert "必须改" in r["text"]


def test_verdict_blocks_submission(session):
    r = answer(session, "我能交了吗？")
    assert "不行" in r["text"]


def test_readme_template_has_code(session):
    r = answer(session, "README 怎么写？")
    assert r["code"] and "## 运行方法" in r["code"]


def test_requirements_template(session):
    r = answer(session, "requirements 不会写")
    assert r["code"] == "pip freeze > requirements.txt"


def test_unknown_question_falls_back_without_crashing(session, monkeypatch):
    monkeypatch.setenv("LLM_BACKEND", "mock")
    r = answer(session, "今天天气怎么样")
    assert r["source"] == "兜底"
    assert r["text"]


def test_empty_question_prompts(session):
    r = answer(session, "   ")
    assert r["chips"]
