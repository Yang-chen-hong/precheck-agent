"""MCPToolbox —— 通过 stdio 连本地 MCP Server，实现 ToolBox 协议。

内核 loop.py 只认 ToolBox 协议（list_tools + call），
LocalToolbox 和 MCPToolbox 是两种实现，互换时 loop.py 一行都不用改。

为什么这很重要（答辩）：
  - 本地开发调试用 LocalToolbox（零依赖、单测直接跑）；
  - 真实部署用 MCPToolbox（工具可以被任何 MCP 客户端复用，VS Code / Claude Desktop 也能连）；
  - 工具层可替换 = Agent 的"能力来源"不是写死的，是协议驱动的。

同步封装：SDK 的 ClientSession 是 async，这里用独立事件循环 + run_until_complete 桥接，
对外暴露纯同步接口（和 LocalToolbox 一样）。
注意：桥接层必须给每个 await 加超时，否则 server 卡死会把整个 Agent 卡死。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from ..llm.base import ToolSpec

DEFAULT_INIT_TIMEOUT = 30.0
DEFAULT_CALL_TIMEOUT = 60.0


class MCPToolbox:
    """stdio MCP 客户端，实现 ToolBox 协议。"""

    def __init__(
        self,
        server_args: list[str] | None = None,
        cwd: Path | None = None,
        init_timeout: float = DEFAULT_INIT_TIMEOUT,
    ) -> None:
        """启动 MCP Server 子进程并完成初始化握手。

        Args:
            server_args: MCP Server 启动命令，默认 `[python, -m, precheck.mcp.server]`
            cwd: 子进程工作目录，默认当前目录
            init_timeout: 握手超时，超时直接抛错（不让它静默卡住）
        """
        self._cwd = cwd or Path.cwd()
        self._server_args = server_args or [sys.executable, "-m", "precheck.mcp.server"]
        self._init_timeout = init_timeout
        self._loop = asyncio.new_event_loop()
        self._session = None
        self._stdio_ctx = None
        self._specs: list[ToolSpec] | None = None
        self._closed = False
        self._connect()

    # ---------- ToolBox 协议 ----------

    def list_tools(self, refresh: bool = False) -> list[ToolSpec]:
        """向 MCP Server 请求工具清单，转换成我们的 ToolSpec（默认缓存一次）。"""
        if self._specs is not None and not refresh:
            return list(self._specs)
        tools = self._run(self._session.list_tools(), DEFAULT_CALL_TIMEOUT)
        self._specs = [
            ToolSpec(
                name=t.name,
                description=t.description or "",
                parameters=getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)
                or {"type": "object", "properties": {}},
            )
            for t in tools.tools
        ]
        return list(self._specs)

    def call(self, name: str, args: dict[str, Any], timeout: float = DEFAULT_CALL_TIMEOUT) -> str:
        """调一个 MCP 工具，返回纯文本结果。"""
        if self._closed:
            return "[MCP ERROR] toolbox 已关闭，不能再调用"
        try:
            result = self._run(self._session.call_tool(name, args), timeout)
        except Exception as exc:  # noqa: BLE001 - 协议/进程/超时错误统一包装成可读观察
            return f"[MCP ERROR] {type(exc).__name__}: {exc}"

        is_error = bool(getattr(result, "is_error", False) or getattr(result, "isError", False))
        text_parts = [
            getattr(c, "text", "")
            for c in (getattr(result, "content", None) or [])
            if getattr(c, "text", "")
        ]

        if is_error:
            return "[SERVER ERROR] " + ("\n".join(text_parts) if text_parts else "未知错误")
        if not text_parts:
            return "[OK] （无文本返回）"
        return "\n".join(text_parts)

    def close(self) -> None:
        """关闭 session + 释放子进程。幂等，且不会因为某一步失败就漏掉后面的清理。"""
        if self._closed:
            return
        self._closed = True

        for name, obj in (("session", self._session), ("transport", self._stdio_ctx)):
            if obj is None:
                continue
            try:
                self._run(obj.__aexit__(None, None, None), timeout=10.0)
            except Exception as exc:  # noqa: BLE001 - 关闭阶段的问题只能记录，不能抛
                print(f"[MCPToolbox] 关闭 {name} 时出错：{type(exc).__name__}: {exc}", file=sys.stderr)

        try:
            self._loop.close()
        except Exception:  # noqa: BLE001
            pass

    # ---------- 上下文管理 ----------

    def __enter__(self) -> "MCPToolbox":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------- 内部 ----------

    def _connect(self) -> None:
        """启动子进程、initialize、拉一次 tools/list 验证。"""

        async def _start() -> None:
            try:
                from mcp import ClientSession, StdioServerParameters
                from mcp.client.stdio import stdio_client
            except ImportError as exc:  # noqa: BLE001
                raise RuntimeError(
                    "需要 mcp>=2.0（2.x 把 FastMCP 改名成 MCPServer）。当前环境："
                    f"{exc}。执行 pip install -U 'mcp>=2.0'。"
                ) from exc

            import os as _os

            params = StdioServerParameters(
                command=self._server_args[0],
                args=self._server_args[1:],
                cwd=str(self._cwd),
                # 继承父进程环境：PRECHECK_PLUGIN 等专业插件选择会传给 MCP Server
                env=dict(_os.environ),
            )
            self._stdio_ctx = stdio_client(params)
            read, write = await self._stdio_ctx.__aenter__()
            self._session = ClientSession(read, write)
            await self._session.__aenter__()
            await self._session.initialize()
            await self._session.list_tools()  # 握手期间就验证一次

        self._run(_start(), self._init_timeout)

    def _run(self, coro, timeout: float | None):
        """在独立事件循环里跑一个协程（带超时），返回结果。"""
        if timeout is not None:
            coro = asyncio.wait_for(coro, timeout=timeout)
        return self._loop.run_until_complete(coro)


__all__ = ["MCPToolbox"]
