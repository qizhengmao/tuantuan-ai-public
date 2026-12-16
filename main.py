from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from src.agent_clients import create_ai_client, provider_model
from src.events import write_jsonl
from src.analyze import (
    analyze_persona,
    generate_slang_dictionary,
    render_dictionary_markdown,
    render_persona_markdown,
    save_report,
)
from src.config import get_analysis_config, get_input_format, get_output_dir, load_config
from src.importers import load_events
from src.parse import get_messages_by_person, load_messages
from src.translate import load_json_if_exists, render_translation_markdown, translate_message


def main() -> None:
    parser = argparse.ArgumentParser(description="团团 AI 聊天分析工具")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")

    subparsers = parser.add_subparsers(dest="command", required=True)

    analyze_parser = subparsers.add_parser("analyze", help="生成性格画像")
    _add_common_args(analyze_parser)
    analyze_parser.add_argument("--deep", action="store_true", help="使用 deepseek-v4-pro")

    dict_parser = subparsers.add_parser("dict", help="生成个人表达词典")
    _add_common_args(dict_parser)
    dict_parser.add_argument("--deep", action="store_true", help="使用 deepseek-v4-pro")

    translate_parser = subparsers.add_parser("translate", help="把一句话翻译成潜台词")
    _add_common_args(translate_parser, include_csv=False)
    translate_parser.add_argument("--text", required=True, help="要翻译的原话")
    translate_parser.add_argument("--persona", help="画像 JSON 路径，默认读取 output/<person>_persona.json")
    translate_parser.add_argument("--dictionary", help="词典 JSON 路径，默认读取 output/<person>_dictionary.json")
    translate_parser.add_argument("--deep", action="store_true", help="使用 deepseek-v4-pro")

    normalize_parser = subparsers.add_parser("normalize", help="把 CSV/其他输入转换为标准 JSONL 事件")
    _add_common_args(normalize_parser)
    normalize_parser.add_argument("--output", help="JSONL 输出路径，默认 data/chat.jsonl")

    args = parser.parse_args()
    config = load_config(args.config)

    if args.command == "analyze":
        result = run_analyze(args, config)
    elif args.command == "dict":
        result = run_dictionary(args, config)
    elif args.command == "translate":
        result = run_translate(args, config)
    elif args.command == "normalize":
        result = run_normalize(args, config)
    else:
        parser.error("未知命令")
        return

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))


def run_analyze(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    person = _person(args, config)
    messages = _load_person_messages(args, config, person)
    analysis_config = get_analysis_config(config)
    model = provider_model(config, provider=args.provider, deep=args.deep)
    client = create_ai_client(config, provider=args.provider, model=model)

    persona = analyze_persona(
        messages,
        person=person,
        client=client,
        model=model,
        chunk_size=analysis_config["chunk_size"],
        max_messages=analysis_config["max_messages"],
    )

    output_dir = get_output_dir(config)
    json_path = output_dir / f"{person}_persona.json"
    md_path = output_dir / f"{person}_画像.md"
    save_report(json.dumps(persona, ensure_ascii=False, indent=2), json_path)
    save_report(render_persona_markdown(persona), md_path)

    if not args.json:
        print(f"已生成画像：{md_path}")
    return {"persona": persona, "json_path": str(json_path), "markdown_path": str(md_path)}


def run_dictionary(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    person = _person(args, config)
    messages = _load_person_messages(args, config, person)
    analysis_config = get_analysis_config(config)
    model = provider_model(config, provider=args.provider, deep=args.deep)
    client = create_ai_client(config, provider=args.provider, model=model)

    dictionary = generate_slang_dictionary(
        messages,
        person=person,
        client=client,
        model=model,
        max_messages=analysis_config["max_messages"],
    )

    output_dir = get_output_dir(config)
    json_path = output_dir / f"{person}_dictionary.json"
    md_path = output_dir / f"{person}_词典.md"
    save_report(json.dumps(dictionary, ensure_ascii=False, indent=2), json_path)
    save_report(render_dictionary_markdown(dictionary), md_path)

    if not args.json:
        print(f"已生成词典：{md_path}")
    return {"dictionary": dictionary, "json_path": str(json_path), "markdown_path": str(md_path)}


def run_translate(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    person = _person(args, config)
    output_dir = get_output_dir(config)
    persona_path = args.persona or output_dir / f"{person}_persona.json"
    dictionary_path = args.dictionary or output_dir / f"{person}_dictionary.json"

    model = provider_model(config, provider=args.provider, deep=args.deep)
    client = create_ai_client(config, provider=args.provider, model=model)
    result = translate_message(
        args.text,
        person=person,
        client=client,
        model=model,
        persona=load_json_if_exists(persona_path),
        slang_dictionary=load_json_if_exists(dictionary_path),
    )

    if args.json:
        return result

    print(render_translation_markdown(result))
    return result


def run_normalize(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    csv_path = Path(args.csv or config.get("input_csv", "data/chat.csv"))
    events = load_events(
        csv_path,
        local_sender_name=str(config.get("local_sender_name", "我")),
        text_only=False,
        source_format=args.source_format or get_input_format(config),
    )
    output = Path(args.output or "data/chat.jsonl")
    write_jsonl(events, output)
    result = {"output": str(output), "event_count": len(events), "source": str(csv_path)}
    if not args.json:
        print(f"已转换 {len(events)} 条聊天事件：{output}")
    return result


def _add_common_args(parser: argparse.ArgumentParser, *, include_csv: bool = True) -> None:
    parser.add_argument("--person", help="目标联系人昵称，默认读取 config.yaml")
    parser.add_argument("--provider", help="模型提供方，默认读取 config.yaml，例如 deepseek/ollama")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON，适合 Codex/Cursor 调用")
    parser.add_argument(
        "--source-format",
        choices=("auto", "csv", "json", "jsonl"),
        help="输入聊天格式；默认按 config.yaml 或文件扩展名识别",
    )
    if include_csv:
        parser.add_argument("--csv", help="聊天记录 CSV 路径，默认读取 config.yaml")


def _person(args: argparse.Namespace, config: dict[str, Any]) -> str:
    person = args.person or config.get("target_person")
    if not person:
        raise ValueError("缺少目标联系人。请使用 --person 或在 config.yaml 设置 target_person。")
    return str(person)


def _load_person_messages(
    args: argparse.Namespace,
    config: dict[str, Any],
    person: str,
):
    csv_path = Path(args.csv or config.get("input_csv", "data/chat.csv"))
    all_messages = load_messages(
        csv_path,
        local_sender_name=str(config.get("local_sender_name", "我")),
        remote_sender_name=person,
        source_format=args.source_format or get_input_format(config),
    )
    person_messages = get_messages_by_person(all_messages, person)
    if not person_messages:
        raise ValueError(f"CSV 中没有找到发送者为“{person}”的文本消息。")
    return person_messages


if __name__ == "__main__":
    main()
