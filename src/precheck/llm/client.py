"""两种 Provider 实现：真实模型（OpenAI 兼容协议）与离线 mock。

为什么抹平成同一个协议：内核 loop.py 只调用 `think()`，
换 DeepSeek / Qwen / Ollama / mock 不需要改内核一行 —— 这也是答辩时
"后端可替换、可做模型对比实验"的落地依据。
"""
from __future__ import annotations

import json
import time
from typing import Any

from .base import Provider, Step, ToolCall, ToolSpec, to_openai_tools

SYSTEM_PROMPT = """你是「提交包预检 Agent」，负责检查学生交付的课程设计提交包是否符合交付要求。

工作方式（T-A-O）：
- Thought：先说明你这一步要查什么、为什么查；
- Action：调用提供的工具去获取事实，不要凭猜测下结论；
- Observation：根据工具返回继续判断，直到能给出结论。

硬性要求：
1. 只依据工具返回的事实下结论，观察里没有的信息不要编造。
2. 工具报错时读错误信息，修正参数后重试，不要重复同样的错误调用。
3. 最多 12 步；信息足够时立刻给结论，不要为了"多查几步"而拖延。
4. 最终结论要分条：问题是什么、依据哪条观察、建议怎么修。
"""


class OpenAIProvider:
    """DeepSeek / Qwen / Ollama 都走 OpenAI 兼容协议，只是 base_url 和模型名不同。"""

    def __init__(self, settings: Any) -> None:
        from openai import OpenAI

        if not settings.api_key and settings.backend != "ollama":
            raise RuntimeError(
                f"后端 {settings.backend} 缺少 API key："
                f"请在 .env 里填 {settings.backend.upper()}_API_KEY，或用 --mock 离线跑。"
            )
        self.settings = settings
        self.client = OpenAI(
            api_key=settings.api_key or "ollama",
            base_url=settings.base_url,
            timeout=60.0,
            max_retries=0,  # 重试由本类控制，便于记录到 trace
        )

    def think(self, task: str, history: list[dict], tools: list[ToolSpec]) -> Step:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history]
        payload: dict[str, Any] = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": self.settings.temperature,
            "max_tokens": self.settings.max_tokens,
        }
        if tools:
            payload["tools"] = to_openai_tools(tools)

        last_err: Exception | None = None
        for attempt in range(5):
            try:
                resp = self.client.chat.completions.create(**payload)
                break
            except Exception as exc:  # noqa: BLE001 - 网络/限流都按可重试处理
                last_err = exc
                time.sleep(min(2 ** attempt, 8))
        else:
            raise RuntimeError(f"模型调用连续失败 5 次：{last_err}") from last_err

        msg = resp.choices[0].message
        calls: list[ToolCall] = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}  # 参数不是合法 JSON：交给内核把可用工具列表回灌给模型
            calls.append(ToolCall(name=tc.function.name, args=args))

        usage = getattr(resp, "usage", None)
        tokens = int(getattr(usage, "total_tokens", 0) or 0)
        content = (msg.content or "").strip()
        return Step(
            thought=content,
            tool_calls=calls,
            final=None if calls else content,
            tokens=tokens,
        )


class MockProvider:
    """离线自检：按预置脚本吐出 Step，不联网、不花钱。

    用途：pytest、断网演示兜底、以及验证"内核本身正确"（而不是验证模型多聪明）。
    注意：mock 的结论是写死的，**不能**用它证明 Agent 有效果 —— 效果必须用真实模型跑。
    """

    def __init__(self, script: list[Step] | None = None) -> None:
        self.script = list(script or [])
        self.index = 0

    def think(self, task: str, history: list[dict], tools: list[ToolSpec]) -> Step:
        if self.index < len(self.script):
            step = self.script[self.index]
            self.index += 1
            return step
        return Step(thought="（mock）脚本已结束，直接给结论。", final="（mock）检查流程结束。")


def build_provider(settings: Any) -> Provider:
    if settings.backend == "mock":
        return MockProvider()
    return OpenAIProvider(settings)
