# E1 消融结果（规则 / LLM / 混合 / 自适应路由）

> 生成：`python bench/ablation_e1.py --configs auto_safe --repeat 1`
> case 集合：case-01, case-02, case-03, case-04, case-05, case-06, case-07, case-08, case-09, case-10, case-11, case-12, case-13, case-14, case-15, case-16, case-17, case-18, case-19, case-20, healthy；仅单一配置
> 每个配置重复 1 次；区间为 min–max，括号内为均值。

## 汇总（微平均）

| 配置 | 用例数 | 召回 | 精确率 | 总 token | 总步数 |
|---|---|---|---|---|---|
| auto_safe | 21 | 98% | 88% | 372638 | 134 |

## 逐 case 明细（第 1 次重复）

| 配置 | case | 召回 | 精确率 | 报出 | 真值 | 漏检 | 误报 | token |
|---|---|---|---|---|---|---|---|---|
| auto_safe | case-01 | 100% | 100% | 5 | 5 | — | — | 20476 |
| auto_safe | case-02 | 100% | 100% | 9 | 9 | — | — | 28621 |
| auto_safe | case-03 | 100% | 100% | 11 | 11 | — | — | 36238 |
| auto_safe | case-04 | — | — | 0 | 0 | — | — | 10249 |
| auto_safe | case-05 | 100% | 100% | 5 | 5 | — | — | 16687 |
| auto_safe | case-06 | 100% | 100% | 3 | 3 | — | — | 11667 |
| auto_safe | case-07 | 100% | 100% | 2 | 2 | — | — | 10732 |
| auto_safe | case-08 | 100% | 100% | 2 | 2 | — | — | 14329 |
| auto_safe | case-09 | 100% | 100% | 1 | 1 | — | — | 10219 |
| auto_safe | case-10 | 100% | 100% | 2 | 2 | — | — | 11247 |
| auto_safe | case-11 | 100% | 100% | 3 | 3 | — | — | 10582 |
| auto_safe | case-12 | 100% | 100% | 4 | 4 | — | — | 38935 |
| auto_safe | case-13 | 100% | 40% | 5 | 2 | — | R07,R08,R09 | 22774 |
| auto_safe | case-14 | 100% | 100% | 5 | 5 | — | — | 19263 |
| auto_safe | case-15 | 100% | 100% | 1 | 1 | — | — | 10566 |
| auto_safe | case-16 | — | 0% | 3 | 0 | — | R07,R08,R10 | 31534 |
| auto_safe | case-17 | 100% | 80% | 5 | 4 | — | R10 | 11304 |
| auto_safe | case-18 | — | 0% | 1 | 0 | — | R09 | 25533 |
| auto_safe | case-19 | 100% | 100% | 2 | 2 | — | — | 10818 |
| auto_safe | case-20 | 0% | — | 0 | 1 | R10 | — | 10756 |
| auto_safe | healthy | — | — | 0 | 0 | — | — | 10108 |

> 召回/精确率为 — 表示该 case 无可判定项（如健康包、套目录包），不是 100%。
