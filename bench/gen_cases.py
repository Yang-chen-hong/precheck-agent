"""
生成基准集：1 份正例 + 3 份带病包（用 python-docx 生成真 docx）
每份 case 附 truth.yaml 记录预埋缺陷真值（YAML，机读）

用法：
    python bench/gen_cases.py          # 重建全部
    python bench/gen_cases.py --verify # 重建 + 自检（healthy 包必须 0 缺陷）
"""
import sys
import tempfile
import shutil
import zipfile
from pathlib import Path

CASES_DIR = Path(__file__).parent / "cases"

# ---------- 用 python-docx 生成真 docx ----------

def _make_docx(path, sections):
    """生成真 .docx：sections = [(标题级别, 文字), ...]"""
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


def make_healthy(case_dir):
    """完美提交包"""
    (case_dir / "src").mkdir()
    (case_dir / "src" / "main.py").write_text(
        "def greet(name: str) -> str:\n"
        "    return f'Hello, {name}!'\n\n"
        "def main():\n"
        "    print(greet('World'))\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n", encoding="utf-8")

    (case_dir / "src" / "utils.py").write_text(
        "def add(a, b):\n"
        "    return a + b\n", encoding="utf-8")

    (case_dir / "README.md").write_text(
        "# 健康提交示例\n\n"
        "## 项目概述\n"
        "这是一个健康的提交包示例，用于测试预检 Agent 的基准集。\n\n"
        "## 运行方法\n"
        "```bash\n"
        "pip install -r requirements.txt\n"
        "python src/main.py\n"
        "```\n\n"
        "## 目录结构\n"
        "- `src/` - 源代码\n"
        "- `report/` - 实验报告\n", encoding="utf-8")

    (case_dir / "requirements.txt").write_text("pytest>=8.0\n", encoding="utf-8")

    (case_dir / "report").mkdir()
    _make_docx(
        case_dir / "report" / "202530224014_杨陈宏_实验报告.docx",
        sections=[
            (1, "实验目的"),
            (0, "验证预检 Agent 对健康提交包的识别能力。"),
            (1, "实验原理"),
            (0, "规则引擎 + LLM 双通道检查，确定性规则处理文件结构，LLM 判断文档内容。"),
            (1, "实现过程"),
            (0, "开发了 8 个 MCP 工具，覆盖解包、读文件、解析文档、代码检查等场景。"),
            (1, "结果分析"),
            (0, "健康包在 benchmark 中零误报，所有规则通过。"),
            (1, "总结"),
            (0, "基准集设计完成，可以作为预检 Agent 的回归测试用例。"),
        ]
    )


def make_case_01(case_dir):
    """轻度缺陷：缺 README、报告缺章节、requirements 空"""
    (case_dir / "src").mkdir()
    (case_dir / "src" / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (case_dir / "requirements.txt").write_text("", encoding="utf-8")

    _make_docx(
        case_dir / "报告.docx",  # 文件名没学号
        sections=[
            (1, "实验目的"),
            (0, "测试用。"),
        ]  # 缺：实验原理 / 实现过程 / 结果分析 / 总结
    )
    # 缺 README.md


def make_case_02(case_dir):
    """中度缺陷：语法错 + 缺章节 + 空 requirements + 拼写错"""
    (case_dir / "src").mkdir()
    # 语法错：def broken() 缺冒号
    (case_dir / "src" / "main.py").write_text(
        "def broken()\n    return 42\n", encoding="utf-8")
    # 运行时拼写错（py_compile 通过，但 import 后会 AttributeError）
    (case_dir / "src" / "utils.py").write_text(
        "import os\nprint(os.path.joing('a','b'))\n", encoding="utf-8")

    (case_dir / "README.md").write_text("一行说明\n", encoding="utf-8")  # 缺运行方法
    (case_dir / "requirements.txt").write_text("", encoding="utf-8")

    (case_dir / "report").mkdir()
    _make_docx(
        case_dir / "report" / "202530224014_杨陈宏_期中报告.docx",
        sections=[
            (1, "实验目的"),
            (0, "xxx"),
            (1, "实现过程"),
            (0, "xxx"),
        ]  # 缺：实验原理 / 结果分析 / 总结
    )


def make_case_03(case_dir):
    """重度缺陷：多文件缺失 + 命名混乱 + 语法错"""
    (case_dir / "code").mkdir()  # 目录名是 code 不是 src
    (case_dir / "code" / "app.py").write_text("print('hi'\n", encoding="utf-8")  # 语法错
    # 缺 README
    # 缺 requirements.txt
    _make_docx(
        case_dir / "MyProject_FINAL_v2.zip_真的最终版.docx",  # 文件名混乱，无学号
        sections=[
            (1, "说明"),
            (0, "这是报告"),
        ]  # 缺所有 5 个章节
    )


def pack(case_dir, zip_path):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in case_dir.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(case_dir))


# ---------- 真值（YAML，机读）----------

TRUTHS = {
    "healthy": {
        "description": "健康提交包 — 所有规则应通过",
        "expected_defect_count": 0,
        "defects": []
    },
    "case-01": {
        "description": "轻度缺陷：缺 README + 报告缺 4 个章节 + requirements 空 + 文件名无学号",
        "expected_defect_count": 5,
        "defects": [
            {"rule": "R01", "severity": "critical",
             "desc": "根目录缺少 README.md"},
            {"rule": "R03", "severity": "warning",
             "desc": "requirements.txt 为空"},
            {"rule": "R06", "severity": "warning",
             "desc": "报告文件名不含学号（应为 学号_姓名_xxx.docx）"},
            {"rule": "R07", "severity": "critical",
             "desc": "报告缺实验原理章节"},
            {"rule": "R10", "severity": "critical",
             "desc": "报告缺结果分析章节"},
        ]
    },
    "case-02": {
        "description": "中度缺陷：语法错 + README 缺运行方法 + requirements 空 + utils 运行时错 + 报告缺 3 章节",
        "expected_defect_count": 6,
        "defects": [
            {"rule": "R02", "severity": "critical",
             "desc": "README 存在但缺'运行方法'章节"},
            {"rule": "R03", "severity": "warning",
             "desc": "requirements.txt 为空"},
            {"rule": "R08", "severity": "critical",
             "desc": "报告缺实验原理章节"},
            {"rule": "R11", "severity": "critical",
             "desc": "src/main.py 有语法错误（def broken() 缺冒号）"},
            {"rule": "R13", "severity": "warning",
             "desc": "src/utils.py 含明显拼写错误 os.path.joing（py_compile 通过但运行必炸）"},
            {"rule": "R09", "severity": "critical",
             "desc": "报告缺结果分析或总结章节"},
        ]
    },
    "case-03": {
        "description": "重度缺陷：缺 README + 缺 requirements + 目录名不规范 + 语法错 + 文件名混乱 + 报告缺所有章节",
        "expected_defect_count": 6,
        "defects": [
            {"rule": "R01", "severity": "critical",
             "desc": "根目录缺少 README.md"},
            {"rule": "R03", "severity": "warning",
             "desc": "缺少 requirements.txt"},
            {"rule": "R04", "severity": "warning",
             "desc": "源代码目录命名不规范（code/ 建议改名 src/）"},
            {"rule": "R06", "severity": "warning",
             "desc": "报告文件名混乱，无学号无姓名"},
            {"rule": "R11", "severity": "critical",
             "desc": "code/app.py 有语法错误（print('hi' 缺右括号）"},
            {"rule": "R07", "severity": "critical",
             "desc": "报告缺实验目的、原理、实现过程、结果分析、总结全部 5 个章节"},
        ]
    },
}


def write_truth_yaml(case_name):
    import yaml
    truth = TRUTHS[case_name]
    path = CASES_DIR / f"{case_name}-truth.yaml"
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(truth, f, allow_unicode=True, default_flow_style=False, sort_keys=False)
    return path


# ---------- 自检 ----------

def verify_healthy_package(zip_path):
    """解压 healthy 包，验证 docx 能被 python-docx 打开、py_compile 能跑"""
    import zipfile, io, ast
    from docx import Document

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())

        # 1. README 存在
        assert any("README" in n for n in names), "README.md 缺失"

        # 2. main.py 存在且语法正确
        main_names = [n for n in names if n.endswith(".py")]
        assert main_names, "没找到 .py 文件"
        for py_name in main_names:
            src = zf.read(py_name).decode("utf-8")
            ast.parse(src, filename=py_name)  # SyntaxError 会抛

        # 3. 至少一个 .docx 能被打开
        docx_names = [n for n in names if n.endswith(".docx")]
        assert docx_names, "没找到 .docx 文件"
        ok = False
        for dn in docx_names:
            try:
                data = zf.read(dn)
                Document(io.BytesIO(data))
                ok = True
                break
            except Exception as e:
                print(f"  [WARN] {dn} 打开失败: {e}")
        assert ok, f"所有 .docx 都打不开: {docx_names}"

        # 4. 能读到 README 里有"运行"
        readme = [n for n in names if "README" in n][0]
        readme_text = zf.read(readme).decode("utf-8")
        assert "运行" in readme_text.lower() or "run" in readme_text.lower(), \
            "README 缺运行方法关键词"

    print(f"  [OK] healthy_submission.zip 自检通过")


# ---------- 主流程 ----------

def main():
    CASES_DIR.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        # healthy
        print("生成 healthy_submission.zip ...")
        d = tmp / "healthy"; d.mkdir()
        make_healthy(d); pack(d, CASES_DIR / "healthy_submission.zip")
        write_truth_yaml("healthy")
        shutil.rmtree(d)

        # case-01
        print("生成 case-01_mild.zip ...")
        d = tmp / "case-01"; d.mkdir()
        make_case_01(d); pack(d, CASES_DIR / "case-01_mild.zip")
        write_truth_yaml("case-01")
        shutil.rmtree(d)

        # case-02
        print("生成 case-02_medium.zip ...")
        d = tmp / "case-02"; d.mkdir()
        make_case_02(d); pack(d, CASES_DIR / "case-02_medium.zip")
        write_truth_yaml("case-02")
        shutil.rmtree(d)

        # case-03
        print("生成 case-03_severe.zip ...")
        d = tmp / "case-03"; d.mkdir()
        make_case_03(d); pack(d, CASES_DIR / "case-03_severe.zip")
        write_truth_yaml("case-03")
        shutil.rmtree(d)

    # 自检
    if "--verify" in sys.argv:
        print("\n=== 自检 healthy 包 ===")
        verify_healthy_package(CASES_DIR / "healthy_submission.zip")

    print("\n基准集生成完毕：")
    for f in sorted(CASES_DIR.iterdir()):
        size = f.stat().st_size
        print(f"  {f.name:35s} {size:>6} bytes")


if __name__ == "__main__":
    main()
