# GitHub 代码地图：哪个文件在哪、每块代码干什么、做了哪些 MCP 和 Skill

> 答辩时老师问"这段代码在哪写的""你做了什么 MCP""技能是怎么加的"，翻这一份就够。
> 三个仓库都已推送到 GitHub，下面的路径都能直接打开。

---

## 0 仓库一览（两个，不是三个）

| 仓库 | 地址 | 是什么 |
|---|---|---|
| **precheck-agent** | https://github.com/Yang-chen-hong/precheck-agent | 主入口：平台 + 两条能力线 + 全部交付物 |
| **DeepTutor**（fork） | https://github.com/Yang-chen-hong/DeepTutor/tree/feature/assignment-checker | 开源基座 + 扩展分支（同一套能力装进别人的框架） |

作业检查的文档、评测集、截图都已并入主仓库的 `assignment/` 目录：

```
precheck-agent/
├── src/precheck/assignment/     13 个模块（代码）
├── assignment/docs/             01 方案书 … 10 GitHub 代码地图
├── assignment/evals/            12 份跨专业评测 + 指标脚本 + 结果
└── assignment/screenshots/      6 张真机截图
```

> 早期还有一个 `deeptutor-assignment` 仓库，内容与上面 `assignment/` 相同，是合并前的镜像，可以忽略。

## 1 仓库一：precheck-agent（自研平台）

### 1.1 顶层结构

```
precheck-agent/
├── src/precheck/          核心代码（下面逐块说明）
├── tests/                 8 个测试文件，共 98 项
├── docs/                  14 份文档
├── bench/                 规则基准包（提交包样本）
├── scripts/               启动、MCP 测试、文档打包脚本
├── web/                   前端资源
└── pyproject.toml         依赖声明（含 fsrs、rapidfuzz）
```

### 1.2 代码逐块说明

**内核层（T-A-O 主循环，项目核心）**

| 文件 | 干什么 |
|---|---|
| `kernel/loop.py` | **T-A-O 主循环**：想一想 → 做一步 → 看结果，三种终止条件。答辩要能默写这一段 |
| `kernel/budget.py` | 预算：步数 / token / 时间，超了就停 |
| `llm/base.py` | LLM 层数据结构：Step、ToolCall、ToolSpec |
| `llm/client.py` | 模型调用封装（OpenAI 兼容） |

**工具层**

| 文件 | 干什么 |
|---|---|
| `tools/base.py` | 工具箱抽象 + 本地实现，**8 个工具**（解包、读文件、搜关键词、语法检查…） |
| `tools/mcp_box.py` | **MCPToolbox**：通过 stdio 连 MCP Server，让"工具可替换"落地 |

**MCP 层**

| 文件 | 干什么 |
|---|---|
| `mcp/server.py` | **MCP Server（stdio）**，把工具箱暴露成 MCP 标准工具，共 12 个（见 1.3） |

**规则与多 Agent**

| 文件 | 干什么 |
|---|---|
| `rules/engine.py` | 确定性规则引擎（23 条规则的执行体） |
| `rules/checklist.yaml` | 规则数据：每条规则的判据、严重度 |
| `multi/orchestrator.py` | 多 Agent 编排器（子 Agent 并行 + 汇总） |
| `multi/blackboard.py` | 黑板：子 Agent 之间唯一的共享通道 |
| `multi/subagents/agent.py` | 单规则子 Agent |
| `multi/subagents/toolbox.py` | 子 Agent 专用工具箱（只读、窄权限） |

**流水线与入口**

| 文件 | 干什么 |
|---|---|
| `pipeline.py` | 扫描流水线：CLI / API / Web 共用同一份实现 |
| `router.py` | 自适应路由：先跑零成本规则，再决定要不要上模型 |
| `report.py` | 把检查结果渲染成 Markdown 报告 |
| `approval.py` | 审批状态机 + 文件快照回滚（写操作前先备份） |
| `trace/recorder.py` | 每步落盘一行 JSONL，可回放 |
| `cli.py` | 命令行入口：`precheck check / trace / version` |
| `config.py` | 配置读取（不依赖 python-dotenv） |

**Web 与对话**

| 文件 | 干什么 |
|---|---|
| `api.py` | HTTP API + Web 页面（工作台、登录、会话、流式对话） |
| `chat.py` | 提交包预检的对话层（能追问） |
| `assignment_api.py` | 作业检查的 Web 入口（`/assignment` 页 + `/api/assignment/*`） |
| `assignment_chat.py` | 作业检查的对话层（6 个工具 + 流式回答） |
| `materials.py` | 资料 → 摘要 |
| `timetable.py` | 课表截图 → 课程列表（OCR） |

**作业检查内核（13 个模块，和基座里是同一份代码）**

| 文件 | 干什么 |
|---|---|
| `assignment/schemas.py` | 数据结构（Rubric/Item/Evidence/Report）+ 引文校验 |
| `assignment/requirement_extractor.py` | **要求抽取**：老师的要求 → 条目化清单 |
| `assignment/evidence_locator.py` | **第一段判定**：在稿件里定位证据 |
| `assignment/judge.py` | **第二段判定**：只凭证据下结论 |
| `assignment/format_checks.py` | **确定性事实**：文件名、全文/章节字数 |
| `assignment/pipeline.py` | 串起：解析 → 抽取 → 定位 → 判定 → 报告 |
| `assignment/report.py` | 报告渲染（三段式：总览 / 明细 / 优先清单） |
| `assignment/intent.py` | 意图判断（检查 / 提醒 / 普通对话） |
| `assignment/learning_loop.py` | 闭环：薄弱项 → 补练题 → 1/3/7 天队列（第 4 次用 FSRS） |
| `assignment/reminders.py` | 截止提醒：解析 deadline，建基座 cron 任务 |
| `assignment/baseline.py` | 对照组：单段 prompt 一次判完 |
| `assignment/llm.py` | 模型适配（默认走基座配置，可用环境变量覆盖） |

### 1.3 MCP：我做了什么

**一个符合协议的服务端，stdio 传输**，文件是 `src/precheck/mcp/server.py`。

为什么选 stdio：不用起 HTTP 服务，内核用 subprocess 拉起 `python -m precheck.mcp.server`，通过 stdin/stdout 通信。

暴露的工具（**8 个核心 + 4 个会话/语义**）：

| # | 工具名 | 作用 |
|---|---|---|
| 1 | `unpack_submission` | 解压提交包到沙箱，返回目录树（必须先调） |
| 2 | `list_files` | 列出包内全部文件与大小 |
| 3 | `read_text` | 读某个文本文件（默认 2000 字） |
| 4 | `search_text` | 关键词搜索，返回"文件:行号:内容" |
| 5 | `check_python_syntax` | 对包内 .py 做语法检查 |
| 6 | `read_docx_headings` | 解析 docx 标题层级，判断章节是否齐全 |
| 7 | `check_filename_rules` | 文件名是否含学号（8 位以上数字） |
| 8 | `check_requirements` | requirements.txt 是否存在/为空/几条依赖 |
| 9 | `run_deterministic_rules` | 一次跑完 19 条确定性规则 |
| 10 | `record_semantic_verdict` | 记录一条语义判定结果 |
| 11 | `get_semantic_verdicts` | 取出本次会话的语义判定 |
| 12 | `reset_session` | 清空沙箱，准备下一份 |

**关键设计**：Server 持有一个全局 Toolbox，解包后状态保留给后续工具；所有工具只读，写操作留给审批后的 `apply_fix`。

现场演示（一条命令就能列出工具清单）：

```powershell
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"test","version":"0"}}}' | .venv\Scripts\python.exe -m precheck.mcp.server
```

测试在 `tests/test_mcp_box.py`，另有 `scripts/test_mcp.py`、`scripts/test_mcp_sdk.py` 做端到端验证。

### 1.4 文档（docs/）

| 文件 | 内容 |
|---|---|
| `00-提交包清单与规则库.md` | 23 条规则的定义 |
| `01-选题与竞品对比.md` | 选题理由、和 RATAS 等的区别 |
| `02-架构设计.md` | 整体架构 |
| `03-T-A-O内核设计.md` | 内核循环细节 |
| `04-MCP工具协议.md` | **MCP 协议与 12 个工具** |
| `05-多Agent调度协议.md` | 黑板与编排 |
| `06-开发日志.md` | 逐日记录 |
| `07-调试记录.md` | 踩坑与修法 |
| `08-版本变更.md` | 版本历史 |
| `09-消融与对比实验.md` | 3 份构造集消融 |
| `10-答辩问答准备.md` | 问答 |
| `11-错题本.md` | 错题沉淀 |
| `12-双能力线融合.md` | 预检 + 作业检查的融合设计 |
| `合集.md` | 以上合并版 |

---

## 2 仓库二：DeepTutor fork（基座扩展）

分支：`feature/assignment-checker`，基于上游 `9fb92e0 Release v1.7.6`。

### 2.1 我的 5 个提交

| 提交 | 内容 |
|---|---|
| `eac6689` | 新增作业要求检查能力线（13 模块 + Skill） |
| `b77fb2d` | 补 12 份跨专业 case 与指标协议 |
| `ee9c552` | 判定细则 + gold 自校验（更正 5 条标注） |
| `6fd9261` | 章节级字数确定性判定 |
| `a813a9e` | 本地字体加载 + deepseek 配置模板 |

### 2.2 新增目录：`deeptutor/assignment/`（13 个模块）

和 precheck 里的 `assignment/` **是同一份代码**，只是宿主不同。各文件职责见上面 1.2 最后一张表。

### 2.3 Skill：`deeptutor/skills/builtin/assignment-checker/SKILL.md`

这是**给基座加技能的唯一入口**。文件开头的 frontmatter：

```yaml
---
name: assignment-checker
description: 当用户上传了老师的作业要求（PDF/Word/文字），并要求检查自己的
  完成稿是否达标、能否提交、还差什么时使用。典型触发："帮我看看这份作业能拿
  多少分""老师要求的我都写了吗""这稿子还差什么才能交"。
license: Apache-2.0
metadata:
  tags: assignment, rubric, grading, study
  deeptutor-requires-bins: python
---
```

`description` 就是**触发词**——模型靠它判断"这个请求该不该用这个技能"。

正文写了 8 个步骤，每步调用哪个函数：

```
1 确认输入（要求 + 稿件，缺一个就问用户要）
2 解析 parse_document(path)
3 抽取 extract_requirement(requirement_text)
4 定位 locate_evidence(rubric.items, submission_text)
5 判定 judge_items(pairs)      ← 只传条目 + 证据，不传全文
6 渲染 render_markdown(report)
7 闭环 run_learning_loop(...)   （可选）
8 提醒 plan_from_deadline + create_reminders（可选）
```

还写了"**不要用**在什么情况"：只问怎么写、问概念、闲聊——那些走普通对话。

基座自带的其他 5 个技能（可以对比着讲"技能机制"长什么样）：`docx`、`pdf`、`pptx`、`xlsx`、`skill-creator`。

### 2.4 唯一改动过的基座文件

`web/app/layout.tsx` —— 去掉了 `next/font/google` 的 Geist/Lora 加载，换成本地字体栈。
原因：这台电脑连不上 Google Fonts，`next build` 直接失败。**代码逻辑没改**，只有字体来源。

---

## 3 交付目录：`assignment/`（文档 + 评测 + 截图）

```
deeptutor-assignment/
├── extension/deeptutor/assignment/   13 个模块的副本（方便单独阅读）
├── evals/                            评测：数据 + 脚本 + 细则
│   ├── data/                         3 份构造集（v1）
│   ├── data_real/                    12 份跨专业（v2，主力）
│   ├── compute_metrics.py            算四项指标
│   ├── label_policy.py               标注自校验（抓过我 5 条错标）
│   ├── build_cases.py / cases_batch1~3.py   生成构造集
│   ├── sync_numbers.py               文档里的数字同步脚本
│   └── 判定细则.md                    四类判定的可执行定义
├── docs/                             9 份文档 + shots 截图
├── demo/server.py                    不依赖基座的演示服务
├── scripts/verify_in_base.py         在基座环境里验证扩展
└── tests/                            单元测试
```

### 3.1 文档清单

| 文件 | 用途 |
|---|---|
| `01-方案书.md` | 3000–4000 字方案书（可直接交） |
| `02-答辩预演.md` | 15 个尖锐问题 + 回答 |
| `03-实验结果.md` | 3 份构造集结果 |
| `04-集成说明.md` | 改动清单 / 5 分钟验证 |
| `05-构造集v2评测.md` | 12 份跨专业逐 case 分析 |
| `06-答辩PPT框架.md` | 14 页框架 + 演示脚本 |
| `07-开发过程实录.md` | 12 天时间线、16 条踩坑、数字出处 |
| `08-大白话讲项目.md` | 零基础版、名词词典、10 个追问答案 |
| `09-演讲稿.md` | 逐页 15 分钟演讲稿 |
| `docs/shots/*.png` | 6 张真机截图（登录 / 工作台 / 表单 / 报告 / 技能 / 基座对话） |

### 3.2 评测数据

| 目录 | 规模 | 用途 |
|---|---|---|
| `evals/data/` | 3 份 / 24 条 | 第一轮验证（v1） |
| `evals/data_real/` | 12 份 / 116 条 | 主力评测（v2），跨 11 个专业 |

每份 case 三个文件：`requirement.md`（老师要求）、`submission.md`（学生稿）、`gold.json`（人工真值）。

---

## 4 功能 → 代码 对照表（老师问"这个功能在哪"时用）

| 功能 | 文件 | 关键函数 |
|---|---|---|
| 把要求拆成清单 | `assignment/requirement_extractor.py` | `extract_requirement()` |
| 在稿件里找证据 | `assignment/evidence_locator.py` | `locate_evidence()` |
| 逐条判定 | `assignment/judge.py` | `judge_items()` |
| 文件名/字数判断 | `assignment/format_checks.py` | `check_filename()`、`count_words()` |
| 出报告 | `assignment/report.py` | `render_markdown()` |
| 复盘 + 补练 | `assignment/learning_loop.py` | `run_learning_loop()` |
| 截止提醒 | `assignment/reminders.py` | `plan_from_deadline()`、`create_reminders()` |
| 对照组 baseline | `assignment/baseline.py` | `judge_baseline()` |
| 对话追问（6 工具） | `assignment_chat.py` | `TOOLS`、`_run_tool()`、`stream_answer()` |
| 流式输出 | `api.py` + `assignment_chat.py` | `/api/chat/stream`、`stream_answer()` |
| MCP 服务 | `mcp/server.py` | 12 个 `@mcp.tool` |
| 规则引擎 | `rules/engine.py` | 19 条确定性规则 |
| 多 Agent | `multi/orchestrator.py` | `run_cluster()` |
| 课表 OCR | `timetable.py` | `recognize()` |
| 资料摘要 | `materials.py` | `summarize()` |

---

## 5 MCP 和 Skill 的区别（大概率会被问）

| | MCP | Skill |
|---|---|---|
| 是什么 | **工具协议**：把函数按标准暴露给任何 MCP 客户端 | **操作手册**：一段给模型看的自然语言流程 |
| 我做的 | `mcp/server.py`，12 个工具，stdio 传输 | `SKILL.md`，8 步流程 + 触发词 |
| 谁用 | 任何支持 MCP 的客户端（Claude Desktop、我的内核） | 基座里的模型，按 description 判断何时启用 |
| 解决什么 | "能调用什么" | "什么时候用、按什么顺序用" |
| 一句话 | 手和脚 | 操作说明书 |

**答辩可以说**：MCP 让我的工具能被别人的客户端调用；Skill 让基座的模型知道该在什么时候叫我这条能力线。一个是能力出口，一个是使用入口。

---

## 6 现场怎么指（三步）

1. **"代码在哪"** → 打开 https://github.com/Yang-chen-hong/DeepTutor/tree/feature/assignment-checker/deeptutor/assignment
2. **"这个功能怎么写"** → 打开对应文件（照第 4 节表查），比如 `requirement_extractor.py`，看 `extract_requirement()` 的 docstring
3. **"你怎么证明跑了"** → 打开 `deeptutor-assignment/evals/out/metrics_table.md`（两行数据）+ `docs/shots/` 截图

---

## 7 复现命令

```bash
# 1 跑 12 份评测
python extension/assignment_cli.py --case-dir evals/data_real --out evals/out/run_twostage.json --mode two-stage
python extension/assignment_cli.py --case-dir evals/data_real --out evals/out/run_baseline.json --mode baseline
python evals/compute_metrics.py --baseline evals/out/run_baseline.json --improved evals/out/run_twostage.json

# 2 校验标注与判定细则是否一致
python evals/label_policy.py --data evals/data --data evals/data_real

# 3 在基座环境验证扩展
.venv\Scripts\python scripts\verify_in_base.py

# 4 启动 MCP Server 并列出工具
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"0"}}}' | .venv\Scripts\python.exe -m precheck.mcp.server
```

---

## 8 一句话总结（被问"你 GitHub 上有什么"）

> 三个仓库：**自研平台**（能跑能演示）、**基座分支**（13 模块 + 1 个技能装进开源框架）、**评测与文档**（12 份数据、9 份文档、指标脚本）。
> 关键技术实现是 **MCP Server（12 个工具）** 和 **Skill（8 步流程）**，代码都在上面，路径写在最后一节。
