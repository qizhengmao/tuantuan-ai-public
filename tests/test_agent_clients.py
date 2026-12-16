import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.agent_clients import CodexCliClient, create_ai_client, _analysis_only_options


def test_reply_reasoning_overrides_high_template_without_changing_persona_default(tmp_path):
    config = {"ai": {"default_provider": "codex", "providers": {"codex": {
        "command_template": ["codex", "exec", "-c", 'model_reasoning_effort="high"', "-"], "cwd": str(tmp_path)}}}}
    reply = create_ai_client(config, provider=None, model="auto", purpose="reply")
    analysis = create_ai_client(config, provider=None, model="auto")
    with patch("src.agent_clients.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout='{}', stderr='')) as run:
        reply.chat_json([{"role": "user", "content": "test"}])
        assert run.call_args.args[0][-2:] == ["-c", 'model_reasoning_effort="low"']
        analysis.chat_json([{"role": "user", "content": "test"}])
        assert 'model_reasoning_effort="low"' not in run.call_args.args[0]
        assert Path(run.call_args.kwargs["cwd"]) != tmp_path


def test_analysis_overrides_disable_mcp_without_adding_invalid_quoted_server(tmp_path):
    (tmp_path / "config.toml").write_text('[mcp_servers.node_repl]\ncommand="node"\n', encoding="utf-8")
    with patch.dict("os.environ", {"CODEX_HOME": str(tmp_path)}):
        options = _analysis_only_options()
    assert "mcp_servers.node_repl.enabled=false" in options
    assert "features.shell_tool=false" in options
    assert "project_doc_max_bytes=0" in options


def test_configured_reply_model_is_passed_even_when_template_has_no_model_placeholder(tmp_path):
    config = {"ai": {"default_provider": "codex", "providers": {"codex": {
        "command_template": ["codex", "exec", "-"], "model": "auto", "reply_model": "reply-model", "cwd": str(tmp_path)}}}}
    client = create_ai_client(config, provider=None, model="auto", purpose="reply")
    with patch("src.agent_clients.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout='{}', stderr='')) as run:
        client.chat_json([{"role": "user", "content": "test"}], model="auto")
    command = run.call_args.args[0]
    assert command[command.index("--model") + 1] == "reply-model"


def test_codex_images_use_native_attachments_isolated_cwd_and_final_json_file(tmp_path):
    image = tmp_path / "test image.png"
    image.write_bytes(b"fixture")
    client = CodexCliClient(command_template=["codex", "exec", "-"], model="test-model", cwd=str(tmp_path))
    def execute(command, **kwargs):
        assert str(image) in command
        assert "--image" in command and "--ephemeral" in command
        assert command[command.index("--sandbox") + 1] == "read-only"
        assert Path(kwargs["cwd"]) != tmp_path
        schema = json.loads(Path(command[command.index("--output-schema") + 1]).read_text(encoding="utf-8"))
        assert schema == {"type": "object"}
        Path(command[command.index("--output-last-message") + 1]).write_text('{"description":"cup"}', encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout='progress which is not JSON', stderr='')
    with patch("src.agent_clients.subprocess.run", side_effect=execute):
        assert client.image_json([image], prompt="read image", schema={"type": "object"}) == {"description": "cup"}
