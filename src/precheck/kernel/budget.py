"""预算：步数 / token / 墙钟时间。三个终止条件里的两个靠它。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class Budget:
    max_steps: int = 12
    max_tokens: int = 60_000
    max_seconds: float = 180.0
    steps: int = 0
    tokens: int = 0
    started: float = field(default_factory=time.monotonic)

    def tick(self) -> None:
        self.steps += 1

    def add_tokens(self, n: int) -> None:
        self.tokens += n

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def exhausted(self) -> str | None:
        """耗尽则返回原因字符串，否则 None。"""
        if self.steps >= self.max_steps:
            return f"步数达到上限 {self.max_steps}"
        if self.tokens >= self.max_tokens:
            return f"token 达到上限 {self.max_tokens}"
        if self.elapsed() >= self.max_seconds:
            return f"耗时达到上限 {self.max_seconds:.0f}s"
        return None
