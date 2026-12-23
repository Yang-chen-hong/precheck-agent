# Precheck Agent · 课程设计提交包预检

> 一句话：**把老师给的交付要求写成可执行规则**的 Agent。
> 学生交之前自查，教师收上来批量预检；自动修复会先问你，修坏了能回滚。

## 它做什么（定位）

面向高校课程设计/大作业的**提交物质量门禁**（Submission Quality Gate）。

不做什么：不做在线判题、不做查重、不做评分给分。只做"是否符合交付要求"——
黑白分明，没有学术争议。

## 核心特性（Day 10：10 本地工具 / 12 MCP 工具 / 23 条规则 / 双专业规则集 / 16 份基准集 / 自适应路由 / Super Agent 集群）

- 🎯 **规则 + LLM 双通道**：确定性规则抓格式缺失（零误报），LLM 抓内容不达标（带置信度）
- 🛠️ **T-A-O 工作循环**：显式 Thought → Action → Observation，带预算与三个终止条件
- 🔌 **MCP 动态工具发现**：运行时 `list_tools`，加工具不用改内核（Day 3 接 stdio）
- ✅ **审批 + 回滚**：危险写操作先审批，修坏了一键还原
- 🕸️ **Super Agent 集群**：复杂包拉起多子 Agent 并行检查，简单包自动降级
- 📚 **可回放 trace**：每次检查的思考/动作/观察全落盘，可逐帧回放
- 🧪 **自评测**：**21 份**基准集（编程类 18 + 跨专业 3，含 5 份对抗样本，62 条缺陷真值）
  + 真值可达性校验 + E1 消融（规则 / LLM / 混合 / 自适应路由，N=3，见 `docs/09`）

## 快速开始

```powershell
# 一键：建 venv、装依赖、生成基准包、跑两个校验脚本
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1

# 如果你的 Python 不在这个路径，指定解释器：
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Python "C:\Users\你\AppData\Local\Programs\Python\Python310\python.exe"

# 激活环境
.venv\Scripts\Activate.ps1

# 配 key
copy .env.example .env
# 编辑 .env 填入 DEEPSEEK_API_KEY

# 跑一次预检（--mock 不联网，先验证通路）
precheck check ./bench/cases/case-04_nested.zip --mock --report reports\demo.md

# 回放 trace（答辩演示用）
precheck trace traces\<trace_id>.jsonl

# 起 Web + HTTP API（浏览器打开 http://127.0.0.1:8000）
precheck serve --port 8000
```

> ⚠️ 本机 `python` 不在 PATH（`where python` 为空），所以不要直接照抄 `python -m venv`；
> 用 `scripts/setup.ps1`，或写全解释器路径。

### 单独跑校验

```powershell
python bench/gen_cases.py --verify     # 重建基准包 + healthy 包自检
python bench/validate_truth.py         # 真值 ↔ 规则清单 四项一致性校验
python bench/check_deterministic.py    # 确定性规则回归（复用引擎，对比真值）
python -m pytest -q                    # 64 项离线测试
python bench/ablation_e1.py --configs rules   # E1 消融：规则-only（免费），加 llm,hybrid 需 key
precheck scan bench/cases/case-02_medium.zip --report reports/case-02.md
                                       # 只跑规则层，秒出 markdown 报告
```

## 目录结构

```
src/precheck/
  kernel/      T-A-O 主循环、预算、规划、反思
  llm/         多后端适配（DeepSeek / Qwen / Ollama / mock）
  tools/       ToolBox 协议 + LocalToolbox（10 工具）+ MCPToolbox（stdio 客户端）
  trace/       trace 落盘与回放
  multi/       Super Agent 调度 + 4 子 Agent
  rules/       23 条规则 checklist.yaml + engine.py + report.py
  api.py       FastAPI + SSE
  cli.py       Typer CLI
src/precheck/mcp/  MCP Server（stdio）+ approval 审批回滚
bench/         基准集 + 真值校验 + 确定性空跑 + 消融实验
docs/          过程文档（00 规则 / 01 竞品 / 06 开发日志 …）
demo/          录屏、截图
scripts/       setup.ps1 一键环境
tests/         64 项离线测试
```

## 四条硬性要求映射

| 老师要求 | 我的实现 |
|---|---|
| ① T-A-O 工作循环 | `kernel/loop.py` 显式状态机，三终止条件 |
| ② MCP + 工具调用 | `src/precheck/mcp/server.py` 暴露 12 个工具，运行时 `list_tools` 动态发现 |
| ③ 多入口 | `cli.py` / `api.py` / Web 页面共用 `pipeline.scan_zip`，测试断言三者结论一致 |
| ④ Super Agent 加分 | 4 子 Agent + 黑板 + 降级 + 自适应路由 |

## 技术选型

自研 Python 轻内核（~600 行）+ 官方 MCP SDK + 原生 HTML + SSE。
DeepSeek-V3 主力，Qwen 备，Ollama 本地兜底（断网也能答辩）。

**框架越薄，答辩越稳。**

## 日程

- 12/03 — 定题、建仓、抄规则、基准集、竞品表 ✅
- 12/03 夜 — truth 语义对齐 + 严重度单源 + docs 来源更正 ✅
- 12/04 — 规则引擎 23 条 + 报告生成 ✅
- 12/05 — MCP Server（stdio）+ MCPToolbox
- 12/06 — 规则引擎 + 报告
- 12/07 — Super Agent
- 12/08 — API + Web
- 12/05 — 基准集扩到 12 份 + E1 全量固化 ✅
- 12/06 — 自适应路由 + case-12 + E1 N=3 重复 ✅
- 12/08 — Super Agent 集群（4 子 Agent + 黑板 + 投票 + 降级），v2 修复子 Agent 逐词搜索 ✅
- 12/09 — E2/E5 消融 + 重复实验
- 12/10 — 稳定性 + 调试记录
- 12/11 — 文档整理 + README
- 12/12 — 录屏 + 干净环境验证
- 12/13 — PPT + 20 题演练 + 冻结
- 12/14 — 答辩

## 许可证

MIT

---

## 两条能力线（本仓库）

| 能力线 | 做什么 | 代码 | 交付物 |
|---|---|---|---|
| ① 提交包预检 | 按 23 条规则检查课程设计提交包 | `src/precheck/rules/`、`kernel/`、`multi/` | `docs/00–12` |
| ② 作业要求检查 | 老师的一段要求 → 逐条清单 → 在稿件里找证据 → 判定与报告 | `src/precheck/assignment/`（13 模块） | **`assignment/`**（docs 01–10、evals、screenshots） |

两条线共用同一个 T-A-O 内核、同一套 LLM 接口、同一个 Web 工作台。

### 仓库怎么组织

```
precheck-agent/                ← 主入口：平台 + 两条能力线 + 全部交付物
├── src/precheck/              代码（assignment/ 是作业检查的 13 个模块）
├── docs/                      预检线文档 00–12
└── assignment/                作业检查线交付物
    ├── docs/                  01 方案书 … 10 GitHub 代码地图
    ├── evals/                 12 份跨专业评测集 + 指标脚本 + 结果
    └── screenshots/           6 张真机截图

DeepTutor（fork）              ← 开源基座：同一套能力以扩展形式装入
└── feature/assignment-checker 分支：13 模块 + 1 个 Skill，0 处改框架代码
```

**为什么基座一定是独立仓库**：DeepTutor 是别人的 Apache-2.0 项目，GitHub 的 fork 机制天然产生一个独立仓库；
把 9 万个文件的上游代码并进来既没必要，也会丢掉 fork 关系与许可证归属。所以用「主仓库 + fork」两个仓库，
作业检查的**交付物（文档 / 评测 / 截图）全部并入本仓库**，不再单独占一个仓库。

---

## 部署到 Render（公网演示）

仓库自带 `render.yaml`，在 Render 里 **New → Blueprint** 选这个仓库即可一键创建：

| 配置项 | 值 |
|---|---|
| Runtime | Python 3.12 |
| Build Command | `pip install -r requirements.txt && pip install -e .` |
| Start Command | `uvicorn precheck.api:app --host 0.0.0.0 --port $PORT` |
| Health Check | `/healthz` |
| Plan | Free |

创建时需要填一个环境变量：`DEEPSEEK_API_KEY`（DeepSeek 的 API Key，不写进仓库）。
其余（`DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL`、`PRECHECK_SEED_DEMO`、`PRECHECK_TEACHERS`）已在 `render.yaml` 里给好默认值。

部署后的入口：

| 路径 | 说明 |
|---|---|
| `/` | 登录页（可选「我是学生 / 我是老师」） |
| `/teacher` | 教师端：项目化管理（项目 → 检查 / 分析） |
| `/assignment` | 「要求 + 稿件」单份演示 |

**免费实例的限制**（部署前先知道）：

- 闲置约 15 分钟后休眠，第一次访问要等约 1 分钟冷启动
- 实例磁盘是临时的：`users/`、`teacher_data/`、`reports/` 重启后不保留
  （需要持久化就升级付费实例并挂 Disk；再往后用户/Token/会话/项目记录应统一迁 PostgreSQL，
  共享缓存与分布式限流用 Redis —— 不要为过渡先迁一次 SQLite）
- 默认**不创建**演示账号：`render.yaml` 里 `PRECHECK_SEED_DEMO` 已设为 `0`，需要演示时临时改成 `1`，
  并在演示结束后改回、检查线上是否残留 `potato` 账号
- 教师端 `/teacher` 及其接口需要登录：项目按老师账号隔离（`teacher_data` 里带 `owner`），未登录访问会跳回登录页;
  配置 `PRECHECK_TEACHERS=alice,bob` 后只有名单内账号能进教师端（留空 = 所有登录账号都可以，课程演示用）

## 安全边界（当前版本做到哪一步）

| 能力 | 现状 |
|---|---|
| 身份认证 | `Authorization: Bearer <token>`，PBKDF2-SHA256（20 万轮 + 随机盐），token 7 天过期并落盘 |
| 退出与改密 | `POST /api/logout` 吊销当前 token；`POST /api/password` 改密后吊销该账号全部旧 token |
| 权限隔离 | 报告下载校验 owner；会话缓存按 `(user, sid)` 分桶、磁盘按用户目录；教师项目按 `owner` 过滤 |
| 限流 | 分级限流（登录 10/分、注册 10/5 分、AI 检查 10–30/分、普通查询 300/分）；登录失败 5 次锁 10 分钟 |
| 匿名面 | `/api/assignment/check` 只放行内置示例（每 IP 每小时 10 次）；上传自己的稿件必须登录 |
| 上传防护 | 单文件大小上限 + zip 炸弹防护（解压总量/文件数上限） |

已知不足：限流与登录锁定是**进程内**计数（多副本部署要换 Redis）；`users/`、`reports/`、
`teacher_data/` 是文件级持久化，免费实例的磁盘仍是临时的；密码策略只校验长度（≥6 位）。

安全提醒：公网演示不要传真实学生的作业与个人信息；API Key 只在 Render 控制台里填，别写进代码。

---

## 专业插件（跨专业，12/21）

内核通用，专业差异下沉为 `plugins/<id>/`（知识库 / 规则 / 检查工具 / 评测集 / 报告模板）。
内置：`cs-course-design`、`lab-report`、`math-modeling`、`general-assignment`。

MCP 工具会按插件动态装配——`tools/list` 随 `PRECHECK_PLUGIN` 变化：

```powershell
.venv\Scripts\python.exe scripts\test_mcp.py                                # 计算机：13 个工具
$env:PRECHECK_PLUGIN='lab-report';    .venv\Scripts\python.exe scripts\test_mcp.py   # 实验报告：10 个
$env:PRECHECK_PLUGIN='math-modeling'; .venv\Scripts\python.exe scripts\test_mcp.py   # 数学建模：9 个
```

插件说明：`plugins/README.md`；创新点与设计：`assignment/docs/17-跨专业插件体系.md`。

## 教师端选插件（12/21）

教师端「新建/编辑项目」弹窗新增**专业插件**下拉：不选=通用（只按老师要求检查）；
选专业插件后会自动带出该专业的默认检查模块（实验报告=完整性+规范，数学建模=对错+规范），
批量检查时把该插件 `knowledge/` 的知识库带进“要求抽取”的提示词。
