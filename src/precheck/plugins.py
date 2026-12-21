"""专业插件加载：内核通用，知识库/规则/工具/评测/报告模板按专业装配。

插件位于仓库根 plugins/<id>/，清单为 plugin.yaml。
MCP server 用 active_plugin() 读取 PRECHECK_PLUGIN（未设则默认 cs-course-design），
按清单只注册该专业的工具 —— 这就让 MCP 的 tools/list 随专业动态变化。
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
from typing import Any

PLUGINS_DIR = pathlib.Path(__file__).resolve().parents[2] / "plugins"
DEFAULT_PLUGIN = "cs-course-design"


def plugins_dir() -> pathlib.Path:
    return PLUGINS_DIR


def _read_manifest(directory: pathlib.Path) -> dict[str, Any] | None:
    manifest = directory / "plugin.yaml"
    if not manifest.exists():
        return None
    try:
        import yaml

        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or not data.get("id"):
        return None
    data["dir"] = str(directory)
    components = data.get("components") or {}
    data["components"] = {
        key: str(directory / value)
        for key, value in components.items()
        if isinstance(value, str)
    }
    return data


def get_plugin(plugin_id: str) -> dict[str, Any] | None:
    directory = PLUGINS_DIR / plugin_id
    if not directory.is_dir():
        return None
    return _read_manifest(directory)


def list_plugins() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not PLUGINS_DIR.is_dir():
        return items
    for directory in sorted(PLUGINS_DIR.iterdir()):
        if not directory.is_dir():
            continue
        data = _read_manifest(directory)
        if data:
            items.append(
                {
                    key: data.get(key)
                    for key in (
                        "id",
                        "name",
                        "majors",
                        "description",
                        "default_checks",
                        "tools",
                        "components",
                    )
                }
            )
    return items


def active_plugin(plugin_id: str | None = None) -> dict[str, Any]:
    """取当前插件：显式参数 > 环境变量 PRECHECK_PLUGIN > 默认。找不到时回退默认。"""
    pid = plugin_id or os.environ.get("PRECHECK_PLUGIN") or DEFAULT_PLUGIN
    plugin = get_plugin(pid)
    if plugin is None:
        plugin = get_plugin(DEFAULT_PLUGIN)
    if plugin is None:
        return {
            "id": "core",
            "name": "通用内核",
            "majors": [],
            "description": "",
            "tools": [],
            "components": {},
            "dir": "",
        }
    return plugin


def extra_tools(plugin: dict[str, Any]) -> dict[str, tuple[Any, str]]:
    """加载插件 tools.py 里的额外 MCP 工具：TOOLS = {name: (fn, description)}。"""
    directory = pathlib.Path(plugin.get("dir") or "")
    tools_py = directory / "tools.py" if str(directory) else None
    if not tools_py or not tools_py.exists():
        return {}
    module_name = "precheck_plugin_" + str(plugin.get("id", "plugin")).replace("-", "_")
    spec = importlib.util.spec_from_file_location(module_name, tools_py)
    if spec is None or spec.loader is None:
        return {}
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    raw = getattr(module, "TOOLS", {}) or {}
    found: dict[str, tuple[Any, str]] = {}
    for name, value in raw.items():
        if isinstance(value, (tuple, list)) and len(value) >= 2:
            found[str(name)] = (value[0], str(value[1]))
    return found


__all__ = ["plugins_dir", "list_plugins", "get_plugin", "active_plugin", "extra_tools", "DEFAULT_PLUGIN"]
