"""LLM 适配层：默认走基座的 provider 配置，可用环境变量覆盖。

为什么需要这层：
- 正常部署时，基座从 `data/user/settings/model_catalog.json` 读 provider，直接调
  `deeptutor.services.llm.complete(prompt, system_prompt=...)` 即可；
- 但做离线评测 / CI / 换模型对比时，不方便改基座设置文件，因此支持三个环境变量覆盖：
  `DEEPTUTOR_ASSIGNMENT_API_KEY` / `_BASE_URL` / `_MODEL`；
- 都没设时，完全走基座默认（与基座其他功能用同一个模型、同一份 key）。

覆盖变量优先级高于基座设置，便于"同一套代码跑 baseline 与 improved 两个模型"。
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

ENV_API_KEY = "DEEPTUTOR_ASSIGNMENT_API_KEY"
ENV_BASE_URL = "DEEPTUTOR_ASSIGNMENT_BASE_URL"
ENV_MODEL = "DEEPTUTOR_ASSIGNMENT_MODEL"


def _override() -> dict[str, str]:
    """收集覆盖参数。

    顺序：请求头里的用户配置（X-LLM-Key…）> DEEPTUTOR_ASSIGNMENT_* > DEEPSEEK_* > 项目根 .env。
    都没有时返回空字典——在 DeepTutor 宿主里会走基座的 complete；
    在 precheck 宿主里没有基座，此时会抛"未配置模型"的明确错误。
    """
    try:  # 用户在浏览器里填的 Key（通过请求头带上来），优先
        from ..request_llm import current_config

        rc = current_config()
        if rc and rc.get("api_key"):
            return {
                "api_key": rc["api_key"],
                "base_url": rc.get("base_url") or "https://api.deepseek.com/v1",
                "model": rc.get("model") or "deepseek-chat",
            }
    except Exception:  # noqa: BLE001 - 基座/独立使用环境下没有这个模块，照旧走环境变量
        pass

    api_key = os.environ.get(ENV_API_KEY) or os.environ.get("DEEPSEEK_API_KEY") or ""
    base_url = os.environ.get(ENV_BASE_URL) or os.environ.get("DEEPSEEK_BASE_URL") or ""
    model = os.environ.get(ENV_MODEL) or os.environ.get("DEEPSEEK_MODEL") or ""

    if not api_key or not base_url:
        file_values = _read_dotenv()
        api_key = api_key or file_values.get("DEEPSEEK_API_KEY", "")
        base_url = base_url or file_values.get("DEEPSEEK_BASE_URL", "")
        model = model or file_values.get("DEEPSEEK_MODEL", "")

    if not api_key or not base_url:
        return {}
    payload = {"api_key": api_key, "base_url": base_url}
    if model:
        payload["model"] = model
    return payload


def _read_dotenv() -> dict[str, str]:
    """读项目根的 .env（只认 DEEPSEEK_* 三个键），避免依赖 python-dotenv。"""
    import pathlib

    for parent in pathlib.Path(__file__).resolve().parents:
        candidate = parent / ".env"
        if not candidate.exists():
            continue
        values: dict[str, str] = {}
        for line in candidate.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
        if values:
            return values
    return {}


async def call_llm(prompt: str, system_prompt: str, *, max_retries: int = 2) -> str:
    """调用模型。参数与基座 `complete` 的前两个位置参数一致，便于替换。

    两条路径：
    - 没配覆盖变量 → 基座 `services/llm.complete`（与基座其他功能同模型、同 key）；
    - 配了覆盖变量 → 直连 OpenAI 兼容接口。这条路径用于离线评测 / CI / 换模型对比，
      不依赖基座的 provider 注册表，也不受基座依赖链影响。

    Args:
        prompt: 用户消息。
        system_prompt: 系统提示（三个模块各自不同，扮演不同角色）。
        max_retries: 失败重试次数。

    Returns:
        模型输出的原始文本。

    Raises:
        RuntimeError: provider 不可用或重试耗尽。
    """
    override = _override()
    if override:
        return await _complete_direct(prompt, system_prompt, override, max_retries=max_retries)

    try:
        from deeptutor.services.llm import complete  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "未配置模型：请设置 DEEPTUTOR_ASSIGNMENT_API_KEY/BASE_URL，"
            "或在项目根 .env 里配置 DEEPSEEK_API_KEY/BASE_URL"
        ) from exc

    try:
        return await complete(prompt, system_prompt=system_prompt, max_retries=max_retries)
    except Exception as exc:  # noqa: BLE001 - 统一成 RuntimeError，上层按"服务不可用"处理
        raise RuntimeError(f"模型调用失败：{exc}") from exc


async def _complete_direct(
    prompt: str,
    system_prompt: str,
    override: dict[str, str],
    *,
    max_retries: int,
) -> str:
    """直连 OpenAI 兼容接口（覆盖模式专用）。"""
    try:
        from openai import AsyncOpenAI
    except ImportError as exc:
        raise RuntimeError("覆盖模式需要 openai SDK；或去掉 DEEPTUTOR_ASSIGNMENT_* 走基座") from exc

    import httpx

    # trust_env=False：不读系统代理。实测机器上配了 HTTP(S)_PROXY 时，
    # 直连请求会被代理转走并返回 Connection error，而 base_url 明明是可达的。
    http_client = httpx.AsyncClient(trust_env=False, timeout=120.0)
    client = AsyncOpenAI(
        api_key=override["api_key"],
        base_url=override["base_url"],
        timeout=120.0,
        max_retries=max_retries,
        http_client=http_client,
    )
    model = override.get("model") or "deepseek-chat"
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            response = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.1,
                max_tokens=2000,
            )
            return (response.choices[0].message.content or "").strip()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.warning("直连调用失败（第 %d 次）：%s", attempt + 1, exc)
    raise RuntimeError(f"模型调用失败：{last_error}")


__all__ = ["call_llm"]
