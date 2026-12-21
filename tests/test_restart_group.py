"""An unanswered message survives a restart; group_send goes through the outgoing filters; channels are not "her groups"."""
from __future__ import annotations

import asyncio
import time

from app.channels.base import Incoming
from app.llm.base import ChatResult
from core.life import state as S
from core.people import guests
from tests.test_skills import GROUP, GUEST, OWNER, make, octx

CHANNEL = -900


FAST = {"chat": {"recoverPauseSec": 0}}


def mk(tmp_path, script=(), extra=None):
    return make(tmp_path, script, extra={**FAST, **(extra or {})})


async def _settle(eng):
    if eng._recover_task:
        await eng._recover_task
    await asyncio.gather(*list(eng._timers.values()))


def _chat(eng, in_ago=60, out_ago=None, chat=OWNER):
    now = time.time()
    eng.db.add_message(chat, "in", "ты тут?", tg_id=5, sender_id=chat, ts=now - in_ago)
    if out_ago is not None:
        eng.db.add_message(chat, "out", "да", ts=now - out_ago)


async def test_unanswered_is_answered_once_after_start(tmp_path):
    eng, ch = mk(tmp_path, [ChatResult("тут", [], "x:y")])
    _chat(eng)
    assert eng.recover_unanswered() == 1
    await _settle(eng)
    assert [t for _, t in ch.sent] == ["тут"] and len(eng.llm.reqs) == 1
    assert eng.db.events("recovered")
    assert eng.recover_unanswered() == 0                      # now there is an outgoing line: no second answer


async def test_already_answered_or_old_or_channel_or_asleep_is_skipped(tmp_path):
    eng, ch = make(tmp_path)
    _chat(eng, in_ago=60, out_ago=30)                         # she spoke after the last incoming line
    assert eng.recover_unanswered() == 0
    eng2, _ = make(tmp_path / "b")
    _chat(eng2, in_ago=31 * 60)                               # older than 30 minutes
    assert eng2.recover_unanswered() == 0
    eng3, _ = make(tmp_path / "c")
    _chat(eng3)
    eng3.db.set(f"chat_kind:{OWNER}", "channel")
    assert eng3.recover_unanswered() == 0
    eng4, _ = make(tmp_path / "d")
    _chat(eng4)
    eng4.db.set("sleep", {"asleep": True, "wakeAt": time.time() + 3600})   # sleep is led by wake_inbox
    assert eng4.recover_unanswered() == 0
    eng5, _ = make(tmp_path / "e")
    _chat(eng5)
    eng5.db.set(f"pause:{OWNER}", True)
    assert eng5.recover_unanswered() == 0
    assert eng.llm.reqs == []


async def test_channel_post_is_marked_and_group_is_not(tmp_path):
    eng, _ = make(tmp_path, extra={"people": {"open": True}})
    await eng.on_message(Incoming(chat_id=CHANNEL, sender_id=0, text="post", msg_id=1, is_group=True, is_channel=True))
    assert eng.db.get(f"chat_kind:{CHANNEL}") == "channel" and not eng._pending
    assert CHANNEL not in S.known_groups(octx(eng)) and GROUP in S.known_groups(octx(eng))
    from core.chat import memes
    eng.cfg.learn_name(CHANNEL, "Рассылка")
    eng.cfg.learn_name(-901, "Лента друзей")
    assert "Collecting" in await memes.meme_source(octx(eng), "лента друзей")      # a group is found, a channel is not
    assert "No such group" in await memes.meme_source(octx(eng), "рассылка")


async def test_group_send_refuses_a_channel(tmp_path):
    eng, ch = make(tmp_path)
    eng.db.add_message(CHANNEL, "in", "post", ts=time.time())
    eng.db.set(f"chat_kind:{CHANNEL}", "channel")
    r = await guests.group_send(octx(eng), "привет", chat=CHANNEL)
    assert ch.sent == [] and "Name the group explicitly" in r


async def test_group_send_goes_through_filters_without_draft(tmp_path):
    eng, ch = make(tmp_path, extra={"behavior": {"group": {"approval": True}}})
    c = octx(eng)
    c.report["hidden"] = "alpha bravo charlie delta echo foxtrot golf hotel india"
    r = await guests.group_send(c, "alpha bravo charlie delta echo foxtrot golf hotel", chat=GROUP)   # a retold hidden line
    assert ch.sent == [] and "held back" in r
    r = await guests.group_send(c, "всем привет", chat=GROUP, reply_to=7)
    assert ch.sent == [(GROUP, "всем привет")] and r == "Sent to the group."
    assert not eng.db.get("group_drafts")                     # the owner's own words: no approval draft to the owner
    assert [t for c_, t in ch.sent if c_ == OWNER] == []


async def test_group_send_strips_tool_markup(tmp_path):
    eng, ch = make(tmp_path)
    await guests.group_send(octx(eng), "ну привет\n<tool_call>{\"name\": \"x\"}</tool_call>", chat=GROUP)
    assert ch.sent and all("tool_call" not in t for _, t in ch.sent)


async def test_turn_that_stayed_silent_is_not_repeated(tmp_path):
    """NO_REPLY (or a reaction, or a held-back turn) before the restart: the turn happened — nothing to recover."""
    eng, ch = mk(tmp_path, [ChatResult("NO_REPLY", [], "x:y")])
    _chat(eng)
    await eng.reply([Incoming(chat_id=OWNER, sender_id=OWNER, text="ты тут?", msg_id=5, ts=time.time() - 60)])
    assert ch.sent == [] and eng.db.get(f"turn:last_in:{OWNER}")
    assert eng.recover_unanswered() == 0
    eng.db.add_message(OWNER, "in", "ещё", tg_id=6, sender_id=OWNER, ts=time.time() - 10)      # a newer line is recovered
    assert eng.recover_unanswered() == 1
    await _settle(eng)


async def test_crash_loop_makes_one_attempt(tmp_path):
    eng, ch = mk(tmp_path)
    _chat(eng)

    async def boom(batch):
        raise RuntimeError("turn fell over")
    eng._reply = boom
    assert eng.recover_unanswered() == 1
    await _settle(eng)
    assert eng.db.get(f"recover:tries:{OWNER}") == "5" and not eng.db.get(f"turn:last_in:{OWNER}")
    assert eng.recover_unanswered() == 0                           # the next start does not repeat the same line


async def test_recover_off_and_errors_do_not_break_start(tmp_path):
    eng, _ = mk(tmp_path, extra={"chat": {"recoverMin": 0}})
    _chat(eng)
    assert eng.recover_unanswered() == 0
    eng2, _ = mk(tmp_path / "b")
    _chat(eng2)

    async def boom(cid):
        raise RuntimeError("x")
    eng2._flush_later = boom
    assert eng2.recover_unanswered() == 1
    await eng2._recover_task                                       # the exception stays inside


async def test_saved_messages_bots_and_fresh_race_are_left(tmp_path):
    from types import SimpleNamespace
    eng, ch = mk(tmp_path, extra={"people": {"open": True, "bots": [888]}})
    ch.me = SimpleNamespace(id=777)
    _chat(eng, chat=777)                                           # "Saved messages" is the account's own chat
    _chat(eng, chat=888)                                           # a bot account
    assert eng.recover_unanswered() == 0
    _chat(eng, chat=999)
    eng._pending[999] = [Incoming(chat_id=999, sender_id=999, text="только что", msg_id=9)]   # the usual path is already on it
    assert eng.recover_unanswered() == 0


async def test_busy_owner_is_left_to_the_busy_reply(tmp_path):
    eng, _ = mk(tmp_path)
    _chat(eng)
    eng.db.set("busy", {"until": time.time() + 600})
    assert eng.recover_unanswered() == 0


async def test_chats_go_one_at_a_time_and_at_most_five(tmp_path):
    eng, ch = mk(tmp_path, [ChatResult("ок", [], "x:y")] * 8, extra={"people": {"open": True}})
    for cid in range(101, 108):
        _chat(eng, chat=cid)
    marks = []
    real = eng.reply

    async def reply(batch):
        marks.append(("start", batch[0].chat_id))
        out = await real(batch)
        marks.append(("end", batch[0].chat_id))
        return out
    eng.reply = reply
    assert eng.recover_unanswered() == 5
    await _settle(eng)
    assert len(marks) == 10 and all(marks[i][0] == "start" and marks[i + 1] == ("end", marks[i][1]) for i in range(0, 10, 2))
    assert len({c for _, c in marks}) == 5


async def test_guest_is_answered_stranger_is_not_and_media_batch_survives(tmp_path):
    eng, ch = mk(tmp_path, [ChatResult("привет", [], "x:y")])
    _chat(eng, chat=GUEST)                                          # guest tier
    eng.db.add_message(300, "in", "эй", sender_id=300, ts=time.time() - 30)      # a stranger: tier None
    eng.db.add_message(GUEST, "in", "[стикер]", sender_id=GUEST, ts=time.time() - 20,
                       media=[{"kind": "sticker", "path": None, "mime": None, "caption": None, "meta": {"emoji": "x"}}])
    assert eng.recover_unanswered() == 1
    await _settle(eng)
    assert [c for c, _ in ch.sent] == [GUEST]


async def test_group_send_echo_of_the_last_line_is_cut(tmp_path):
    eng, ch = mk(tmp_path)
    eng.db.add_message(GROUP, "in", "хочу больше пиццы сегодня", tg_id=3, sender_id=GUEST, ts=time.time() - 30)
    r = await guests.group_send(octx(eng), "хочу больше пиццы", chat=GROUP)
    assert ch.sent == [] and "Nothing was sent" in r
    await guests.group_send(octx(eng), "а мне хватит, спасибо", chat=GROUP)
    assert [t for _, t in ch.sent] == ["а мне хватит, спасибо"]


async def test_group_send_passes_reply_to_to_the_channel(tmp_path):
    eng, ch = mk(tmp_path)
    calls = []
    real = ch.send_text

    async def send_text(chat_id, text, reply_to=None):
        calls.append((chat_id, text, reply_to))
        return await real(chat_id, text, reply_to=reply_to)
    ch.send_text = send_text
    await guests.group_send(octx(eng), "ответ тебе", chat=GROUP, reply_to=42)
    assert calls == [(GROUP, "ответ тебе", 42)]


async def test_newer_incoming_after_the_scan_skips_the_recovery(tmp_path):
    eng, ch = mk(tmp_path)
    _chat(eng)
    assert eng.recover_unanswered() == 1
    eng.db.add_message(OWNER, "in", "и ещё", tg_id=6, sender_id=OWNER, ts=time.time())      # catch-up brought a newer line
    await _settle(eng)
    assert ch.sent == [] and eng.db.events("recover_skip") and not eng.db.events("recovered")


async def test_a_locked_chat_is_skipped_after_the_wait_limit(tmp_path):
    eng, ch = mk(tmp_path, extra={"chat": {"recoverWaitSec": 0.5}})
    _chat(eng)
    assert eng.recover_unanswered() == 1
    async with eng.lock(OWNER):
        await _settle(eng)
    assert ch.sent == [] and "lock" in eng.db.events("recover_skip")[0]["data"]


async def test_a_stashed_reply_is_not_marked_as_handled(tmp_path):
    eng, ch = mk(tmp_path)
    _chat(eng)

    async def stash(batch):
        eng.db.event("unsaid", chat=OWNER, text="недосказанное")        # the reply was interrupted and stashed
        return []
    eng._reply = stash
    await eng.reply([Incoming(chat_id=OWNER, sender_id=OWNER, text="ты тут?", msg_id=5, ts=time.time() - 60)])
    assert not eng.db.get(f"turn:last_in:{OWNER}")
    assert eng.recover_unanswered() == 1                                 # so it is recovered after a restart
    await _settle(eng)
