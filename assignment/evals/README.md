# 评测目录说明

## 目录结构

```
evals/
├── build_cases.py          生成 3 个示例 case（可重复运行）
├── compute_metrics.py      指标计算 + 两次运行对比
├── data/
│   └── {case_id}/
│       ├── requirement.md  老师的要求（纯文本，来自 docx/pdf 解析后的结果）
│       ├── submission.md   学生稿件
│       └── gold.json       人工标注真值：每条要求的正确判定
└── out/
    ├── metrics.json        指标明细（含逐条 mismatch）
    └── metrics_table.md    可直接贴进报告的 Markdown 表
```

`gold.json` 的字段：

```json
{
  "case_id": "case-01-missing-section",
  "description": "这份用例想测什么",
  "items": [
    {"item_id": "R7", "key": "测试与结果分析", "verdict": "缺失", "mandatory": true}
  ]
}
```

`key` 是匹配用的锚点：既可以是要求原文片段，也可以是要求的核心词。`compute_metrics.py` 先按
`source_quote` 包含关系匹配，匹配不到再用 `key` 里的实词匹配 `desc`。

## 三个示例 case

| case | 构造意图 | 期望系统表现 |
|---|---|---|
| case-01-missing-section | 没有「测试与结果分析」一节；参考文献只有 2 篇；文件名不合规 | 这几条判「缺失/部分达标」，其余达标 |
| case-02-format-violation | 文件名不含学号姓名；正文不足 2000 字；引用无正文标注 | 格式类判「缺失」，内容类达标 |
| case-03-compliant | 四章齐全、参考文献 3 篇、文件名规范 | 绝大多数达标；字数不足判「部分达标」 |

## 跑一次评测

```bash
# 1) 跑四种模式（同一个数据目录、同一批 case）
python scripts/run_eval.py --mode baseline          --out assignment/evals/out/run_baseline.json
python scripts/run_eval.py --mode baseline-evidence --out assignment/evals/out/run_baseline_evidence.json
python scripts/run_eval.py --mode pipeline          --out assignment/evals/out/run_pipeline.json
python scripts/run_eval.py --mode pipeline-noverify --out assignment/evals/out/run_noverify.json

# 2) 一起算指标并出对比表（--runs 可重复）
python assignment/evals/compute_metrics.py ^
    --runs assignment/evals/out/run_baseline.json ^
    --runs assignment/evals/out/run_baseline_evidence.json ^
    --runs assignment/evals/out/run_pipeline.json ^
    --runs assignment/evals/out/run_noverify.json
```

四种模式的用途：

| 模式 | 含义 | 用来回答 |
|---|---|---|
| `baseline` | 单段 prompt，一次调用直接判 | 对照组：只给 prompt 能做到多好 |
| `baseline-evidence` | 单段 prompt，但要求给原文证据 | 增益是不是只来自"多要了一步证据" |
| `pipeline` | 两段式（定位→判定）+ 规则覆盖 + 校准 + 验证 Agent | 当前系统的实际水平 |
| `pipeline-noverify` | 同上，但关掉验证 Agent | 验证 Agent 单独的贡献（只降级不翻案） |

单个模式支持 `--limit N`、`--only case-a,case-b`、`--resume` 续跑；
每次跑完的 JSON 会立即落盘，中途断掉也不会全丢。

`run_xxx.json` 的最小结构（`CheckResult.to_dict()` 的超集）：

```json
[{"case_id": "case-03-compliant",
  "rows": [{"item_id": "R7", "desc": "测试与结果分析", "source_quote": "报告需包含「测试与结果分析」一节",
            "verdict": "达标", "mandatory": true, "evidence_quote": "## 测试与结果分析"}]}]
```

## 两套数据

| 目录 | 规模 | 用途 |
|---|---|---|
| `data/` | 3 份（数据库课设） | 冒烟与指标脚本自测，跑得快 |
| `data_real/` | 12 份 / 12 个专业 / 116 条要求 | 主实验数据，见 `docs/05-构造集v2评测.md` |

`data_real/` 的 case 由 `cases_batch1.py`～`cases_batch3.py` 生成，含计算机、法学、
汉语言文学、数学、英语、物理、化学、经济、机械、医学、教育、新闻。
换成真实作业时目录结构不变，只需替换 `requirement.md` / `submission.md` / `gold.json`。

## 判定细则与自校验

- `判定细则.md`：四类判定的可执行定义（数量阈值、拆分规则、不适用条件）；
- `label_policy.py`：用细则校验 gold 里可机械判定的部分（整篇字数、文件名含学号）。

```bash
python evals/label_policy.py --data evals/data --data evals/data_real
```

## 评测协议（三条约定，影响所有指标）

1. **条目粒度**：一条要求含多个可独立判断的要素时必须拆开。抽取器 prompt 已写入该规则；
   不拆会与 gold 粒度不一致，一致率虚低。
2. **匹配方式**：允许多条 gold 共用一个预测条目（多对一）。一条预测覆盖多条要求是合理的，
   不应算漏检。
3. **数量口径**：全文类（"报告不少于 2000 字"）低于 50% 判缺失；章节类（"译文不少于 600 字"）
   只要该节存在就至少判部分达标，整节缺失才判缺失。章节按 Markdown 标题切分，
   文档标题（含"报告/说明书/论文"的一级标题）不算章节。

## 指标解读模板（每个 200 字以内，可直接贴进报告）

**条目抽取召回率 Recall = |P ∩ G| / |G|**
> 衡量"老师写的要求，被系统拆出来了几成"。低于 80% 说明抽取阶段漏了要求，典型原因是要求写在同一段里、没有编号，模型把两条并成一条。高于 95% 时仍要看不丢弃率：如果丢弃率同时很高，说明系统靠"大量丢弃"换来了高精度，实际漏检藏在了丢弃项里。

**硬性漏检率 Miss_mandatory**
> 只在 `mandatory=true` 的条目上算，比总召回更贴近实际后果——漏一条硬性要求，作业可能直接被退回。这个值高于 10% 就不能上线，因为它意味着"系统说你没问题，但老师会扣分"，是预检工具最不能犯的错。

**与人工标注一致率 Agreement 与 Cohen's kappa**
> 一致率只看"判定相同"，kappa 扣掉了"碰巧相同"的部分。一致率 85% 但 kappa 0.4，说明两个标注者/系统与人的分布差异大，一致性主要来自"大部分条目都达标"这个偏斜。kappa ≥ 0.6 才算实质一致，报告里两个数都要给。

**幻觉率 Hallucination**
> 引文无法在稿件原文中定位的比例，直接反映"模型编造证据"的程度。这个指标的分子由脚本做归一化子串校验得出，不依赖人工。高于 5% 时，报告里的"原文定位"就不可信了，用户会开始怀疑每一条证据——这是预检工具信誉的底线。
