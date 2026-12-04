"""内核行为测试：验证 T-A-O 的三个终止条件与"错误即观察"这条原则。

这些测试不联网、不花钱，跑的是内核本身 —— 答辩被问"你怎么保证循环不会死"
可以直接打开这个文件讲。
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from precheck.cli import app
from precheck.kernel.budget import Budget
from precheck.kernel.loop import AgentLoop
from precheck.llm.base import Step, ToolCall
from precheck.llm.client import MockProvider
from precheck.tools.base import LocalToolbox
from precheck.trace.recorder import TraceRecorder


@pytest.fixture()
def recorder(tmp_path: Path) -> TraceRecorder:
    return TraceRecorder(trace_id="t", out_dir=tmp_path / "traces")


def make_zip(tmp_path: Path, files: dict[str, str], name: str = "submission.zip") -> Path:
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        for filename, content in files.items():
            zf.writestr(filename, content)
    return path


def run(script: list[Step], recorder: TraceRecorder, **kwargs) -> "object":
    toolbox = LocalToolbox()
    try:
        loop = AgentLoop(MockProvider(script), toolbox, recorder=recorder, **kwargs)
        return loop.run("检查提交包")
    finally:
        toolbox.close()


# ---------- 终止条件 ----------

def test_模型给结论即终止(recorder: TraceRecorder) -> None:
    result = run([Step(thought="想清楚了", final="结论 A")], recorder)
    assert result.status == "ok"
    assert result.answer == "结论 A"
    assert result.steps == 1


def test_预算耗尽即终止(recorder: TraceRecorder) -> None:
    script = [Step(thought="一直查", tool_calls=[ToolCall("check_python_syntax", {})])] * 5
    result = run(script, recorder, budget=Budget(max_steps=1))
    assert result.status == "budget"
    assert "预算耗尽" in result.answer


def test_连续重复动作判定无进展(recorder: TraceRecorder) -> None:
    script = [Step(thought="再查一次", tool_calls=[ToolCall("check_python_syntax", {})])] * 5
    result = run(script, recorder)
    assert result.status == "stalled"
    assert "无进展" in result.answer


# ---------- 错误处理 ----------

def test_工具报错变成观察而不是崩溃(tmp_path: Path, recorder: TraceRecorder) -> None:
    script = [
        Step(thought="读一个不存在的文件", tool_calls=[ToolCall("read_text", {"rel_path": "nope.txt"})]),
        Step(thought="放弃这条路，给结论", final="完成"),
    ]
    result = run(script, recorder)
    events = TraceRecorder.read(result.trace_path)
    observations = [e["text"] for e in events if e["phase"] == "observation"]
    assert "FileNotFoundError" in observations[0]
    assert result.status == "ok"


def test_幻觉工具名会把可用工具回灌(recorder: TraceRecorder) -> None:
    script = [
        Step(thought="调用一个不存在的工具", tool_calls=[ToolCall("delete_everything", {})]),
        Step(thought="换正确的工具", final="完成"),
    ]
    result = run(script, recorder)
    events = TraceRecorder.read(result.trace_path)
    observation = next(e["text"] for e in events if e["phase"] == "observation")
    assert "不存在" in observation
    assert "unpack_submission" in observation


def test_危险操作被拒绝时不执行(recorder: TraceRecorder) -> None:
    from precheck.llm.base import ToolSpec

    class FakeToolbox(LocalToolbox):
        SPECS = [
            ToolSpec(
                name="apply_fix",
                description="改文件",
                parameters={"type": "object", "properties": {}},
                dangerous=True,
            )
        ]

    toolbox = FakeToolbox()
    try:
        loop = AgentLoop(
            MockProvider([Step(thought="改吧", tool_calls=[ToolCall("apply_fix", {})]), Step(final="结束")]),
            toolbox,
            recorder=recorder,
            approve=lambda call: False,
        )
        result = loop.run("修一下")
    finally:
        toolbox.close()

    events = TraceRecorder.read(result.trace_path)
    observation = next(e["text"] for e in events if e["phase"] == "observation")
    assert "审批" in observation


# ---------- trace ----------

def test_trace_按顺序落盘(recorder: TraceRecorder) -> None:
    result = run([Step(thought="直接给结论", final="OK")], recorder)
    phases = [e["phase"] for e in TraceRecorder.read(result.trace_path)]
    assert phases == ["task", "thought", "final"]


# ---------- CLI 端到端 ----------

def test_cli_mock_跑通并写报告(tmp_path: Path) -> None:
    submission = make_zip(tmp_path, {"src/main.py": "print('hi')\n", "README.md": "# x\n"})
    report = tmp_path / "report.md"
    result = CliRunner().invoke(app, ["check", str(submission), "--mock", "--report", str(report)])

    assert result.exit_code == 0, result.stdout
    assert report.exists()
    assert "预检报告" in report.read_text(encoding="utf-8")
