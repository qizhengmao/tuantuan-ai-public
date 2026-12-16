from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import yaml


DEFAULT_CONFIG_PATH = Path("config.yaml")


def load_config(config_path: str | Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"找不到配置文件：{path}")
    with path.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}
    load_configured_plugins(config)
    return config


def load_configured_plugins(config: dict[str, Any]) -> list[str]:
    """Import optional local extension modules declared by the user.

    A plugin module can call ``src.importers.register_importer`` (or register
    another application extension) during import.  The list is intentionally
    explicit and empty by default; no code is discovered implicitly.
    """

    raw_plugins = config.get("plugins", [])
    if raw_plugins is None:
        return []
    if isinstance(raw_plugins, str):
        raw_plugins = [raw_plugins]
    if not isinstance(raw_plugins, list):
        raise ValueError("plugins 必须是模块名列表")
    loaded: list[str] = []
    for item in raw_plugins:
        module_name = str(item or "").strip()
        if not module_name:
            continue
        importlib.import_module(module_name)
        loaded.append(module_name)
    return loaded


def get_model(config: dict[str, Any], use_deep_model: bool = False) -> str:
    models = config.get("models", {})
    if use_deep_model:
        return models.get("deep", "deepseek-v4-pro")
    return models.get("default", "deepseek-v4-flash")


def get_output_dir(config: dict[str, Any]) -> Path:
    return Path(config.get("output_dir", "output"))


def get_input_format(config: dict[str, Any]) -> str | None:
    value = config.get("input_format")
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def get_memory_config(config: dict[str, Any]) -> dict[str, Any]:
    memory = config.get("memory", {})
    if not isinstance(memory, dict):
        memory = {}
    return {
        "enabled": bool(memory.get("enabled", True)),
        "db_path": str(memory.get("db_path") or Path(config.get("output_dir", "output")) / "memory.sqlite3"),
        "top_k": max(1, int(memory.get("top_k", 6))),
        "window": max(0, int(memory.get("window", 2))),
    }


def get_analysis_config(config: dict[str, Any]) -> dict[str, int]:
    analysis = config.get("analysis", {})
    return {
        "max_messages": int(analysis.get("max_messages", 5000)),
        "chunk_size": int(analysis.get("chunk_size", 120)),
    }
