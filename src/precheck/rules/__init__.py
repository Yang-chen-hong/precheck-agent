"""规则包：checklist.yaml 是本包的数据文件，随 wheel 一起分发。

必须存在这个 __init__.py，否则 setuptools 不会把 rules/ 识别为包，
`pip install .` 后运行时找不到 checklist.yaml。
"""
from pathlib import Path

RULES_FILE = Path(__file__).parent / "checklist.yaml"

__all__ = ["RULES_FILE"]
