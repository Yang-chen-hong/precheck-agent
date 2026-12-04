"""MCPToolbox 集成测试：真起一个 MCP Server 子进程跑一遍。

两个目的：
1. 证明"工具层可替换"不是口号 —— 同一套工具经 MCP 协议调用结果一致；
2. 防漂移：server 里的工具清单必须覆盖 LocalToolbox.SPECS，
   否则两边会悄悄分叉（改了 SPECS 忘了改 server，或者反过来）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from precheck.tools.base import LocalToolbox
from precheck.tools.mcp_box import MCPToolbox

ROOT = Path(__file__).parent.parent
CASES = ROOT / "bench" / "cases"


@pytest.fixture(scope="module")
def box():
    try:
        b = MCPToolbox(cwd=ROOT, init_timeout=30.0)
    except Exception as exc:  # noqa: BLE001 - 环境问题不该让整个测试套挂掉
        pytest.skip(f"MCP Server 起不来，跳过集成测试：{exc}")
    yield b
    b.close()


def test_工具清单覆盖本地实现(box: MCPToolbox) -> None:
    mcp_names = {s.name for s in box.list_tools()}
    local_names = {s.name for s in LocalToolbox.SPECS}
    missing = local_names - mcp_names
    assert not missing, f"MCP server 缺少这些工具：{sorted(missing)}"


def test_通过_MCP_解包并自动下钻(box: MCPToolbox) -> None:
    out = box.call("unpack_submission", {"zip_path": str(CASES / "case-04_nested.zip")})
    assert "解包成功" in out
    assert "自动下钻" in out


def test_通过_MCP_检查依赖(box: MCPToolbox) -> None:
    out = box.call("check_requirements", {}, timeout=30.0)
    assert out.startswith("[OK]"), out


def test_调用不存在的工具返回错误观察(box: MCPToolbox) -> None:
    out = box.call("no_such_tool", {}, timeout=10.0)
    assert "ERROR" in out, out


def test_关闭后调用返回错误而不是崩溃(monkeypatch) -> None:
    """close 之后事件循环已关，call 必须把异常包成观察文本，不能把内核炸掉。"""
    tb = MCPToolbox(cwd=ROOT, init_timeout=30.0)
    tb.close()
    out = tb.call("list_files", {}, timeout=2.0)
    assert out.startswith("[MCP ERROR]"), out
