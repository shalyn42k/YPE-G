"""A chat that is not the owner's private one gets only what is explicitly allowed: the persona's guest/ files and hooks
marked guest=True (docs/architecture.md §9). Everything here is invented; `xsekret` marks what must never get there."""
import json
import os
import random
import time
from pathlib import Path

import pytest

from app.engine import Ctx
from app.llm.base import ChatResult
from app.skills import Hook
from tests.test_skills import GROUP, OWNER, make, msg

GUEST, TRUSTED, OTHER = 200, 300, 400
T = 1773144000.0                     # 2026-03-10 12:00 UTC: 13:00 Warsaw, 17:00 Karachi, 09:00 Sao Paulo
DAY = "2026-03-10"
MARK = "xsekret"
PLUGINS = ["yandere", "relationship", "eggs", "attitude", "learning", "life", "memes", "stickers", "social", "proactive",
           "promises", "ideas", "work", "gallery"]
SNAPSHOT = Path(__file__).parent / "data" / "owner_snapshot.json"


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: T)
    random.seed(7)


def _w(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def fill(root: Path) -> None:
    """Every ordinary source of the persona, each with its own mark."""
    for f in ("IDENTITY.md", "SOUL.md", "USER.md", "MEMORY.md", "STYLE.md", "STYLE.ru.md", "STYLE.en.md"):
        _w(root, f, f"# {f}\n{MARK}_{f.replace('.', '_').lower()}\n")
    _w(root, "реакции.md", "".join(f"## {h}\n{MARK}_react_{i}\n\n" for i, h in enumerate(
        ("меня задели", "спрашивает", "стадия 1", "стадия 3", "рассказываю ему про других", "фото нельзя"))))
    for name, when in (("always", "always"), ("every", "every"), ("keys", "keys"), ("group", "group"), ("flirt", "flirt")):
        _w(root, f"правила/{name}.md", f"---\nwhen: {when}\nkeys: [работа]\n---\n{MARK}_rule_{name}\n")
    _w(root, "факты/job.md", f"---\nkeys: [работа]\n---\n- {MARK}_fact\n")
    _w(root, "факты/из-памяти.md", f"---\nkeys: auto\n---\n- работа {MARK}_archive\n")
    _w(root, "memory/юмор.md", f"# Юмор\n{MARK}_humor\n")
    _w(root, "memory/близость.md", f"## нравится\n- {MARK}_close\n")
    _w(root, "memory/о себе.md", f"- {MARK}_self\n")
    _w(root, "memory/relationship.md", f"---\nstage: 3\nstage_name: {MARK}_stage\npoints: 5\n---\n- {MARK}_rel\n")
    _w(root, f"memory/{DAY}.md", f"# {DAY}\n\n## Резюме дня\n{MARK}_diary\n")
    _w(root, f"memory/день-{DAY}.md", f"# Day\n- {DAY} 12:00 private: {MARK}_dayfile [private]\n")
    _w(root, "примеры.md", "".join(f"## {h}\n- {MARK}_ex_{i}\n\n" for i, h in enumerate(
        ("коротко", "мат", "зашло", "не так", "мем", "прощание", "поторопить", "реакции"))))
    _w(root, "реплики.md", f"## личное\n- он: {MARK} работа → я: {MARK}_private\n"
                           f"## неизвестная\n- он: работа → я: {MARK}_unknown\n"
                           "## общее\n- он: как работа → я: нормально работается\n")
    _w(root, "scenarios.md", "## личное\n! tags: private\n## общее\n! tags: everyday\n")
    _w(root, "memory/друзья.md",
       f"# Друзья\n\n## Коля · id {OTHER}\n- {DAY}: {MARK}_otherperson [chat {OTHER}]\n\n"
       f"## Петя · id {GUEST}\n- {DAY}: {MARK}_ownernote\n- {DAY}: {MARK}_elsewhere [chat {OTHER}]\n\n"
       f"## Вася · id {TRUSTED}\n- {DAY}: {MARK}_ownernote2\n")
    _w(root, "memory/группы.md", f"# Группы\n\n## чат · id {GROUP}\n- {DAY}: {MARK}_groupnote\n")


def fill_guest(root: Path) -> None:
    _w(root, "guest/SOUL.md", "guestsoul marker\n")
    _w(root, "guest/STYLE.md", "gueststyle marker\n")
    _w(root, "guest/реакции.md", "## меня задели\nguestreact marker\n")
    _w(root, "guest/правила/a.md", "---\nwhen: always\n---\nguestrule marker\n")
    _w(root, "guest/примеры.md", "## поторопить\n- guesthurry marker\n")


def fill_state(eng) -> None:
    db = eng.db
    db.set("proactive", {"day": DAY, "mood": "так себе", "why": f"{MARK}_moodwhy", "k": 1.0})
    db.set("mode", {"yandere": True, "day": DAY, "since": T})
    db.set("scene:card", {"mode": "секстинг", "phase": "идёт", "where": f"{MARK}_scene", "ts": T})
    db.set("dayplan", {"date": DAY, "items": [{"from": "00:00", "to": "23:59", "what": f"{MARK}_plan", "busy": False}]})
    db.set("journal", [{"ts": T - 600, "chat": OWNER, "label": "private", "text": f"{MARK}_journal", "private": True}])
    for i, (who, text) in enumerate((("in", f"{MARK}_dm_owner работа"), ("out", f"{MARK}_dm_her завтра скину"))):
        db.add_message(OWNER, who, text, sender_id=OWNER if who == "in" else None, ts=T - 300 + i, tg_id=1000 + i)


def world(tmp_path, turn="v1", n=30, extra=None, guest=True):
    cfg = {"owner": {"id": OWNER, "name": "Друг", "tz": "Europe/Warsaw", "city": f"{MARK}_city"},
           "persona": {"dir": str(tmp_path / "persona"), "tz": "Asia/Karachi", "name": "Аня", "age": 22, "city": "Порт"},
           "people": {"guests": {str(GUEST): {"name": "Петя"}}, "trusted": {str(TRUSTED): {"name": "Вася"}},
                      "groups": {str(GROUP): {"name": "чат"}}},
           "plugins": {"enabled": PLUGINS}, "chat": {"turn": turn},
           "behavior": {"voice": {"mat": 1.0, "tinyReply": 1.0}}}
    for k, v in (extra or {}).items():
        cfg.setdefault(k, {}).update(v)
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y") for _ in range(n)], extra=cfg)
    fill(tmp_path / "persona")
    if guest:
        fill_guest(tmp_path / "persona")
    fill_state(eng)
    return eng, ch


def asked(eng) -> str:
    return "\n".join(r.system + "\n" + json.dumps(r.messages, ensure_ascii=False) for r in eng.llm.reqs)


def clean(eng) -> None:
    text = asked(eng)
    assert eng.llm.reqs, "no request reached the model — the check checks nothing"
    low = text.lower()
    assert MARK not in low, sorted({low[i:i + 30] for i in range(len(low)) if low.startswith(MARK, i)})


CHATS = {"guest": (GUEST, GUEST), "trusted": (TRUSTED, TRUSTED), "group_with_owner": (GROUP, OWNER)}


@pytest.mark.parametrize("turn", ["v1", "v2"])
@pytest.mark.parametrize("who", list(CHATS))
async def test_foreign_turn_holds_nothing_of_ordinary_files(tmp_path, frozen, who, turn):
    eng, ch = world(tmp_path, turn)
    chat, sender = CHATS[who]
    await eng.reply([msg(chat, "аня, как работа? что у тебя?", sender=sender, mid=5, mentioned=True)])
    clean(eng)
    text = asked(eng)
    assert "guestsoul marker" in text and "guestrule marker" in text
    if turn == "v2":
        assert len(eng.llm.reqs) >= 2 and "guestreact marker" in eng.llm.reqs[-2].system


def _dump(eng, tmp_path) -> list:
    out = [{"system": r.system, "messages": r.messages, "tools": sorted(t["name"] for t in r.tools or [])}
           for r in eng.llm.reqs]
    return json.loads(json.dumps(out, ensure_ascii=False).replace(str(tmp_path), "<tmp>"))


async def test_owner_private_request_is_unchanged(tmp_path, frozen):
    """The golden file was taken from the code before the guest view (SNAPSHOT_OUT=<file> rewrites it)."""
    got = {}
    for turn in ("v1", "v2"):
        random.seed(7)
        eng, _ = world(tmp_path / turn, turn, guest=True)
        await eng.reply([msg(OWNER, "как работа? что у тебя с мемами в чате?", mid=5, ts=T)])
        got[turn] = _dump(eng, tmp_path / turn)
    if out := os.environ.get("SNAPSHOT_OUT"):
        Path(out).write_text(json.dumps(got, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    assert got == json.loads(SNAPSHOT.read_text(encoding="utf-8"))


async def test_no_guest_soul_warns_once_and_never_takes_the_ordinary_one(tmp_path, frozen, caplog):
    eng, _ = world(tmp_path, guest=False, extra={"persona": {"vibe": "спокойная"}})
    for mid in (5, 6):
        await eng.reply([msg(GUEST, "привет, как работа?", mid=mid)])
    clean(eng)
    system = eng.llm.reqs[0].system
    assert all(x in system for x in ("Аня", "22", "Порт", "спокойная"))
    assert len([r for r in caplog.records if "guest/SOUL.md" in r.getMessage()]) == 1


def test_new_file_and_unmarked_hook_are_closed(tmp_path, frozen):
    eng, _ = world(tmp_path)
    _w(tmp_path / "persona", "новое.md", f"{MARK}_newfile\n")
    eng.persona.files.append("новое.md")
    owner, guest = Ctx(eng, OWNER, "owner", OWNER, []), Ctx(eng, GUEST, "owner", OWNER, [])   # tier says nothing: chat_id does
    assert f"{MARK}_newfile" in owner.persona.stable()
    assert not owner.is_foreign_chat and guest.is_foreign_chat
    assert MARK not in guest.persona.stable() and guest.persona.doc("новое.md") is None
    assert MARK not in owner.persona_for(GUEST).stable()
    assert f"{MARK}_newfile" in guest.persona_for(OWNER).stable()

    def fresh_note(ctx, topic):
        return "new"
    eng.reg.hooks["notes"].append(Hook("notes", fresh_note, 1, "core.people.guests"))
    names = lambda foreign: [h.name for h in eng.reg.hooks_for("notes", foreign=foreign)]
    assert "core.people.guests:fresh_note" in names(False) and "core.people.guests:fresh_note" not in names(True)


ALLOWED = {
    "notes": {"closeness:closeness_note", "guests:who_note", "guests:group_context", "vision:screenshot_of_me",
              "replicas:real_lines", "notes:people_memory", "catchphrases:catchphrases_note", "timeline:time_facts",
              "now:now_everywhere", "memory:unsaid", "sleep:sleep_note", "sleep:woke_note", "mood:mood_note", "attitude:attitude_note",
              "openers:openers_note", "facts:turn_facts", "react_media:on_media", "lang:lang_note", "notes:status",
              "notes:dice", "notes:asked_before", "crosschat:group_dm_note", "crosschat:dm_group_note",
              "crosschat:about_me_note", "memes:meme_hint", "memes:memes_truth", "gallery:photos_closed_note"},
    "signals": {"signals:perception", "signals:turn_facts", "signals:dice", "sleep:sleep_signal", "mood:mood_signal",
                "busy:busy_signal", "attitude:attitude_signal", "gallery:photos_closed_signal"},
    "system": {"lang:style_for_lang"},
}


def test_exactly_these_hooks_are_open_to_foreign_chats(tmp_path):
    eng, _ = world(tmp_path)
    for point, want in ALLOWED.items():
        got = {f"{h.module.split('.')[-1]}:{h.func.__name__}" for h in eng.reg.hooks.get(point, []) if h.guest}
        assert got == want, point


async def test_turn_report_names_hooks_with_module(tmp_path, frozen):
    eng, _ = world(tmp_path)
    reports = []
    eng.reg.hooks.setdefault("turn_done", []).append(Hook("turn_done", lambda ctx, r: reports.append(r), 999, "core.core.x"))
    await eng.reply([msg(GUEST, "привет, как работа?", mid=5)])
    fired = reports[0]["notes"]["hooks"]
    assert "core.people.guests:who_note" in fired and all(":" in h for h in fired)


# --- the notebook ------------------------------------------------------------------------------------------------
def book(tmp_path) -> str:
    return (tmp_path / "persona" / "memory" / "друзья.md").read_text(encoding="utf-8")


def fctx(eng, chat, sender=None):
    return Ctx(eng, chat, "guest", sender or chat, [msg(chat, "привет", sender=sender or chat, mid=5)])


async def test_note_from_foreign_chat_is_marked_and_keeps_other_sections(tmp_path, frozen):
    from core.people import notes
    eng, _ = world(tmp_path)
    await notes.people_note(fctx(eng, GUEST), "любит сыр [chat 999]")
    text = book(tmp_path)
    for kept in ("_otherperson", "_ownernote", "_elsewhere", "_ownernote2"):
        assert MARK + kept in text
    assert f": любит сыр [chat {GUEST}]\n" in text and "999" not in text
    notes.append_note(Ctx(eng, OWNER, "owner", OWNER, []), GUEST, "из лички владельца [chat 200]")
    assert ": из лички владельца\n" in book(tmp_path)


async def test_foreign_chat_sees_only_its_own_lines(tmp_path, frozen):
    from core.people import notes
    eng, _ = world(tmp_path)
    await notes.people_note(fctx(eng, GUEST), "сказано в личке")
    group = Ctx(eng, GROUP, "group", GUEST, [msg(GROUP, "аня", sender=GUEST, mid=6)])
    await notes.people_note(group, "сказано в группе", about_id=GUEST)
    for ctx, has, hasnt in ((fctx(eng, GUEST), "сказано в личке", "сказано в группе"),
                            (group, "сказано в группе", "сказано в личке")):
        for shown in (notes.people_memory(ctx, ""), await notes.people_recall(ctx, "Петя"), await notes.people_recall(ctx, "сказано")):
            assert has in shown and hasnt not in shown and MARK not in shown and "[chat" not in shown
    assert await notes.people_recall(fctx(eng, GUEST), f"{MARK}_ownernote") == "Nothing written."   # hidden text is not searched
    owner = Ctx(eng, OWNER, "owner", OWNER, [])
    full = await notes.people_recall(owner, "Петя")
    assert "сказано в личке" in full and "сказано в группе" in full and f"{MARK}_ownernote" in full and "[chat" not in full


def test_repeat_search_ignores_the_mark(tmp_path, frozen):
    from core.people import notes
    eng, _ = world(tmp_path)
    notes.append_note(fctx(eng, GUEST), GUEST, "любит чай")
    notes.append_note(fctx(eng, GUEST), GUEST, "Любит чай")
    notes.append_note(Ctx(eng, OWNER, "owner", OWNER, []), GUEST, "любит чай")
    assert book(tmp_path).lower().count("любит чай") == 1


async def test_night_review_marks_with_the_chat_it_read(tmp_path, frozen):
    from core.people import notes
    eng, _ = world(tmp_path)
    for i in range(3):
        eng.db.add_message(GUEST, "in", f"сообщение {i}", sender_id=GUEST, ts=T - 100 + i, tg_id=50 + i)
    eng.llm.script = [ChatResult(json.dumps({"group": "", "people": {str(GUEST): "играет в шахматы"}}), [], "x:y")]
    await notes.people_nightly(Ctx(eng, OWNER, "owner", OWNER, []))
    assert f"играет в шахматы [chat {GUEST}]" in book(tmp_path)
    assert f"{MARK}_otherperson" in book(tmp_path)


def test_forget_still_recognizes_a_marked_line(tmp_path, frozen):
    from core.core import forget
    eng, _ = world(tmp_path)
    line = f"- {DAY}: заметка [chat {GUEST}]"
    assert forget.NOTE_DATE.match(line)[1] == DAY
    rep = forget.forget(Ctx(eng, OWNER, "owner", OWNER, []), T - 3600, T + 60)
    assert any("друзья.md" in x for x in rep["review"])


# --- what the allowed hooks say in a foreign chat ----------------------------------------------------------------
def signals_of(ctx, *names):
    out = []
    for h in ctx.engine.reg.hooks_for("signals", foreign=ctx.is_foreign_chat):
        if h.func.__name__ in names:
            out.append(str(h.func(ctx)))
    return " ".join(out)


def test_busy_sleep_mood_without_reasons(tmp_path, frozen):
    from core.chat import notes as chat_notes
    from core.life import mood, now, sleep
    eng, _ = world(tmp_path)
    eng.db.set("busy", {"until": T + 3600, "why": f"{MARK}_busywhy"})
    ctx = fctx(eng, GUEST)
    said = " ".join([now.now_everywhere(ctx, ""), signals_of(ctx, "busy_signal", "mood_signal"), mood.mood_note(ctx, ""),
                     chat_notes.status(ctx, "")])
    assert "busy" in said and MARK not in said.lower() and "Друг" not in said
    assert "13:00" not in said and "17:00" in said                      # the persona's clock, not the owner's
    eng.db.set("busy", {})
    eng.db.set("sleep", {"asleep": True, "since": T - 3600, "wakeAt": T + 3600})
    said = " ".join([now.now_everywhere(ctx, ""), signals_of(ctx, "sleep_signal"), sleep.sleep_note(ctx, "")])
    assert "asleep" in said.lower() and "11:00" not in said and "12:00" not in said and MARK not in said.lower()


@pytest.mark.parametrize("tz, hm", [("America/Sao_Paulo", "09:00"), (None, "17:00"), ("Nowhere/Nothing", "17:00")])
def test_time_is_the_persons_or_the_personas(tmp_path, frozen, tz, hm):
    from core.chat import notes as chat_notes, timeline
    eng, _ = world(tmp_path, extra={"people": {"guests": {str(GUEST): {"name": "Петя", **({"tz": tz} if tz else {})}}}})
    ctx = fctx(eng, GUEST)
    said = chat_notes.status(ctx, "") + timeline.facts(ctx)["now_theirs"] + signals_of(ctx, "perception")
    assert hm in said and "13:00" not in said


def test_scene_flags_only_in_the_owners_private_chat(tmp_path, frozen):
    from core.core import signals
    eng, _ = world(tmp_path)
    assert "scene" in signals.situation_flags(Ctx(eng, OWNER, "owner", OWNER, []))
    assert not {"scene", "scene_sexting"} & signals.situation_flags(Ctx(eng, GUEST, "owner", OWNER, []))


def test_repeated_words_are_counted_in_this_chat(tmp_path, frozen):
    from core.chat import notes as chat_notes
    eng, _ = world(tmp_path)
    for i in range(3):
        eng.db.add_message(OWNER, "out", f"{MARK}слововладельца снова", ts=T - 50 + i)
        eng.db.add_message(GUEST, "out", "гостевоесловечко снова", ts=T - 50 + i)
    note = chat_notes.dice(fctx(eng, GUEST), "")
    assert MARK not in note.lower() and "гостевоесловечко" in note


def test_guest_text_in_code_does_not_invite_owner_talk_or_photos(tmp_path):
    from core.people import guests
    eng, _ = world(tmp_path)
    for note in (guests.who_note(fctx(eng, GUEST), ""), guests.who_note(Ctx(eng, GROUP, "group", GUEST, []), "")):
        assert "may talk about" not in note and "photos, stickers" not in note
        assert "never give" in note.lower()                              # the safety line stays


# --- background initiators writing into a foreign chat -----------------------------------------------------------
def job(eng):
    return Ctx(eng, OWNER, "owner", OWNER, [])


def plugin(eng, name):
    import sys
    return sys.modules[next(h.module for hs in eng.reg.hooks.values() for h in hs if h.module.endswith(f"{name}.{name}"))]


ITEM = {"id": GUEST, "chat": GROUP, "kind": "насмешка", "what": "посмеялся", "hurt": 3}


@pytest.mark.parametrize("turn", ["v1", "v2"])
async def test_attitude_initiators_use_the_target_chats_persona(tmp_path, frozen, turn):
    eng, _ = world(tmp_path, turn)
    at = plugin(eng, "attitude")
    await at.choose(job(eng), dict(ITEM))
    clean(eng)
    assert "guestreact marker" in asked(eng) and "guestsoul marker" in asked(eng)
    prompt = at._dm_prompt(job(eng), dict(ITEM), ["пиши в личку"])
    assert MARK not in prompt and "guestreact marker" in prompt
    eng.llm.reqs.clear()
    eng.db.set("attitude", {"dm_after": [{**ITEM, "due": 0, "said": ["пиши"]}]})
    await at.follow_dm(job(eng))
    clean(eng)
    eng.db.set("initiate:log", {})
    for do in ("dm", "group_dm"):
        eng.llm.reqs.clear()
        eng.llm.script.insert(0, ChatResult(json.dumps({"do": do}), [], "x:y"))
        eng.db.add_message(GUEST, "in", "привет", sender_id=GUEST, ts=T - 4000)
        eng.db.set("attitude", {"act": [{**ITEM, "due": 0}]})
        eng.db.set("initiate:log", {})
        await at.act(job(eng))
        clean(eng)
        assert len(eng.llm.reqs) >= 2


def test_attitude_note_is_marked_with_the_chat_of_the_event(tmp_path, frozen):
    eng, _ = world(tmp_path)
    plugin(eng, "attitude").record(job(eng), GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "нагрубил"}])
    assert f"нагрубил [chat {GROUP}]" in book(tmp_path)


async def test_tease_takes_the_target_chats_words(tmp_path, frozen, monkeypatch):
    from core.life import presence
    eng, ch = world(tmp_path)
    monkeypatch.setattr(ch, "typing_since", lambda uid: T - 120 if uid == GUEST else None)
    monkeypatch.setattr(presence.random, "random", lambda: 0.0)
    eng.db.add_message(GUEST, "in", "щас", sender_id=GUEST, ts=T - 120)
    await presence.tease(job(eng))
    assert [t for c, t in ch.sent if c == GUEST] == ["guesthurry marker"]


@pytest.mark.parametrize("turn", ["v1", "v2"])
async def test_reach_out_and_group_share_are_clean(tmp_path, frozen, turn):
    from core.life import group_share, reach_out
    eng, _ = world(tmp_path, turn, extra={"behavior": {"groupShare": {"chancePerHour": 4}, "voice": {"mat": 1.0}}})
    eng.db.add_message(GUEST, "in", "привет", sender_id=GUEST, ts=T - 90000)
    await reach_out._write(job(eng), GUEST, "Петя")
    clean(eng)
    eng.llm.reqs.clear()
    eng.db.add_message(GROUP, "in", "кто тут", sender_id=GUEST, ts=T - 600)
    await group_share.group_share(job(eng))
    clean(eng)


async def test_group_send_runs_filters_with_the_groups_persona(tmp_path, frozen):
    from core.people import guests
    eng, ch = world(tmp_path)
    eng.db.set("known_groups", [GROUP])
    assert await guests.group_send(job(eng), "всем привет", chat=GROUP) == "Sent to the group."


# --- text that hooks open to foreign chats take from other chats
async def test_night_review_is_not_shown_lines_written_elsewhere(tmp_path, frozen):
    """The review writes its result with this chat's mark, so a hidden line in its prompt would come back as a visible one."""
    eng, _ = world(tmp_path)
    for i in range(4):
        eng.db.add_message(GUEST, "in", f"привет {i}", sender_id=GUEST, ts=T - 60 + i, tg_id=2000 + i)
    from core.people import notes
    notes.append_note(fctx(eng, GUEST), GUEST, "любит чай")
    await notes.people_nightly(Ctx(eng, OWNER, "owner", OWNER))
    text = asked(eng)
    assert "любит чай" in text
    assert MARK not in text


def test_memes_truth_names_no_chats_to_others(tmp_path, frozen):
    eng, _ = world(tmp_path)
    eng.db.set("memes:chats", [GROUP])
    from core.chat import memes
    own, other = (memes.memes_truth(Ctx(eng, c, t, c, []), "какие мемы") for c, t in ((OWNER, "owner"), (GUEST, "guest")))
    assert "Chats you are in" in own and "You collect memes from" in own
    assert "Chats you are in" not in other and "You collect memes from" not in other and "memes you can send to this person: none" in other


def test_group_does_not_get_what_happened_in_private(tmp_path, frozen):
    eng, _ = world(tmp_path)
    att = plugin(eng, "attitude")
    ev = lambda chat, what: {"ts": T - 60, "chat": chat, "kind": "наезд", "hurt": 2, "what": what}
    eng.db.set(att.KEY, {"people": {str(GUEST): {"name": "Петя", "events": [ev(GUEST, "inprivate"), ev(GROUP, "ingroup")]}}})
    here = att.attitude_note(fctx(eng, GROUP, GUEST), "")
    assert "ingroup" in here and "inprivate" not in here
    assert "inprivate" in att.attitude_note(fctx(eng, GUEST), "")


def test_worn_phrases_are_counted_in_this_chat(tmp_path, frozen, monkeypatch):
    eng, _ = world(tmp_path)
    from core.chat import catchphrases
    monkeypatch.setattr(catchphrases, "phrases", lambda ctx: ["гремлин"])
    eng.db.add_message(OWNER, "out", "ты гремлин", ts=T - 60, tg_id=3000)
    assert catchphrases.used_today(Ctx(eng, OWNER, "owner", OWNER)) == {"гремлин": 1}
    assert catchphrases.used_today(fctx(eng, GUEST)) == {}


def test_woke_note_tells_others_without_the_time(tmp_path, frozen):
    eng, _ = world(tmp_path)
    eng.db.set(f"sleep:woke:{GUEST}", T - 3600)
    from core.life import sleep
    note = sleep.woke_note(fctx(eng, GUEST), "")
    assert "just woken up" in note and "since" not in note
    assert "core.life.sleep:woke_note" in {h.name for h in eng.reg.hooks_for("notes", foreign=True)}


def test_talked_about_topics_are_counted_in_this_chat(tmp_path, frozen):
    eng, _ = world(tmp_path, extra={"style": {"anchors": ["барабаны"]}})
    from core.chat import facts
    for i in range(5):
        eng.db.add_message(OWNER, "out", "барабаны", ts=T - 60 + i, tg_id=3000 + i)
    assert facts.anchors_said(Ctx(eng, OWNER, "owner", OWNER))
    assert facts.anchors_said(fctx(eng, GUEST)) == []


@pytest.mark.parametrize("where,named", [(OWNER, False), (OTHER, False), (GUEST, True)])
def test_screenshot_of_another_chat_is_not_confirmed_or_quoted(tmp_path, frozen, where, named):
    from app.channels.base import Media
    from core.chat import vision
    eng, _ = world(tmp_path)
    ctx = fctx(eng, GUEST)
    ctx.batch[0].media.append(Media("photo", meta={"mine": "herwords", "mine_from": where}))
    note = vision.screenshot_of_me(ctx, "")
    assert ("herwords" in note) is named and "Друг" not in note and "SCREENSHOT" in note


async def test_same_line_learned_in_two_chats_is_seen_in_both(tmp_path, frozen):
    from core.people import notes
    eng, _ = world(tmp_path)
    notes.append_note(Ctx(eng, OWNER, "owner", OWNER, []), GUEST, "любит чай")
    await notes.people_note(fctx(eng, GUEST), "любит чай")
    await notes.people_note(fctx(eng, GUEST), "любит чай")
    assert notes.section(fctx(eng, GUEST), GUEST, GUEST).count("любит чай") == 1


def _pic(eng, tmp_path, source, text):
    f = tmp_path / f"{text}.jpg"
    f.write_bytes(text.encode())
    eng.db.conn.execute("INSERT INTO pics(file, ext, size, kind, description, text, joke, tags, caption, is_meme, nsfw, status, "
                        "source_chat, added, foreign_ok) VALUES (?,'.jpg',?,'photo',?,'','','','',1,0,'ok',?,?,1)", (str(f), abs(source), text, source, T))
    return eng.db.conn.execute("SELECT max(id) FROM pics").fetchone()[0]


@pytest.mark.parametrize("turn", ["v1", "v2"])
async def test_ordinary_samples_do_not_reach_others(tmp_path, frozen, turn):
    """Real replies are lines of the owner's private chat, whatever topic they are filed under."""
    eng, _ = world(tmp_path, turn)
    _w(tmp_path / "persona", "реплики.md", f"## общее\n- он: как дела дома → я: {MARK}_everyday\n")
    _w(tmp_path / "persona", "guest/реплики.md", "## общее\n- он: как дела → я: гостевой образец\n")
    await eng.reply([msg(GUEST, "как дела дома?", mid=5)])
    clean(eng)
    assert "гостевой образец" in asked(eng)


@pytest.mark.parametrize("turn", ["v1", "v2"])
@pytest.mark.parametrize("where,quoted", [(OWNER, False), (OTHER, False), (GUEST, True)])
async def test_screenshot_quote_in_the_whole_request(tmp_path, frozen, turn, where, quoted):
    from app.channels.base import Media
    eng, _ = world(tmp_path, turn)
    shot = Media("photo", meta={"description": "скрин чата", "mine": "herwords there", "mine_from": where})
    eng.db.add_message(GUEST, "in", "глянь", sender_id=GUEST, ts=T - 5, tg_id=5, media=[{"kind": "photo", "meta": shot.meta}])
    await eng.reply([msg(GUEST, "глянь", mid=5, media=[shot])])
    assert "SCREENSHOT" in asked(eng) and ("herwords there" in asked(eng)) is quoted


def test_group_does_not_quote_private_chats_of_its_members(tmp_path, frozen):
    from core.chat import crosschat
    eng, _ = world(tmp_path)
    eng.db.add_message(GROUP, "in", "всем привет", sender_id=GUEST, ts=T - 60, tg_id=71)
    eng.db.add_message(GUEST, "in", f"{MARK}_dm_guest", sender_id=GUEST, ts=T - 50, tg_id=72)
    note = crosschat.group_dm_note(Ctx(eng, GROUP, "guest", OTHER, [msg(GROUP, "аня", sender=OTHER)]), "")
    assert "Петя" in note and MARK not in note


async def test_meme_from_a_private_chat_stays_there(tmp_path, frozen):
    from core.chat import memes
    eng, ch = world(tmp_path)
    mine = _pic(eng, tmp_path, OWNER, f"{MARK} кот")
    _pic(eng, tmp_path, OTHER, f"{MARK} другой кот")
    pub = _pic(eng, tmp_path, -500, "публичный кот")
    g = fctx(eng, GUEST)
    assert [r["id"] for r in memes.candidates(g, "кот", True, GUEST, False)[1]] == [pub]
    assert MARK not in (memes.memes_truth(g, "мемы") or "") + memes.list_pics(g, True)
    out = await memes.send_pic(g, "", True, mine)                      # asked by the private one's id: only the public one goes out
    assert MARK not in out and "публичный кот" in out and g.report["meme_sent"] == pub
    assert "NOTHING was sent" in await memes.send_pic(g, "", True, mine)
    own = Ctx(eng, OWNER, "owner", OWNER, [])
    assert len(memes.candidates(own, "кот", True, OWNER, True)[1]) == 3


def test_private_quarrel_does_not_show_in_a_group(tmp_path, frozen):
    from plugins.attitude import attitude as at
    eng, _ = world(tmp_path)
    ev = lambda chat, hurt: {"ts": T - 60, "chat": chat, "kind": "грубость", "hurt": hurt, "what": "x"}
    kind = next(iter(at.BAD))
    people = {str(GUEST): {"name": "Петя", "events": [{**ev(GUEST, 3), "kind": kind}]}}
    eng.db.set(at.KEY, {"people": people})
    group = Ctx(eng, GROUP, "guest", GUEST, [msg(GROUP, "аня", sender=GUEST)])
    assert at.hurt_now(group, GUEST) == 0 and at.hurt_now(fctx(eng, GUEST), GUEST) == 3
    people[str(GUEST)]["events"] = [{**ev(GROUP, 2), "kind": kind}]
    eng.db.set(at.KEY, {"people": people})
    assert at.hurt_now(group, GUEST) == 2 and at.hurt_now(fctx(eng, GUEST), GUEST) == 2      # the group -> his private chat


def test_phrases_of_persona_json_are_for_the_owner(tmp_path, frozen):
    from core.core.examples import canned
    eng, _ = world(tmp_path, extra={"behavior": {"tease": [MARK], "sleep": {"groggy": [MARK]}}})
    assert canned(fctx(eng, GUEST), "сонная", "behavior.sleep.groggy", []) == []
    assert canned(fctx(eng, GUEST), "поторопить", "behavior.tease", []) == ["guesthurry marker"]
    assert canned(Ctx(eng, OWNER, "owner", OWNER, []), "сонная", "behavior.sleep.groggy", []) == [MARK]


def test_owner_digest_still_quotes_her_words_from_a_screenshot(tmp_path, frozen):
    from core.people import guests
    eng, _ = world(tmp_path)
    eng.db.add_message(GUEST, "in", "глянь", sender_id=GUEST, ts=T - 60, tg_id=77, media=[
        {"kind": "photo", "meta": {"description": "скрин", "mine": "herwords", "mine_from": OTHER}}])
    assert "herwords" in guests.digest(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "что нового у людей?")]), "")


async def test_quote_from_a_screenshot_is_taken_from_the_chat_it_is_marked_with(tmp_path, frozen):
    """Two of her lines from this chat and a fresher look-alike from the owner's: the guest must not get the owner's one."""
    from core.chat import vision
    eng, _ = world(tmp_path)
    for i, (chat, text) in enumerate(((GUEST, "купила сегодня зелёный чайник"), (GUEST, "завтра поеду смотреть велосипед"),
                                      (OWNER, "очень скучаю по нашему морю"))):
        eng.db.add_message(chat, "out", text, ts=T - 100 + i, tg_id=8100 + i)
    desc = "Переписка: купила сегодня зелёный чайник, завтра поеду смотреть велосипед, очень скучаю по нашему морю"
    quote, where = vision.mine_hit(fctx(eng, GUEST), desc)
    assert where == GUEST and "морю" not in quote and "велосипед" in quote


def test_old_quote_marks_are_not_trusted():
    from app.render import media_text
    old = [{"kind": "photo", "meta": {"description": "скрин", "mine": "herwords", "mine_chat": GUEST}}]
    new = [{"kind": "photo", "meta": {"description": "скрин", "mine": "herwords", "mine_from": GUEST}}]
    assert "herwords" not in media_text(old, GUEST, OWNER) and "herwords" in media_text(old, OWNER, OWNER)
    assert "herwords" in media_text(new, GUEST, OWNER) and "herwords" not in media_text(new, OTHER, OWNER)


def test_adult_pictures_and_stickers_follow_the_chat_not_the_tier(tmp_path, frozen):
    """A background task carries the owner's tier into another person's chat."""
    from core.chat import memes, stickers
    eng, _ = world(tmp_path)
    eng.cfg.data.setdefault("behavior", {}).setdefault("media", {})["nsfwStickers"] = True
    eng.cfg.data.setdefault("persona", {})["age"] = 20
    for f in (memes.nsfw_ok, stickers.nsfw_ok):
        assert f(Ctx(eng, OWNER, "owner", OWNER, [])), f.__module__
        for chat in (GUEST, GROUP):
            assert not f(Ctx(eng, chat, "owner", OWNER, [])), (f.__module__, chat)
