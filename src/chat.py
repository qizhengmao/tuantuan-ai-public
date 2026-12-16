from __future__ import annotations

import json
from typing import Any

from src.contracts import ChatJsonClient
from src.multimodal import format_analysis_messages as format_messages
from src.parse import Message
from src.reply_options import WRITING_RULES, prepare_replies, profile_text, writing_intent
from src.reply_voice import ReplyStyle, ReplyVoice, voice_for_text


CHAT_SYSTEM_PROMPT = "你是微信回复建议助手。\n" + WRITING_RULES + """
前面的示例只用来学我如何回这个人。只回最后一条请求。不要断言他人动机或做医学、人格诊断。用 suggested_reply 放我这次回给对方的话。"""


def simulate_chat_reply(
    *,
    person: str,
    user_message: str,
    client: ChatJsonClient,
    model: str,
    my_persona: dict[str, Any] | None = None,
    my_slang_dictionary: dict[str, Any] | None = None,
    my_reply_samples: list[Message] | None = None,
    persona: dict[str, Any] | None = None,
    slang_dictionary: dict[str, Any] | None = None,
    recent_messages: list[Message] | None = None,
    retrieved_messages: list[Message] | None = None,
    user_instruction: str = "",
    voice: ReplyVoice | None = None,
    reply_style: ReplyStyle = "auto",
    avoid_replies: list[str] | None = None,
) -> dict[str, Any]:
    if not user_message.strip():
        raise ValueError("聊天内容不能为空。")

    voice = voice or voice_for_text(user_message)
    parts = [f"给 {json.dumps(person, ensure_ascii=False)} 回一条微信。"]
    for label, data in [("用户本人的人格与沟通画像", my_persona), ("本人表达习惯", my_slang_dictionary),
                        ("对方画像，帮助理解", persona), ("对方表达习惯", slang_dictionary)]:
        if data:
            parts.append(f"{label}\n{profile_text(data)}")
    if my_reply_samples:
        parts.append("用户以往对这个人的回复\n" + format_messages(my_reply_samples[-12:]))
    if retrieved_messages:
        parts.append("相关历史话题\n" + format_messages(retrieved_messages))
    if recent_messages:
        parts.append("会话上下文，留意原话之后的补充\n" + format_messages(recent_messages))
    parts.append("我平时怎么回这个人，是写法的最高优先级证据。\n"
                 + voice.prompt(reply_style, avoid_replies, include_examples=False))
    direction = voice.playful_direction(reply_style)
    two_angles = bool(direction) and voice.scene != "work"
    parts.append("现在轮到我回了。用 JSON 的 suggested_reply 写一条能直接发的微信。"
                 + ("" if two_angles else "另有不同角度的完整回复才给 alternative_replies 字符串数组，最多两条。")
                 + "确实需要提醒我注意的事项另写 safety_note。")
    parts.append("对方刚发来\n" + json.dumps(user_message, ensure_ascii=False))
    if direction:
        parts.append(direction)
    if user_instruction.strip():
        parts.append("我的意思和写作要求。保留事实，把要求落实在措辞里，别把指令发出去。\n"
                     + json.dumps(user_instruction, ensure_ascii=False))
        if constraint := writing_intent(user_instruction, reply_style):
            parts.append(constraint)
    if two_angles:
        parts.append("写出两种不同接法。suggested_reply 顺着今天的话往下接，alternative_replies 数组里再放一条把梗抛回去的。"
                     "两条都要是新写的微信正文，别复用旧句。")
    else:
        parts.append("我回")
    data = client.chat_json(
        [
            {"role": "system", "content": CHAT_SYSTEM_PROMPT},
            *voice.demonstrations(),
            {"role": "user", "content": "\n\n".join(parts)},
        ],
        model=model,
        temperature=0.6,
    )
    result = prepare_replies(data, voice, reply_style, avoid_replies, user_instruction, incoming=user_message)
    result["person"] = person
    return result
