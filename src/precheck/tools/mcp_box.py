"""MCPToolbox —— 通过 stdio 连本地 MCP Server，实现 ToolBox 协议。

内核 loop.py 只认 ToolBox 协议（list_tools + call），
LocalToolbox 和 MCPToolbox 是两种实现，互换时 loop.py 一行都不用改。

为什么这很重要（答辩）：
  - 本地开发调试用 LocalToolbox（零依赖、单测直接跑）；
  - 真实部署用 MCPToolbox（工具可以被任何 MCP 客户端复用，VS Code / Claude Desktop 也能连）；
  - 工具层可替换 = Agent 的"能力来源"不是写死的，是协议驱动的。

同步封装：SDK ClientSession 是 async，MCPToolbox 用 asyncio.run() 包一层，
对外暴露纯同步接口（和 LocalToolbox 一样）。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from ..llm.base import ToolSpec


class MCPToolbox:
    """stdio MCP 客户端，实现 ToolBox 协议。"""

    def __init__(self, server_args: list[str] | None = None, cwd: Path | None = None) -> None:
        """启动 MCP Server 子进程并完成初始化握手。

        Args:
            server_args: MCP Server 启动命令，默认 `[python, -m, precheck.mcp.server]`
            cwd: 工作目录，默认项目根
        """
        self._cwd = cwd or Path.cwd()
        self._server_args = server_args or [sys.executable, "-m", "precheck.mcp.server"]
        self._loop = asyncio.new_event_loop()
        self._session = None
        self._stdio_ctx = None
        self._connect()

    # ---------- ToolBox 协议 ----------

    def list_tools(self) -> list[ToolSpec]:
        """向 MCP Server 请求工具清单，转换成我们的 ToolSpec。"""
        tools = self._run_async(self._session.list_tools())
        result = []
        for t in tools.tools:
            result.append(ToolSpec(
                name=t.name,
                description=t.description or "",
                parameters=t.input_schema or {"type": "object", "properties": {}},
            ))
        return result

    def call(self, name: str, args: dict[str, Any]) -> str:
        """调一个 MCP 工具，返回纯文本结果。"""
        try:
            result = self._run_async(self._session.call_tool(name, args))
        except Exception as exc:  # noqa: BLE001 - MCP 协议/进程层错误统一包装
            return f"[MCP ERROR] {type(exc).__name__}: {exc}"

        # MCP 2.x: is_error + content（snake_case）；content 是 list[TextContent | ImageContent | ...]
        is_error = getattr(result, "is_error", False) or getattr(result, "isError", False)

        text_parts: list[str] = []
        for c in (getattr(result, "content", None) or []):
            # TextContent 有 text 字段
            text = getattr(c, "text", None)
            if text:
                text_parts.append(text)

        if is_error:
            return "[SERVER ERROR] " + ("\n".join(text_parts) if text_parts else "未知错误")
        if not text_parts:
            return "[OK] （无文本返回）"
        return "\n".join(text_parts)

    def close(self) -> None:
        """关闭 session + kill 子进程。"""
        try:
            if self._session is not None:
                self._run_async(self._session.__aexit__(None, None, None))
        except Exception:
            pass
        try:
            if self._stdio_ctx is not None:
                self._run_async(self._stdio_ctx.__aexit__(None, None, None))
        except Exception:
            pass
        try:
            self._loop.close()
        except Exception:
            pass

    # ---------- 上下文管理 ----------

    def __enter__(self) -> "MCPToolbox":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------- 内部 ----------

    def _connect(self) -> None:
        """启动子进程、initialize、拉一次 tools/list 验证。"""
        async def _start():
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client

            params = StdioServerParameters(
                command=self._server_args[0],
                args=self._server_args[1:],
                cwd=str(self._cwd),
            )
            self._stdio_ctx = stdio_client(params)
            read, write = await self._stdio_ctx.__aenter__()
            self._session = ClientSession(read, write)
            await self._session.__aenter__()
            await self._session.initialize()
            # 验证：至少能 list_tools
            await self._session.list_tools()

        self._run_async(_start())

    def _run_async(self, coro):
        """在独立事件循环里跑一个协程，返回结果。"""
        return self._loop.run_until_complete(coro)
