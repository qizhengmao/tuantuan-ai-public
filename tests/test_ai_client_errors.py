"""Failure categories remain actionable without returning provider secrets."""
import time

import httpx
import pytest
from openai import OpenAI

import src.llm as llm
from src.person_assistant import AssistantJobRequest, PersonAssistant


def saved_client(monkeypatch, handler):
    monkeypatch.setattr(llm, "OpenAI", lambda **options: OpenAI(
        **options, http_client=httpx.Client(transport=httpx.MockTransport(handler))))
    return llm.SavedServiceClient(api_key="synthetic-key", model="synthetic-model",
        base_url="https://synthetic.invalid/v1", max_retries=0)


@pytest.mark.parametrize("status,upstream_code,expected", [
    (400, "model_not_found", "model_not_found"),
    (400, "private-upstream-code", "invalid_request"),
    (401, None, "authentication_failed"),
    (402, None, "insufficient_balance"),
    (403, None, "permission_denied"),
    (404, None, "endpoint_not_found"),
    (422, "invalid_model", "model_not_found"),
    (429, None, "rate_limited"),
    (503, None, "service_unavailable"),
])
def test_chat_json_keeps_http_category_without_provider_body(monkeypatch, status, upstream_code, expected):
    client = saved_client(monkeypatch, lambda request: httpx.Response(status, json={
        "error": {"message": "synthetic-key private-chat-body", "code": upstream_code}}))
    try:
        with pytest.raises(llm.AiServiceCallError) as caught:
            client.chat_json([{"role": "user", "content": "synthetic-prompt"}])
        assert caught.value.code == expected
        assert str(caught.value) == llm.AiServiceCallError.MESSAGES[expected]
        assert all(secret not in str(caught.value) for secret in (
            "synthetic-key", "private-chat-body", "private-upstream-code", "synthetic-prompt"))
    finally:
        client.client.close()


@pytest.mark.parametrize("exception,expected", [
    (httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "connection_failed")])
def test_transport_errors_remain_distinct(monkeypatch, exception, expected):
    def fail(request):
        raise exception("synthetic-key private-body", request=request)
    client = saved_client(monkeypatch, fail)
    try:
        with pytest.raises(llm.AiServiceCallError) as caught:
            client.chat_json([{"role": "user", "content": "test"}])
        assert caught.value.code == expected
        assert "private-body" not in str(caught.value)
    finally:
        client.client.close()


def test_invalid_json_does_not_expose_model_output(monkeypatch):
    client = saved_client(monkeypatch, lambda request: httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": "private non-JSON output"}}]}))
    try:
        with pytest.raises(llm.AiServiceCallError) as caught:
            client.chat_json([{"role": "user", "content": "test"}])
        assert caught.value.code == "invalid_response"
        assert "private non-JSON output" not in str(caught.value)
    finally:
        client.client.close()


@pytest.mark.parametrize("error,expected", [
    (llm.AiServiceCallError("model_not_found"), "model_not_found"),
    (PermissionError("private-path synthetic-key"), "local_file_access"),
])
def test_person_job_returns_actionable_safe_error(tmp_path, error, expected):
    def fail(*args):
        raise error
    assistant = PersonAssistant(tmp_path, source_key="synthetic", messages=lambda: [], client_factory=fail)
    try:
        job = assistant.start_job(AssistantJobRequest(kind="profile", sender_id="synthetic-person"))
        deadline = time.monotonic() + 3
        while job["status"] in {"running", "queued"} and time.monotonic() < deadline:
            time.sleep(0.01)
            job = assistant.get_job(job["id"])
        assert job["status"] == "failed" and job["error_code"] == expected
        assert all(value not in job["error"] for value in ("private-path", "synthetic-key", "AiServiceCallError"))
        assert not list((tmp_path / "output/person-temp").glob("profile-*"))
    finally:
        assistant.close()
