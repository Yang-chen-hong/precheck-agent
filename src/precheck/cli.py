"""命令行入口：precheck check / trace / version。

一个入口原则：CLI 只负责"组装内核 + 读 trace 渲染"，
所有判断逻辑都在 kernel/loop.py 里 —— Day 8 的 HTTP API 和 Web 复用同一套组装。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import json
import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from . import __version__
from .config import load_settings
from .router import decide
from .kernel.budget import Budget
from .kernel.loop import AgentLoop
from .llm.base import Step, ToolCall
from .llm.client import MockProvider, build_provider
from .multi import Orchestrator
from .report import write_report
from .rules.engine import Finding, RuleEngine, SubmissionMeta, open_submission
from .tools.base import LocalToolbox
from .tools.mcp_box import MCPToolbox
from .trace.recorder import TraceRecorder

app = typer.Typer(add_completion=False, help="Precheck Agent · 课程设计提交包预检")
console = Console()

TASK_TEMPLATE = """请检查提交包 {zip_path} 是否符合课程设计的交付要求。

第 0 步（必做）：解包时 zip_path 必须用下面这个完整路径，不要只写文件名。
{zip_path}

工作流程：
1. 先调用 unpack_submission 解包；
2. 立刻调用 run_deterministic_rules —— 19 条确定性规则由它一次判完，
   这些结论已经可信，**不要自己再数文件、再查语法**；
3. 只针对它列出的语义规则（R07–R10）取证：用 read_docx_headings 看报告标题结构，
   必要时用 read_text / search_text 辅助；
4. 每条语义规则判定后，调用 record_semantic_verdict 登记（verdict=pass/fail，附依据与置信度）；
5. 最终结论只写：语义层你判定的问题 + 确定性层的关键致命项，不要逐条复述规则表。
"""


TASK_FOLLOWUP = """上一次检查只登记了部分语义判定，还缺：{missing}。

请**只针对这些规则**补做判定：读取报告的标题结构（必要时读一点正文），
逐条调用 record_semantic_verdict 登记 rule_id / verdict / evidence / confidence，
然后给一句结论。不要重复已经登记过的规则，也不要做其他检查。
"""


TASK_GOAL = """请检查提交包 {zip_path} 是否符合课程设计的交付要求。

可用工具（自己判断用哪些、什么顺序）：
unpack_submission / run_deterministic_rules / list_files / read_text / search_text /
read_docx_headings / check_filename_rules / check_requirements /
record_semantic_verdict

唯一硬约束：其他工具都依赖解包结果，第一步必须先解包；zip_path 用下面这个完整路径。
{zip_path}

判定标准（只依据工具返回的事实，不要猜）：
- 包里有 README 且写了怎么运行、有依赖清单、有源码、有实验报告；
- 报告要有目的/原理/实现/结果这类章节，报告文件名要能看出是谁的（学号）；
- 代码不能有语法错误。

提示：确定性检查用 run_deterministic_rules 一次完成，别手工数文件；
它列出的语义规则要逐条用 record_semantic_verdict 登记才算判完。
最后分条给结论：问题 / 依据（引用观察原文）/ 建议怎么修。
"""


def _mock_script(zip_path: Path) -> list[Step]:
    """--mock 的固定脚本：不联网，只为验证内核通路。"""
    return [
        Step(thought="先解包看目录结构。", tool_calls=[ToolCall("unpack_submission", {"zip_path": str(zip_path)})]),
        Step(thought="再看代码有没有语法错误。", tool_calls=[ToolCall("check_python_syntax", {})]),
        Step(thought="信息够了，给结论。", final="（离线 mock）已完成解包与语法检查，结论见上方观察。"),
    ]


def _subagent_mock_script(rule_id: str) -> list[Step]:
    """--multi --mock 的子 Agent 脚本：每条规则一个子 Agent，走完取证→登记流程。"""
    return [
        Step(thought="先看提交包里有哪些文件。", tool_calls=[ToolCall("list_files", {})]),
        Step(thought="读报告标题结构。", tool_calls=[ToolCall("read_docx_headings", {"rel_path": "report.docx"})]),
        Step(
            thought=f"{rule_id} 判定完成。",
            tool_calls=[ToolCall("record_semantic_verdict", {
                "rule_id": rule_id, "verdict": "pass",
                "evidence": "mock：标题命中关键词", "confidence": 0.9,
            })],
        ),
        Step(final=f"{rule_id} 语义判定完成。"),
    ]


def _collect_findings(zip_path: Path) -> tuple[list[Finding], SubmissionMeta, int]:
    """用和 `precheck scan` 完全相同的引擎，拿到确定性层结论与语义规则总数。"""
    engine = RuleEngine()
    with open_submission(zip_path) as (root, meta):
        return engine.run(root), meta, len(engine.semantic_rules)


def _semantic_coverage(zip_path: Path) -> tuple[bool, list[str]]:
    """算标题对语义章节的覆盖度（给 fast 路由当闸门）。"""
    from .rules.engine import RuleEngine, open_submission

    engine = RuleEngine()
    with open_submission(zip_path) as (root, _meta):
        return engine.semantic_coverage(root)


def _collect_verdicts(toolbox: Any) -> list[dict]:
    """取 Agent 登记过的语义判定；local 读内存，mcp 走工具调用。"""
    if hasattr(toolbox, "get_semantic_verdicts"):
        return toolbox.get_semantic_verdicts()
    try:
        data = json.loads(toolbox.call("get_semantic_verdicts", {}))
    except (json.JSONDecodeError, KeyError):
        return []
    return data if isinstance(data, list) else []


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


@app.command()
def check(
    zip_path: Path = typer.Argument(..., help="提交包 zip 路径"),
    mock: bool = typer.Option(False, "--mock", help="离线自检：用固定脚本代替真实模型"),
    backend: Optional[str] = typer.Option(None, "--backend", help="deepseek / qwen / ollama / mock"),
    transport: str = typer.Option("local", "--transport", help="工具层：local（直接函数）/ mcp（stdio MCP Server）"),
    max_steps: int = typer.Option(12, "--max-steps", help="最大步数预算"),
    report: Optional[Path] = typer.Option(None, "--report", help="把报告写到指定 markdown 路径"),
    guidance: str = typer.Option("full", "--guidance", help="prompt 策略：full=步骤清单 / goal=只给目标（E5 消融用）"),
    route: str = typer.Option("off", "--route", help="自适应路由：off / safe（无报告或报告打不开才跳过 LLM）/ fast（确定性全过就跳过）"),
    multi: bool = typer.Option(False, "--multi", help="Super Agent 集群：4 个子 Agent 并行判 R07–R10（B4 加分项）"),
) -> None:
    """对一个提交包跑一次预检。"""
    if not zip_path.exists():
        console.print(f"[red]找不到文件：{zip_path}[/red]")
        raise typer.Exit(code=2)

    if route not in {"off", "safe", "fast"}:
        console.print(f"[red]未知 route：{route}，可选 off / safe / fast[/red]")
        raise typer.Exit(code=2)

    # 便宜的先跑：确定性规则零成本，先据此决定要不要上 LLM
    findings, meta, sem_total = _collect_findings(zip_path)
    if route != "off":
        covered, missing = _semantic_coverage(zip_path)
        decision = decide(findings, route, coverage=covered, missing=missing)
        if not decision.run_llm:
            merged = report or (Path("reports") / f"{zip_path.stem}-report.md")
            write_report(
                findings, meta, merged,
                zip_name=zip_path.name,
                semantic_total=sem_total if decision.semantic_applicable else 0,
            )
            console.print(Panel(decision.reason, title=f"路由 · {decision.policy} · 跳过 LLM",
                                border_style="cyan"))
            det = sum(1 for f in findings if f.violated)
            console.print(f"[dim]合并报告：确定性违规 {det} 条 + 语义 0 条 → {merged}[/dim]")
            critical = any(f.violated and f.severity == "critical" for f in findings)
            raise typer.Exit(code=1 if critical else 0)

    # ---------- Super Agent 集群（--multi）----------
    if multi:
        if mock or backend == "mock":
            provider_factory = lambda rid: MockProvider(_subagent_mock_script(rid))
        else:
            settings = load_settings(backend)
            provider_factory = lambda rid: build_provider(settings)

        orch = Orchestrator(provider_factory, trace_dir=Path("traces"))
        console.print(Panel(
            "4 个子 Agent 并行判定 R07–R10\n"
            "子 Agent 不互相对话，只走黑板 + 结构化任务包",
            title="Super Agent 集群 · B4", border_style="magenta",
        ))
        orch_result = orch.run(zip_path, findings)
        verdicts = orch_result.verdicts

        # 黑板状态表
        table = Table(title="子 Agent 状态（黑板）", show_lines=False)
        table.add_column("规则", width=5)
        table.add_column("状态", width=10)
        table.add_column("判定", width=6)
        table.add_column("置信度", width=8)
        table.add_column("依据", overflow="fold")
        for rid, status in orch_result.blackboard.statuses.items():
            r = orch_result.blackboard.get_result(rid)
            verdict = r.verdict if r and r.status == "ok" else "—"
            conf = f"{r.confidence:.0%}" if r and r.status == "ok" else "—"
            ev = (r.evidence[:80] if r else "") or ""
            table.add_row(rid, status, verdict, conf, ev)
        console.print(table)
        if orch_result.conflicts:
            console.print(Panel("\n".join(orch_result.conflicts), title="冲突消解记录", border_style="yellow"))

        merged = report or (Path("reports") / f"{zip_path.stem}-multi-report.md")
        write_report(
            findings, meta, merged,
            zip_name=zip_path.name, semantic_notes=verdicts, semantic_total=sem_total,
        )
        det_violated = sum(1 for f in findings if f.violated)
        sem_failed = sum(1 for v in verdicts if v.get("verdict") == "fail")
        console.print(
            f"[dim]合并报告：确定性违规 {det_violated} 条 + 语义违规 {sem_failed} 条"
            f"（语义已判定 {len(verdicts)}/{sem_total}）→ {merged}[/dim]"
        )
        if sem_failed or det_violated:
            raise typer.Exit(code=1)
        return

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
        # 必须在 close 之前取：MCP 模式下判定结果存在 server 进程内存里
        verdicts = _collect_verdicts(toolbox)

        # 语义登记完整性自检：4 条没登记全就补一次（偶发漏登是实测见过的问题）
        offline = mock or backend == "mock"
        if not offline and len(verdicts) < sem_total:
            from .rules.engine import RuleEngine

            done = {v.get("rule") for v in verdicts}
            missing = [r["id"] for r in RuleEngine().semantic_rules if r["id"] not in done]
            if missing:
                console.print(f"[yellow]语义登记 {len(verdicts)}/{sem_total}，补登：{missing}[/yellow]")
                retry_loop = AgentLoop(
                    provider, toolbox, recorder=TraceRecorder(), budget=Budget(max_steps=6),
                )
                retry_loop.run(TASK_FOLLOWUP.format(missing="、".join(missing)))
                verdicts = _collect_verdicts(toolbox)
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

    # ---- 双通道合流：确定性结果（路由阶段已算好）+ Agent 的语义结论 → 一份报告 ----
    merged = report or (Path("reports") / f"{result.trace_id}.md")
    write_report(
        findings, meta, merged,
        zip_name=zip_path.name, semantic_notes=verdicts, semantic_total=sem_total,
    )
    det_violated = sum(1 for f in findings if f.violated)
    sem_failed = sum(1 for v in verdicts if v.get("verdict") == "fail")
    console.print(
        f"[dim]合并报告：确定性违规 {det_violated} 条 + 语义违规 {sem_failed} 条"
        f"（语义已判定 {len(verdicts)}/{sem_total}）→ {merged}[/dim]"
    )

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
    console.print(f"[dim]提交类型：{engine.profile}（按类型选择规则子集）[/dim]")

    table = Table(title=f"确定性规则 · {zip_path.name}", show_lines=False, expand=True)
    table.add_column("规则", width=5, no_wrap=True)
    table.add_column("严重度", width=11, no_wrap=True)
    table.add_column("判定", width=6, no_wrap=True)
    table.add_column("说明", ratio=4, min_width=24)
    table.add_column("依据", ratio=5, min_width=26, overflow="fold")

    style = {"critical": "red", "warning": "yellow", "suggestion": "blue"}
    label = {"violated": "未通过", "passed": "通过", "skipped": "跳过"}
    for f in findings:
        if f.status != "violated" and not show_passed:
            continue
        table.add_row(
            f.rule_id, f.severity, label.get(f.status, f.status), f.plain or f.desc, f.evidence[:100],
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
        console.print(f"[dim]另有 {len(engine.semantic_rules)} 条「报告内容是否写全」的检查需要 AI 阅读正文（用 precheck check 跑）[/dim]")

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
def serve(
    host: str = typer.Option("0.0.0.0", "--host", help="监听地址；默认局域网可访问（手机同 WiFi 可打开），只想本机用设 127.0.0.1"),
    port: int = typer.Option(8000, "--port", help="监听端口"),
) -> None:
    """启动 Web + HTTP API（与 CLI 共用同一条扫描流水线）。"""
    import uvicorn

    console.print(f"[bold]Precheck Agent[/bold] → http://{host}:{port}  （Ctrl+C 停止）")
    uvicorn.run("precheck.api:app", host=host, port=port, log_level="info")


@app.command()
def version() -> None:
    """打印版本。"""
    console.print(f"precheck-agent {__version__}（Day 8：内核 + MCP + 规则引擎 + 路由 + 集群）")


if __name__ == "__main__":
    app()
