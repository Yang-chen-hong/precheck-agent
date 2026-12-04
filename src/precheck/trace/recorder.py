"""trace 落盘：每步一行 JSONL，trace_id 一个文件。

为什么是 JSONL 而不是内存里攒着最后写：
- 进程崩了，前面的步骤还在（调试时救命）；
- 一行一条，`jq` / 前端回放 / 答辩演示都能直接吃；
- 失败 trace 故意不删 —— 它就是最真实的调试记录（docs/07 的素材）。
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


class TraceRecorder:
    def __init__(self, trace_id: str | None = None, out_dir: str | Path = "traces") -> None:
        self.trace_id = trace_id or f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        self.dir = Path(out_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"{self.trace_id}.jsonl"
        self._closed = False

    def record(self, phase: str, **payload: Any) -> None:
        """phase: task / thought / action / observation / final"""
        if self._closed:
            return
        line = {"ts": round(time.time(), 3), "trace_id": self.trace_id, "phase": phase}
        line.update(payload)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")

    def close(self) -> Path:
        self._closed = True
        return self.path

    @staticmethod
    def read(path: str | Path) -> list[dict]:
        """把一份 trace 读回来（CLI 渲染时间线、答辩回放都用它）。"""
        p = Path(path)
        if not p.exists():
            return []
        return [
            json.loads(line)
            for line in p.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
