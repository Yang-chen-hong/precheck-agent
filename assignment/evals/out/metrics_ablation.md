# 消融与验证实验（12 份 / 12 专业 / 116 条 gold）

数据：`assignment/evals/data_real`（与 `bench/assignment/data_real` 同一份）
模型：DeepSeek（服务端 `.env` 配置），judge/locate 温度 0.1
跑法：`scripts/run_eval.py` 四种模式各跑一轮，`compute_metrics.py` 汇总

| 方式 | 召回 | 硬性漏检 | 一致率 | kappa | 幻觉率 | 引文数 |
|---|---|---|---|---|---|---|
| 直接问（baseline） | 79.3% | 6.1% | 59.8% | 0.365 | — | 0 |
| 要求给出证据（仍看全文） | 79.3% | 6.1% | 63.0% | 0.402 | 0.0% | 50 |
| 两段式 + 规则覆盖 + 验证 Agent | **81.0%** | **5.2%** | **81.9%** | **0.695** | 0.0% | 159 |
| 两段式但不做验证（消融） | 80.2% | 6.1% | 74.2% | 0.583 | 0.0% | 154 |

## 怎么读这张表

- **增益主要来自「两段式」**：把"找证据"和"下判定"拆开、并且判定时看不到全文，一致率从 59.8%（单段）升到 81.9%，kappa 从 0.365 升到 0.695。只要求模型顺带给证据（第二行）几乎没有帮助，说明关键不是"多问一句"，而是"判定阶段不再接触全文"。
- **验证 Agent 不改判定**：按设计它只下调置信度、置人工复核，不翻案。本轮 12 份里它标了 3 条存疑（模型复核反对 2 条 + 自洽核验 1 条），判定本身未变；第四行与第三行的差异（74.2% vs 81.9%）来自两次独立采样（抽取条目 172 vs 176 条），不能当作验证 Agent 的增益，也不能当作损失。
- **幻觉率 0.0% 是修出来的**：修复前同一套代码跑出 21.3%，原因是规则通道为了让报告可读，把「章节标题：正文」和「多行用 / 连接」拼成引文，拼接串在原文里不连续，按"能否逐字定位"口径即算编造。现在统一回退成原文连续片段（`schemas.contiguous_quote`），155 条引文全部可逐字核对。
- **复核标记还不够准**：运维口径下整体判错 17/94（18.1%），8 条存疑里错 1 条（12%），存疑标记没有富集错误——样本太小，只能说明"没有反作用"，不能说"复核有效"。

## 主要错误形态（17 条）

| gold → 系统 | 条数 | 含义 |
|---|---|---|
| 达标 → 部分达标 | 9 | 偏严：要求含多个要素时，系统只认到其中一部分 |
| 缺失 → 部分达标 | 5 | 偏松：要求写得含糊，系统把相邻内容当成部分满足 |
| 部分达标 → 达标 | 2 | 偏松 |
| 缺失 → 达标 | 1 | 偏松 |

偏严占一半以上，下一步优先调判定粒度（要素级拆分 + 规则覆盖），而不是继续扩数据集。

## 复现

```bash
python scripts/run_eval.py --mode baseline          --out assignment/evals/out/run_baseline.json
python scripts/run_eval.py --mode baseline-evidence --out assignment/evals/out/run_baseline_evidence.json
python scripts/run_eval.py --mode pipeline          --out assignment/evals/out/run_pipeline.json
python scripts/run_eval.py --mode pipeline-noverify --out assignment/evals/out/run_noverify.json
python assignment/evals/compute_metrics.py ^
  --runs assignment/evals/out/run_baseline.json ^
  --runs assignment/evals/out/run_baseline_evidence.json ^
  --runs assignment/evals/out/run_pipeline.json ^
  --runs assignment/evals/out/run_noverify.json
```
