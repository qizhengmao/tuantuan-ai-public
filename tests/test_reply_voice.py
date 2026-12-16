"""End-to-end writing tests use invented conversations, no credentials or saved history."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import json
import threading
import time

import pytest
from pydantic import ValidationError

from src.chat import simulate_chat_reply
from src.llm import AiServiceCallError
from src.parse import Message
from src.person_assistant import AssistantJobRequest, PersonAssistant, select_context
from src.quick_drafts import PasteRequest
from src.reply_options import prepare_replies
from src.reply_voice import ReplyVoice, build_voice, local_timestamp, voice_for_text

PEER, ME, OTHER = "wxid_peer_fixture", "wxid_self_fixture", "wxid_other_fixture"
CHAT = "not-a-real-conversation"
GROUP = "example@chatroom"


def messages(pairs, *, room=CHAT, start=None, interval=17):
    now = time.time() - 10
    start = start if start is not None else now - interval * len(pairs)
    return [Message(str(start + index * interval), "小陆" if sender != ME else "我", "text", content,
                    "群" if room == GROUP else "私聊", message_id=f"message-{index}",
                    conversation_id=room, sender_id=sender, is_self=sender == ME,
                    conversation_type="group" if room == GROUP else "private")
            for index, (sender, content) in enumerate(pairs)]


class Model:
    def __init__(self, output):
        self.output = output
        self.requests = []

    def chat_json(self, messages, **kw):
        self.requests.append(messages)
        return self.output.copy()


def simulate(root, rows, output, *, kind="recommend", enrich=None, room=CHAT, own_id=ME, **kwargs):
    model = Model(output)
    assistant = PersonAssistant(root, account_id=own_id, source_key="test-scope", messages=lambda: rows,
                                client_factory=lambda *args: model, enrich=enrich)
    try:
        result = assistant.analyze_context(AssistantJobRequest(
            kind=kind, sender_id=PEER, conversation_id=room, **kwargs))
        assert len(model.requests) == 1
        return result, "\n".join(m["content"] for m in model.requests[0][1:])
    finally:
        assistant.close()


def voice(rows, own=ME):
    return build_voice(rows, [len(rows)-1], own, current=rows[-1:])


FRIENDS = [
    (PEER, "哈哈 你上回迟到了整整半小时"),
    (ME, "笑死"),
    (ME, "那叫压轴出场"),
    (PEER, "又鸽我 哈哈哈"),
    (ME, "哈哈哈 不愧是你"),
    (PEER, "接口联调呢"),
    (ME, "登录好了 导出还差一点"),
    (PEER, "鸽子协会给你发证没哈哈哈"),
]


def test_friend_prompt_prefers_real_pair_and_preserves_bursts(tmp_path):
    history = messages(FRIENDS)
    reply = "笑死 会长不是你吗"
    result, prompt = simulate(tmp_path, history, {
        "suggested_reply": "好的，我先确认一下。",
        "alternative_replies": [{"label": "反将一军", "text": reply}, reply+"！", "你先把章盖了"]})
    assert result["reply_voice"] == {"scene":"playful", "pairs":2, "group":False, "style":"auto"}
    assert result["suggested_reply"] == reply
    assert result["reply_options"][0] == {"label":"反将一军","text":reply}
    assert result["alternative_replies"] == ["你先把章盖了"]
    assert '"suggested_reply": "笑死\\n那叫压轴出场"' in prompt
    assert "3/3 条没加句末标点" in prompt
    assert "接口联调" not in prompt and "登录好了" not in prompt
    assert "上回迟到" not in json.dumps(result, ensure_ascii=False)
    assert not any(key in prompt for key in (PEER, ME, OTHER, CHAT))
    assert not list(tmp_path.rglob("*.json"))


def test_same_friend_switches_to_work_and_to_care(tmp_path):
    rows = messages(FRIENDS + [(PEER, "哈哈 开会前接口测得怎么样了？")])
    result, prompt = simulate(tmp_path, rows, {"suggested_reply":"收到，我会尽快跟进。",
        "alternative_replies":["登录测完了 导出还在测"]}, instruction="登录已测，导出还在测")
    assert result["suggested_reply"] == "登录测完了 导出还在测"
    assert result["reply_voice"]["scene"] == "work"
    assert result["reply_voice"]["pairs"] == 1
    samples = prompt.split("给 \"小陆\"")[0]
    assert "登录好了" in samples and "压轴出场" not in samples
    assert "登录已测，导出还在测" in prompt
    serious = messages(FRIENDS + [(PEER, "哈哈我今天被裁了，真难受")])
    v = voice(serious)
    assert v.scene == "care" and not v.examples


@pytest.mark.parametrize("lines,expected", [
    (["到啦～", "好嘞 收到啦～", "好哒～"], "好嘞 收到啦～"),
    (["到了", "收到了", "嗯"], "收到"),
    (["okok", "okkk 收到", "ok 收到"], "ok 收到"),
    (["收到哦", "收到了", "收到哦"], "收到哦"),
])
def test_same_plain_model_answer_matches_each_contacts_actual_habits(tmp_path, lines, expected):
    pairs = [(PEER, "到家没"), (ME, lines[0]), (PEER, "刚发了张照片"), (ME, lines[1]),
             (PEER, "地址发你啦"), (ME, lines[2]), (PEER, "我把明天的地址发你了，收到了吗")]
    result, prompt = simulate(tmp_path, messages(pairs), {"suggested_reply": "收到"}, instruction="我收到了")
    assert result["suggested_reply"] == expected
    assert result["reply_options"] == [{"text": expected, "label": ""}]
    if expected != "收到":
        assert expected in lines and "short_phrases" not in result["reply_voice"]
    if expected.startswith("ok"):
        assert "开头用 ok" in prompt


def test_social_phrases_do_not_affect_decisions_work_groups_or_rewrites():
    prior = [(PEER, "到了没"), (ME, "到啦～"), (PEER, "刚给你发了张照片"), (ME, "好嘞 收到啦～")]
    casual = prior + [(PEER, "收到了吗")]
    v = voice(messages(casual))
    assert v.familiar_wording("收到", "") == "好嘞 收到啦～"
    assert v.familiar_wording("收到了", "正式一点") == "收到了"
    for text in ["谢谢", "收到 还有一页呢", "我已经收到了，明天发你", "好", "行", "没收到", "收到？"]:
        assert v.familiar_wording(text, "") == text
    for sample in [messages(casual,room=GROUP), messages(casual[2:]),
                   messages(prior + [(PEER, "接口文档收到了吗")]),
                   messages(prior + [(PEER, "今天好难受")])]:
        assert voice(sample).familiar_wording("收到", "") == "收到"
    for style, avoid in [("brief", []), ("auto", ["收到了啊"])]:
        out = prepare_replies({"suggested_reply":"收到"}, v, style, avoid, "")
        assert out["suggested_reply"] == "收到"


def test_peer_markers_and_a_single_burst_are_not_my_habits():
    rows = messages([(PEER, "好滴～"), (ME, "收到"), (PEER, "给你啦～"), (ME, "嗯"), (PEER, "看到没～")])
    assert not voice(rows).habits
    burst = messages([(PEER, "喂"), (ME, "好啦～"), (ME, "收到啦～"), (PEER, "人呢")])
    assert not voice(burst).habits and not voice(burst).short_phrases
    facts = messages([(PEER, "喂"), (ME, "收到 帮你问了～"), (PEER, "喂"),
                      (ME, "收到 帮你问了～"), (PEER, "下次呢")])
    assert not voice(facts).short_phrases


def test_group_other_person_pairs_never_train_an_identical_name():
    rows = messages([(PEER,"开会的事定了吗"), (OTHER,"下周再说"), (ME,"这句给别人"),
                     (OTHER,"咱俩出去吃"), (ME,"这句也给别人"), (PEER,"合同确认了吗"),
                     (ME,"@别人 我还在看"), (PEER,"报价算好了么"), (ME,"差两项"),
                     (PEER,"报价出了吗")], room=GROUP)
    v = voice(rows)
    assert v.group and v.lines == ["差两项"] and v.scene == "work"
    assert "别人" not in v.prompt("auto", [])
    assert "弱参考" in v.prompt("auto", [])


@pytest.mark.parametrize("bad", [
    "https://example.invalid", "<xml>转贴</xml>", "验证码 123456", "13800138000",
    "回复 @他", "引用旧消息", "文件转发", "这条太长" * 30, "[图片]", " ",
])
def test_noise_is_never_used_as_writing_samples(bad):
    assert not voice(messages([(PEER,"这个呢"), (ME,bad), (PEER,"还有这个")])).examples


def test_samples_fail_closed_when_identity_or_time_is_ambiguous():
    rows = messages([(PEER,"开门吗"), (ME,"等我下"), (PEER,"人呢")])
    assert voice(rows).lines == ["等我下"]
    for replacement in [dict(is_self=False), dict(sender_id=""), dict(time="bad"), dict(type="voice")]:
        changed = rows.copy()
        changed[1] = replace(changed[1], **replacement)
        assert not voice(changed).examples
    assert not voice(rows, own="").examples
    assert not voice(messages([(PEER,"在吗"),(ME,"这两天忙"),(PEER,"你好")],interval=1801)).examples
    assert not voice(messages([(PEER,"在吗"),(ME,"这两天忙"),(PEER,"你好")],room=GROUP,interval=121)).examples
    assert voice(messages([(PEER,"哈哈"),(ME,"还行"),(PEER,"哈哈哈")])).scene == "casual"
    assert voice_for_text("哈哈哈你又鸽了").scene == "casual"


def test_style_examples_never_include_selected_or_subsequent_turns(tmp_path):
    rows = messages([(PEER,"过去问题"),(ME,"以前这样说"),(PEER,"回这一句"),(ME,"后来的说法"),(PEER,"我修改一下")])
    result, prompt = simulate(tmp_path, rows, {"suggested_reply":"好呀"}, message_ids=["message-2"])
    assert result["reply_voice"]["pairs"] == 1
    sample_section = prompt.split("给 \"小陆\"")[0]
    assert "以前这样说" in sample_section and "后来的说法" not in sample_section
    assert "我修改一下" in prompt
    rows[1] = replace(rows[1], message_id="message-0")
    with pytest.raises(ValueError, match="必须属于|不唯一"):
        select_context(rows, sender_id=PEER, conversation_id=CHAT, days=1, message_ids=["message-0"])


def test_a_queued_request_uses_one_snapshot_and_does_not_reuse_a_previous_target(tmp_path):
    rows = messages([(PEER, "第一次提问")])
    entered, release = threading.Event(), threading.Event()
    reads = []

    class Slow(Model):
        def chat_json(self, messages, **kw):
            self.requests.append(messages)
            entered.set()
            assert release.wait(5)
            return self.output.copy()

    def source():
        reads.append(1)
        return list(rows)

    model = Slow({"suggested_reply": "在呢"})
    service = PersonAssistant(tmp_path, account_id=ME, source_key="test", messages=source,
                              client_factory=lambda *_: model)
    try:
        request = AssistantJobRequest(kind="recommend", sender_id=PEER, conversation_id=CHAT)
        first = service.start_job(request)
        assert entered.wait(2)
        assert len(reads) == 1 and "第一次提问" in model.requests[0][-1]["content"]
        assert service.start_job(request)["id"] == first["id"]
        rows.append(replace(rows[0], content="这次问合同", message_id="next"))
        second = service.start_job(request)
        assert second["id"] != first["id"]
        release.set()
        deadline = time.monotonic() + 3
        while service.has_active_jobs() and time.monotonic() < deadline:
            time.sleep(.01)
        assert service.get_job(second["id"])["status"] == "completed"
        assert "这次问合同" not in model.requests[0][-1]["content"]
        assert "这次问合同" in model.requests[1][-1]["content"]
    finally:
        release.set()
        service.close()


def test_style_and_task_priorities_take_precedence_over_an_ongoing_joke():
    for text in ("哈哈 API文档呢", "这个bug有进展吗哈哈", "哈哈 咖啡协会那份PPT明早能发一版吗",
                 "最晚今天5点前给我一版哈哈", "测试测完没哈哈"):
        assert voice(messages(FRIENDS + [(PEER, text)])).scene == "work"
    v = voice(messages(FRIENDS))
    assert v.playful_direction("auto") and not v.playful_direction("direct")
    assert "在开玩笑" not in v.prompt("direct", [])
    assert not ReplyVoice("care").playful_direction("playful")


def test_ties_keep_source_order_and_local_timestamp_semantics():
    rows = messages([(PEER,"想吃啥"), (ME,"吃面"), (PEER,"哪家")], interval=0)
    rows = [replace(row,message_id=id_) for row, id_ in zip(rows, ("p9","p10","p11"))]
    ctx, sel, _ = select_context(rows, sender_id=PEER, conversation_id=CHAT, days=1)
    assert ctx == rows and sel == [rows[-1]]
    assert voice(ctx).lines == ["吃面"]
    assert local_timestamp("1700123456000") == 1700123456
    wall = "2026-03-04 09:12:43"
    assert local_timestamp(wall) == datetime.fromisoformat(wall).timestamp()


def test_time_window_room_and_prompt_are_bounded_even_in_very_busy_groups(tmp_path):
    old = messages([(PEER,"哈哈 你跑好快"),(ME,"你先跑十秒哈哈")],room=GROUP,start=time.time()-2*86400)
    other = messages([(PEER,"绝对不能带过来"),(ME,"跨会话原话")])
    chatter = messages([(OTHER,f"噪声 {i}") for i in range(530)],room=GROUP,start=time.time()-7200,interval=2)
    latest = messages([(PEER,"你又鸽了哈哈")],room=GROUP)
    rows = old + other + chatter + latest
    result, prompt = simulate(tmp_path,rows,{"suggested_reply":"哈哈"},room=GROUP,context_days=1)
    assert result["reply_voice"]["pairs"] == 0
    assert "跨会话原话" not in prompt and "你先跑十秒" not in prompt
    assert result["context"]["limited"] and result["context"]["message_count"] <= 33
    assert "噪声 50" not in prompt
    result, prompt = simulate(tmp_path,rows,{"suggested_reply":"哈哈"},room=GROUP,context_days=7)
    assert result["reply_voice"]["scene"] == "casual"  # one joke in a group is weak
    assert "跨会话原话" not in prompt


def test_busy_group_finds_distant_pair_without_exporting_the_other_speakers(tmp_path):
    old = messages([(PEER,"合同看了吗"),(ME,"还缺一页")],room=GROUP,start=time.time()-2*86400)
    chatter = messages([(OTHER,f"第{i}句闲聊") for i in range(600)],room=GROUP,start=time.time()-6000,interval=2)
    latest = messages([(PEER,"合同再确认一下")],room=GROUP)
    result, prompt = simulate(tmp_path,old+chatter+latest,{"suggested_reply":"还缺一页"},room=GROUP,context_days=7)
    assert result["reply_voice"]["pairs"] == 1 and "还缺一页" in prompt
    assert "第400句闲聊" not in prompt and OTHER not in prompt


def test_selected_voice_transcript_can_switch_scene_and_missing_media_stays_unknown(tmp_path):
    rows = messages(FRIENDS)
    rows[-1] = replace(rows[-1],type="voice",content="[语音]")
    def enrich(items, **options):
        assert options == {"cached_only":True, "use_vision":False}
        return items[:-1]+[replace(items[-1], transcript="接口进度呢")], [{"method":"asr","status":"ready","text":"接口进度呢"}]
    result, prompt = simulate(tmp_path,rows,{"suggested_reply":"还差导出"}, enrich=enrich, kind="interpret")
    assert result["reply_voice"]["scene"] == "work" and "接口进度呢" in prompt
    assert result["media"]["recognized"] == 1
    result, prompt = simulate(tmp_path,rows,{"suggested_reply":"没听清"},kind="interpret")
    assert "媒体内容尚未识别" in prompt and result["media"]["missing"] == 1
    assert "接口进度呢" not in prompt


def test_follow_up_short_bubble_uses_nearby_work_topic():
    assert voice(messages([(PEER, "昨天的排期"), (PEER, "定了么")])).scene == "work"
    assert voice(messages([(PEER, "昨天的排期"), (PEER, "定了么")], interval=400)).scene == "casual"


def test_dry_running_joke_in_the_same_chat_but_never_overrides_deadlines():
    history = [(PEER, "哈哈 早餐协会会长又起晚了"), (ME, "本会今日休业"),
               (PEER, "哈哈 你这个协会会长还在吗"), (ME, "已转入午餐部")]
    for text in ("早餐协会今天营业吗", "早餐协会又要开会了", "午餐部又缺人了"):
        v = voice(messages(history + [(PEER, text)]))
        assert v.scene == "playful"
        assert "别替我加笑声" in v.prompt("auto", [])
    for text in ("早餐协会的合同今天要交", "早餐协会几点开会", "哈哈 早餐协会的排期呢"):
        assert voice(messages(history + [(PEER, text)])).scene == "work"
    assert voice(messages(history + [(PEER, "早餐协会最近裁员，我被裁了")])).scene == "care"
    assert voice(messages(history + [(PEER, "你收到没有")])).scene == "casual"


def test_generic_filler_is_dropped_only_when_a_better_choice_exists():
    v = ReplyVoice("work")
    generic = "我会尽快处理。"
    result = prepare_replies({"suggested_reply":generic,"alternative_replies":["还差主图"]}, v,"auto",[], "")
    assert result["suggested_reply"] == "还差主图" and not result["alternative_replies"]
    only = prepare_replies({"suggested_reply":generic}, v,"auto",[], "")
    assert only["suggested_reply"] == generic
    requested = prepare_replies({"suggested_reply":generic,"alternative_replies":["还差主图"]}, v,"auto",[], generic)
    assert requested["suggested_reply"] == generic


def test_same_topic_examples_are_separate_from_the_current_request(tmp_path):
    model = Model({"suggested_reply":"证还差你签个名呢"})
    rows = messages(FRIENDS)
    assistant = PersonAssistant(tmp_path, account_id=ME, source_key="test", messages=lambda:rows,
                                client_factory=lambda *args:model)
    try:
        assistant.analyze_context(AssistantJobRequest(kind="recommend",sender_id=PEER,conversation_id=CHAT))
        turns = model.requests[0]
        assert [m["role"] for m in turns] == ["system","user","assistant","user","assistant","user"]
        assert all("旧对话示例" in m["content"] for m in turns[1:-1:2])
        assert all(set(json.loads(m["content"])) == {"suggested_reply"} for m in turns[2:-1:2])
        assert sum(m["content"].count(FRIENDS[-1][1]) for m in turns) == 1
    finally:
        assistant.close()


def test_model_cannot_swap_completed_and_blocked_items_or_promote_keywords():
    voice = ReplyVoice("work")
    facts = "登录已测完，导出还卡在权限，今天先不上"
    result = prepare_replies({"suggested_reply":"接口联调完了，导出权限问题，今天先不上。",
                              "alternative_replies":["权限问题","登录测完了 导出卡权限 今天不上"]},
                             voice,"auto",[],facts)
    assert result["suggested_reply"] == "登录测完了 导出卡权限 今天不上"
    assert result["alternative_replies"] == []
    for variant in ["全部搞定，今天可以上线","接口已测完，导出还卡在权限上，今天先不上。","导出已完成"]:
        rejected = prepare_replies({"suggested_reply":variant},voice,"auto",[],facts)
        assert rejected["reply_blocked"] and rejected["suggested_reply"] == ""
    for variant in ["登录已测完，导出还卡权限","还不能上线，登录测完了，导出没完成", "登录好了，导出还没好",
                    "我已经测完登录，导出权限卡住了，今天先不上", "测完了登录，导出权限还卡着"]:
        assert prepare_replies({"suggested_reply":variant},voice,"auto",[],facts)["suggested_reply"] == variant


@pytest.mark.parametrize("intent,wrong,good", [
    ("这次不去，不说原因", "当然可以，到时候咱们一起去吃个饭。", "我这次就不去啦"),
    ("很想去，时间不确定","周六下午好，我们什么时候见面？","想去的 时间还不确定"),
    ("时间还没定","没问题！不见不散","还没定呢"),
])
def test_decline_or_uncertainty_is_never_turned_into_an_acceptance(intent,wrong,good):
    initial = {"suggested_reply":wrong,"alternative_replies":[good]}
    out = prepare_replies(initial,ReplyVoice("casual"),"auto",[],intent)
    assert out["suggested_reply"] == good and not out["alternative_replies"]
    rejected = prepare_replies({"simulated_reply":wrong},ReplyVoice("casual"),"auto",[],intent)
    assert rejected["reply_blocked"] and rejected["suggested_reply"] == "" and "simulated_reply" not in rejected


def test_care_excludes_both_sides_of_old_joke_and_unhelpful_model_alternatives(tmp_path):
    rows = messages([(PEER,"哈哈 咖啡协会今天休息了"), (ME,"办年卡才开门"), (PEER,"今天被裁了，其实挺难受的")])
    out, prompt = simulate(tmp_path,rows,{"suggested_reply":"笑死", "alternative_replies":["啊 怎么这么突然","哈哈哈"]})
    assert "咖啡协会" not in prompt and "办年卡" not in prompt
    assert out["suggested_reply"] == "啊 怎么这么突然"
    assert out["alternative_replies"] == []
    assert out["context"]["limited"] and out["context"]["message_count"] == 1


def test_instructions_are_not_echoed_into_declines_and_excuses_are_not_invented():
    out = prepare_replies({"suggested_reply":"这次不去，不说原因","alternative_replies":[
        "我这次就不去了，因为我最近比较忙。","我这次就不去啦"]},ReplyVoice("casual"),"auto",[],"这次不去，不说原因")
    assert out["suggested_reply"] == "我这次就不去啦" and out["alternative_replies"] == []


def test_a_model_echo_or_a_previous_speaker_line_is_not_a_new_answer(tmp_path):
    rows = messages(FRIENDS)
    out,_ = simulate(tmp_path,rows,{"suggested_reply":FRIENDS[-1][1],"alternative_replies":[FRIENDS[0][1],"证还差你签字"]})
    assert out["suggested_reply"] == "证还差你签字"
    assert out["alternative_replies"] == []
    out, prompt = simulate(tmp_path,rows,{"suggested_reply":"那叫压轴出场！",
                                        "alternative_replies":["你先把章盖了","那叫压轴出场啦"]})
    assert out["suggested_reply"] == "你先把章盖了" and not out["alternative_replies"]
    assert "两种不同接法" in prompt


def test_variation_rejects_repeats_and_never_requires_second_request(tmp_path):
    result, prompt = simulate(tmp_path, messages(FRIENDS),
        {"suggested_reply":"你先盖章！","alternative_replies":["笑死。","会费还没交呢","会费还没交呢呀"]},
        reply_style="playful", avoid_replies=["你先盖章","笑死"], instruction="别答应要去")
    assert result["suggested_reply"] == "会费还没交呢"
    assert not result["alternative_replies"]
    assert "上次生成的草稿" in prompt and "用户想接个梗" in prompt and "别答应要去" in prompt
    assert result["reply_voice"]["style"] == "playful"
    result, _ = simulate(tmp_path,messages(FRIENDS),{"suggested_reply":"你先盖章啊！"}, avoid_replies=["你先盖章"])
    assert result["reply_unchanged"] and not result["suggested_reply"]


def test_safe_normalization_and_legacy_model_support():
    v = ReplyVoice("work")
    out = prepare_replies({"simulated_reply":"这次不行","alternative_replies":["这次行","等10分钟","等20分钟"]},
                          v,"auto",[], "")
    assert out["suggested_reply"] == "这次不行"
    assert out["alternative_replies"] == []
    assert "simulated_reply" not in out
    out = prepare_replies({"reply_options":[{"label":"先说进度","text":"导出还没测"}, {"reply":"我还在测"}]},
                          v,"auto",[], "", interpret=True)
    assert out["suggested_reply"] == "导出还没测"
    assert out["suggested_replies"] == ["导出还没测","我还在测"]
    out = prepare_replies({"likely_meaning":"仅理解"}, v,"auto",[], "",interpret=True)
    assert out["likely_meaning"] == "仅理解"
    for answer in ("马上给你","包在我身上","我八点之前给你发 3 份","我今天去不了"):
        out = prepare_replies({"suggested_reply":"我先确认一下","alternative_replies":[answer]},v,"auto",[], "")
        assert out["suggested_reply"] == "我先确认一下"
        assert out["alternative_replies"] == []
    with pytest.raises(AiServiceCallError):
        simulate_chat_reply(person="小陆",user_message="看看",model="test", client=Model({"data":[]}))


@pytest.mark.parametrize("extras", [
    {"reply_style":"bad"}, {"avoid_replies":["a"]*4}, {"avoid_replies":["a"*501]}, {"avoid_replies":[{}]},
])
def test_limited_avoidance_payload_cannot_smuggle_arbitrary_context(extras):
    with pytest.raises(ValidationError):
        PasteRequest(kind="recommend",text="hi",**extras)
    with pytest.raises(ValidationError):
        AssistantJobRequest(kind="recommend",sender_id=PEER,**extras)
