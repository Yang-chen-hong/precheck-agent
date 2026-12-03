"""
生成基准集：1 份正例 + 3 份带病包
每份 case 含 truth.yaml 记录预埋缺陷真值
"""
import tempfile
import shutil
from pathlib import Path

CASES_DIR = Path(__file__).parent / "cases"


def make_healthy(case_dir):
    """完美提交包：全部符合规则"""
    (case_dir / "src").mkdir()
    (case_dir / "src" / "main.py").write_text('''
def greet(name: str) -> str:
    """打招呼函数"""
    return f"Hello, {name}!"


def main():
    result = greet("World")
    print(result)


if __name__ == "__main__":
    main()
'''.strip() + '\n', encoding="utf-8")

    (case_dir / "README.md").write_text('''
# 健康提交示例

## 项目概述
这是一个健康的提交包示例，用于测试预检 Agent 的基准集。

## 运行方法
```bash
pip install -r requirements.txt
python src/main.py
```

## 目录结构
- `src/` - 源代码
- `report/` - 实验报告
'''.strip() + '\n', encoding="utf-8")

    (case_dir / "requirements.txt").write_text("pytest>=8.0\n", encoding="utf-8")

    (case_dir / "report").mkdir()
    (case_dir / "report" / "202530224014_杨陈宏_实验报告.docx").write_text(
        "实验目的：测试预检 Agent\n"
        "实验原理：规则 + LLM 双通道检查\n"
        "实现过程：开发了提交包预检工具\n"
        "结果分析：基准集测试通过\n"
        "总结：预检 Agent 工作正常\n",
        encoding="utf-8"
    )


def make_case_01(case_dir):
    """轻度缺陷：缺 README、文件名不规范"""
    (case_dir / "src").mkdir()
    (case_dir / "src" / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (case_dir / "requirements.txt").write_text("", encoding="utf-8")
    (case_dir / "报告.docx").write_text(
        "实验目的：xxx\n实验原理：xxx\n", encoding="utf-8"
    )


def make_case_02(case_dir):
    """中度缺陷：语法错 + 缺章节 + 空 requirements"""
    (case_dir / "src").mkdir()
    (case_dir / "src" / "main.py").write_text(
        "def broken()\n    return 42\n",
        encoding="utf-8"
    )
    (case_dir / "README.md").write_text("一行说明\n", encoding="utf-8")
    (case_dir / "requirements.txt").write_text("", encoding="utf-8")
    (case_dir / "src" / "utils.py").write_text(
        "import os\nprint(os.path.joing('a','b'))\n",
        encoding="utf-8"
    )
    (case_dir / "report").mkdir()
    (case_dir / "report" / "202530224014_杨陈宏_期中报告.docx").write_text(
        "实验目的：xxx\n"
        "实现过程：xxx\n",
        encoding="utf-8"
    )


def make_case_03(case_dir):
    """重度缺陷：多文件缺失 + 命名混乱 + 空白图"""
    (case_dir / "code").mkdir()
    (case_dir / "code" / "app.py").write_text("print('hi'\n", encoding="utf-8")
    (case_dir / "MyProject_FINAL_v2.zip_真的最终版.docx").write_text(
        "这是报告\n", encoding="utf-8"
    )
    (case_dir / "screenshots").mkdir()
    (case_dir / "screenshots" / "1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)


def pack(case_dir, zip_path):
    import zipfile
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in case_dir.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(case_dir))


def write_truth(case_name):
    """每个 case 的真值文件"""
    truths = {
        "healthy": [],
        "case-01": [
            ("CRITICAL", "R01", "缺 README.md"),
            ("CRITICAL", "R02", "README 缺运行方法章节"),
            ("WARNING", "R06", "报告文件名不含学号"),
            ("CRITICAL", "R10", "报告缺结果分析章节"),
        ],
        "case-02": [
            ("WARNING", "R03", "requirements.txt 为空"),
            ("CRITICAL", "R02", "README 缺运行方法"),
            ("CRITICAL", "R11", "main.py 语法错误（def broken() 缺冒号）"),
            ("WARNING", "R12", "utils.py 拼写错误 os.path.joing"),
            ("CRITICAL", "R08", "报告缺实验原理、结果分析、总结"),
        ],
        "case-03": [
            ("CRITICAL", "R01", "缺 README.md"),
            ("WARNING", "R03", "缺 requirements.txt"),
            ("CRITICAL", "R04", "源代码目录名不规范（code/ vs src/）"),
            ("WARNING", "R06", "报告文件名混乱，无学号"),
            ("CRITICAL", "R11", "app.py 语法错误（print 缺右括号）"),
            ("CRITICAL", "R07", "报告缺实验目的、原理、结果、总结"),
            ("WARNING", "R20", "截图文件疑似假的（仅 108 字节）"),
            ("WARNING", "R00", "整个提交找不到学号或姓名标识"),
        ],
    }
    defects = truths[case_name]
    truth_file = CASES_DIR / f"{case_name}-truth.txt"
    lines = [f"# {case_name} 真值 - 人工预埋缺陷清单"]
    lines.append(f"# 总计: {len(defects)} 个缺陷")
    lines.append("")
    for sev, rid, desc in defects:
        lines.append(f"[{sev}] {rid}: {desc}")
    truth_file.write_text("\n".join(lines), encoding="utf-8")


def main():
    CASES_DIR.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        print("生成 healthy_submission.zip ...")
        d = tmp / "healthy"
        d.mkdir()
        make_healthy(d)
        pack(d, CASES_DIR / "healthy_submission.zip")
        write_truth("healthy")
        shutil.rmtree(d)

        print("生成 case-01_mild.zip ...")
        d = tmp / "case-01"
        d.mkdir()
        make_case_01(d)
        pack(d, CASES_DIR / "case-01_mild.zip")
        write_truth("case-01")
        shutil.rmtree(d)

        print("生成 case-02_medium.zip ...")
        d = tmp / "case-02"
        d.mkdir()
        make_case_02(d)
        pack(d, CASES_DIR / "case-02_medium.zip")
        write_truth("case-02")
        shutil.rmtree(d)

        print("生成 case-03_severe.zip ...")
        d = tmp / "case-03"
        d.mkdir()
        make_case_03(d)
        pack(d, CASES_DIR / "case-03_severe.zip")
        write_truth("case-03")
        shutil.rmtree(d)

    print("\n基准集生成完毕：")
    for f in sorted(CASES_DIR.iterdir()):
        size = f.stat().st_size
        print(f"  {f.name:35s} {size:>6} bytes")


if __name__ == "__main__":
    main()
