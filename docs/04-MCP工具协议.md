# docs/04 — MCP 工具协议

> 代码：`tools/mcp_box.py` + `mcp/server.py`。答辩被问"为什么要接 MCP、怎么接的"时用这份。

---

## 一、为什么要接 MCP

核心问题：**工具的来源是谁？**

最初所有工具都写死在 `LocalToolbox` 里（解包、读文件、跑规则…），但：

1. **工具不可复用**：Agent 只能用我们自己写的 10 个工具。要加个"跑 pytest"工具就得改 `LocalToolbox` 源码。
2. **部署受限**：所有工具必须在 Agent 的进程里跑。在服务器上部署时，Agent 和工具绑死在同一环境。

引入 MCP 后：**工具可以被任何 MCP 客户端调用**，VS Code / Claude Desktop / 我们的 Agent 都能连同一个 MCP Server。Agent 不再关心"工具在哪、怎么跑"，只知道"有个协议可以 list_tools / call_tool"。

## 二、核心设计：ToolBox 协议统一

AgentLoop 只认一个接口：

```python
class ToolBox(Protocol):
    def list_tools(self) -> list[ToolSpec]: ...
    def call(self, name: str, args: dict[str, Any]) -> str: ...
```

两种实现：

| 实现 | 位置 | 内部 | 适用场景 |
|---|---|---|---|
| **LocalToolbox** | `tools/base.py` | 直接调 Python 函数 | 本地开发、单测、不依赖外部服务 |
| **MCPToolbox** | `tools/mcp_box.py` | 通过 stdio 连 MCP Server | 生产部署、工具可被复用 |

**关键**：AgentLoop 代码里没有一行 import MCP 的地方。切换只改 CLI 的 `--transport local|mcp` 参数。

## 三、MCPToolbox 内部：桥接 async → sync

MCP Python SDK 的 `ClientSession` 是 async（`async def list_tools()`、`async def call_tool()`），但 AgentLoop 的工具调用是**同步**的（`obs = toolbox.call(name, args)`）。桥接方案：

```python
class MCPToolbox:
    def __init__(self, ...):
        self._loop = asyncio.new_event_loop()    # 独立事件循环
        self._session = ...                       # async ClientSession
        # ...

    def call(self, name, args, timeout=60):     # ← 同步接口
        async def _call():
            return await self._session.call_tool(name, args)
        return self._loop.run_until_complete(
            asyncio.wait_for(_call(), timeout)    # ← 带超时
        )

    def close(self):                             # 幂等关闭
        self._closed = True
        self._loop.run_until_complete(
            self._session.__aexit__(None, None, None)
        )
        self._loop.close()
```

**三个安全细节**：

1. **超时**：每次 call 都有默认 60s 超时，否则 MCP Server 卡死会把整个 Agent 卡死
2. **幂等 close**：`self._closed` 标志防止重复 close，且关闭阶段的错误只记录不抛
3. **独立事件循环**：不抢占 AgentLoop 自己的 asyncio（如果将来 AgentLoop 要 async 化，也不会冲突）

## 四、连接流程（stdio）

```
CLI.run(transport="mcp")
    │
    ▼
MCPToolbox(server_args=[python, -m, precheck.mcp.server])
    │
    ├── subprocess.Popen([python, -m, precheck.mcp.server])  # 启动 MCP Server 子进程
    │
    ├── ClientSession(stdio_transport)                       # 建 async session
    │
    ├── session.initialize()                                # MCP 协议握手
    │
    └── session.list_tools()                                # 拉工具清单，验证连通
        │
        ▼
    MCPToolbox.list_tools() → [ToolSpec, ...]              # 缓存一次
        │
        ▼
    MCPToolbox.call("run_deterministic_rules", {...})       # 后续调用都走 call_tool
```

## 五、MCP Server 暴露哪些工具

`mcp/server.py` 里，MCP Server 把工具**通过 MCP 协议暴露出来**：10 个本地工具 + `get_semantic_verdicts` + `reset_session` = 12 个。
VS Code 装了 MCP 扩展后连这个 server，就能直接调这些工具检查 zip 包。

这就是"工具可复用"的意思——同一个 server，我们的 Agent 和其他客户端都能用。

## 六、错误处理

所有 MCP 相关错误统一包装成可读字符串返回给 Agent（`call()` 方法）：

```python
except Exception as exc:
    return f"[MCP ERROR] {type(exc).__name__}: {exc}"
```

为什么？因为 AgentLoop 的工具失败回灌机制（见 `docs/03` 第五节）只认 `[FAIL]` / `[ERROR]` 前缀，
只要返回值以这些开头，Agent 就知道"调失败了，重新选参数"。

不会因为 MCP 断了就炸 AgentLoop——**MCP 的不可用性被降级成 Agent 级的工具调用失败**。

## 七、为什么不直接用 HTTP

| 方式 | 优点 | 缺点 |
|---|---|---|
| **stdio（我们用的）** | 无端口冲突、进程随 Agent 生命周期、无需鉴权 | 只能本地同机 |
| HTTP | 可远程、多客户端 | 需要端口管理、鉴权、心跳 |
| SSE | 流式推送 | 比 HTTP 更复杂 |

答辩要讲：**我们选 stdio 是因为工具和 Agent 在同一台机器上**，进程管理简单。
如果将来要部署到远程服务器，加一层 HTTP 桥接就行，MCPToolbox 代码基本不变
（`_connect()` 里换 transport 类型）。

## 八、MCP 的已知局限（诚实标注）

- **工具清单只拉一次**：`list_tools()` 默认缓存，工具动态增删需要 `refresh=True` 手动刷新
- **stdout 污染**：MCP Server 的 stdout 是协议通道，不能打 print 调试。
  Server 里所有调试输出必须走 stderr
- **mcp SDK 版本敏感**：v1 → v2 API 大改（`FastMCP` → `MCPServer`），
  pyproject.toml 锁 `mcp>=2.0`
