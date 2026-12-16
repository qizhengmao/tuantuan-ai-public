from __future__ import annotations

import argparse
from typing import Any

from mcp.server.fastmcp import FastMCP

from main import run_analyze, run_dictionary, run_translate
from src.config import load_config


mcp = FastMCP("wechat-chat-distillation")


@mcp.tool()
def analyze_wechat_persona(
    person: str,
    csv_path: str = "data/chat.csv",
    config_path: str = "config.yaml",
    deep: bool = False,
    provider: str | None = None,
    source_format: str | None = None,
) -> dict[str, Any]:
    """分析某个微信联系人的性格画像，并生成 Markdown/JSON 报告。"""
    config = load_config(config_path)
    args = argparse.Namespace(
        person=person,
        csv=csv_path,
        json=True,
        deep=deep,
        provider=provider,
        source_format=source_format,
    )
    return run_analyze(args, config)


@mcp.tool()
def build_wechat_phrase_dictionary(
    person: str,
    csv_path: str = "data/chat.csv",
    config_path: str = "config.yaml",
    deep: bool = False,
    provider: str | None = None,
    source_format: str | None = None,
) -> dict[str, Any]:
    """根据某个微信联系人的发言生成个人表达词典。"""
    config = load_config(config_path)
    args = argparse.Namespace(
        person=person,
        csv=csv_path,
        json=True,
        deep=deep,
        provider=provider,
        source_format=source_format,
    )
    return run_dictionary(args, config)


@mcp.tool()
def translate_wechat_message(
    person: str,
    text: str,
    config_path: str = "config.yaml",
    persona_json: str | None = None,
    dictionary_json: str | None = None,
    deep: bool = False,
    provider: str | None = None,
) -> dict[str, Any]:
    """结合已生成画像，把某个人的一句话翻译成潜台词和可回复建议。"""
    config = load_config(config_path)
    args = argparse.Namespace(
        person=person,
        text=text,
        persona=persona_json,
        dictionary=dictionary_json,
        json=True,
        deep=deep,
        provider=provider,
        source_format=None,
    )
    return run_translate(args, config)


if __name__ == "__main__":
    mcp.run()
