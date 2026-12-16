from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from src.contracts import ChatJsonClient
from src.llm import AiServiceCallError, DeepSeekClient, OpenAICompatibleClient, SavedServiceClient, _parse_json_response


def create_ai_client(config: dict[str, Any], *, provider: str | None, model: str,
                     purpose: str | None = None) -> ChatJsonClient:
    provider_name = (provider or _ai_config(config).get("default_provider") or "deepseek").strip().lower()
    providers = _ai_config(config).get("providers", {})
    if not isinstance(providers, dict):
        raise ValueError("ai.providers 必须是对象")

    saved = _provider_config(providers, provider_name)
    if provider_name.startswith("saved_api_") and saved.get("managed_service"):
        if saved.get("key_error"):
            raise AiServiceCallError("key_unavailable")
        return SavedServiceClient(api_key=saved.get("api_key") or "local", base_url=saved["base_url"],
            model=saved["model"], provider_name=provider_name, timeout_seconds=120, max_retries=0,
            include_temperature=False)

    if provider_name == "deepseek":
        return DeepSeekClient(model=model)
    if provider_name in {"ollama", "local", "vllm", "lmstudio", "openai_compatible"}:
        provider_config = _provider_config(providers, provider_name)
        # A provider with a base_url is also accepted under an arbitrary name;
        # this makes adding a new OpenAI-compatible gateway configuration-only.
        return OpenAICompatibleClient(
            api_key=_provider_api_key(provider_config),
            base_url=str(provider_config.get("base_url") or "http://127.0.0.1:11434/v1"),
            model=str(provider_config.get("model") or model or "qwen3:8b"),
            timeout_seconds=int(provider_config.get("timeout_seconds") or 600),
            provider_name=provider_name,
            extra_body=_provider_extra_body(provider_config),
        )
    if provider_name == "cursor":
        provider_config = _provider_config(providers, "cursor")
        return CursorAgentClient(
            model=str(provider_config.get("model") or model or "composer-2.5"),
            cwd=str(provider_config.get("cwd") or "."),
            timeout_seconds=int(provider_config.get("timeout_seconds") or 600),
        )
    if provider_name == "codex":
        provider_config = _provider_config(providers, "codex")
        return CodexCliClient(
            command_template=provider_config.get("command_template") or ["codex", "exec", "-"],
            model=str((provider_config.get("reply_model") if purpose == "reply" else None) or provider_config.get("model") or model or ""),
            cwd=str(provider_config.get("cwd") or "."),
            timeout_seconds=int(provider_config.get("timeout_seconds") or 600),
            use_stdin=bool(provider_config.get("stdin", True)),
            reasoning_effort=str(provider_config.get("reply_reasoning_effort", "low")) if purpose == "reply" else None,
        )

    provider_config = _provider_config(providers, provider_name)
    if provider_config.get("base_url"):
        return OpenAICompatibleClient(
            api_key=_provider_api_key(provider_config),
            base_url=str(provider_config["base_url"]),
            model=str(provider_config.get("model") or model or "auto"),
            timeout_seconds=int(provider_config.get("timeout_seconds") or 600),
            provider_name=provider_name,
            extra_body=_provider_extra_body(provider_config),
        )
    raise ValueError(f"不支持的 AI 引擎：{provider_name}")


def provider_model(config: dict[str, Any], *, provider: str | None, deep: bool) -> str:
    provider_name = (provider or _ai_config(config).get("default_provider") or "deepseek").strip().lower()
    if provider_name == "deepseek":
        from src.config import get_model

        return get_model(config, deep)

    providers = _ai_config(config).get("providers", {})
    if not isinstance(providers, dict):
        raise ValueError("ai.providers 必须是对象")
    provider_config = _provider_config(providers, provider_name)
    if provider_config.get("model"):
        return str(provider_config["model"])
    return "auto"


def _provider_api_key(provider_config: dict[str, Any]) -> str | None:
    """Resolve a provider key without putting secrets in YAML."""

    load_dotenv()
    env_name = str(provider_config.get("api_key_env") or "").strip()
    if env_name:
        return os.getenv(env_name)
    configured_key = provider_config.get("api_key")
    if configured_key:
        return str(configured_key)
    # Local gateways (Ollama/LM Studio/vLLM) generally ignore the key.  A
    # conventional env var is still supported for secured reverse proxies.
    return os.getenv("OPENAI_COMPATIBLE_API_KEY") or os.getenv("OLLAMA_API_KEY")


def _provider_extra_body(provider_config: dict[str, Any]) -> dict[str, Any] | None:
    value = provider_config.get("extra_body")
    return dict(value) if isinstance(value, dict) else None


def _provider_config(providers: dict[str, Any], name: str) -> dict[str, Any]:
    value = providers.get(name, {})
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"ai.providers.{name} 必须是对象")
    return value


class CursorAgentClient:
    def __init__(self, *, model: str, cwd: str, timeout_seconds: int = 600) -> None:
        load_dotenv()
        self.model = model
        self.cwd = Path(cwd).resolve()
        self.timeout_seconds = timeout_seconds

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        try:
            from cursor_sdk import Agent, AgentOptions, LocalAgentOptions
        except ImportError as error:
            raise RuntimeError("当前版本未安装可选的 Cursor 组件。使用源码版时，可通过 pip install cursor-sdk==0.1.7 安装。") from error

        api_key = os.getenv("CURSOR_API_KEY")
        if not api_key:
            raise RuntimeError("缺少 CURSOR_API_KEY。请在 .env 中配置 Cursor API Key。")

        prompt = _messages_to_json_prompt(messages)
        result = Agent.prompt(
            prompt,
            AgentOptions(
                api_key=api_key,
                model=model or self.model,
                local=LocalAgentOptions(cwd=str(self.cwd)),
            ),
        )
        text = _result_text(result)
        return _parse_json_response(text)


class CodexCliClient:
    def __init__(
        self,
        *,
        command_template: list[str],
        model: str,
        cwd: str,
        timeout_seconds: int = 600,
        use_stdin: bool = True,
        reasoning_effort: str | None = None,
    ) -> None:
        self.command_template = [str(part) for part in command_template]
        self.model = model
        self.cwd = Path(cwd).resolve()
        self.timeout_seconds = timeout_seconds
        self.use_stdin = use_stdin
        self.reasoning_effort = reasoning_effort

    def image_json(self, image_paths: list[str | Path], *, prompt: str, schema: dict[str, Any],
                   model: str | None = None, reasoning_effort: str = "low") -> dict[str, Any]:
        """Use native CLI image attachments and a validated final response file.

        An isolated working directory keeps unrelated project instructions and
        chat files out of this image-only task. Never parse progress JSON as the
        answer, and never include CLI stderr (which may echo media) in errors.
        """
        paths = [Path(path).resolve(strict=True) for path in image_paths]
        if not paths:
            raise ValueError("图片分析需要至少一个文件")
        selected_model = model if model and model != "auto" else self.model
        with tempfile.TemporaryDirectory(prefix="wechat-vision-") as directory:
            task_dir = Path(directory)
            schema_path, output = task_dir / "schema.json", task_dir / "answer.json"
            schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
            # Reuse the configured executable. Image work deliberately uses a
            # dedicated exec invocation rather than arbitrary text wrappers.
            executable = _resolve_command(self.command_template[0] if self.command_template else "codex", cwd=self.cwd)
            command = [executable, "exec", "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only",
                       "--output-schema", str(schema_path), "--output-last-message", str(output)]
            command.extend(_analysis_only_options())
            if selected_model and selected_model != "auto":
                command.extend(["--model", selected_model])
            if reasoning_effort in {"minimal", "low", "medium", "high"}:
                command.extend(["-c", "model_reasoning_effort=" + json.dumps(reasoning_effort)])
            for path in paths:
                command.extend(["--image", str(path)])
            command.append("-")
            completed = subprocess.run(command, cwd=directory, input=prompt, text=True, encoding="utf-8",
                                       errors="replace", capture_output=True, timeout=self.timeout_seconds,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if completed.returncode or not output.is_file():
                raise RuntimeError(f"Codex 图片分析失败（退出码 {completed.returncode}）")
            return _parse_json_response(output.read_text(encoding="utf-8"))

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        prompt = _messages_to_json_prompt(messages)
        selected_model = model if model and model != "auto" else self.model
        isolated = tempfile.TemporaryDirectory(prefix="wechat-analysis-")
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as file:
            file.write(prompt)
            prompt_file = file.name
        try:
            command = [
                part.format(
                    prompt=prompt,
                    prompt_file=prompt_file,
                    model=selected_model,
                    cwd=isolated.name,
                )
                for part in self.command_template
            ]
            command = _normalize_codex_command(command)
            if selected_model and selected_model != "auto" and not any(flag in command for flag in ("--model", "-m")):
                command.extend(["--model", selected_model])
            command.extend(_analysis_only_options())
            if "--ephemeral" not in command:
                command.append("--ephemeral")
            if self.reasoning_effort in {"minimal", "low", "medium", "high"}:
                command.extend(["-c", "model_reasoning_effort=" + json.dumps(self.reasoning_effort)])
            command[0] = _resolve_command(command[0], cwd=self.cwd)
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            startup_info = None
            if os.name == "nt":
                startup_info = subprocess.STARTUPINFO()
                startup_info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup_info.wShowWindow = subprocess.SW_HIDE
            completed = subprocess.run(
                command,
                cwd=isolated.name,
                input=prompt if self.use_stdin else None,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=self.timeout_seconds,
                creationflags=creation_flags,
                startupinfo=startup_info,
            )
        except FileNotFoundError as error:
            raise RuntimeError(
                "找不到 Codex CLI 命令："
                + (self.command_template[0] if self.command_template else "codex")
                + "。请确认 Codex 已安装，或在 config.yaml 的 "
                + "ai.providers.codex.command_template 第一项配置 codex.cmd 的绝对路径。"
            ) from error
        finally:
            Path(prompt_file).unlink(missing_ok=True)
            isolated.cleanup()

        if completed.returncode != 0:
            raise RuntimeError(
                f"Codex 命令执行失败（退出码 {completed.returncode}）"
            )
        return _parse_json_response(completed.stdout)


def _ai_config(config: dict[str, Any]) -> dict[str, Any]:
    value = config.get("ai", {})
    if not isinstance(value, dict):
        raise ValueError("ai 配置必须是对象")
    return value


def _messages_to_json_prompt(messages: list[dict[str, str]]) -> str:
    rendered = "\n\n".join(
        f"{message.get('role', 'user').upper()}:\n{message.get('content', '')}" for message in messages
    )
    return (
        "你是本项目的只读分析助手。请严格完成下面任务，只输出一个合法 JSON 对象，"
        "不要使用 Markdown，不要解释过程，不要调用工具、访问网络或读取和修改任何文件。"
        "全部必要资料都在下方消息中。\n\n"
        f"{rendered}"
    )


def _resolve_command(command: str, *, cwd: Path | None = None) -> str:
    if any(separator in command for separator in ("/", "\\")):
        path = Path(command)
        return str(path if path.is_absolute() else ((cwd or Path.cwd()) / path).resolve())
    resolved = shutil.which(command)
    if resolved:
        return resolved
    if os.name == "nt" and not command.lower().endswith((".exe", ".cmd", ".bat")):
        resolved = shutil.which(command + ".cmd")
        if resolved:
            return resolved
    return command


def _analysis_only_options() -> list[str]:
    """CLI-local overrides: no MCP startup or repository/skills context.

    These affect this subprocess only, never the user's Codex configuration.
    JSON analysis and native image inputs need no coding-agent tools.
    """
    settings = ["features.shell_tool=false", "features.view_image=false", 'web_search="disabled"',
                "skills.include_instructions=false", "skills.bundled.enabled=false",
                "skills.max_context_tokens=1", "project_doc_max_bytes=0"]
    config_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        configured = tomllib.loads((config_home / "config.toml").read_text(encoding="utf-8"))
        for name in configured.get("mcp_servers", {}):
            # The CLI override parser splits dots itself (quoted components
            # become literal names); only override simple server identifiers.
            if re.fullmatch(r"[\w-]+", str(name)):
                settings.append(f"mcp_servers.{name}.enabled=false")
    except (OSError, ValueError, TypeError):
        pass
    return [part for value in settings for part in ("-c", value)]


def _normalize_codex_command(command: list[str]) -> list[str]:
    if len(command) < 2:
        return command
    executable = Path(command[0]).name.lower()
    if not executable.startswith("codex"):
        return command
    if command[1] != "exec":
        return command
    if "--skip-git-repo-check" in command:
        return command
    return [command[0], command[1], "--skip-git-repo-check", *command[2:]]


def _result_text(result: object) -> str:
    for attr in ("result", "text", "output"):
        value = getattr(result, attr, None)
        if isinstance(value, str):
            return value
    return str(result)
