# 作业要求检查能力线（Assignment Checker）

> 这是本仓库的**第二条能力线**：把老师的一段作业要求，拆成条目化清单，在学生稿件里逐条找证据，
> 判定「达标 / 部分达标 / 缺失」，输出带原文定位的报告。
>
> 代码在 `src/precheck/assignment/`（13 个模块），本目录只放**交付物**：文档、评测数据、截图。

## 目录

| 路径 | 内容 |
|---|---|
| `docs/01-方案书.md` | 3000–4000 字方案书（可直接交） |
| `docs/02-答辩预演.md` | 15 个尖锐问题 + 回答 |
| `docs/03-实验结果.md` | 3 份构造集的结果 |
| `docs/04-集成说明.md` | 改动清单 / 5 分钟验证 |
| `docs/05-构造集v2评测.md` | 12 份跨专业逐 case 分析 |
| `docs/06-答辩PPT框架.md` | 14 页框架 + 演示脚本 |
| `docs/07-开发过程实录.md` | 12 天时间线、16 条踩坑、数字出处 |
| `docs/08-大白话讲项目.md` | 零基础版、名词词典、10 个追问答案 |
| `docs/09-演讲稿.md` | 逐页 15 分钟演讲稿 |
| `docs/10-GitHub代码地图.md` | 代码在哪、每块干什么、MCP 与 Skill 清单 |
| `evals/data/` | 3 份构造集（v1，24 条真值） |
| `evals/data_real/` | **12 份跨专业（v2，116 条真值）**，主力评测集 |
| `evals/compute_metrics.py` | 算四项指标（召回 / 漏检 / 一致率 / kappa） |
| `evals/label_policy.py` | 标注自校验（抓出过我 5 条错标） |
| `evals/判定细则.md` | 四类判定的可执行定义 |
| `evals/out/metrics_table.md` | 结果表（可直接贴报告） |
| `screenshots/` | 6 张真机截图（登录 / 工作台 / 表单 / 报告 / 技能 / 基座对话） |

## 核心结果（12 份 / 116 条）

| 方法 | 召回 | 硬性漏检 | 一致率 | kappa | 幻觉率 |
|---|---|---|---|---|---|
| 单段 prompt（baseline） | 82.8% | 5.2% | 57.3% | 0.347 | — |
| **两段式（本实现）** | **88.8%** | **2.6%** | **75.7%** | **0.596** | **0.0%** |

复现：

```bash
python -m precheck.assignment_cli --case-dir assignment/evals/data_real --out /tmp/two.json --mode two-stage
python assignment/evals/compute_metrics.py --baseline /tmp/base.json --improved /tmp/two.json
python assignment/evals/label_policy.py --data assignment/evals/data --data assignment/evals/data_real
```

## 和开源基座的关系

这套能力同时以**扩展形式**装在 DeepTutor 上（13 个模块 + 1 个 Skill，0 处改框架代码）：

- 代码：https://github.com/Yang-chen-hong/DeepTutor/tree/feature/assignment-checker
- 技能：`deeptutor/skills/builtin/assignment-checker/SKILL.md`

本仓库是**主入口**：平台能跑、能演示；基座仓库用来证明这套能力不绑死在自己的应用里。

## 设计要点（三句话）

1. **两段式**：先定位证据，再只凭证据判定 —— 第二步看不到全文，模型没东西可编。
2. **三道闸**：抽不到原文的要求丢弃；引文必须在稿子里能找到；判定只吃证据。
3. **可数的事交给代码**：文件名、全文/章节字数用代码算，模型只判语义。
