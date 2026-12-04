"""MCP stdio 客户端快速验证：用 SDK 内置 ClientSession 连我们的 server。

如果 SDK 能直接跑通，MCPToolbox 就用 SDK，省得手写 JSON-RPC。
"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent


async def test():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "precheck.mcp.server"],
        cwd=str(ROOT),
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print(f"[OK] list_tools: {len(tools.tools)} 个：")
            for t in tools.tools:
                print(f"    {t.name}")

            # 调 unpack_submission
            result = await session.call_tool(
                "unpack_submission",
                {"zip_path": "bench/cases/healthy_submission.zip"},
            )
            text = result.content[0].text
            print(f"\n[OK] unpack_submission: {text.splitlines()[0]}")

            # 调 check_python_syntax
            result = await session.call_tool("check_python_syntax", {})
            print(f"[OK] check_python_syntax: {result.content[0].text[:80]}")


if __name__ == "__main__":
    asyncio.run(test())
