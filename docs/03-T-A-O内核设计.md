# docs/03 — T-A-O 内核设计（Task → Agent → Observation）

> 对应 `kernel/loop.py`。答辩被问"你这个 Agent 是怎么一步步工作的"时按这份讲。
> 不要死背代码，讲思路：**任务 → 模型给 Step → 执行工具 → 回填历史 → 继续循环**。

---

## 一、一句话：AgentLoop 是个什么

`AgentLoop` 是一个**带预算的 while 循环**，驱动 LLM 按步骤完成任务。
输入一个 `task` 字符串 + 一个 `toolbox`（工具集合），输出一个 `RunResult`（结论 + 步数 + token）。

## 二、核心伪代码

```python
# kernel/loop.py · AgentLoop.run(task) 真实逻辑简化

def run(self, task: str) -> RunResult:
    budget = self.budget          # 步数 + token 双预算
    history = []                  # 对话历史（system/user/assistant/tool）
    toolbox = self.toolbox

    while True:
        # ---- T：模型给出一个 Step ----
        step = self.provider.think(task, history, toolbox.list_tools())
        # Step = thought? + tool_calls? + final? + tokens

        budget.add_tokens(step.tokens)
        self.rec.record(step)

        # ---- O：模型说"我有结论了"，循环结束 ----
        if step.final is not None:
            break

        # ---- A：执行所有工具调用 ----
        for tc in step.tool_calls:
            obs = toolbox.call(tc.name, tc.args)
            budget.add_steps(1)

            history.append({"role": "assistant", "tool_calls": [tc]})
            history.append({"role": "tool", "content": obs})

            if obs.startswith("[FAIL]"):
                # 工具调用失败：把可用工具列表回灌给模型一次，让它重选
                history.append({
                    "role": "user",
                    "content": f"工具 {tc.name} 调用失败：{obs}\n"
                               f"可用工具：{toolbox.list_tools()}",
                })

        # ---- 预算耗尽：强制收工 ----
        if budget.exhausted():
            self.rec.record("warn", "budget_exhausted")
            break

    return RunResult(final=step.final, steps=budget.steps, tokens=budget.tokens)
```

## 三、为什么叫 T-A-O

| 阶段 | 谁做 | 产出 | 对应 |
|---|---|---|---|
| **T**hought | 模型 Provider.think() | Step（thought / tool_calls / final） | `llm/client.py` 的 think() |
| **A**ction | AgentLoop.for tc in tool_calls | obs（工具返回值） | `tools/base.py` 的 call() |
| **O**bservation | AgentLoop.history.append() | 对话历史回填 | 下一轮 think() 的输入 |

循环终止条件：
- 模型给了 `final` 文本（"我检查完了，结论是…"）
- 步数预算耗尽（默认 14 步，B4 子 Agent 是 8 步）
- token 预算耗尽

## 四、三个关键参数

### 1. Budget（预算）

`kernel/budget.py`，两个计数：
- `steps`：成功工具调用次数。每次 toolbox.call() 成功 +1。
- `tokens`：模型返回的 usage.total_tokens，每次 think() +1。

```python
class Budget:
    def __init__(self, max_steps=14, max_tokens=80000): ...
    def add_steps(self, n=1): ...
    def add_tokens(self, n): ...
    def exhausted(self) -> bool:
        return self.steps >= self.max_steps or self.tokens >= self.max_tokens
```

**为什么要有两个预算？** 有的模型每步输出很短但步数多，有的每步输出很长但步数少。
两个同时限制，防止任何一个单独爆掉。

### 2. History（对话历史）

每一轮追加：
- `assistant`：模型的 tool_calls（让模型知道"我上轮想调这个工具"）
- `tool`：工具返回值（让模型知道"工具执行后得到了这个"）
- `user`（可选）：失败回灌时塞"可用工具列表"

```python
history = [
    {"role": "system", "content": "你是代码审查员…"},  # 由 Provider 注入
    {"role": "user", "content": "请检查这个 zip…"},    # task
    {"role": "assistant", "tool_calls": [ToolCall("unpack_submission", {...})]},
    {"role": "tool", "content": "[OK] 已解包到 /tmp/precheck-xx"},
    ...
]
```

### 3. Tools（工具清单）

每次 think() 都把工具清单塞进去。不同 agent 看到的工具清单不同：
- **单 Agent（check）**：10 个工具（unpack + run_rules + 取证 + 登记 + 质量检查）
- **子 Agent（--multi）**：5 个工具（list_files + read_docx + read_text + search + record_verdict）
- **MCP 模式**：动态从 MCP Server 拉

Provider 层负责把 `list_tools()` 结果转成 OpenAI function calling 格式
（`to_openai_tools()` 在 `llm/base.py`）。

## 五、工具调用失败回灌（重要！）

第一次让模型调 `unpack_submission` 但参数错了（比如 `{"zip_path": "xxx.zip"}` 少了扩展名），
返回 `[FAIL] zipfile: file not found`。AgentLoop 会：

1. 记录 FAIL 到 history
2. **立刻追加一条 user 消息**："工具 xxx 调用失败：… 可用工具：[完整列表]"
3. 下一轮 think() 时模型就能看到这次失败，并重新选参数

这是**模型自纠错**的唯一机制。没有它的话，模型可能反复调同样错的参数直到预算耗尽。

```python
if obs.startswith("[FAIL]"):
    history.append({
        "role": "user",
        "content": f"工具 {tc.name} 调用失败：{obs}\n"
                   f"可用工具：{toolbox.list_tools()}",
    })
```

## 六、两种 Step 类型

模型每次 think() 返回一个 Step（`llm/base.py`）。两个关键变体：

**Step A（工具调用）**：
```json
{
  "thought": "先解包看看里面有什么",
  "tool_calls": [
    {"name": "unpack_submission", "args": {"zip_path": "/tmp/a.zip"}}
  ],
  "final": null,
  "tokens": 512
}
```
→ AgentLoop 执行 tool_calls，history 回填，继续循环。

**Step B（最终结论）**：
```json
{
  "thought": null,
  "tool_calls": [],
  "final": "所有规则检查完毕。确定性层 3 条违规（R02/R06/R23），语义层 R07 缺失章节。",
  "tokens": 1024
}
```
→ AgentLoop 把 final 塞进 RunResult，循环结束。

判定逻辑很简单：`if step.final is not None: break`。

## 七、Provider Protocol：内核不关心底下是谁

```python
# llm/base.py
class Provider(Protocol):
    def think(self, task: str, history: list[dict], tools: list[ToolSpec]) -> Step: ...
```

只要实现这一个方法，就能插进 AgentLoop。现在有两个实现：

| 实现 | 位置 | 说明 |
|---|---|---|
| OpenAIProvider | `llm/client.py:30` | 走 deepseek-chat，3 次重试（网络/限流） |
| MockProvider | `llm/client.py:91` | 按预置脚本吐 Step，不联网 |

将来要加 llama.cpp 本地推理、Anthropic、甚至自己的规则引擎，
只要写一个新的 Provider 实现就行——AgentLoop 代码一行不改。

## 八、Trace（全程可观测）

`TraceRecorder`（`trace/recorder.py`）**每一步都记**，落 JSONL：

```jsonl
{"ts": 1733623271.12, "phase": "task", "content": "请检查…"}
{"ts": 1733623271.45, "phase": "thought", "content": "先解包看看"}
{"ts": 1733623271.67, "phase": "tool_call", "tool": "unpack_submission", "args": {...}}
{"ts": 1733623272.12, "phase": "tool_result", "tool": "unpack_submission", "result": "[OK] 已解包…"}
...
{"ts": 1733623285.01, "phase": "final", "content": "结论：3 条违规"}
```

答辩价值：
1. **可以展示 trace 文件**：证明 Agent 不是黑盒，每一步都可审计；
2. **可以对比 E1/E2 的 trace**：看 single 在 case-12 上为什么漏判（跑完 6 步直接 final，没登记语义）。

## 九、SubAgent 和 AgentLoop 的关系

B4 Super Agent 集群里，**每个子 Agent 都是一个 AgentLoop 实例**，
只是 prompt 不一样（"你只判 R07"），工具清单更小（5 个工具而非 10 个）。

```python
# multi/subagents/agent.py
loop = AgentLoop(
    provider=provider,       # 每个子 Agent 独立的 Provider
    toolbox=SubAgentToolbox, # 共享 root 的轻量工具箱
    recorder=TraceRecorder(  # 每个子 Agent 独立的 trace
        trace_id=f"sub-{rule_id}",
        out_dir=self.trace_dir,
    ),
    budget=Budget(max_steps=8),  # 子 Agent 步数更紧
)
run_result = loop.run(task_text)
```

## 十、可能被问的问题（准备）

| 问题 | 回答 |
|---|---|
| 为什么用 while 循环不用递归？ | 循环好写、好控预算、好 trace。递归容易爆栈（虽然 14 步不会） |
| 为什么预算同时限 steps 和 tokens？ | 两个指标互补，防止单一边爆。实测有些 case 每步 token 很少但步数多，反之亦然 |
| 工具调用失败怎么处理？ | 记录 FAIL → 回灌可用工具列表 → 让模型重试。不自动重试工具（可能工具确实不存在） |
| history 会无限增长吗？ | 不会。max_tokens=80000 限制了上下文长度，Budget.exhausted() 会强制收工 |
| MockProvider 有什么用？ | pytest 和断网演示。不联网就能跑完整 AgentLoop，证明内核通路正确 |
| final 和 tool_calls 同时存在怎么办？ | 看 final 优先：`if step.final is not None: break`。tool_calls 会被忽略 |
