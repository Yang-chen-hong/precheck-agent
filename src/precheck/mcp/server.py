"""MCP Server（stdio）—— 按「专业插件」动态装配工具集。

内核工具（解包/读文件/搜关键词/重置/列插件）对所有专业通用；
专业工具由 plugins/<id>/plugin.yaml 的 tools 列表声明，插件 tools.py 还能提供额外工具。
启动时读 PRECHECK_PLUGIN（或 --plugin），tools/list 只暴露该专业的工具 ——
计算机有语法检查/依赖检查，实验报告有章节/截图检查，数学建模有建模章节检查。

跑法：
    set PRECHECK_PLUGIN=lab-report
    .venv\\Scripts\\python.exe -m precheck.mcp.server
"""

from __future__ import annotations

import json
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer

from precheck.tools.base import LocalToolbox

# --- 全局状态：一个 toolbox 服务一次完整预检流程 ---
_state: dict[str, LocalToolbox] = {}


def _get() -> LocalToolbox:
    if "box" not in _state:
        _state["box"] = LocalToolbox()
    return _state["box"]


# ---------------- 工具函数（不加装饰器，由 build_server 按插件筛选注册） ----------------

def unpack_submission(zip_path: str) -> str:
    """解压提交包 zip 到沙箱目录，返回目录树与文件统计。必须先调用它，其他工具依赖解包结果。"""
    box = _get()
    if box.root.exists() and any(box.root.iterdir()):
        box.close()
        _state["box"] = LocalToolbox()
        box = _state["box"]
    return box.call("unpack_submission", {"zip_path": zip_path})


def list_files() -> str:
    """列出提交包内全部文件（相对路径 + 大小）。解包后想再看一遍目录结构时用。"""
    return _get().call("list_files", {})


def read_text(rel_path: str, max_chars: int = 2000) -> str:
    """读取提交包内某个文本文件的内容（默认最多 2000 字）。适合 README / requirements / .py。"""
    return _get().call("read_text", {"rel_path": rel_path, "max_chars": max_chars})


def search_text(keyword: str, glob: str = "**/*") -> str:
    """在提交包的文本文件里搜关键词，返回 文件:行号:内容。找'运行方法'这类章节时先用它。"""
    return _get().call("search_text", {"keyword": keyword, "glob": glob})


def check_python_syntax() -> str:
    """对提交包内所有 .py 做语法检查，返回语法错误的文件与行号。"""
    return _get().call("check_python_syntax", {})


def read_docx_headings(rel_path: str) -> str:
    """解析一个 .docx 的标题层级和段落统计，判断报告章节是否齐全。"""
    return _get().call("read_docx_headings", {"rel_path": rel_path})


def check_filename_rules() -> str:
    """检查报告类文件（.docx/.pdf）文件名是否含学号（8 位以上数字）。"""
    return _get().call("check_filename_rules", {})


def check_requirements() -> str:
    """检查 requirements.txt：是否存在、是否为空、有几条依赖。"""
    return _get().call("check_requirements", {})


def run_deterministic_rules() -> str:
    """一次跑完全部 19 条确定性规则，返回结构化结论（已验证规则无需你再看）以及需要你判定的语义规则清单。解包后应立即调用，不要自己数文件。"""
    return _get().call("run_deterministic_rules", {})


def record_semantic_verdict(rule_id: str, verdict: str, evidence: str, confidence: float = 0.8) -> str:
    """登记一条语义规则的判定结果（只能登记语义规则，不能登记确定性规则）。每条语义规则判定完必须调用一次，报告从这里取结论。"""
    return _get().call(
        "record_semantic_verdict",
        {"rule_id": rule_id, "verdict": verdict, "evidence": evidence, "confidence": confidence},
    )


def get_semantic_verdicts() -> str:
    """取出本次会话已登记的全部语义判定（JSON 数组），供报告汇总使用。"""
    return json.dumps(_get().get_semantic_verdicts(), ensure_ascii=False)


def reset_session() -> str:
    """清空沙箱目录，准备检查下一个提交包。"""
    if "box" in _state:
        _state["box"].close()
    _state["box"] = LocalToolbox()
    return "[OK] 会话已重置，下一个提交包请先用 unpack_submission 解包。"


def list_plugins() -> str:
    """列出当前可用的专业插件（id / 专业 / 工具数 / 组件路径），用于动态发现。"""
    from precheck.plugins import list_plugins as _list

    return json.dumps(_list(), ensure_ascii=False, indent=2)


# 名称 → (函数, 说明)；说明优先取函数 docstring（上面已写）
_TOOLS: dict[str, Callable[..., Any]] = {
    "unpack_submission": unpack_submission,
    "list_files": list_files,
    "read_text": read_text,
    "search_text": search_text,
    "check_python_syntax": check_python_syntax,
    "read_docx_headings": read_docx_headings,
    "check_filename_rules": check_filename_rules,
    "check_requirements": check_requirements,
    "run_deterministic_rules": run_deterministic_rules,
    "record_semantic_verdict": record_semantic_verdict,
    "get_semantic_verdicts": get_semantic_verdicts,
    "reset_session": reset_session,
    "list_plugins": list_plugins,
}

# 所有插件都拿到的核心工具
_CORE_TOOLS = ("unpack_submission", "list_files", "read_text", "search_text", "reset_session", "list_plugins")


def build_server(plugin_id: str | None = None) -> MCPServer:
    """按专业插件装配 MCP Server：核心工具 + 清单里声明的专业工具 + 插件提供的额外工具。"""
    from precheck.plugins import active_plugin, extra_tools

    plugin = active_plugin(plugin_id)
    enabled = set(_CORE_TOOLS) | set(plugin.get("tools") or [])
    server = MCPServer(
        "precheck-tools",
        version="0.3.0",
        description=f"precheck 工具集 · 专业插件：{plugin.get('name', plugin.get('id'))}",
    )
    for name, fn in _TOOLS.items():
        if name in enabled:
            server.add_tool(fn, name=name, description=(fn.__doc__ or "").strip() or None)
    for name, (fn, description) in extra_tools(plugin).items():
        server.add_tool(fn, name=name, description=description)
    return server


mcp = build_server()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="precheck MCP server（按专业插件动态装配工具）")
    parser.add_argument("--plugin", default=None, help="专业插件 id；默认读 PRECHECK_PLUGIN，否则 cs-course-design")
    args = parser.parse_args()
    server = build_server(args.plugin) if args.plugin else mcp
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
