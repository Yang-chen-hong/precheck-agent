"""命令行入口：precheck check / trace / version。

一个入口原则：CLI 只负责"组装内核 + 读 trace 渲染"，
所有判断逻辑都在 kernel/loop.py 里 —— Day 8 的 HTTP API 和 Web 复用同一套组装。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from . import __version__
from . import __version__
from .config import load_settings
from .kernel.budget import Budget
from .kernel.loop import AgentLoop
from .llm.base import Step, ToolCall
from .llm.client import MockProvider, build_provider
from .tools.base import LocalToolbox
from .tools.mcp_box import MCPToolbox
from .trace.recorder import TraceRecorder

app = typer.Typer(add_completion=False, help="Precheck Agent · 课程设计提交包预检")
console = Console()

TASK_TEMPLATE = """请检查提交包 {zip_path} 是否符合课程设计的交付要求。

注意：unpack_submission 的 zip_path 参数必须是上面这个完整路径，不要只写文件名。

可用工具：unpack_submission（先解包）、list_files（看目录结构）、read_text（读 README / 源码）、
search_text（搜关键词）、check_python_syntax（语法检查）、read_docx_headings（docx 标题结构）、
check_filename_rules（报告文件名学号）、check_requirements（依赖清单）。

要求：
1. 先解包（用上面的完整路径），看清目录结构里有什么、缺什么；
2. 用 list_files 和 search_text 找到 README 和报告 .docx；
3. 用 check_python_syntax 检查所有 .py；
4. 用 read_docx_headings 看报告章节是否齐全；
5. 用 check_filename_rules / check_requirements 跑两个快速检查；
6. 最后分条给出结论：发现的问题 / 依据（引用观察原文）/ 严重度。
"""


TASK_GOAL = """请检查提交包 {zip_path} 是否符合课程设计的交付要求。

可用工具（你自己判断该用哪些、按什么顺序）：
unpack_submission / list_files / read_text / search_text /
check_python_syntax / read_docx_headings / check_filename_rules / check_requirements

唯一硬约束：其他工具都依赖解包结果，所以第一步必须先解包；
zip_path 用下面这个完整路径，不要只写文件名。
{zip_path}

判定标准（只依据工具返回的事实，不要猜）：
- 包里有 README 且写了怎么运行、有依赖清单、有源码、有实验报告；
- 报告要有目的/原理/实现/结果这类章节，报告文件名要能看出是谁的（学号）；
- 代码不能有语法错误。

最后分条给结论：问题 / 依据（引用观察原文）/ 建议怎么修。
"""


def _mock_script(zip_path: Path) -> list[Step]:
    """--mock 的固定脚本：不联网，只为验证内核通路。"""
    return [
        Step(thought="先解包看目录结构。", tool_calls=[ToolCall("unpack_submission", {"zip_path": str(zip_path)})]),
        Step(thought="再看代码有没有语法错误。", tool_calls=[ToolCall("check_python_syntax", {})]),
        Step(thought="信息够了，给结论。", final="（离线 mock）已完成解包与语法检查，结论见上方观察。"),
    ]


def _render_trace(trace_path: Path) -> None:
    events = TraceRecorder.read(trace_path)
    table = Table(title=f"trace · {trace_path.name}", show_lines=True)
    table.add_column("#", justify="right", width=3)
    table.add_column("phase", width=12)
    table.add_column("内容")

    for i, ev in enumerate(events, 1):
        phase = ev.get("phase", "?")
        if phase == "thought":
            body = ev.get("thought", "")
        elif phase == "action":
            body = f"{ev.get('name')}({ev.get('args')}) → {ev.get('status')}"
        elif phase == "observation":
            body = str(ev.get("text", ""))[:400]
        elif phase == "task":
            body = str(ev.get("task", ""))[:200]
        elif phase == "final":
            body = f"[{ev.get('status')}] {str(ev.get('answer', ''))[:400]}"
        else:
            body = str(ev)
        style = {"thought": "cyan", "action": "yellow", "observation": "green", "final": "magenta"}.get(phase)
        table.add_row(str(i), phase, body, style=style)

    console.print(table)


def _write_report(trace_path: Path, report_path: Path, task: str) -> None:
    events = TraceRecorder.read(trace_path)
    final = next((e for e in events if e.get("phase") == "final"), {})
    lines = [
        "# 预检报告（Day 2 骨架版）",
        "",
        f"- trace_id：`{trace_path.stem}`",
        f"- 状态：**{final.get('status', '?')}**",
        f"- 步数：{final.get('steps', '?')}　token：{final.get('tokens', '?')}",
        "",
        "## 任务",
        "",
        "```text",
        task.strip(),
        "```",
        "",
        "## 结论",
        "",
        str(final.get("answer", "（没有结论）")),
        "",
        "## 执行时间线",
        "",
        "| # | phase | 内容 |",
        "|---|---|---|",
    ]
    for i, ev in enumerate(events, 1):
        phase = ev.get("phase", "?")
        if phase == "thought":
            body = ev.get("thought", "")
        elif phase == "action":
            body = f"{ev.get('name')}({ev.get('args')}) → {ev.get('status')}"
        elif phase == "observation":
            body = str(ev.get("text", ""))
        elif phase == "final":
            body = f"{ev.get('status')}：{ev.get('answer', '')}"
        else:
            body = str(ev.get("task", ""))[:100]
        lines.append(f"| {i} | {phase} | {body.replace('|', '/')[:300]} |")

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@app.command()
def check(
    zip_path: Path = typer.Argument(..., help="提交包 zip 路径"),
    mock: bool = typer.Option(False, "--mock", help="离线自检：用固定脚本代替真实模型"),
    backend: Optional[str] = typer.Option(None, "--backend", help="deepseek / qwen / ollama / mock"),
    transport: str = typer.Option("local", "--transport", help="工具层：local（直接函数）/ mcp（stdio MCP Server）"),
    max_steps: int = typer.Option(12, "--max-steps", help="最大步数预算"),
    report: Optional[Path] = typer.Option(None, "--report", help="把报告写到指定 markdown 路径"),
    guidance: str = typer.Option("full", "--guidance", help="prompt 策略：full=步骤清单 / goal=只给目标（E5 消融用）"),
) -> None:
    """对一个提交包跑一次预检。"""
    if not zip_path.exists():
        console.print(f"[red]找不到文件：{zip_path}[/red]")
        raise typer.Exit(code=2)

    if transport == "local":
        toolbox = LocalToolbox()
        transport_label = "LocalToolbox"
    elif transport == "mcp":
        toolbox = MCPToolbox(cwd=Path.cwd())
        transport_label = "MCPToolbox (stdio)"
    else:
        console.print(f"[red]未知 transport：{transport}，可选 local / mcp[/red]")
        raise typer.Exit(code=2)

    console.print(f"[dim]工具层：{transport_label}（{len(toolbox.list_tools())} 个工具）[/dim]")

    if guidance not in {"full", "goal"}:
        console.print(f"[red]未知 guidance：{guidance}，可选 full / goal[/red]")
        raise typer.Exit(code=2)
    template = TASK_GOAL if guidance == "goal" else TASK_TEMPLATE
    task = template.format(zip_path=str(zip_path))
    try:
        if mock or backend == "mock":
            provider = MockProvider(_mock_script(zip_path))
        else:
            provider = build_provider(load_settings(backend))

        loop = AgentLoop(provider, toolbox, recorder=TraceRecorder(), budget=Budget(max_steps=max_steps))
        result = loop.run(task)
    finally:
        toolbox.close()

    _render_trace(result.trace_path)
    console.print(
        Panel(
            result.answer,
            title=f"结论 · {result.status} · {result.steps} 步 · {result.tokens} tokens",
            border_style="green" if result.ok else "red",
        )
    )
    console.print(f"[dim]trace 已落盘：{result.trace_path}[/dim]")

    if report:
        _write_report(result.trace_path, report, task)
        console.print(f"[dim]报告已写入：{report}[/dim]")

    if not result.ok:
        raise typer.Exit(code=1)


@app.command()
def scan(
    zip_path: Path = typer.Argument(..., help="提交包 zip 路径"),
    report: Optional[Path] = typer.Option(None, "--report", help="把 markdown 报告写到指定路径"),
    show_passed: bool = typer.Option(False, "--all", help="连通过的规则一起打印"),
) -> None:
    """只跑确定性规则层（不调用 LLM，秒出结果）。"""
    from .report import write_report
    from .rules.engine import RuleEngine, open_submission, summarize

    if not zip_path.exists():
        console.print(f"[red]找不到文件：{zip_path}[/red]")
        raise typer.Exit(code=2)

    engine = RuleEngine()
    with open_submission(zip_path) as (root, meta):
        findings = engine.run(root)
    stats = summarize(findings)

    table = Table(title=f"确定性规则 · {zip_path.name}", show_lines=False)
    table.add_column("规则", width=5)
    table.add_column("严重度", width=10)
    table.add_column("判定", width=6)
    table.add_column("说明")
    table.add_column("依据", overflow="fold")

    style = {"critical": "red", "warning": "yellow", "suggestion": "blue"}
    label = {"violated": "未通过", "passed": "通过", "skipped": "跳过"}
    for f in findings:
        if f.status != "violated" and not show_passed:
            continue
        table.add_row(
            f.rule_id, f.severity, label.get(f.status, f.status), f.desc, f.evidence[:100],
            style=style.get(f.severity) if f.violated else "dim",
        )
    console.print(table)

    console.print(
        f"[bold]汇总[/bold]：{stats['total']} 条规则 → "
        f"[green]通过 {stats['passed']}[/green]　"
        f"[red]未通过 {stats['violated']}[/red]（致命 {stats['critical']}／警告 {stats['warning']}／建议 {stats['suggestion']}）　"
        f"[dim]跳过 {stats['skipped']}[/dim]"
    )
    if engine.semantic_rules:
        console.print(f"[dim]另有 {len(engine.semantic_rules)} 条语义规则需 LLM 判定（用 precheck check 跑）[/dim]")

    if report:
        write_report(findings, meta, report, zip_name=zip_path.name,
                     semantic_total=len(engine.semantic_rules))
        console.print(f"[dim]报告已写入：{report}[/dim]")

    if stats["critical"] > 0:
        raise typer.Exit(code=1)


@app.command()
def trace(path: Path = typer.Argument(..., help="trace jsonl 路径")) -> None:
    """回放一份 trace（答辩演示用）。"""
    if not path.exists():
        console.print(f"[red]找不到 trace：{path}[/red]")
        raise typer.Exit(code=2)
    _render_trace(path)


@app.command()
def version() -> None:
    """打印版本。"""
    console.print(f"precheck-agent {__version__}（Day 4：规则引擎 23 条 + 报告生成）")


if __name__ == "__main__":
    app()
