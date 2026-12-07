"""子 Agent 专用工具箱。

和 LocalToolbox 的区别：
1. **共享 root**：不自己解包、不创建临时目录，直接用编排器给的已解包目录
   —— 4 个子 Agent 读同一份提交包，不重复 IO；
2. **只暴露语义取证工具**：list_files / read_docx_headings / read_text / search_text；
   子 Agent 不能调 run_deterministic_rules（那是编排器的活），
   也不能 unpack（包已解好）；
3. **只登记一条判定**：每个子 Agent 只负责一条规则，record_verdict 覆盖式写入，
   编排器从 self.verdict 取结果。

复用 LocalToolbox 的底层实现（路径安全、docx 解析等），不重造轮子。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...llm.base import ToolSpec
from ...tools.base import LocalToolbox


class SubAgentToolbox(LocalToolbox):
    """共享 root、只含语义工具的轻量工具箱。"""

    # 只保留语义取证需要的工具 + 登记判定
    SEMANTIC_SPECS = [
        s for s in LocalToolbox.SPECS
        if s.name in {"list_files", "read_docx_headings", "read_text", "search_text", "record_semantic_verdict"}
    ]

    def __init__(self, root: Path) -> None:
        # 跳过 LocalToolbox.__init__（它会 mkdtemp 建自己的沙箱），
        # 直接用编排器给的共享 root。
        self._tmp = None  # 不拥有临时目录，close 时不清理
        self.root = root
        self.verdict: dict[str, Any] | None = None

    # ---------- 内核接口 ----------

    def list_tools(self) -> list[ToolSpec]:
        return list(self.SEMANTIC_SPECS)

    def call(self, name: str, args: dict[str, Any]) -> str:
        if name == "record_semantic_verdict":
            return self._record_verdict(**args)
        # 其余走 LocalToolbox 的实现（list_files / read_text / ...）
        return super().call(name, args)

    # ---------- 语义判定登记 ----------

    def _record_verdict(self, rule_id: str, verdict: str, evidence: str,
                        confidence: float = 0.8) -> str:
        if verdict not in {"pass", "fail"}:
            raise ValueError(f"verdict 只能是 pass/fail，收到 {verdict!r}")
        try:
            confidence = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            confidence = 0.8
        self.verdict = {
            "rule": rule_id,
            "verdict": verdict,
            "confidence": round(confidence, 2),
            "evidence": evidence[:200],
        }
        return f"[OK] 已登记 {rule_id} = {verdict}（置信度 {confidence:.2f}）"

    def close(self) -> None:
        # 共享 root 由编排器统一清理，这里什么都不做
        pass
