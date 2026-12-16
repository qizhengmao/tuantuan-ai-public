import csv
from unittest.mock import patch
from fastapi.testclient import TestClient
import web_app


def test_independent_api_keeps_same_named_people_separate(tmp_path):
    source = tmp_path / "chat.csv"
    with source.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["time", "sender", "type", "content", "conversation", "message_id", "sender_id", "conversation_id", "is_sender"])
        writer.writerow(["2026-11-03 10:00:00", "同名", "text", "来自甲", "同名", "1", "a", "a", "0"])
        writer.writerow(["2026-11-03 10:00:01", "同名", "text", "来自乙", "同名", "1", "b", "b", "0"])
    config = {"input_csv": str(source), "input_format": "csv", "local_sender_name": "我",
              "live_notifications_path": str(tmp_path / "live.jsonl"), "wechat_export": {"enabled": False}}
    # No lifespan is entered: no real capture, external model or desktop starts.
    client = TestClient(web_app.app, base_url="http://127.0.0.1:8766")
    web_app._clear_message_caches()
    with patch.object(web_app, "_config", return_value=config), patch.object(web_app, "_base_config", return_value=config):
        assert client.get("/api/health").json()["ok"]
        people = client.get("/api/people").json()
        assert len(people["people"]) == 2
        for person in people["conversations"]:
            response = client.get("/api/messages", params={"person": person["key"]})
            assert response.status_code == 200
            messages = response.json()["messages"]
            assert len(messages) == 1
            assert messages[0]["conversation_id"] == person["id"]
            assert not messages[0]["is_mine"]
        assert client.get("/api/live-state").json()["capture"]["mode"] == "files"
        assert client.get("/static/vendor/vue.global.prod.js").status_code == 200
        assert client.get("/").status_code == 200
    web_app._clear_message_caches()


def test_public_desktop_checks_all_routes_before_dispatch():
    client = TestClient(web_app.app, base_url="http://127.0.0.1:8766")
    for path in ("/", "/api/messages", "/api/history/status", "/reader", "/api/live-state"):
        for headers in ({"Host":"unrelated.invalid"}, {"Origin":"https://unrelated.invalid"},
                        {"Origin":"http://127.0.0.1:8765"}, {"Sec-Fetch-Site":"cross-site"},
                        {"Sec-Fetch-Site":"same-site"}, {"Origin":"null"}):
            assert client.get(path, headers=headers).status_code == 403
    assert client.post("/api/assistant/jobs", headers={"Origin":"https://outside.invalid"}).status_code==403
    assert client.get("/api/health", headers={"Origin":"http://127.0.0.1:8766"}).status_code==200
    reader=client.get("/reader?desktop=1")
    assert reader.status_code==200 and reader.headers["X-Frame-Options"]=="DENY"
    assert reader.headers["Cache-Control"]=="no-store"
    assert client.get("/api/health").headers["Cache-Control"]=="no-store"


def test_desktop_only_reuses_compatible_loopback_server():
    from desktop_app import _url_available
    import json
    with patch("http.client.HTTPConnection") as connection:
        assert not _url_available("https://outside.invalid")
        connection.assert_not_called()
        response = connection.return_value.getresponse.return_value.__enter__.return_value
        response.status = 302
        assert not _url_available("http://127.0.0.1:8766")
        response.status = 200
        response.read.return_value = b"{}"
        assert not _url_available("http://127.0.0.1:8766")
        response.read.return_value = json.dumps({"ok":True,"application":"other","revision":3}).encode()
        assert not _url_available("http://127.0.0.1:8766")
        response.read.return_value = json.dumps(web_app.api_health()).encode()
        assert _url_available("http://127.0.0.1:8766")
        connection.return_value.close.assert_called()


def test_lifespan_opens_and_closes_local_archive():
    with patch.object(web_app, "start_live_notification_capture") as start, \
         patch.object(web_app, "stop_live_notification_capture") as stop:
        with TestClient(web_app.app, base_url="http://127.0.0.1:8766") as client:
            start.assert_called_once_with()
            assert client.get("/api/health").json()["application"] == "tuantuan-ai-public"
            stop.assert_not_called()
        stop.assert_called_once_with()
