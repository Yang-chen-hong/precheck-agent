"""生成 evals 的 3 个示例 case（可重复运行，覆盖：故意缺失 / 格式违规 / 完全合规）。

用法：
    python evals/build_cases.py

产出：
    evals/data/case-01-missing-section/{requirement.md, submission.md, gold.json}
    evals/data/case-02-format-violation/...
    evals/data/case-03-compliant/...
"""

from __future__ import annotations

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent
DATA = ROOT / "data"


REQUIREMENT = """《数据库系统》课程设计提交要求

一、提交物
1. 提交课程设计报告一份，文件命名为「学号_姓名_课设报告.docx」。
2. 报告正文不少于 2000 字。
3. 同时提交源代码压缩包，包里要有 README 说明如何运行。

二、报告内容
4. 报告需包含「需求分析」一节，说明系统的功能需求与非功能需求。
5. 报告需包含「数据库设计」一节，给出 E-R 图或表结构设计。
6. 报告需包含「系统实现」一节，说明关键功能的实现思路。
7. 报告需包含「测试与结果分析」一节，给出测试用例与运行结果。

三、其他
8. 参考文献不少于 3 篇，正文中要有引用标注。
9. 请于 2026 年 10 月 20 日前提交，逾期不候。
"""

SUBMISSION_OK = """# 数据库课程设计报告

## 需求分析

本系统面向校园二手交易场景，功能需求包括商品发布、搜索、下单、评价四类；
非功能需求包括并发 100 用户时响应时间低于 2 秒、数据每日备份一次。

## 数据库设计

核心表为 user、item、order、review 四张表。user(id, name, campus) 存储用户；
item(id, seller_id, title, price, status) 存储商品；order(id, item_id, buyer_id, created_at)
记录订单；review(id, order_id, rating, comment) 记录评价。四张表通过外键关联，
item.seller_id 引用 user.id，order.item_id 引用 item.id。

## 系统实现

发布功能先写入 item 表再更新索引；搜索使用倒排索引按标题分词匹配；
下单在事务中同时写 order 并更新 item.status，避免超卖。

## 测试与结果分析

测试用例包括：并发下单 50 次无超卖；搜索关键词命中率 92%；
异常输入（价格为空）返回 400 而不写库。三类用例全部通过，平均响应 320 毫秒。

## 参考文献

[1] 王珊. 数据库系统概论. 高等教育出版社, 2014.
[2] Date C J. An Introduction to Database Systems. Addison-Wesley, 2003.
[3] 李强. 高并发场景下的库存一致性方案. 计算机应用, 2019.
"""

SUBMISSION_MISSING = """# 数据库课程设计报告

## 需求分析

系统面向校园二手交易，功能需求有商品发布与搜索，非功能需求要求响应快、数据安全。

## 数据库设计

使用 user、item、order 三张表。user 存用户，item 存商品，order 存订单。

## 系统实现

发布商品时写入 item 表；搜索按标题模糊匹配；下单写 order 表。

## 参考文献

[1] 王珊. 数据库系统概论. 高等教育出版社, 2014.
[2] Date C J. An Introduction to Database Systems. Addison-Wesley, 2003.
"""

SUBMISSION_FORMAT = """# 数据库课设

## 需求分析

功能需求包括发布、搜索、下单；非功能需求包括响应时间与数据备份。

## 数据库设计

四张表：user、item、order、review，通过外键关联。

## 系统实现

发布写 item 表，搜索用索引，下单用事务。

## 测试与结果分析

测试了并发下单与搜索命中率，均通过。

## 参考文献

[1] 王珊. 数据库系统概论. 高等教育出版社, 2014.
"""


CASES = {
    "case-01-missing-section": {
        "requirement": REQUIREMENT,
        "submission": SUBMISSION_MISSING,
        "submission_name": "报告.docx",
        "gold": {
            "case_id": "case-01-missing-section",
            "description": "故意缺失：没有「测试与结果分析」一节，参考文献只有 2 篇，文件名不合规",
            "items": [
                {"item_id": "R1", "key": "文件命名为学号_姓名_课设报告", "verdict": "缺失", "mandatory": True},
                {"item_id": "R2", "key": "正文不少于2000字", "verdict": "缺失", "mandatory": True},
                {"item_id": "R3", "key": "提交源代码压缩包与README", "verdict": "缺失", "mandatory": True},
                {"item_id": "R4", "key": "需求分析", "verdict": "达标", "mandatory": True},
                {"item_id": "R5", "key": "数据库设计", "verdict": "达标", "mandatory": True},
                {"item_id": "R6", "key": "系统实现", "verdict": "达标", "mandatory": True},
                {"item_id": "R7", "key": "测试与结果分析", "verdict": "缺失", "mandatory": True},
                {"item_id": "R8", "key": "参考文献不少于3篇且正文标注引用", "verdict": "部分达标", "mandatory": True},
            ],
        },
    },
    "case-02-format-violation": {
        "requirement": REQUIREMENT,
        "submission": SUBMISSION_FORMAT,
        "submission_name": "数据库课设.docx",
        "gold": {
            "case_id": "case-02-format-violation",
            "description": "格式违规：文件名不含学号姓名、正文不足 2000 字、引用无正文标注",
            "items": [
                {"item_id": "R1", "key": "文件命名为学号_姓名_课设报告", "verdict": "缺失", "mandatory": True},
                {"item_id": "R2", "key": "正文不少于2000字", "verdict": "缺失", "mandatory": True},
                {"item_id": "R3", "key": "提交源代码压缩包与README", "verdict": "缺失", "mandatory": True},
                {"item_id": "R4", "key": "需求分析", "verdict": "达标", "mandatory": True},
                {"item_id": "R5", "key": "数据库设计", "verdict": "达标", "mandatory": True},
                {"item_id": "R6", "key": "系统实现", "verdict": "达标", "mandatory": True},
                {"item_id": "R7", "key": "测试与结果分析", "verdict": "达标", "mandatory": True},
                {"item_id": "R8", "key": "参考文献不少于3篇且正文标注引用", "verdict": "部分达标", "mandatory": True},
            ],
        },
    },
    "case-03-compliant": {
        "requirement": REQUIREMENT,
        "submission": SUBMISSION_OK,
        "submission_name": "202530224014_杨陈宏_课设报告.docx",
        "gold": {
            "case_id": "case-03-compliant",
            "description": "完全合规：四个章节齐全、参考文献 3 篇、文件名规范（正文字数不足 2000，按 50% 阈值判缺失）",
            "items": [
                {"item_id": "R1", "key": "文件命名为学号_姓名_课设报告", "verdict": "达标", "mandatory": True},
                {"item_id": "R2", "key": "正文不少于2000字", "verdict": "缺失", "mandatory": True},
                {"item_id": "R3", "key": "提交源代码压缩包与README", "verdict": "缺失", "mandatory": True},
                {"item_id": "R4", "key": "需求分析", "verdict": "达标", "mandatory": True},
                {"item_id": "R5", "key": "数据库设计", "verdict": "达标", "mandatory": True},
                {"item_id": "R6", "key": "系统实现", "verdict": "达标", "mandatory": True},
                {"item_id": "R7", "key": "测试与结果分析", "verdict": "达标", "mandatory": True},
                {"item_id": "R8", "key": "参考文献不少于3篇且正文标注引用", "verdict": "部分达标", "mandatory": True},
            ],
        },
    },
}


def main() -> None:
    for case_id, payload in CASES.items():
        case_dir = DATA / case_id
        case_dir.mkdir(parents=True, exist_ok=True)
        (case_dir / "requirement.md").write_text(payload["requirement"], encoding="utf-8")
        (case_dir / "submission.md").write_text(payload["submission"], encoding="utf-8")
        gold = payload["gold"]
        gold["submission_name"] = payload["submission_name"]
        (case_dir / "gold.json").write_text(
            json.dumps(gold, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"写入 {case_dir.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
