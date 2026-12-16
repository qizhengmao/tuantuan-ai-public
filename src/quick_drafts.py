"""One-shot, user-initiated drafting. No chat store, clipboard reader, history or disk writes."""
from __future__ import annotations

from threading import BoundedSemaphore
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.agent_clients import create_ai_client, provider_model
from src.chat import simulate_chat_reply
from src.llm import AiServiceCallError
from src.reply_voice import EarlierReplies, ReplyStyle
from src.translate import translate_message

_SLOTS = BoundedSemaphore(2)


class PasteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["recommend", "interpret"]
    text: str = Field(min_length=1, max_length=4000)
    instruction: str = Field(default="", max_length=1000)
    reply_style: ReplyStyle = "auto"
    avoid_replies: EarlierReplies = Field(default_factory=list)


def draft_once(request: PasteRequest, config: dict) -> dict:
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, "正在处理其他草稿，请稍后再试。")
    try:
        model = provider_model(config, provider=None, deep=False)
        client = create_ai_client(config, provider=None, model=model, purpose="reply")
        options = dict(person="对方", client=client, model=model, user_instruction=request.instruction,
                       reply_style=request.reply_style, avoid_replies=request.avoid_replies)
        if request.kind == "interpret":
            result = translate_message(request.text, **options)
        else:
            result = simulate_chat_reply(user_message=request.text, **options)
        return {**result, "paste_only": True}
    except AiServiceCallError as exc:
        raise HTTPException(502, AiServiceCallError.MESSAGES[exc.code]) from None
    except Exception:
        raise HTTPException(502, "暂时无法生成，请在设置里检查 AI 服务和模型。") from None
    finally:
        _SLOTS.release()
