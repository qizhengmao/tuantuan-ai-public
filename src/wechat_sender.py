"""Verified, explicit desktop text operations; no automatic conversation switching.

The service is independent of Windows so every send decision can be tested with
a fake UI adapter. A UI invocation is reported as submitted, never as delivered.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import re
import threading
from typing import Any, Callable


@dataclass(frozen=True)
class SendTarget:
    conversation_id: str
    key: str
    display_name: str


def _display_name(item: dict[str, Any]) -> str:
    name = str(item.get("name") or item.get("key") or "").strip()
    suffix = f" [{item.get('id')}]"
    return name[:-len(suffix)] if name.endswith(suffix) else name


def comparable_title(text: str) -> str:
    """Windows OCR may separate CJK glyphs; never substitute guessed glyphs."""
    return re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text).strip()


def resolve_send_target(request: dict[str, Any], catalogue: dict[str, Any]) -> SendTarget:
    identity = str(request.get("conversation_id") or "").strip()
    key = str(request.get("conversation") or "").strip()
    if not identity or not key:
        raise ValueError("缺少可核验的会话身份，请先选择有身份标识的会话")
    records = catalogue.get("conversations") or []
    matches = [item for item in records if str(item.get("id") or "") == identity and item.get("key") == key]
    if len(matches) != 1:
        raise ValueError("会话身份或名称已经变化，请刷新会话后再操作")
    name = _display_name(matches[0])
    if not name:
        raise ValueError("来源没有提供可核验的微信会话名称")
    # Native WeChat's accessible header usually exposes a name, not a wxid.
    # Name-only verification is safe only for a unique known identity.
    peers = [item for item in records if comparable_title(_display_name(item)) == comparable_title(name)]
    if len(peers) != 1:
        raise ValueError("存在同名会话，无法可靠核验微信窗口；请复制草稿后手动确认对象")
    return SendTarget(identity, key, name)


def comparable_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


class VerifiedTextSender:
    def __init__(self, catalogue_loader: Callable[[], dict[str, Any]], adapter_factory: Callable[[], Any],
                 prepare_send: Callable | None = None, observe_send: Callable | None = None):
        self._catalogue_loader = catalogue_loader
        self._adapter_factory = adapter_factory
        self._prepare_send, self._observe_send = prepare_send, observe_send
        self._lock = threading.Lock()
        self._completed: OrderedDict[str, tuple[tuple[str, str, str], dict[str, Any]]] = OrderedDict()

    def perform(self, action: str, request: Any) -> dict[str, Any]:
        if action not in {"draft", "send"} or not isinstance(request, dict):
            return {"ok": False, "status": "rejected", "message": "无效的草稿操作"}
        text = request.get("text")
        request_id = str(request.get("request_id") or "")
        if not isinstance(text, str) or not text.strip() or len(text) > 10_000 or "\0" in text:
            return {"ok": False, "status": "rejected", "message": "回复为空、过长或包含不支持的字符"}
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", request_id):
            return {"ok": False, "status": "rejected", "message": "缺少有效的操作标识，请重新点击按钮"}
        signature = (action, str(request.get("conversation_id") or ""), hashlib.sha256(text.encode()).hexdigest())
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "status": "busy", "message": "上一次微信操作尚未结束，请稍候"}
        adapter = None
        mutation_started = False
        submit_started = False
        attempt_id = ""
        try:
            previous = self._completed.get(request_id)
            if previous:
                if previous[0] != signature:
                    raise ValueError("操作标识与内容不一致，已拒绝重复操作")
                return {**previous[1], "replayed": True}
            target = resolve_send_target(request, self._catalogue_loader())
            adapter = self._adapter_factory()
            witness = adapter.inspect(target)
            witness["expected_text"] = text
            adapter.verify_target(witness, target)
            existing = comparable_text(adapter.read_draft(witness))
            if existing and existing != comparable_text(text):
                raise ValueError("微信输入框已有其他未发送草稿，未覆盖；请先在微信中处理原草稿")
            if existing != comparable_text(text):
                mutation_started = True
                adapter.write_draft(witness, target, text)
            adapter.verify_target(witness, target)
            if comparable_text(adapter.read_draft(witness)) != comparable_text(text):
                raise ValueError("微信输入框回读内容不一致，未执行发送")
            if action == "send":
                if self._prepare_send:
                    attempt_id = str(self._prepare_send(target, text).get("attempt_id") or "")
                    if not attempt_id:
                        raise ValueError("无法建立发送回读检查，未执行发送")
                # The adapter repeats identity verification immediately before Invoke.
                submit_started = True
                adapter.submit(witness, target)
                result = {"ok": True, "status": "submitted", "delivered": False,
                          "message": f"已向「{target.display_name}」提交发送，等待微信消息同步确认"}
                if attempt_id and self._observe_send:
                    echo = self._observe_send(attempt_id)
                    observed = echo.get("state") == "observed"
                    result.update(ok=observed, status="observed" if observed else "unknown", attempt_id=attempt_id)
                    result["message"] = (f"已从本机聊天记录确认向「{target.display_name}」发出此消息；送达状态以微信为准" if observed
                                         else f"已向「{target.display_name}」提交发送，但尚未读到回显；请先查看微信，勿重复发送")
            else:
                result = {"ok": True, "status": "draft_ready", "delivered": False,
                          "message": f"已核对会话标题并填入「{target.display_name}」的微信草稿，尚未发送"}
            result.update(conversation_id=target.conversation_id, request_id=request_id)
            self._remember(request_id, signature, result)
            return result
        except Exception as error:
            status = "unknown" if submit_started else "draft_unknown" if mutation_started else "rejected"
            prefix = "发送结果尚未确认，请先查看微信，勿重复发送。" if submit_started else ""
            result = {"ok": False, "status": status, "delivered": False,
                      "message": prefix + str(error), "request_id": request_id}
            if attempt_id:
                result["attempt_id"] = attempt_id
            if mutation_started or submit_started:
                self._remember(request_id, signature, result)
            return result
        finally:
            try:
                if adapter is not None:
                    try:
                        adapter.close()
                    except Exception:
                        pass  # Cleanup cannot turn an already submitted action into a retry.
            finally:
                self._lock.release()

    def _remember(self, request_id: str, signature: tuple[str, str, str], result: dict[str, Any]) -> None:
        self._completed[request_id] = (signature, result)
        while len(self._completed) > 256:
            self._completed.popitem(last=False)
