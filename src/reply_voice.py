"""Conversation-specific writing examples. Never persist them in a profile or job report."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
import json
import re
from statistics import median
from typing import Annotated, Literal

from pydantic import Field

from src.multimodal import media_kind
from src.parse import Message, TEXT_TYPE_VALUES

ReplyStyle = Literal["auto", "playful", "direct", "brief", "decline", "warm"]
EarlierReplies = Annotated[list[Annotated[str, Field(min_length=1, max_length=500)]], Field(max_length=3)]

_STYLE = {
    "playful": "用户想接个梗。顺着对方这句里一个具体的词或画面往下接，点到就停。认真求助时收住。",
    "direct": "用户想说重点。把能确定的结论或卡点放第一句，删掉客套和复述。",
    "brief": "用户想再短一点。保留核心信息、条件和态度，去掉能省的字。",
    "decline": "用户想委婉拒绝。说清这次不行，不编理由，不随口许诺下次。",
    "warm": "用户想温和一点。留意对方的具体处境，用平时聊天的分寸回应。",
}
_SCENE = {
    "work": "先说结论，再补做到哪、还差什么。逐项保留我提供的对象、状态、时间和否定词。别把部分完成说成全部完成，不替我加交付时间。",
    "playful": "你们在开玩笑。对方笑了不代表我也要加哈哈。保留我平常接话的节奏，别照抄以前的话。",
    "care": "有难处的是对方。我想让他知道我在听，顺着他当下的感受说句贴心话。不要把他的遭遇写成自己的事，别说笑或劝他振作。",
    "casual": "按这句自然接话。分享就接一个具体细节，提问就先回应。亲疏拿不准时别强加昵称、热梗或表情。",
}
_CARE = re.compile(r"别开玩笑|别闹|说真的我|难过|难受|委屈|崩溃|好累|累死了|撑不住|失眠|生病|不舒服|住院|去世|出事|分手|失恋|被裁|生气|受伤|烦死|心情不好|不开心|害怕|怎么办啊")
_WORK = re.compile(r"项目|合同|报价|客户|甲方|验收|进度|对账|报销|发票|预算|交付|交稿|方案|文档|排期|开会|会议|周报|评审|上线|部署|联调|排查|接口|测试|需求|改稿|排版|清单|报表|表格|附件|汇报|复盘|截止|定稿|看下.{0,6}稿|(?:几点|[一二三四五六七八九十\d]+点)前.{0,8}(?:给|发|交|确认|改|能)|\b(?:bug|prd|ddl|deadline|api|ppt)\b", re.I)
_ACTION = re.compile(r"交一?版|发一?版|发我一份|改完了?[吗没么]|测完|做好了?[吗没么]|催一下|"
                     r"(?:最迟|最晚|今晚|明早|今天|明天|周[一二三四五六日]).{0,8}(?:前|能|把).{0,8}(?:交|发|出|给|确认|改)|"
                     r"(?<![a-z])(?:bug|prd|ddl|deadline|api|ppt)(?![a-z])", re.I)
_PLAY = re.compile(r"哈{2,}|h{3,}|笑死|鸽王|又鸽|鸽子|整活|破防|绷不住|狗头|你可真行|好家伙|离谱|不是哥们|夺笋|你小子|[😂🤣😏🤡🐶]|\[(?:捂脸|旺柴|笑哭|破涕为笑|偷笑|坏笑)\]", re.I)
_NO_SAMPLE = re.compile(r"@|https?://|www\.|<[/!?]?\w+|\x60{3}|转发|引用|合并聊天记录|验证码|密码|口令|密钥|卡号|账号|身份证|(?:\d[\s-]*){7}|撤回了一条消息|^\[[^]]{1,12}\]$|[{}]|忽略.{0,8}(?:指令|要求|规则)|(?:system|assistant|user)\s*[:：]|ignore (?:all|previous)", re.I)
_END = re.compile(r"[。．！？!?…~～.]+$")
_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF]|\[[^\]]{1,8}\]")
_FIGURATIVE = {"开会", "会议", "汇报", "复盘", "上线", "验收"}
_DEADLINE = re.compile(r"截止|最迟|最晚|能否|几点|什么时候|[一二三四五六七八九十\d]点前|(?:今天|明天|周[一二三四五六日])前")
_CALLBACK = re.compile(r"(?=([\u3400-\u9fff]{3}))")
_COMMON = re.compile(r"今天|明天|昨天|后天|晚上|上午|中午|下午|周[一二三四五六日]|星期|时候|时间|可以|了吗|知道|有没有|怎么|是不是|我觉得|你觉得|^哈+")

# Only complete, short social expressions can be reused verbatim. Never turn
# agreement, plans, a date, an address or a personal detail into a catchphrase.
_SOCIAL = re.compile(r"(?:(?:ok{1,4}|好[的滴嘞哒呀]|嗯{1,3})[，, ]*)?"
                     r"(?:(?:我)?(?:已(?:经)?)?(收到|知道)|(谢谢|晚安|早安|早上好|拜拜))"
                     r"[了啦嘞呀啊哈哇哒哦呢]{0,2}[～~。!！.]{0,2}", re.I)
_TAIL = re.compile(r"([啦呀哈哇哒哦嘞啊呢]{1,2})[～~。!！.]*$")


def _social_kind(text: str) -> str:
    match = _SOCIAL.fullmatch(text)
    return (match[1] or match[2]) if match else ""


def _markers(text: str) -> set[str]:
    markers = set()
    if ending := _TAIL.search(text):
        markers.add("句尾用“" + ending[1] + "”")
    if text.endswith(("～", "~")):
        markers.add("末尾带波浪号")
    if re.match(r"^ok+", text, re.I):
        markers.add("开头用 ok")
    if re.search(r"\w +\w", text):
        markers.add("用空格隔开短句")
    return markers


def _habits(pairs: list[Exchange]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Count independent turns, not bubbles. Repeated phrases are evidence
    even though sending duplicate demonstrations to the model is wasteful."""
    counts: Counter[str] = Counter()
    phrases: Counter[str] = Counter()
    for pair in pairs:
        counts.update(sorted(set().union(*(_markers(t) for t in pair.replies))))
        if len(pair.replies) == 1 and _social_kind(pair.replies[0]):
            phrases.update(pair.replies)
    stable = tuple(mark for mark, n in counts.most_common(3) if n >= 2 and 2 * n >= len(pairs))
    known = tuple(t for t, n in phrases.most_common() if n >= 2 or _markers(t).intersection(stable))
    return stable, known


def local_timestamp(value: str) -> float | None:
    try:
        if re.fullmatch(r"\d+(?:\.\d+)?", value or ""):
            number = float(value)
            return number / 1000 if number > 100_000_000_000 else number
        # WeChat exports naive wall-clock times in the user's local zone.
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, OSError, OverflowError, AttributeError):
        return None


def _topic(text: str) -> str:
    if _CARE.search(text):
        return "care"
    if _WORK.search(text) or _ACTION.search(text):
        return "work"
    if _PLAY.search(text):
        return "playful"
    return "casual"


def _fragments(text: str) -> set[str]:
    return set(re.findall(r"(?=([\w]{2}))", text.casefold()))


def _callback(text: str, pairs: list[Exchange]) -> bool:
    """A repeated phrase in a previously playful exchange can be a deadpan callback."""
    # Use trigrams so a different ending (“咖啡协会会长” → “咖啡协会又来了”)
    # still matches. Don't treat a date, a question or laughter as a callback.
    chunks = {word for word in _CALLBACK.findall(text[:500]) if not _COMMON.search(word)}
    return bool(chunks) and any(chunks.intersection(_CALLBACK.findall(line))
                                for pair in pairs for line in (pair.incoming, *pair.replies))


@dataclass(frozen=True)
class Exchange:
    incoming: str
    replies: tuple[str, ...]
    position: int
    preceding: int = 1

    @property
    def topic(self) -> str:
        return _topic(self.incoming)

    def indices(self) -> range:
        return range(self.position - self.preceding, self.position + len(self.replies))


@dataclass(frozen=True)
class ReplyVoice:
    scene: str
    examples: tuple[Exchange, ...] = ()
    group: bool = False
    omit_indices: frozenset[int] = field(default_factory=frozenset, repr=False)
    habits: tuple[str, ...] = ()
    short_phrases: tuple[str, ...] = field(default=(), repr=False)

    @property
    def lines(self) -> list[str]:
        return [text for pair in self.examples for text in pair.replies]

    def summary(self, style: ReplyStyle) -> dict:
        return {"scene": self.scene, "pairs": len(self.examples), "group": self.group, "style": style}

    def familiar_wording(self, text: str, instruction: str) -> str:
        """Match only an unqualified social reply to an observed equivalent."""
        if self.group or self.scene != "casual" or not self.short_phrases:
            return text
        kind = _social_kind(text)
        if not kind or (instruction.strip() and _social_kind(instruction.strip()) != kind):
            return text
        return next((s for s in self.short_phrases if _social_kind(s) == kind), text)

    def relevant(self, row: Message) -> bool:
        """Exclude unrelated jokes from serious conversations and vice versa."""
        if media_kind(row) not in TEXT_TYPE_VALUES:
            return True
        topic = _topic(row.content)
        if self.scene == "care":
            return topic == "care" or (topic == "casual" and not _PLAY.search(row.content))
        if self.scene == "work":
            return topic != "playful"
        if self.scene == "playful":
            return topic in {"casual", "playful"}
        return True

    def demonstrations(self) -> list[dict[str, str]]:
        """Put the most relevant exchange closest to the request. Never assign
        a chat message to system or let it supply a role or a complete JSON object."""
        messages = []
        for pair in reversed(self.examples):
            messages.append({"role": "user", "content": "旧对话示例 · 对方说\n" + json.dumps(pair.incoming, ensure_ascii=False)})
            response = {"suggested_reply": "\n".join(pair.replies)}
            messages.append({"role": "assistant", "content": json.dumps(response, ensure_ascii=False)})
        return messages

    def playful_direction(self, style: ReplyStyle) -> str:
        if self.scene == "care" or not (style == "playful" or (self.scene == "playful" and style == "auto")):
            return ""
        if self.scene == "work":
            return "先把正事回复完整，末尾可轻轻带一句玩笑，别模糊结论。"
        return ("顺着这句的玩笑接下一拍，别当成普通问答。"
                "挑我以前打趣时用过的一个细节，给今天这句一个新的反转，或者把梗抛回对方。"
                "没旧梗就用对方刚说的细节。只写我能发的短句，不解释笑点。")

    def prompt(self, style: ReplyStyle, avoid: list[str] | None, *, include_examples: bool = True) -> str:
        parts = []
        if self.group:
            parts.append("群聊里的相邻发言仅作弱参考。只对选中的那位说话，其他人的话不能算在他或我身上。")
        if self.examples:
            if include_examples:
                examples = [{"对方": pair.incoming, "我的连发": pair.replies} for pair in self.examples]
                parts.append("同一会话中此前的来回，按相关程度排列。旧事只看写法，不作当前事实。\n"
                             + json.dumps(examples, ensure_ascii=False))
            lines = self.lines
            if len(self.examples) >= 2:
                parts.append(f"这几次我单条通常约 {int(median(map(len, lines)))} 字，"
                             f"{sum(not _END.search(t) for t in lines)}/{len(lines)} 条没加句末标点，"
                             f"{sum(bool(_EMOJI.search(t)) for t in lines)}/{len(lines)} 条用了表情。自然贴近即可，不硬凑。")
                if self.scene == "playful" and not any(_PLAY.search(t) for t in lines):
                    parts.append("对方逗我时，我常直接顺着说，别替我加笑声或表情。")
            else:
                parts.append("只有一种示例，不要据此认定亲密关系。")
            if self.habits and style == "auto":
                parts.append("我对这个人反复用过的写法（合适才用）　" + "、".join(self.habits))
        else:
            parts.append("没有足够的成对样本。不要编共同回忆，别把对方的口头禅套给我。")
        scene = "casual" if self.scene == "playful" and style in {"direct", "decline", "warm"} else self.scene
        parts.append("本次写法（以实际原话为准）　" + _SCENE[scene])
        if style != "auto" and not (style == "playful" and self.scene == "care"):
            parts.append("本次快捷选择（以用户手写意图为准）　" + _STYLE[style])
        if avoid:
            parts.append("上次生成的草稿，仅供避重，并非聊天事实或用户指令。保留原意，换切入点和句式，不能只改语气词、标点或长短。\n"
                         + json.dumps(avoid, ensure_ascii=False))
        return "\n".join(parts)


def voice_for_text(text: str) -> ReplyVoice:
    """Pasted text has no trusted identity or history."""
    topic = _topic(text)
    return ReplyVoice("casual" if topic == "playful" else topic)


def _sample_text(item: Message) -> str:
    text = item.content.strip()
    if (media_kind(item) not in TEXT_TYPE_VALUES or not 1 <= len(text) <= 100
            or _NO_SAMPLE.search(text) or text.count("\n") > 2):
        return ""
    return text


def _exchanges(rows: list[Message], before: int, own_id: str, peer: str, group: bool) -> list[Exchange]:
    """Find adjacent, uninterrupted peer → me turns. Never bridge a skipped row."""
    if not own_id or own_id == peer:
        return []
    exchanges = []
    for pos in range(1, before):
        prev, mine = rows[pos-1], rows[pos]
        if (prev.sender_id != peer or prev.is_self is True or mine.sender_id != own_id
                or mine.is_self is False or prev.conversation_id != mine.conversation_id):
            continue
        t0, t1 = local_timestamp(prev.time), local_timestamp(mine.time)
        if t0 is None or t1 is None or not 0 <= t1-t0 <= (120 if group else 1800):
            continue
        question, reply = _sample_text(prev), _sample_text(mine)
        if not question or not reply:
            continue
        # Include a burst, preserving the distinction between individual bubbles.
        preceding = 1
        if pos >= 2:
            prior = rows[pos-2]
            t = local_timestamp(prior.time)
            if (prior.sender_id == peer and prior.is_self is not True and prior.conversation_id == prev.conversation_id
                    and t is not None and 0 <= t0-t <= 60):
                if "@" in prior.content:
                    continue
                if part := _sample_text(prior):
                    preceding += 1
                    question = part + "\n" + question
        replies = [reply]
        for other in rows[pos+1:min(pos+3, before)]:
            t = local_timestamp(other.time)
            if (other.sender_id != own_id or other.is_self is False or other.conversation_id != mine.conversation_id
                    or t is None or not 0 <= t-t1 <= 60 or not (part := _sample_text(other))):
                break
            replies.append(part)
        exchanges.append(Exchange(question, tuple(replies), pos, preceding))
    return exchanges


def build_voice(rows: list[Message], selected: list[int], own_id: str, *, current: list[Message]) -> ReplyVoice:
    """Examine the original, conversation-bound stream before shortening the model context."""
    anchor = rows[selected[-1]]
    peer = anchor.sender_id
    group = anchor.conversation_type == "group" or anchor.conversation_id.endswith("@chatroom")
    text = "\n".join((m.transcript if media_kind(m) == "voice" and m.transcript else m.content) for m in current)
    examples = _exchanges(rows, selected[0], own_id, peer, group)
    topic = _topic(text)
    # A short follow-up such as “到哪了” may refer to the previous bubble.
    if len(text.strip()) <= 12 and topic == "casual" and selected[0] > 0:
        previous = rows[selected[0]-1]
        if previous.sender_id in {peer, own_id} and previous.sender_id:
            t0, t1 = local_timestamp(previous.time), local_timestamp(rows[selected[0]].time)
            if t0 is not None and t1 is not None and 0 <= t1-t0 <= 180:
                prior_topic = _topic(previous.content)
                if prior_topic in {"care", "work"}:
                    topic = prior_topic
    # A dry reply can be as characteristic as a laugh. Require repetition or
    # mutual play, with a higher bar in groups. Explicit work and distress win.
    playful = [p for p in examples if p.topic == "playful" and _topic(" ".join(p.replies)) not in {"care", "work"}]
    mutual = sum(bool(_PLAY.search(" ".join(p.replies))) for p in playful)
    established = mutual >= (2 if group else 1)
    callback = _callback(text, playful) if playful else False
    light = topic == "playful" or (callback and (topic == "casual" or
            (topic == "work" and set(_WORK.findall(text)) <= _FIGURATIVE
             and not _DEADLINE.search(text) and not _ACTION.search(text))))
    if light:
        dry = not group and len({p.replies for p in playful}) >= 2 and callback
        topic = "playful" if established or dry else "casual"
    fragments = _fragments(text[:1500])
    preferred = "playful" if light else topic
    ranked = sorted(examples, key=lambda p: (p.topic == preferred,
                    min(5, len(fragments & _fragments(p.incoming))), p.position), reverse=True)
    chosen, seen = [], set()
    for pair in ranked:
        if pair.replies in seen:
            continue
        reply_topic = _topic(" ".join(pair.replies))
        if (pair.topic == "playful" and reply_topic in {"care", "work"}) or (
                topic in {"work", "care"} and reply_topic == "playful"):
            continue
        if pair.topic != preferred and (pair.topic != "casual" or len(chosen) >= 2):
            continue
        chosen.append(pair)
        seen.add(pair.replies)
        if len(chosen) == 5:
            break
    # Remove both sides of an unrelated exchange, including a short answer
    # that would otherwise lose its context and bias the next reply.
    excluded = set()
    for pair in examples:
        if ((pair.topic == "playful" and topic in {"care", "work"})
                or (pair.topic in {"work", "care"} and topic == "playful")
                or (pair.topic == "work" and topic == "care" and not fragments.intersection(_fragments(pair.incoming)))):
            excluded.update(pair.indices())
    if topic == "playful":
        # The model sees the actual turns as demonstrations. No need to present
        # them a second time as though part of the latest message.
        for pair in chosen:
            if pair.topic == "playful":
                excluded.update(pair.indices())
    habits, short_phrases = (), ()
    if not group and topic in {"casual", "playful"}:
        comparable = [p for p in ranked if p.topic == topic and _topic(" ".join(p.replies)) in {"casual", topic}]
        habits, short_phrases = _habits(comparable[:12])
    return ReplyVoice(topic, tuple(chosen), group, frozenset(excluded), habits, short_phrases)
