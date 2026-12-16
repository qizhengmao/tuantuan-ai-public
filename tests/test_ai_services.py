import json
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.ai_services import AiServiceStore, ServiceError, DPAPI, _CACHE
import src.ai_service_api as api


def profile(**changes):
    return {"name": "Demo", "base_url": "https://api.deepseek.com", "model": "demo-model", "api_key": "test-secret-never-real", **changes}


def test_windows_keys_are_encrypted_and_blank_edit_preserves_key(tmp_path):
    store = AiServiceStore(tmp_path)
    saved = store.save(profile())
    identity = saved["saved_id"]
    raw = store.path.read_text()
    assert "test-secret-never-real" not in raw
    assert "test-secret-never-real" not in json.dumps(saved)
    store.activate(identity)
    loaded = AiServiceStore(tmp_path)
    config = loaded.overlay({"ai": {"default_provider": "legacy", "providers": {}}})
    assert config["ai"]["providers"]["saved_api_" + identity]["api_key"] == "test-secret-never-real"
    loaded.save(profile(id=identity, api_key="", model="updated-model"))
    assert loaded.public()["services"][0]["model"] == "updated-model"
    assert loaded.overlay({})["ai"]["providers"]["saved_api_" + identity]["api_key"] == "test-secret-never-real"
    loaded.activate(None)
    assert loaded.overlay({"original": True}) == {"original": True}


def test_changing_origin_requires_reentered_key(tmp_path):
    store = AiServiceStore(tmp_path)
    identity = store.save(profile())["saved_id"]
    before = store.path.read_bytes()
    with pytest.raises(ServiceError, match="key_required_on_origin_change"):
        store.save(profile(id=identity, base_url="https://elsewhere.example/v1", api_key=""))
    assert store.path.read_bytes() == before
    with pytest.raises(ServiceError, match="balance_origin_mismatch"):
        store.save(profile(id=identity, balance={"mode": "custom", "url": "https://elsewhere.example/balance", "path": "amount"}))


@pytest.mark.parametrize("url", ["http://remote.example/v1", "https://user:password@example.com", "https://example.com/v1?key=secret", "file:///c:/secret", "https://example.com/#key", "https://example.com:bad", "https://example.com/\nfoo"])
def test_bad_addresses_are_rejected_without_echo(tmp_path, url):
    with pytest.raises(ServiceError) as error:
        AiServiceStore(tmp_path).save(profile(base_url=url))
    assert str(error.value) == "invalid_url"


def test_probe_uses_fixed_text_not_chat_and_never_echoes_error(tmp_path):
    seen = []
    def handler(request):
        seen.append(json.loads(request.content))
        assert request.headers["authorization"] == "Bearer test-secret-never-real"
        return httpx.Response(401, json={"error": "test-secret-never-real plus private upstream body"})
    store = AiServiceStore(tmp_path, transport=httpx.MockTransport(handler))
    with pytest.raises(ServiceError, match="authentication_failed") as error:
        store.test(profile())
    assert "secret" not in str(error.value)
    assert seen == [{"model": "demo-model", "messages": [{"role": "user", "content": "Reply with only OK."}]}]
    assert not store.path.exists()


def test_saved_probe_does_not_require_reentering_key(tmp_path):
    store = AiServiceStore(tmp_path, transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})))
    identity = store.save(profile())["saved_id"]
    assert store.test({"id": identity}) == {"ok": True}


def test_balance_supports_true_zero_currency_and_cache(tmp_path):
    calls = []
    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={"balance_infos": [{"currency": "CNY", "total_balance": "0.00"}, {"currency": "USD", "total_balance": "9.5"}]})
    store = AiServiceStore(tmp_path, transport=httpx.MockTransport(handler))
    store.activate(store.save(profile())["saved_id"])
    result = store.balance()
    assert result["status"] == "ready" and result["items"][0] == {"amount": "0", "currency": "CNY"}
    assert store.balance() == result and calls == ["https://api.deepseek.com/user/balance"]


def test_any_provider_can_use_manual_or_same_origin_custom_balance(tmp_path):
    store = AiServiceStore(tmp_path, transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"data": {"credit": "42.50"}})))
    saved = store.save(profile(base_url="https://gateway.example/v1"))
    identity = saved["saved_id"]
    store.activate(identity)
    assert store.balance()["status"] == "unsupported"
    store.save(profile(id=identity, base_url="https://gateway.example/v1", api_key="", balance={"mode": "manual", "amount": "50", "currency": "积分"}))
    assert store.balance()["status"] == "manual"
    store.save(profile(id=identity, base_url="https://gateway.example/v1", api_key="", balance={"mode": "custom", "url": "https://gateway.example/balance", "path": "data.credit", "currency": "USD"}))
    assert store.balance()["items"] == [{"amount": "42.5", "currency": "USD"}]
    store.delete(identity)
    assert store.balance()["status"] == "unconfigured"


def test_balance_errors_never_become_fake_zero(tmp_path):
    store = AiServiceStore(tmp_path, transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"balance_infos": [{"currency": "CNY", "total_balance": "NaN"}]})))
    store.activate(store.save(profile())["saved_id"])
    assert store.balance()["status"] == "error"
    assert store.balance()["items"] == []


def test_forced_balance_refresh_bypasses_cache_and_uses_updated_value(tmp_path):
    amounts = iter(["42.50", "42.25"])
    calls = []
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"balance_infos": [{"currency": "CNY", "total_balance": next(amounts)}]})
    store = AiServiceStore(tmp_path, transport=httpx.MockTransport(handler))
    store.activate(store.save(profile())["saved_id"])
    assert store.balance()["items"][0]["amount"] == "42.5"
    assert store.balance()["items"][0]["amount"] == "42.5"
    assert store.balance(force=True)["items"][0]["amount"] == "42.25"
    assert store.balance()["items"][0]["amount"] == "42.25"
    assert len(calls) == 2


def test_balance_failure_is_safe_not_cached_and_removes_old_success(tmp_path):
    outcomes = iter(["10", "failed", "9"])
    def handler(request):
        outcome = next(outcomes)
        if outcome == "failed":
            raise httpx.ConnectError("test-secret-never-real upstream-private-body", request=request)
        return httpx.Response(200, json={"balance_infos": [{"currency": "CNY", "total_balance": outcome}]})
    store = AiServiceStore(tmp_path, transport=httpx.MockTransport(handler))
    store.activate(store.save(profile())["saved_id"])
    assert store.balance()["status"] == "ready"
    failed = store.balance(force=True)
    assert failed["status"] == "error" and failed["error_code"] == "connection_failed" and failed["items"] == []
    assert "test-secret" not in json.dumps(failed) and "upstream-private-body" not in json.dumps(failed)
    assert store.balance()["items"][0]["amount"] == "9"


@pytest.mark.parametrize("status,code", [(401,"authentication_failed"), (403,"permission_denied"), (429,"rate_limited")])
def test_balance_exposes_safe_provider_category(tmp_path, status, code):
    store = AiServiceStore(tmp_path, transport=httpx.MockTransport(lambda request: httpx.Response(status,
        json={"error": "test-secret-never-real upstream-private-body"})))
    store.activate(store.save(profile())["saved_id"])
    result = store.balance()
    assert result["status"] == "error" and result["error_code"] == code and result["items"] == []
    assert "test-secret" not in json.dumps(result)


def test_balance_route_passes_explicit_force_and_rejects_cross_site(tmp_path, monkeypatch):
    store = Mock()
    store.balance.return_value = {"status": "ready", "items": []}
    monkeypatch.setattr(api, "AiServiceStore", lambda root: store)
    app = FastAPI(); app.include_router(api.router)
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    assert client.get("/api/ai/services/balance").status_code == 200
    store.balance.assert_called_with(False)
    assert client.get("/api/ai/services/balance?force=true").status_code == 200
    store.balance.assert_called_with(True)
    store.balance.reset_mock()
    assert client.get("/api/ai/services/balance?force=true", headers={"Origin":"https://unrelated.example"}).status_code == 403
    store.balance.assert_not_called()


def test_api_rejects_cross_site_and_does_not_echo_input(tmp_path, monkeypatch):
    store = AiServiceStore(tmp_path)
    monkeypatch.setattr(api, "AiServiceStore", lambda root: store)
    app = FastAPI(); app.include_router(api.router)
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    for headers in ({"Origin": "https://evil.example"}, {"Host": "evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        result = client.post("/api/ai/services", json=profile(), headers=headers)
        assert result.status_code == 403 and "test-secret" not in result.text
    assert client.post("/api/ai/services", content=json.dumps(profile()), headers={"Content-Type": "text/plain"}).status_code == 415
    result = client.post("/api/ai/services", json=profile(api_key="secret\nsecret"))
    assert result.status_code == 400 and "secret" not in result.text
    result = client.post("/api/ai/services", json=profile(), headers={"Origin": "http://127.0.0.1:8765"})
    assert result.status_code == 200 and "test-secret" not in result.text


def test_new_client_uses_selected_credentials_and_sanitizes_provider_failures(tmp_path, monkeypatch):
    import src.llm as llm
    from src.agent_clients import create_ai_client, provider_model
    store = AiServiceStore(tmp_path)
    store.activate(store.save(profile())["saved_id"])
    config = store.overlay({})
    fake = Mock()
    fake.chat.completions.create.side_effect = RuntimeError("test-secret-never-real provider-private-body")
    factory = Mock(return_value=fake)
    monkeypatch.setattr(llm, "OpenAI", factory)
    client = create_ai_client(config, provider=None, model=provider_model(config, provider=None, deep=True))
    assert factory.call_args.kwargs["max_retries"] == 0
    assert factory.call_args.kwargs["api_key"] == "test-secret-never-real"
    with pytest.raises(RuntimeError) as error:
        client.chat_json([{"role": "user", "content": "synthetic"}])
    assert "test-secret" not in str(error.value) and "private-body" not in str(error.value)
    assert "temperature" not in fake.chat.completions.create.call_args.kwargs
