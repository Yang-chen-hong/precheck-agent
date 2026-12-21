# 专业插件（跨专业知识与规则）

```
Precheck Agent 内核（通用）
  任务编排 / 工具调用 / 证据管理 / 评测 / 修复
        │  按专业加载
        ▼
plugins/<专业>/
  plugin.yaml      清单：id / name / majors / tools / components
  knowledge/       专业知识库
  rules/           规则文件（领域规则）
  eval/            评测集说明（指向 bench/assignment 评测数据）
  report/          报告模板
  tools.py         （可选）本专业的 MCP 工具：TOOLS = {name: (fn, description)}
```

## 内置插件

| id | 专业 | 说明 |
|---|---|---|
| `cs-course-design` | 计算机课程设计 | 代码/依赖/语法/文档结构；沿用 23 条规则与原有 12 个工具 |
| `lab-report` | 实验报告（物理/化学/生物/环境） | 八节结构、图1/图2/图3 引用；`check_lab_sections`、`check_lab_figures` |
| `math-modeling` | 数学建模 | 假设/符号/建模/求解/检验；`check_modeling_sections` |
| `general-assignment` | 其他专业 | 规则可自定义，要求现场抽 rubric（不预设规则） |

## 动态工具发现（MCP）

MCP server 启动时读取 `PRECHECK_PLUGIN`（或 `--plugin`）：
- 核心工具固定：`unpack_submission` / `list_files` / `read_text` / `search_text` / `reset_session` / `list_plugins`
- 专业工具按插件清单过滤：计算机插件才有 `check_python_syntax` / `check_requirements` / `run_deterministic_rules`；
  实验报告插件才有 `check_lab_sections` / `check_lab_figures`；数学建模插件才有 `check_modeling_sections`
- 不同专业调用 `tools/list` 拿到的工具集不同——这就是“动态工具发现”的实际意义

```powershell
# 默认 = 计算机课程设计
.venv\Scripts\python.exe -m precheck.mcp.server
# 实验报告
set PRECHECK_PLUGIN=lab-report && .venv\Scripts\python.exe -m precheck.mcp.server
# 数学建模
set PRECHECK_PLUGIN=math-modeling && .venv\Scripts\python.exe -m precheck.mcp.server
```

验证（tools/list）：
```
.venv\Scripts\python.exe scripts\test_mcp.py
```

## 怎么加一个新专业插件

1. 复制 `plugins/general-assignment/` 为 `plugins/<your-id>/`
2. 改 `plugin.yaml` 的 id/name/majors；把领域规则放到 `rules/checklist.yaml`；知识库放 `knowledge/`
3. 如需专用检查工具，在 `tools.py` 里写函数并导出 `TOOLS = {name: (fn, desc)}`
4. 启动时设 `PRECHECK_PLUGIN=<your-id>`，`tools/list` 就会出现你的工具

现有跨专业评测：`assignment/evals/data_real/real-01..12`（12 个专业案例，含 gold.json）。
