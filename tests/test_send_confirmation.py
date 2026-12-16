from datetime import datetime
from unittest.mock import patch
from src.parse import Message
import web_app as web


def test_send_confirmation_requires_new_own_message_in_exact_conversation():
    stamp = datetime.now().isoformat(timespec="seconds")
    old = Message(stamp, "我", "text", "收到", "朋友", "old", conversation_id="friend", is_self=True)
    store = web._build_message_store([old], exclude="我")
    with patch.object(web, "_config", return_value={"local_sender_name": "我"}), patch.object(web, "_message_store", return_value=store):
        request = web.SendAttemptRequest(conversation_id="friend", text="收到")
        token = web.api_prepare_send_attempt(request)["attempt_id"]
        assert web.api_send_attempt(token)["state"] == "pending"
        wrong = Message(stamp, "我", "text", "收到", "另一人", "new1", conversation_id="other", is_self=True)
        web._append_message_to_store(store, wrong)
        remote = Message(stamp, "朋友", "text", "收到", "朋友", "new2", conversation_id="friend", is_self=False)
        web._append_message_to_store(store, remote)
        assert web.api_send_attempt(token)["state"] == "pending"
        outgoing = Message(stamp, "我", "text", "收到", "朋友", "new3", conversation_id="friend", is_self=True)
        web._append_message_to_store(store, outgoing)
        result = web.api_send_attempt(token)
        assert result["state"] == "observed"
        assert result["message_id"] == "new3"
