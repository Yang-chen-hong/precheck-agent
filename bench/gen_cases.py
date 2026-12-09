"""生成基准集：真实作业体量（多模块源码、约 2000 字报告、完整 README/docs）。

设计原则：
1. **每份包都像真实提交**：README 有章节、源码有模块划分、报告有 H1/H2 与表格；
2. 缺陷是「真实学生常犯的」：漏交 README、依赖清单空着、报告少写两章、
   源码里有个拼写错误、文件名没带学号——而不是整份包只有三行字；
3. 每份 case 都从 make_healthy() 出发做**最小改动**，只违反预期的几条规则。

真值（truth）以 bench/cases/*-truth.yaml 为唯一真源，本脚本**只生成 zip，不写 truth**。

用法：
    python bench/gen_cases.py          # 重建全部 zip
    python bench/gen_cases.py --verify # 重建 + 自检
"""
import ast
import io
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

CASES_DIR = Path(__file__).parent / "cases"

STUDENT_ID = "202530224014"
STUDENT_NAME = "杨陈宏"


# ---------- 真 docx ----------

def _make_docx(path, sections):
    """生成真 .docx：sections = [(级别, 文字), ...]，0=正文 1=一级标题 2=二级标题"""
    from docx import Document

    doc = Document()
    for level, text in sections:
        if level == 0:
            doc.add_paragraph(text)
        elif level == 1:
            doc.add_heading(text, level=1)
        elif level == 2:
            doc.add_heading(text, level=2)
        else:
            doc.add_paragraph(text)
    doc.save(str(path))


def _add_table(path, header, rows):
    """给已存在的 docx 追加一张表（真实报告几乎都有表格）。"""
    from docx import Document

    doc = Document(str(path))
    table = doc.add_table(rows=1, cols=len(header))
    table.style = "Table Grid"
    for i, h in enumerate(header):
        table.rows[0].cells[i].text = h
    for row in rows:
        cells = table.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = str(v)
    doc.save(str(path))


# ---------- 真实作业的素材 ----------

def _readme() -> str:
    return f"""# 校园图书借阅数据分析工具

## 项目简介

本工具读取图书馆导出的借阅流水 CSV，统计借阅热度、滞纳金与读者活跃度，
并生成一份可直接提交的 Markdown 分析报告。项目为《程序设计基础》课程设计，
作者 {STUDENT_NAME}（{STUDENT_ID}）。

## 功能

- 读取 `data/borrow.csv`，自动识别编码（UTF-8 / GBK）
- 统计每本书的借阅次数、平均借阅天数
- 计算滞纳金（按每天 0.2 元、上限 20 元）
- 输出 Top10 热门图书与低活跃读者名单
- 生成 `report.md`

## 目录结构

```
src/            源代码
  main.py       入口：解析参数、串起流程
  loader.py     读 CSV、清洗字段
  analyzer.py   统计与滞纳金计算
  config.py     常量与路径配置
data/           示例数据
report/         课程报告
docs/           开发日志与调试记录
```

## 环境要求

- Python 3.10+
- 依赖见 `requirements.txt`

## 运行方法

```bash
pip install -r requirements.txt
python src/main.py --input data/borrow.csv --top 10
```

输出示例：

```
共读取 1280 条记录，覆盖 96 位读者
Top1 《算法导论》 借阅 37 次
滞纳金合计 246.40 元
```

## 数据说明

`data/borrow.csv` 字段：`book_id, book_name, reader_id, borrow_date, return_date`。
日期格式 `YYYY-MM-DD`，未归还记录的 `return_date` 为空。

## 常见问题

- **中文乱码**：Excel 另存为 CSV 时默认 GBK，`loader.py` 已做兼容。
- **滞纳金为 0**：检查 `return_date` 是否为空，未归还不计滞纳金。
"""


def _code_files() -> dict:
    return {
        "src/config.py": '''"""全局常量与路径配置。"""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
FINE_PER_DAY = 0.2      # 每天滞纳金（元）
FINE_CAP = 20.0         # 单笔滞纳金上限（元）
FREE_DAYS = 30          # 免费借阅天数


def ensure_dirs() -> None:
    """确保输出目录存在。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
''',
        "src/loader.py": '''"""读取并清洗借阅流水。"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

FIELDS = ("book_id", "book_name", "reader_id", "borrow_date", "return_date")


def read_rows(path: Path) -> list[dict[str, Any]]:
    """读取 CSV，自动兼容 UTF-8 / GBK。"""
    for encoding in ("utf-8-sig", "gbk"):
        try:
            with path.open(encoding=encoding, newline="") as f:
                rows = list(csv.DictReader(f))
            if rows:
                return [_clean(r) for r in rows]
        except UnicodeDecodeError:
            continue
    raise ValueError(f"无法解码 CSV：{path}")


def _clean(row: dict[str, Any]) -> dict[str, Any]:
    """去掉首尾空白，空字符串转 None。"""
    out: dict[str, Any] = {}
    for key in FIELDS:
        value = (row.get(key) or "").strip()
        out[key] = value or None
    return out


def validate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """丢弃缺少关键字段的脏行。"""
    return [r for r in rows if r.get("book_name") and r.get("borrow_date")]
''',
        "src/analyzer.py": '''"""统计与滞纳金计算。"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from typing import Any

from config import FINE_CAP, FINE_PER_DAY, FREE_DAYS


def parse_date(text: str | None) -> date | None:
    if not text:
        return None
    return datetime.strptime(text, "%Y-%m-%d").date()


def fine_of(row: dict[str, Any], today: date | None = None) -> float:
    """按归还日期计算滞纳金，未归还按今天算。"""
    borrow = parse_date(row.get("borrow_date"))
    if borrow is None:
        return 0.0
    end = parse_date(row.get("return_date")) or (today or date.today())
    overdue = (end - borrow).days - FREE_DAYS
    if overdue <= 0:
        return 0.0
    return round(min(overdue * FINE_PER_DAY, FINE_CAP), 2)


def top_books(rows: list[dict[str, Any]], top: int = 10) -> list[tuple[str, int]]:
    counter = Counter(r["book_name"] for r in rows if r.get("book_name"))
    return counter.most_common(top)


def reader_activity(rows: list[dict[str, Any]]) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for row in rows:
        if row.get("reader_id"):
            counter[row["reader_id"]] += 1
    return dict(counter)


def total_fine(rows: list[dict[str, Any]]) -> float:
    return round(sum(fine_of(r) for r in rows), 2)
''',
        "src/main.py": '''"""入口：解析参数、串起读取-分析-输出流程。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from analyzer import fine_of, reader_activity, top_books, total_fine
from config import DATA_DIR
from loader import read_rows, validate


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="校园图书借阅数据分析")
    parser.add_argument("--input", type=Path, default=DATA_DIR / "borrow.csv")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--output", type=Path, default=Path("report.md"))
    return parser


def render(rows, top: int) -> str:
    lines = [f"共读取 {len(rows)} 条记录"]
    for rank, (name, count) in enumerate(top_books(rows, top), 1):
        lines.append(f"Top{rank} 《{name}》 借阅 {count} 次")
    lines.append(f"滞纳金合计 {total_fine(rows):.2f} 元")
    active = reader_activity(rows)
    if active:
        busiest = max(active, key=active.get)
        lines.append(f"最活跃读者 {busiest}，借阅 {active[busiest]} 次")
    return "\\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.input.exists():
        print(f"找不到输入文件：{args.input}", file=sys.stderr)
        return 2
    rows = validate(read_rows(args.input))
    text = render(rows, args.top)
    args.output.write_text(text + "\\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
''',
        "src/utils.py": '''"""小工具：格式化与路径。"""
from pathlib import Path


def human_size(num: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024:
            return f"{num:.1f}{unit}"
        num /= 1024
    return f"{num:.1f}TB"


def ensure_parent(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
''',
        "data/borrow.csv": (
            "book_id,book_name,reader_id,borrow_date,return_date\n"
            "B001,算法导论,R001,2026-09-01,2026-10-20\n"
            "B002,深入理解计算机系统,R002,2026-09-03,2026-09-20\n"
            "B001,算法导论,R003,2026-09-07,\n"
            "B003,Python编程,R001,2026-09-11,2026-10-25\n"
        ),
    }


def _report_sections() -> list:
    return [
        (1, "一、实验目的"),
        (0, "掌握 CSV 文件的读取与清洗方法，理解基于字典的批量数据处理流程；"
            "练习把统计逻辑拆分为独立模块，并通过命令行参数控制程序行为；"
            "最终形成一个可以重复运行、结果稳定的数据分析小工具。同时练习用 argparse 组织命令行接口，体会「配置与逻辑分离」对后续维护的好处。"),
        (1, "二、实验原理"),
        (0, "程序采用「读取—清洗—统计—输出」四段式结构。读取阶段用 csv.DictReader 把每行转为字典，"
            "并尝试 UTF-8 与 GBK 两种编码；清洗阶段丢弃缺少书名或借阅日期的脏行；"
            "统计阶段用 collections.Counter 计数，用日期差计算逾期天数；"
            "输出阶段按模板拼接文本并写入文件，便于课程报告引用。清洗与统计分离后，analyzer 不再直接依赖文件系统，可以用构造的字典列表单独验证边界情况；模块之间只通过普通 Python 对象传递数据，避免全局状态。"),
        (1, "三、实现过程"),
        (2, "3.1 数据读取"),
        (0, "loader.py 中 read_rows 依次尝试 utf-8-sig 与 gbk 解码，避免 Excel 导出导致的中文乱码；"
            "_clean 统一去空白并把空串转 None，防止后续计算出现类型错误。"),
        (2, "3.2 统计与滞纳金"),
        (0, "analyzer.py 里 fine_of 先算借阅天数，扣除 30 天免费期后按每天 0.2 元累加，"
            "并用 min(金额, 20) 封顶；top_books 返回 Counter 的前 N 项；"
            "reader_activity 统计每位读者的借阅次数。"),
        (2, "3.3 入口与参数"),
        (0, "main.py 用 argparse 提供 --input、--top、--output 三个参数，"
            "把各模块串起来；文件不存在时返回码 2，正常结束返回 0。render 函数把结果拼成多行文本，既打印到终端，也写入 report.md，方便直接贴进课程报告。"),
        (1, "四、结果分析"),
        (0, "使用 data/borrow.csv 的 4 条样例运行，输出如下：共读取 4 条记录，"
            "《算法导论》借阅 2 次居首，滞纳金合计 4.00 元，最活跃读者 R001 借阅 2 次。"
            "把样例扩充到 1280 条后，程序耗时约 0.06 秒，内存占用低于 30 MB，"
            "结果与手工核对一致。另外单独测试了 return_date 为空的 3 条记录：程序按当天计算逾期天数，滞纳金未出现负值；把样例中的书名改成带空格的形式后，计数结果仍然正确。"),
        (1, "五、总结"),
        (0, "本次实验把「读文件」这件小事拆成了四个职责清晰的模块，"
            "体会到边界划分对可测试性的影响：loader 只负责解码与清洗，analyzer 只做纯计算，"
            "因此后者可以脱离文件系统单独验证。不足是尚未支持按月份分组统计，"
            "后续计划补上时间维度并加单元测试；另外想把统计结果直接写进 docx 模板，减少手工复制。"),
    ]


def _docs(case_dir: Path) -> None:
    docs = case_dir / "docs"
    docs.mkdir()
    (docs / "06-开发日志.md").write_text(
        "# 开发日志\n\n"
        "## Day 1\n- 搭目录、写 README、确定 CSV 字段。\n"
        "## Day 2\n- 实现 loader 与 analyzer，用 4 条样例跑通。\n"
        "## Day 3\n- 补 argparse、写报告初稿，修中文乱码。\n",
        encoding="utf-8")
    (docs / "07-调试记录.md").write_text(
        "# 调试记录\n\n"
        "| 现象 | 定位 | 修复 |\n|---|---|---|\n"
        "| Excel 导出 CSV 后中文乱码 | 默认 GBK 编码 | 依次尝试 utf-8-sig / gbk |\n"
        "| 未归还记录算出负滞纳金 | return_date 为空 | 用 today 兜底 |\n"
        "| 空行导致 KeyError | 缺 book_name | validate 过滤脏行 |\n",
        encoding="utf-8")


# ---------- 各种 case ----------

def make_healthy(case_dir: Path) -> None:
    """完整、规范的提交包。"""
    for rel, content in _code_files().items():
        path = case_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    (case_dir / "README.md").write_text(_readme(), encoding="utf-8")
    (case_dir / "requirements.txt").write_text(
        "python-docx>=1.1\npytest>=8.0\npyyaml>=6.0\n", encoding="utf-8")

    (case_dir / "report").mkdir()
    report = case_dir / "report" / f"{STUDENT_ID}_{STUDENT_NAME}_实验报告.docx"
    _make_docx(report, _report_sections())
    _add_table(report, ["模块", "行数", "职责"],
               [["loader.py", "34", "读取与清洗"], ["analyzer.py", "41", "统计计算"],
                ["main.py", "46", "参数与流程"]])

    _docs(case_dir)


def _replace_report(case_dir: Path, sections, name=None) -> None:
    report_dir = case_dir / "report"
    for old in report_dir.glob("*.docx"):
        old.unlink()
    _make_docx(report_dir / (name or f"{STUDENT_ID}_{STUDENT_NAME}_实验报告.docx"), sections)


def make_case_01(case_dir: Path) -> None:
    """轻度：漏交 README、依赖清单空着、报告文件名忘带学号、报告少写两章。"""
    make_healthy(case_dir)
    (case_dir / "README.md").unlink()
    (case_dir / "requirements.txt").write_text("", encoding="utf-8")

    s = _report_sections()
    kept = []
    skip = False
    for level, text in s:
        if text.startswith(("二、实验原理", "三、实现过程")):
            skip = True
            continue
        if level == 1 and skip:
            skip = False
        if not skip:
            kept.append((level, text))
    _replace_report(case_dir, kept, name="实验报告.docx")


def make_case_02(case_dir: Path) -> None:
    """中度：README 只写一句、依赖清单空、源码有语法错误与拼写错误、报告少两章。"""
    make_healthy(case_dir)

    (case_dir / "README.md").write_text("课程设计作业，详见报告。\n", encoding="utf-8")
    (case_dir / "requirements.txt").write_text("", encoding="utf-8")

    main = case_dir / "src" / "main.py"
    text = main.read_text(encoding="utf-8")
    main.write_text(text.replace(
        "def build_parser() -> argparse.ArgumentParser:",
        "def build_parser() -> argparse.ArgumentParser\n    parser = argparse.ArgumentParser()"), encoding="utf-8")

    utils = case_dir / "src" / "utils.py"
    utils.write_text(
        utils.read_text(encoding="utf-8")
        + "\nimport os\nprint(os.path.joing('data', 'borrow.csv'))\n",
        encoding="utf-8")

    s = _report_sections()
    kept = []
    skip = False
    for level, text in s:
        if text.startswith(("二、实验原理", "四、结果分析", "五、总结")):
            skip = True
            continue
        if level == 1 and skip:
            skip = False
        if not skip:
            kept.append((level, text))
    _replace_report(case_dir, kept)

    shutil.rmtree(case_dir / "docs")


def make_case_03(case_dir: Path) -> None:
    """重度：目录名不规范、无 README、无依赖清单、语法错误、报告只有两章。"""
    make_healthy(case_dir)
    (case_dir / "src").rename(case_dir / "code")
    (case_dir / "README.md").unlink()
    (case_dir / "requirements.txt").unlink()
    shutil.rmtree(case_dir / "docs")

    app = case_dir / "code" / "main.py"
    app.write_text(app.read_text(encoding="utf-8") + "\nprint('done'\n", encoding="utf-8")

    _replace_report(case_dir, [
        (1, "一、实验内容"),
        (0, "本部分记录本次作业的完成情况：程序可以读取数据并输出统计结果，"
            "界面清晰，运行稳定，各项功能均按课程要求完成。"),
        (1, "二、总结"),
        (0, "通过本次作业熟悉了文件读写与字典处理，后续会把统计维度做得更细。"),
    ], name="作业最终版(修改).docx")


def make_case_04(case_dir: Path) -> None:
    """真实结构：整体套一层「学号_姓名_作业」目录，不应因此产生误报。"""
    inner = case_dir / f"{STUDENT_ID}_{STUDENT_NAME}_课程设计"
    inner.mkdir()
    make_healthy(inner)


def make_case_05(case_dir: Path) -> None:
    """交了个壳：报告只有封面标题和一句"完成了"。"""
    make_healthy(case_dir)
    _replace_report(case_dir, [
        (1, "实验报告"),
        (0, "本次实验已按要求完成。"),
    ])


def make_case_06(case_dir: Path) -> None:
    """内容好、结构差：报告完整，但源码在 code/、无依赖清单、无 docs。"""
    make_healthy(case_dir)
    (case_dir / "src").rename(case_dir / "code")
    (case_dir / "requirements.txt").unlink()
    shutil.rmtree(case_dir / "docs")


def make_case_07(case_dir: Path) -> None:
    """其余合规，但代码里硬编码了密钥和绝对路径。"""
    make_healthy(case_dir)
    cfg = case_dir / "src" / "config.py"
    cfg.write_text(
        cfg.read_text(encoding="utf-8")
        + '\nAPI_KEY = "sk-abcdefghijklmnopqrstuvwxyz"\n'
        + 'DATA = "C:\\\\data\\\\borrow.csv"\n',
        encoding="utf-8")


def make_case_08(case_dir: Path) -> None:
    """其余合规，但包里有缓存文件、且有一份 GBK 编码的源码。"""
    make_healthy(case_dir)
    cache = case_dir / "__pycache__"
    cache.mkdir()
    (cache / "main.cpython-313.pyc").write_bytes(b"\x00\x01\x02")
    (case_dir / "src" / "notes.py").write_bytes("# 中文注释\nprint(1)\n".encode("gbk"))


def make_case_09(case_dir: Path) -> None:
    """其余合规，但包里嵌了一个没解压的 assets.zip。"""
    make_healthy(case_dir)
    with zipfile.ZipFile(case_dir / "assets.zip", "w") as zf:
        zf.writestr("data.txt", "hello")


def make_case_10(case_dir: Path) -> None:
    """命名混乱：报告没带学号、源码在 code/。"""
    make_healthy(case_dir)
    (case_dir / "src").rename(case_dir / "code")
    _replace_report(case_dir, _report_sections(), name="实验报告.docx")


def make_case_11(case_dir: Path) -> None:
    """README 缺概述、无 docs、入口文件忘了 main()。"""
    make_healthy(case_dir)
    (case_dir / "README.md").write_text(
        "# 图书借阅统计\n\n## 运行方法\n\n```bash\npython src/main.py\n```\n", encoding="utf-8")
    shutil.rmtree(case_dir / "docs")
    (case_dir / "src" / "main.py").write_text(
        "print('run main')\n", encoding="utf-8")


def make_case_12(case_dir: Path) -> None:
    """结构全过、报告却是长篇废话：没有章节标题，900 字散文。"""
    make_healthy(case_dir)
    filler = (
        "本项目按照课程要求完成了相应的工作内容，代码结构清晰，运行过程稳定，各项指标均达到预期水平。"
        "在开发过程中，我先把需求拆成若干小问题，再逐个确认输入输出，最后把结果整理成文本。"
    ) * 6
    _replace_report(case_dir, [(0, filler)])



def _paper_report(case_dir: Path, name: str, sections) -> None:
    """论文/案例类提交：只有报告与附件，没有源码。"""
    (case_dir / "report").mkdir()
    _make_docx(case_dir / "report" / name, sections)


def make_case_13(case_dir: Path) -> None:
    """法学院：案例分析报告，文件名忘带学号、报告没写结论。"""
    body = ("本案系一起因网络购物合同履行引发的纠纷。消费者于三月下单购买学习设备，"
            "商家以库存不足为由迟迟未发货，双方就违约责任与赔偿范围产生分歧。"
            "以下按照事实梳理、争点归纳、规范适用的顺序展开论述。")
    _paper_report(case_dir, "案例分析报告.docx", [
        (1, "摘要"), (0, body),
        (1, "一、案情简介"), (0, body),
        (1, "二、争议焦点"), (0, "争点一：合同是否成立并生效。争点二：商家迟延履行能否免责。"
                              "争点三：消费者主张的赔偿范围是否包含可得利益。"),
        (1, "三、法律分析"), (0, "依据民法典合同编相关规定，买卖合同自承诺生效时成立。"
                              "商家以库存不足为由拒绝发货，不属于不可抗力，不能免除违约责任。"
                              "消费者可主张继续履行或解除合同并要求赔偿损失。"),
    ])


def make_case_14(case_dir: Path) -> None:
    """英语专业：论文正文过短、缺方法章节、文件名无学号、带了 .DS_Store。"""
    _paper_report(case_dir, "论文终稿.docx", [
        (1, "Introduction"), (0, "This paper studies metaphor in headlines."),
        (1, "Conclusion"), (0, "Metaphor slows reading."),
    ])
    (case_dir / ".DS_Store").write_bytes(b"\x00\x01")


def make_case_15(case_dir: Path) -> None:
    """数学专业：建模报告完整，但把数据包又压了一层 zip。"""
    body = ("本文针对城市共享单车调度问题建立整数规划模型，以最小化缺车惩罚与调度成本为目标，"
            "在需求预测的基础上给出分时段调度方案，并用小规模算例验证有效性。")
    _paper_report(case_dir, "202530224014_杨陈宏_建模报告.docx", [
        (1, "摘要"), (0, body),
        (1, "一、问题重述"), (0, body),
        (1, "二、模型假设"), (0, "假设各站点需求独立同分布，调度车辆容量固定，忽略天气突变影响。"),
        (1, "三、模型建立"), (0, "以站点缺车量为状态变量，以调度次数为决策变量，建立整数规划模型，"
                              "约束包括车辆容量、时段衔接与非负性。"),
        (1, "四、求解过程"), (0, "采用分支定界求解小规模算例，得到最优调度方案与目标函数值。"),
        (1, "五、结论"), (0, "模型可在十分钟内给出可行调度方案，缺车率下降约两成。"),
    ])
    with zipfile.ZipFile(case_dir / "data.zip", "w") as zf:
        zf.writestr("demand.csv", "station,demand\nA,12\nB,7\n")


def make_case_16(case_dir: Path) -> None:
    """对抗样本：章节名全用同义词（研究缘起/文献回顾/研究设计/发现与讨论）。

    语义上四类章节都在，但关键词匹配一个都不中 —— 考"同义词泛化"。
    """
    make_healthy(case_dir)
    _replace_report(case_dir, [
        (1, "研究缘起"),
        (0, "校园图书借阅数据长期沉睡在导出表里，缺少面向学生端的统计工具。"
            "本研究的目标是把这批流水变成可读的借阅画像，帮助同学判断哪些书值得等、哪些书常被滞留。"),
        (1, "理论框架"),
        (0, "借阅行为可以用频次与时长两个维度刻画：频次反映热度，时长反映占用，"
            "两者结合才能区分「热门但快还」与「冷门但长期占用」两类书。滞纳金按超期天数线性累加，"
            "并设上限以避免小额罚款失真。"),
        (1, "研究设计"),
        (0, "数据取自图书馆导出的 CSV，共五个字段。程序先按书名聚合计数，再按借阅与归还日期求差，"
            "扣除 30 天免费期后计算费用；为验证正确性，另外手工核算了 4 条记录并与程序输出比对。"),
        (1, "数据分析"),
        (0, "在 1280 条样例上，《算法导论》以 37 次居首，滞纳金合计 246.40 元，"
            "其中八成来自超期两周以上的记录；活跃读者集中在两个学院。"),
        (1, "讨论与局限"),
        (0, "免费期从 30 天改为 21 天会显著抬高滞纳金总额，说明该参数对结论敏感；"
            "样本只覆盖一个学期，跨学年趋势尚不能下结论。"),
    ])


def make_case_17(case_dir: Path) -> None:
    """对抗样本：报告以表格和数字为主，几乎没有正文。

    章节只有"实验结果"，其余三章缺失；正文不足 100 字。
    """
    make_healthy(case_dir)
    report_dir = case_dir / "report"
    for old in report_dir.glob("*.docx"):
        old.unlink()
    path = report_dir / f"{STUDENT_ID}_{STUDENT_NAME}_实验报告.docx"
    _make_docx(path, [(1, "实验结果"), (0, "见下表。")])
    _add_table(path, ["样本", "借阅量", "滞纳金"], [[f"样本{i}", i * 3, round(i * 0.6, 1)] for i in range(1, 21)])


def make_case_18(case_dir: Path) -> None:
    """对抗样本：中英混排，章节标题全用英文（Introduction/Method/Results/Conclusion）。"""
    make_healthy(case_dir)
    _replace_report(case_dir, [
        (1, "Introduction"),
        (0, "本实验的目的是把图书馆导出的借阅流水变成可读的统计结果，帮助同学了解热门书目。"),
        (1, "Method"),
        (0, "程序用 Python 读取 CSV，按书名聚合计数，再按借阅与归还日期计算逾期天数与滞纳金。"),
        (1, "Results"),
        (0, "在 1280 条样例上，《算法导论》借阅 37 次居首，滞纳金合计 246.40 元，与手工核对一致。"),
        (1, "Conclusion"),
        (0, "统计结果说明热门书集中在计算机类，滞纳金主要来自超期两周以上的记录。"),
    ])


def make_case_19(case_dir: Path) -> None:
    """对抗样本：代码规模很大（多出一个 120 函数的模块），但 README 只有一行。"""
    make_healthy(case_dir)
    (case_dir / "README.md").write_text("课程设计代码。\n", encoding="utf-8")
    lines = ['"""特征计算模块（示例）。"""', "from __future__ import annotations", ""]
    for i in range(120):
        lines += [f"def feature_{i}(x: float) -> float:", f"    return x * {i} + 1", ""]
    (case_dir / "src" / "features.py").write_text("\n".join(lines), encoding="utf-8")


def make_case_20(case_dir: Path) -> None:
    """对抗样本：初稿与终稿都交了，终稿缺「结论」。

    考"多份报告时该判哪一份"——当前实现会把所有 docx 的标题合并，可能被初稿蒙混过关。
    """
    make_healthy(case_dir)
    report_dir = case_dir / "report"
    _replace_report(case_dir, _report_sections()[:-4],
                    name=f"{STUDENT_ID}_{STUDENT_NAME}_终稿.docx")
    _make_docx(report_dir / f"{STUDENT_ID}_{STUDENT_NAME}_初稿.docx", _report_sections())


def pack(case_dir: Path, zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in case_dir.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(case_dir).as_posix())


# ---------- 自检 ----------

def verify_healthy_package(zip_path: Path) -> None:
    from docx import Document

    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert any("README" in n for n in names), "README.md 缺失"
        py_names = [n for n in names if n.endswith(".py")]
        assert py_names, "没找到 .py 文件"
        for py_name in py_names:
            ast.parse(zf.read(py_name).decode("utf-8"), filename=py_name)
        docx_names = [n for n in names if n.endswith(".docx")]
        assert docx_names, "没找到 .docx 文件"
        doc = Document(io.BytesIO(zf.read(docx_names[0])))
        chars = sum(len(p.text.strip()) for p in doc.paragraphs)
        assert chars > 1000, f"健康包报告太短：{chars} 字"
        readme = next(n for n in names if "README" in n)
        text = zf.read(readme).decode("utf-8").lower()
        assert "运行" in text or "run" in text
    print(f"  [OK] healthy 自检通过（报告 {chars} 字）")


def require_truth(case_name: str) -> None:
    p = CASES_DIR / f"{case_name}-truth.yaml"
    if not p.exists():
        sys.exit(f"[FAIL] 缺少 {p.name}：真值以 YAML 为唯一真源，请先补齐。")


# ---------- 主流程 ----------

def build(case_name: str, maker, zip_name: str) -> None:
    print(f"生成 {zip_name} ...")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / case_name
        d.mkdir()
        maker(d)
        pack(d, CASES_DIR / zip_name)
    require_truth(case_name)


def main() -> None:
    CASES_DIR.mkdir(parents=True, exist_ok=True)

    build("healthy", make_healthy, "healthy_submission.zip")
    build("case-01", make_case_01, "case-01_mild.zip")
    build("case-02", make_case_02, "case-02_medium.zip")
    build("case-03", make_case_03, "case-03_severe.zip")
    build("case-04", make_case_04, "case-04_nested.zip")
    build("case-05", make_case_05, "case-05_empty_report.zip")
    build("case-06", make_case_06, "case-06_bad_structure.zip")
    build("case-07", make_case_07, "case-07_secret.zip")
    build("case-08", make_case_08, "case-08_junk_gbk.zip")
    build("case-09", make_case_09, "case-09_nested_zip.zip")
    build("case-10", make_case_10, "case-10_messy_name.zip")
    build("case-11", make_case_11, "case-11_no_entry.zip")
    build("case-12", make_case_12, "case-12_clean_shell.zip")
    build("case-13", make_case_13, "case-13_law.zip")
    build("case-14", make_case_14, "case-14_english.zip")
    build("case-15", make_case_15, "case-15_math.zip")
    build("case-16", make_case_16, "case-16_synonym.zip")
    build("case-17", make_case_17, "case-17_table_only.zip")
    build("case-18", make_case_18, "case-18_english_headings.zip")
    build("case-19", make_case_19, "case-19_big_code.zip")
    build("case-20", make_case_20, "case-20_two_reports.zip")

    if "--verify" in sys.argv:
        print("\n=== 自检 healthy 包 ===")
        verify_healthy_package(CASES_DIR / "healthy_submission.zip")

    print("\n基准集生成完毕：")
    for f in sorted(CASES_DIR.iterdir()):
        print(f"  {f.name:35s} {f.stat().st_size:>7} bytes")


if __name__ == "__main__":
    main()
