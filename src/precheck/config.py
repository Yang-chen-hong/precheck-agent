"""运行配置：从 .env / 环境变量读取，不引入 python-dotenv 依赖。"""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

# 每个后端：base_url、默认模型、key 的环境变量名
PRESETS: dict[str, tuple[str, str, str]] = {
    "deepseek": ("https://api.deepseek.com/v1", "deepseek-chat", "DEEPSEEK_API_KEY"),
    "qwen": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus", "QWEN_API_KEY"),
    "ollama": ("http://localhost:11434/v1", "qwen2.5:7b", ""),  # 本地不需要 key
}


@dataclass(frozen=True)
class Settings:
    backend: str = "mock"
    api_key: str = ""
    base_url: str = ""
    model: str = ""
    temperature: float = 0.2
    max_tokens: int = 1024


def _load_dotenv(path: Path) -> None:
    """极简 .env 解析：KEY=VALUE，# 开头注释，已存在的环境变量不覆盖。"""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_settings(backend: str | None = None, **overrides) -> Settings:
    """.env（项目根）→ 环境变量 → 显式参数，后者优先。"""
    # 浏览器里填的 Key（请求头带上来）优先于服务端配置
    try:
        from .request_llm import current_config

        rc = current_config()
        if rc and rc.get("api_key"):
            settings = Settings(
                backend="deepseek",
                api_key=rc["api_key"],
                base_url=rc.get("base_url") or "https://api.deepseek.com/v1",
                model=rc.get("model") or "deepseek-chat",
            )
            return replace(settings, **_clean(overrides))
    except Exception:  # noqa: BLE001
        pass

    _load_dotenv(Path.cwd() / ".env")
    _load_dotenv(Path(__file__).resolve().parents[2] / ".env")

    name = (backend or os.getenv("LLM_BACKEND") or "deepseek").lower()
    if name == "mock":
        return Settings(backend="mock", **_clean(overrides))

    if name not in PRESETS:
        raise ValueError(f"未知后端 {name!r}，可选：mock / {', '.join(PRESETS)}")
    default_url, default_model, key_env = PRESETS[name]
    prefix = name.upper()

    settings = Settings(
        backend=name,
        api_key=os.getenv(f"{prefix}_API_KEY", "") or (os.getenv(key_env, "") if key_env else ""),
        base_url=os.getenv(f"{prefix}_BASE_URL", default_url),
        model=os.getenv(f"{prefix}_MODEL", default_model),
    )
    return replace(settings, **_clean(overrides))


def _clean(overrides: dict) -> dict:
    return {k: v for k, v in overrides.items() if v is not None}
