"""每次请求的 LLM 配置（可选）：前端在浏览器里填的 Key 通过请求头带上来。

背景：公网部署（Render 免费实例）不该把 API Key 写进代码或共享给所有人。
每个用户可以在自己的浏览器里填 Key，通过以下请求头传给服务端：

    X-LLM-Key      必填，DeepSeek（或其他 OpenAI 兼容）API Key
    X-LLM-Base     可选，默认 https://api.deepseek.com/v1
    X-LLM-Model    可选，默认 deepseek-chat

用 contextvar 保存「本次请求」的配置，请求结束即丢；不落盘、不进日志。
请求头没有时，一切照旧走环境变量 / .env（服务端统一配置）。
"""

from __future__ import annotations

from contextvars import ContextVar, Token

_request_llm: ContextVar[dict | None] = ContextVar("request_llm", default=None)

DEFAULT_BASE = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"


def set_config(cfg: dict | None) -> Token:
    return _request_llm.set(cfg)


def reset_config(token: Token) -> None:
    _request_llm.reset(token)


def current_config() -> dict | None:
    return _request_llm.get()


def config_from_headers(headers) -> dict | None:
    """从 HTTP 请求头取出用户配置；没有 Key 时返回 None。"""
    api_key = (headers.get("x-llm-key") or "").strip()
    if not api_key:
        return None
    return {
        "api_key": api_key,
        "base_url": (headers.get("x-llm-base") or "").strip() or DEFAULT_BASE,
        "model": (headers.get("x-llm-model") or "").strip() or DEFAULT_MODEL,
    }
