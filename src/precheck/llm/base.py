"""LLM 层的公共数据结构：Step / ToolCall / ToolSpec。

内核只认这几个对象，不认具体是哪家模型 —— 换 DeepSeek / Qwen / Ollama / mock
都只是换一个 Provider 实现，loop.py 一行不用改。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ToolCall:
    """模型要求执行的一次工具调用。"""

    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class Step:
    """模型的一步输出：要么是"思考 + 动作"，要么是"最终结论"。"""

    thought: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    final: str | None = None
    tokens: int = 0  # 本步消耗的 token，用于预算与成本统计

    @property
    def is_final(self) -> bool:
        return self.final is not None


@dataclass(frozen=True)
class ToolSpec:
    """工具的声明（名字 / 说明 / JSON Schema / 是否危险）。"""

    name: str
    description: str
    parameters: dict[str, Any]
    dangerous: bool = False


class Provider(Protocol):
    """任何模型后端都只需实现这一个方法。"""

    def think(self, task: str, history: list[dict], tools: list[ToolSpec]) -> Step: ...


def to_openai_tools(tools: list[ToolSpec]) -> list[dict]:
    """ToolSpec -> OpenAI function calling 的 tools 参数。"""
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            },
        }
        for t in tools
    ]
