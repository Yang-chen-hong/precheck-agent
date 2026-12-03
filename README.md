# Precheck Agent · 课程设计提交包预检

> 一句话：**把老师给的交付要求写成可执行规则**的 Agent。
> 学生交之前自查，教师收上来批量预检；自动修复会先问你，修坏了能回滚。

## 它做什么（定位）

面向高校课程设计/大作业的**提交物质量门禁**（Submission Quality Gate）。

不做什么：不做在线判题、不做查重、不做评分给分。只做"是否符合交付要求"。

## 核心特性（Day 1 实现 12 条规则，Day 6 扩充到 23 条）

- 🎯 **规则 + LLM 双通道**：确定性规则抓格式缺失，LLM 抓内容不达标
- 🛠️ **T-A-O 工作循环**：显式 Thought → Action → Observation，带预算与终止条件
- 🔌 **MCP 动态工具发现**：运行时 list_tools，加工具不用改内核
- ✅ **审批 + 回滚**：危险写操作先审批，修坏了一键还原
- 🕸️ **Super Agent 集群**：复杂包拉起多子 Agent 并行检查，简单包自动降级
- 📚 **可回放 trace**：每次检查的思考/动作/观察全落盘，可逐帧回放
- 🧪 **自评测**：4 份"带病提交包"基准集（healthy + mild + medium + severe）+ 4 组消融实验（Day 9 扩充到 12 份）

## 快速开始

```powershell
# 1. 建虚拟环境 + 装依赖（PowerShell）
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .

# 2. 配 key
copy .env.example .env
# 编辑 .env 填入 DEEPSEEK_API_KEY

# 3. 生成基准包（首次 clone 下来要跑）
python bench/gen_cases.py --verify

# 4. 跑一次预检
precheck check ./bench/cases/healthy_submission.zip --report

# 5. 启动 Web 可视化
precheck web --port 8000
```

## 目录结构

```
src/precheck/
  kernel/      T-A-O 主循环、预算、规划、反思
  llm/         多后端适配
  tools/       MCP 客户端、工具注册、审批回滚
  trace/       trace 落盘
  multi/       Super Agent 调度 + 4 子 Agent
  rules/       23 条规则 YAML + 引擎
  api.py       FastAPI + SSE
  cli.py       Typer CLI
mcp_servers/   MCP Server（stdio）
bench/         基准集 + 消融实验
docs/          10 份过程文档（Day1 开始写）
demo/          录屏、截图
```

## 四条硬性要求映射

| 老师要求 | 我的实现 |
|---|---|
| ① T-A-O 工作循环 | `kernel/loop.py` 显式状态机 |
| ② MCP + 工具调用 | `mcp_servers/precheck_server.py` 8 工具，动态发现 |
| ③ 多入口 | CLI / HTTP API / Web 共用 Runtime |
| ④ Super Agent 加分 | 4 子 Agent + 黑板 + 降级 |

## 技术选型

自研 Python 轻内核（~600 行）+ 官方 MCP SDK + 原生 HTML + SSE。
DeepSeek-V3 主力，Qwen 备，Ollama 本地兜底。

**框架越薄，答辩越稳。**

## 日程

- 12/03 — 定题、建仓、抄规则 ✅ 今日
- 12/04 — 内核骨架
- 12/05 — MCP Server + 8 工具
- 12/06 — 规则引擎 + 报告
- 12/07 — Super Agent
- 12/08 — API + Web
- 12/09 — 基准集 + 消融
- 12/10 — 稳定性 + 调试记录
- 12/11 — 文档整理 + README
- 12/12 — 录屏 + 干净环境验证
- 12/13 — PPT + 20 题演练 + 冻结
- 12/14 — 答辩

## 许可证

MIT
