"""Local writing profile. All features have a bounded vocabulary, no chat excerpts."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import re

from src.parse import TEXT_TYPE_VALUES

_LINK = re.compile(r"https?://|www\.|<[/!?]?\w+|(?:\d[\s-]*){7}|验证码|密码|密钥|口令|身份证|转发|^\[.{1,12}\]$", re.I)
_FACE = re.compile(r"[\U0001F300-\U0001FAFF]|\[[^\]]{1,8}\]")
_END = re.compile(r"[。！!？?…~～.]+$")
_TAIL = re.compile(r"([啦呀嘛哦呢啊哇哈嘞])[。！!？?…~～.]*$")
_ACK = re.compile(r"(?:嗯嗯?|收到(?:了|啦)?|好(?:的|呀|哒|嘞|滴|哇|啊)?|明白了?|行|ok(?:ok|k{1,3})?|没问题)", re.I)
_LAUGH = re.compile(r"哈{2,}|笑死|hhh|😂|🤣", re.I)
_SPACE = re.compile(r"[\u3400-\u9fff] +[\u3400-\u9fff]")
_WORK = re.compile(r"客户|报价|任务|项目|合同|预算|上线|截止|接口|测试|周报|评审|设计稿|需求|进度|方案|交付|联调|部署|排期|确认一下|汇报|清单|会议|报表|发票|附件|文档|ppt|bug", re.I)


class _Style:
    def __init__(self):
        self.lengths = Counter()
        self.endings = Counter()
        self.ack = Counter()
        self.features = Counter()
        self.count = 0

    def add(self, text):
        self.count += 1
        self.lengths[len(text)] += 1
        for name, detector in (("punct", _END), ("emoji", _FACE), ("laugh", _LAUGH), ("spaces", _SPACE)):
            if detector.search(text):
                self.features[name] += 1
        if mark := _TAIL.search(text):
            self.endings[mark[1]] += 1
        brief = _END.sub("", text).strip()
        if _ACK.fullmatch(brief):
            self.ack[brief.casefold()] += 1

    def report(self):
        if not self.count:
            return {}
        middle = (self.count + 1) // 2
        for length in sorted(self.lengths):
            middle -= self.lengths[length]
            if middle <= 0:
                break
        rate = lambda key: round(100 * self.features[key] / self.count)
        notes = [f"单条中位长度 {length} 字"]
        if rate("punct") <= 30:
            notes.append("多数短句不加句末标点")
        elif rate("punct") >= 75:
            notes.append("通常有句末标点")
        if rate("spaces") >= 12:
            notes.append("常用空格分开短句")
        if rate("emoji") <= 4:
            notes.append("少用表情")
        elif rate("emoji") >= 20:
            notes.append("习惯配表情")
        if rate("laugh") >= 10:
            notes.append("聊得轻松时会笑着接话")
        frequent = [s for s, n in self.ack.most_common(2) if n >= 3]
        if frequent:
            notes.append("简短确认时常用" + "、".join("“" + s + "”" for s in frequent))
        particles = [s for s, n in self.endings.most_common(2) if n >= max(3, self.count * .03)]
        if particles:
            notes.append("有时用" + "、".join("“" + s + "”" for s in particles) + "收尾")
        return {"samples": self.count, "median_length": length, "emoji_percent": rate("emoji"),
                "punctuation_percent": rate("punct"), "notes": notes}


def build_self_voice(rows, *, cancelled=lambda: False) -> dict:
    """Rows contain only verified outgoing messages from one local library."""
    styles = {key: _Style() for key in ("all", "work", "group", "private")}
    rooms = set()
    for index, (room, kind, text, transcript, group) in enumerate(rows):
        if index % 1000 == 0 and cancelled():
            raise InterruptedError
        if kind in {"voice", "语音", "34"}:
            text = transcript
        elif kind.lower() not in TEXT_TYPE_VALUES:
            continue
        text = (text or "").strip()
        if not 1 <= len(text) <= 300 or _LINK.search(text):
            continue
        rooms.add(room)
        styles["all"].add(text)
        styles["group" if group == "group" else "private"].add(text)
        if _WORK.search(text):
            styles["work"].add(text)
    total = styles["all"].count
    return {"version": 1, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "samples": total, "conversations": len(rooms), "ready": total >= 5,
            "sections": {k: v.report() for k, v in styles.items() if v.count >= 5}}


def writing_summary(profile: dict, *, scene: str, group: bool) -> dict:
    """Only include aggregate cues in the prompt. Specific exchanges take priority."""
    if not profile or not profile.get("ready"):
        return {}
    sections = profile["sections"]
    key = "work" if scene == "work" and "work" in sections else "group" if group else "private"
    selected = sections.get(key) or sections.get("all")
    if not selected:
        return {}
    return {"本人历史表达习惯": selected["notes"],
            "适用范围": {"work": "谈工作", "group": "群聊", "private": "私聊"}.get(key, "平时")
                        if key in sections else "平时",
            "使用方式": "只作写法参考。先遵循我的意图和这次场景，再看我平时怎么回这个人。"}
