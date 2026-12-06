"""生成基准集：1 份正例 + 3 份带病包 + 1 份"套一层目录"的正常包（用 python-docx 生成真 docx）。

真值（truth）以 bench/cases/*-truth.yaml 为唯一真源，本脚本**只生成 zip，不写 truth**。
这样避免"脚本里一份、yaml 里一份"两处打架 —— 手改过的真值不会被重跑覆盖。

用法：
    python bench/gen_cases.py          # 重建全部 zip
    python bench/gen_cases.py --verify # 重建 + 自检（healthy 包必须能被解析、语法必须全过）
"""
import ast
import io
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

CASES_DIR = Path(__file__).parent / "cases"


# ---------- 用 python-docx 生成真 docx ----------

def _make_docx(path, sections):
    """生成真 .docx：sections = [(标题级别, 文字), ...]，0=正文 1=一级标题 2=二级标题"""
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

    # docs/ 过程文档（老师硬性要求，缺了要扣分）
    (case_dir / "docs").mkdir()
    (case_dir / "docs" / "06-开发日志.md").write_text(
        "# 开发日志\n\n## Day 1\n- 建仓、定规则、造基准包。\n", encoding="utf-8")


def make_case_01(case_dir):
    """轻度缺陷：缺 README、报告缺 3 个章节、requirements 空、文件名无学号"""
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


def make_case_02(case_dir):
    """中度缺陷：语法错 + 缺章节 + 空 requirements + 拼写错"""
    (case_dir / "src").mkdir()
    # 语法错：def broken() 缺冒号
    (case_dir / "src" / "main.py").write_text(
        "def broken()\n    return 42\n", encoding="utf-8")
    # 运行时拼写错（py_compile 通过，但模块级执行会 AttributeError）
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
    # 缺 README、缺 requirements.txt
    _make_docx(
        case_dir / "MyProject_FINAL_v2.zip_真的最终版.docx",  # 文件名混乱，无学号
        sections=[
            (1, "说明"),
            (0, "这是报告"),
        ]  # 缺所有 5 个章节
    )


def make_case_04(case_dir):
    """真实结构：整个项目套一层「学号_姓名_作业」目录 —— 不应该因此产生任何误报。

    这是最容易翻车的场景：不解包下钻的话，README/requirements 全部"不存在"。
    """
    inner = case_dir / "202530224014_杨陈宏_作业"
    inner.mkdir()
    make_healthy(inner)



def _replace_report(case_dir, sections, name="202530224014_杨陈宏_实验报告.docx"):
    """把 healthy 的报告换掉（保留 report/ 目录结构）。"""
    report_dir = case_dir / "report"
    for old in report_dir.glob("*.docx"):
        old.unlink()
    _make_docx(report_dir / name, sections)


def make_case_05(case_dir):
    """结构齐全，但报告是空壳：只写了标题，正文 < 100 字。"""
    make_healthy(case_dir)
    _replace_report(case_dir, [(1, "报告")])


def make_case_06(case_dir):
    """内容好、结构差：报告五章齐全，但源码在 code/、无 requirements、无 docs/。"""
    make_healthy(case_dir)
    (case_dir / "src").rename(case_dir / "code")
    (case_dir / "requirements.txt").unlink()
    shutil.rmtree(case_dir / "docs")


def make_case_07(case_dir):
    """其余合规，但代码里硬编码了密钥和 Windows 绝对路径。"""
    make_healthy(case_dir)
    main = case_dir / "src" / "main.py"
    main.write_text(
        main.read_text(encoding="utf-8")
        + "\nAPI_KEY = \"sk-abcdefghijklmnopqrstuvwxyz\"\n"
        + "DATA = \"C:\\\\data\\\\input.csv\"\n",
        encoding="utf-8")


def make_case_08(case_dir):
    """其余合规，但包里有缓存文件、且存在一个 GBK 编码的源码文件。"""
    make_healthy(case_dir)
    cache = case_dir / "__pycache__"
    cache.mkdir()
    (cache / "main.cpython-313.pyc").write_bytes(b"\x00\x01\x02")
    (case_dir / "src" / "gbk_notes.py").write_bytes("# 中文注释\nprint(1)\n".encode("gbk"))


def make_case_09(case_dir):
    """其余合规，但包里嵌了一个没解压的 assets.zip。"""
    make_healthy(case_dir)
    with zipfile.ZipFile(case_dir / "assets.zip", "w") as zf:
        zf.writestr("data.txt", "hello")


def make_case_10(case_dir):
    """命名混乱 + 目录不规范：报告无学号、源码在 code/。"""
    make_healthy(case_dir)
    (case_dir / "src").rename(case_dir / "code")
    body = "这一段是正文，用来保证报告超过 100 字，避免触发 R20。"
    _replace_report(
        case_dir,
        [(1, "实验目的"), (0, body), (1, "实验原理"), (0, body),
         (1, "实现过程"), (0, body), (1, "结果分析"), (0, body),
         (1, "总结"), (0, body)],
        name="报告.docx",
    )


def make_case_11(case_dir):
    """README 缺概述 + 缺 docs/ + 源码没有入口。"""
    make_healthy(case_dir)
    (case_dir / "README.md").write_text(
        "# 作业\n\n## 运行方法\n```bash\npython src/main.py\n```\n", encoding="utf-8")
    shutil.rmtree(case_dir / "docs")
    (case_dir / "src" / "main.py").write_text("print('run')\n", encoding="utf-8")



def make_case_12(case_dir):
    """结构全过、报告却是空壳：没有章节标题，正文是 140 字废话（≥100 字，R20 不报）。

    这个 case 是给 fast 路由准备的「陷阱」：确定性 19 条全过，
    但语义层该报 R07–R10 —— 用来暴露「全过就跳过 LLM」的风险。
    """
    make_healthy(case_dir)
    filler = "本项目按照课程要求完成了相应的工作内容，代码结构清晰，运行过程稳定，各项指标均达到预期水平。" * 4
    _replace_report(case_dir, [(0, filler)])


def pack(case_dir, zip_path):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in case_dir.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(case_dir))


# ---------- 自检 ----------

def verify_healthy_package(zip_path):
    """解压 healthy 包，验证 docx 能被 python-docx 打开、py 能被 ast 解析"""
    from docx import Document

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())

        assert any("README" in n for n in names), "README.md 缺失"

        py_names = [n for n in names if n.endswith(".py")]
        assert py_names, "没找到 .py 文件"
        for py_name in py_names:
            ast.parse(zf.read(py_name).decode("utf-8"), filename=py_name)

        docx_names = [n for n in names if n.endswith(".docx")]
        assert docx_names, "没找到 .docx 文件"
        ok = False
        for dn in docx_names:
            try:
                Document(io.BytesIO(zf.read(dn)))
                ok = True
                break
            except Exception as e:  # noqa: BLE001
                print(f"  [WARN] {dn} 打开失败: {e}")
        assert ok, f"所有 .docx 都打不开: {docx_names}"

        readme = next(n for n in names if "README" in n)
        readme_text = zf.read(readme).decode("utf-8").lower()
        assert "运行" in readme_text or "run" in readme_text, "README 缺运行方法关键词"

    print("  [OK] healthy_submission.zip 自检通过")


def require_truth(case_name):
    """truth 是唯一真源：zip 生成了但缺 truth，直接失败，避免基准集悄悄不完整。"""
    p = CASES_DIR / f"{case_name}-truth.yaml"
    if not p.exists():
        sys.exit(f"[FAIL] 缺少 {p.name}：真值以 YAML 为唯一真源，请先补齐再生成基准包。")


# ---------- 主流程 ----------

def build(case_name, maker, zip_name):
    print(f"生成 {zip_name} ...")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / case_name
        d.mkdir()
        maker(d)
        pack(d, CASES_DIR / zip_name)
    require_truth(case_name)


def main():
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

    if "--verify" in sys.argv:
        print("\n=== 自检 healthy 包 ===")
        verify_healthy_package(CASES_DIR / "healthy_submission.zip")

    print("\n基准集生成完毕：")
    for f in sorted(CASES_DIR.iterdir()):
        print(f"  {f.name:35s} {f.stat().st_size:>6} bytes")


if __name__ == "__main__":
    main()
