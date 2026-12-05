"""MCP Server（stdio）—— 把 LocalToolbox 的 8 个函数暴露成 MCP 工具。

为什么走 stdio：MCP 三种传输里 stdio 最轻量，不需要起 HTTP 服务，
内核 loop 用 subprocess 拉起 `python -m precheck.mcp.server`，通过 stdin/stdout 说话。
答辩时可以现场启动一个 server，用 mcp CLI list-tools 看到这 8 个工具。

关键设计：
1. Server 持有一个全局 Toolbox 实例，unpack 后状态保留给后续工具；
2. 提供 reset_session 工具，需要时清空沙箱；
3. 所有工具只读，写操作留给 apply_fix（Day 4 上线，需要审批）。

跑法：
    .venv\\Scripts\\python.exe -m precheck.mcp.server

调试（列出 MCP 标准工具清单）：
    echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"test","version":"0"}}}' | .venv\\Scripts\\python.exe -m precheck.mcp.server
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from precheck.tools.base import LocalToolbox

# --- 全局状态：一个 toolbox 服务一次完整预检流程 ---
# MCP Server 是长驻进程，unpack 后沙箱目录保留，后续工具共享
_state: dict[str, LocalToolbox] = {}


def _get() -> LocalToolbox:
    if "box" not in _state:
        _state["box"] = LocalToolbox()
    return _state["box"]


# --- FastMCP 实例 ---
mcp = MCPServer(
    "precheck-tools",
    version="0.2.0",
    description="课程设计提交包预检 Agent 的工具集：解包、读文件、语法检查、docx 章节、命名规范等",
)


# --- 工具 1：解包 ---
@mcp.tool(description="解压提交包 zip 到沙箱目录，返回目录树与文件统计。必须先调用它，其他工具依赖解包结果。")
def unpack_submission(zip_path: str) -> str:
    box = _get()
    # 如果之前已经解过，先清掉
    if box.root.exists() and any(box.root.iterdir()):
        box.close()
        _state["box"] = LocalToolbox()
        box = _state["box"]
    return box.call("unpack_submission", {"zip_path": zip_path})


# --- 工具 2：目录列表 ---
@mcp.tool(description="列出提交包内全部文件（相对路径 + 大小）。解包后想再看一遍目录结构时用。")
def list_files() -> str:
    return _get().call("list_files", {})


# --- 工具 3：读文本 ---
@mcp.tool(description="读取提交包内某个文本文件的内容（默认最多 2000 字）。适合 README / requirements / .py。")
def read_text(rel_path: str, max_chars: int = 2000) -> str:
    return _get().call("read_text", {"rel_path": rel_path, "max_chars": max_chars})


# --- 工具 4：关键词搜索 ---
@mcp.tool(description="在提交包的文本文件里搜关键词，返回 文件:行号:内容。找'运行方法'这类章节时先用它。")
def search_text(keyword: str, glob: str = "**/*") -> str:
    return _get().call("search_text", {"keyword": keyword, "glob": glob})


# --- 工具 5：语法检查 ---
@mcp.tool(description="对提交包内所有 .py 做语法检查，返回语法错误的文件与行号。")
def check_python_syntax() -> str:
    return _get().call("check_python_syntax", {})


# --- 工具 6：docx 标题结构 ---
@mcp.tool(description="解析一个 .docx 的标题层级和段落统计，判断报告章节是否齐全。")
def read_docx_headings(rel_path: str) -> str:
    return _get().call("read_docx_headings", {"rel_path": rel_path})


# --- 工具 7：报告文件名规则 ---
@mcp.tool(description="检查报告类文件（.docx/.pdf）文件名是否含学号（8 位以上数字）。")
def check_filename_rules() -> str:
    return _get().call("check_filename_rules", {})


# --- 工具 8：requirements ---
@mcp.tool(description="检查 requirements.txt：是否存在、是否为空、有几条依赖。")
def check_requirements() -> str:
    return _get().call("check_requirements", {})


# --- 规则层工具：确定性 19 条一次跑完 ---
@mcp.tool(description=(
    "一次跑完全部 19 条确定性规则，返回结构化结论（已验证规则无需你再看）"
    "以及需要你判定的语义规则清单。解包后应立即调用，不要自己数文件。"
))
def run_deterministic_rules() -> str:
    return _get().call("run_deterministic_rules", {})


@mcp.tool(description=(
    "登记一条语义规则的判定结果（只能登记语义规则，不能登记确定性规则）。"
    "每条语义规则判定完必须调用一次，报告从这里取结论。"
))
def record_semantic_verdict(rule_id: str, verdict: str, evidence: str,
                            confidence: float = 0.8) -> str:
    return _get().call("record_semantic_verdict", {
        "rule_id": rule_id, "verdict": verdict,
        "evidence": evidence, "confidence": confidence,
    })


@mcp.tool(description="取出本次会话已登记的全部语义判定（JSON 数组），供报告汇总使用。")
def get_semantic_verdicts() -> str:
    import json

    return json.dumps(_get().get_semantic_verdicts(), ensure_ascii=False)


# --- 额外工具：重置会话 ---
@mcp.tool(description="清空沙箱目录，准备检查下一个提交包。")
def reset_session() -> str:
    if "box" in _state:
        _state["box"].close()
    _state["box"] = LocalToolbox()
    return "[OK] 会话已重置，下一个提交包请先用 unpack_submission 解包。"


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
