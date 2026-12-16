from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

import web_app


@pytest.mark.parametrize("payload", [
    {"context_days": 0}, {"context_days": 8}, {"context_days": "3"},
    {"sender_id": "a@chatroom"}, {"sender_id": "../another"},
])
def test_jobs_reject_invalid_identity_or_window_before_queueing(payload):
    client = TestClient(web_app.app, base_url="http://127.0.0.1:8766")  # No lifespan, real capture, or model calls.
    with patch.object(web_app, "_person_assistant") as service:
        result = client.post("/api/assistant/jobs", json={"kind": "recommend", "sender_id": "person-a", **payload})
    assert result.status_code == 422
    service.assert_not_called()


def test_job_contract_and_source_arguments():
    client = TestClient(web_app.app, base_url="http://127.0.0.1:8766")
    service = Mock()
    service.start_job.return_value = {"id": "job-a", "status": "queued"}
    service.get_job.side_effect = KeyError("wrong source")
    with patch.object(web_app, "_person_assistant", return_value=service) as factory:
        result = client.post("/api/assistant/jobs", json={"kind": "profile", "sender_id": "person-a",
            "csv_path": "selected.csv", "source_format": "csv"})
        assert result.status_code == 202 and result.json()["status"] == "queued"
        factory.assert_called_with("selected.csv", "csv")
        with patch.object(web_app, "_person_assistant_context", return_value=({}, "other.csv", None, "other", "", "")) as context:
            assert client.get("/api/assistant/jobs/job-a", params={"csv_path": "other.csv"}).status_code == 404
            context.assert_called_with("other.csv", None)


def test_job_lookup_survives_provider_change_without_crossing_source():
    old, current, foreign = Mock(), Mock(), Mock()
    old.get_job.return_value = {"id": "old-job", "status": "running"}
    current.get_job.side_effect = KeyError()
    cache = {("source", "account", "scope", "old-api"): old,
             ("source", "account", "scope", "new-api"): current,
             ("foreign", "account", "scope", "old-api"): foreign}
    with patch.dict(web_app._PERSON_ASSISTANTS, cache, clear=True), \
         patch.object(web_app, "_person_assistant_context", return_value=({}, "p", "csv", "source", "account", "scope")), \
         patch.object(web_app, "_person_assistant") as factory:
        assert web_app.api_assistant_job("old-job")["status"] == "running"
        factory.assert_not_called()
        foreign.get_job.assert_not_called()


def test_service_cache_does_not_cancel_in_progress_profiles(tmp_path):
    config = {"input_csv": str(tmp_path / "current.csv")}
    active = {("old", i): Mock() for i in range(8)}
    for service in active.values():
        service.has_active_jobs.return_value = True
    with patch.dict(web_app._PERSON_ASSISTANTS, active, clear=True), \
         patch.object(web_app, "_config", return_value=config), \
         patch.object(web_app, "_message_store", return_value={"messages": []}):
        with pytest.raises(web_app.HTTPException) as error:
            web_app._person_assistant()
        assert error.value.status_code == 429
        for service in active.values():
            service.close.assert_not_called()
        idle = list(active.values())[3]
        idle.has_active_jobs.return_value = False
        with patch.object(web_app, "PersonAssistant") as factory:
            assert web_app._person_assistant() is factory.return_value
        idle.close.assert_called_once()
        assert len(web_app._PERSON_ASSISTANTS) == 8


def test_recall_endpoint_rejects_stale_account_scope():
    client = TestClient(web_app.app, base_url="http://127.0.0.1:8766")
    assert client.get("/api/recalls", params={"scope": "old-account"}).status_code == 409
    assert client.get("/api/recalls").json()["total"] == 0
