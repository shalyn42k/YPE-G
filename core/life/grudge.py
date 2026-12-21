"""Обида: человек не отвечает персоне в личке, а в общей группе в это же время пишет. Персона это видит — как любой
человек.

- В группе: человек там написал — с шансом groupChance персона отвечает, даже если пишут не ей. Раз за «эпизод»
  (эпизод = последнее сообщение персоны в личке без ответа).
- В личке (владелец): не ждёт обычную паузу «без ответа» — может написать раньше. Раз за эпизод.
- Как персона это говорит — раздел «## игнорит меня, а в группе пишет» её реакции.md; в коде только факт (код не знает характера).
- Отношения (владелец, плагин relationship): каждый эпизод ночью строкой в журнал и −points очков.

plugins.attitude.ignore (набор «Обиды»): {"enabled": true, "minH": 3 (сообщение персоны без ответа хотя бы столько), "groupChance": 0.25,
                  "dmChance": 0.5 (на 15-мин слот), "points": 1, "cooldownH": 24 (не чаще — упрёк в группе / в личке / минус),
                  "settleSec": 45 (перед упрёком в группе ждёт: проснулся и пишет сразу в оба чата — в личку тоже придёт)}
"""
from __future__ import annotations

import asyncio
import random
import time

from app.sdk import plugin_cfg
from app.skills import every, hook
from core.chat.scene import section
from core.debug import thoughts
from core.life import state as S

SECTION = "игнорит меня, а в группе пишет"     # манера персоны в этом случае — в реакции.md, не здесь
DEFAULTS = {"enabled": True, "minH": 3.0, "groupChance": 0.25, "dmChance": 0.5, "points": 1, "cooldownH": 24, "settleSec": 45}


def cfg(ctx) -> dict:
    """Набор «Обиды»: plugins.attitude.ignore."""
    return {**DEFAULTS, **(plugin_cfg(ctx, "attitude").get("ignore") or {})}


def ignoring(ctx, uid: int) -> dict | None:
    """uid не отвечает персоне в личке (её сообщение без ответа ≥ minH), а в группе после этого писал → эпизод, иначе None."""
    c = cfg(ctx)
    if not c["enabled"] or not uid or uid <= 0 or uid in S.bot_ids(ctx):
        return None
    rows = ctx.db.recent_messages(uid, 60)
    if not rows or rows[-1]["direction"] != "out":
        return None                                   # последнее в личке — от собеседника, персону не игнорят
    her = [r for r in rows if r["direction"] == "out"]
    last = her[-1]
    asked = "?" in (last["text"] or "")
    if not (S.her_unanswered(rows) >= 1 or asked):
        return None                                   # просто договорили (персона ответила последней, без вопроса)
    if time.time() - last["ts"] < float(c["minH"]) * 3600:
        return None
    g = ctx.db.conn.execute("SELECT chat_id, ts, text FROM messages WHERE chat_id<0 AND direction='in' AND sender_id=? AND ts>? "
                            "ORDER BY ts DESC LIMIT 1", (uid, last["ts"])).fetchone()
    if not g:
        return None
    return {"uid": uid, "ep": int(last["ts"]), "hours": (time.time() - last["ts"]) / 3600, "her": (last["text"] or "")[:120],
            "group": g["chat_id"], "group_ts": g["ts"]}


def _state(ctx, uid: int, ep: int) -> dict:
    """Флаги эпизода (сбрасываются с новым сообщением персоны) + время последнего упрёка/минуса (живёт дольше эпизода)."""
    st = (ctx.db.get("grudge", {}) or {}).get(str(uid)) or {}
    return st if st.get("ep") == ep else {"ep": ep, **{k: v for k, v in st.items() if k.startswith("t_")}}


def _cool(ctx, st: dict, what: str) -> bool:
    """Этот вид реакции на этого человека был недавно (cooldownH) или уже в этом эпизоде."""
    return bool(st.get(what)) or time.time() - st.get("t_" + what, 0) < float(cfg(ctx)["cooldownH"]) * 3600


def _mark(ctx, uid: int, st: dict, what: str) -> None:
    st[what] = True
    st["t_" + what] = time.time()
    _save(ctx, uid, st)


def _log_owner(ctx, ig: dict) -> None:
    """Эпизод владельца — для ночной записи в отношения (раз на эпизод, не чаще cooldownH)."""
    if ig["uid"] != ctx.cfg.owner_id:
        return
    st = _state(ctx, ig["uid"], ig["ep"])
    if _cool(ctx, st, "logged"):
        return
    _mark(ctx, ig["uid"], st, "logged")
    log = ctx.db.get("grudge:log", []) or []
    log.append({"ts": time.time(), "ep": ig["ep"], "group": ctx.cfg.who(ig["group"]), "hours": round(ig["hours"], 1)})
    ctx.db.set("grudge:log", log[-20:])
    thoughts.decision(ctx, "grudge", "write", f"обида: не отвечает {ig['hours']:.0f} ч, а в «{ctx.cfg.who(ig['group'])}» пишет")
    from core.life import mood
    mood.shift(ctx, "так себе", angry=True, why=f"{_name(ctx, ig['uid'])} ignores my messages but writes in «{ctx.cfg.who(ig['group'])}»")


def _save(ctx, uid: int, st: dict) -> None:
    all_ = ctx.db.get("grudge", {}) or {}
    all_[str(uid)] = st
    ctx.db.set("grudge", all_)


def _name(ctx, uid: int) -> str:
    return "the owner" if uid == ctx.cfg.owner_id else ctx.cfg.who(uid)


@hook("gate", order=19)
async def grudge_in_group(ctx, batch):
    """Тот, кто игнорит персону в личке, пишет в группе — с шансом персона отвечает (это «мне», а не «молчу»)."""
    if not ctx.is_group or ctx.report.get("group_direct") or S.asleep(ctx.db):
        return None
    for uid in {m.sender_id for m in batch if m.sender_id}:
        ig = ignoring(ctx, uid)
        if not ig:
            continue
        _log_owner(ctx, ig)
        st = _state(ctx, uid, ig["ep"])
        if _cool(ctx, st, "group"):
            continue
        prev = {"group": st.get("group"), "t_group": st.get("t_group")}
        _mark(ctx, uid, st, "group")                  # бросок — один на эпизод; если ход ничего не отправит — вернём (grudge_done)
        ok = random.random() < float(cfg(ctx)["groupChance"])
        thoughts.decision(ctx, "grudge", "write" if ok else "skip",
                          f"{ctx.cfg.who(uid)} не отвечает в личке {ig['hours']:.0f} ч, а в группе пишет"
                          + ("" if ok else " — решено не поднимать"))
        if ok and cfg(ctx)["settleSec"]:
            await asyncio.sleep(float(cfg(ctx)["settleSec"]))   # человек мог проснуться и написать в оба чата сразу
            if not ignoring(ctx, uid):
                thoughts.decision(ctx, "grudge", "skip", f"{ctx.cfg.who(uid)} ответил и в личке — упрекать не за что")
                ok = False
        if ok:
            ctx.report["group_direct"] = True
            ctx.report["grudge"] = ig
            pend = ctx.db.get("grudge:pending", {}) or {}
            pend[str(ctx.chat_id)] = {"ig": ig, "ts": time.time(), "prev": prev}    # новый Ctx после rethink не теряет эпизод
            ctx.db.set("grudge:pending", pend)
            ctx.report["gate_note"] = f"👥 Группа: говорит — {ctx.cfg.who(uid)} игнорит личку, а тут пишет"
        return None
    return None


PENDING_SEC = 600


def episode(ctx) -> dict | None:
    """Эпизод этого хода. После передумывания (rethink) движок строит новый Ctx без report — берём из pending (≤ 10 мин,
    тот же чат, тот же человек среди пишущих)."""
    if ctx.report.get("grudge"):
        return ctx.report["grudge"]
    if not ctx.is_group:
        return None
    pend = ctx.db.get("grudge:pending", {}) or {}
    p = pend.get(str(ctx.chat_id))
    if p and time.time() - p["ts"] > PENDING_SEC:
        pend.pop(str(ctx.chat_id))                    # протухла — из базы долой
        ctx.db.set("grudge:pending", pend)
        return None
    if not p or p["ig"]["uid"] not in {m.sender_id for m in ctx.batch}:
        return None
    ctx.report["grudge"] = p["ig"]
    ctx.report["group_direct"] = True
    return p["ig"]


@hook("turn_done", order=40)
def grudge_done(ctx, report):
    """Упрёк в группе «расходует» эпизод, только если ход правда что-то отправил; промолчала — флаг и время возвращаются."""
    ig = episode(ctx)
    pend = ctx.db.get("grudge:pending", {}) or {}
    p = pend.pop(str(ctx.chat_id), None) if ig else None
    if not p:
        return
    ctx.db.set("grudge:pending", pend)
    if report.get("sent"):
        return
    st = _state(ctx, ig["uid"], ig["ep"])
    for k, v in p["prev"].items():
        if v:
            st[k] = v
        else:
            st.pop(k, None)
    _save(ctx, ig["uid"], st)


@hook("notes", order=8)
def grudge_note(ctx, topic):
    ig = episode(ctx)
    if not ig:
        return None
    who = ctx.cfg.who(ig["uid"])
    how = section(ctx, SECTION) or "React your own way, with a line or two — or answer on topic."
    return (f"[{who} has not answered you in private for {ig['hours']:.0f} h (you wrote: «{ig['her']}»), but writes here in "
            f"the group — you see it. {how} The others in the group do not need to know what is in your private chat — "
            "do not retell it.]")


def owner_dm_reason(ctx) -> str | None:
    """Для proactive: владелец игнорит персону, а в группе пишет — повод написать раньше обычной паузы (раз за эпизод)."""
    ig = ignoring(ctx, ctx.cfg.owner_id)
    if not ig:
        return None
    _log_owner(ctx, ig)
    if _cool(ctx, _state(ctx, ig["uid"], ig["ep"]), "dm"):
        return None
    how = section(ctx, SECTION)
    return (f"the owner has not answered you for a long time (you wrote: «{ig['her']}»), but wrote in the group "
            f"«{ctx.cfg.who(ig['group'])}» — you saw it. " + (how + " " if how else "") + "Once and briefly, without exact "
            "times or hours; if they already apologised for it — do not bring it up again")


def owner_dm_done(ctx, ig: dict | None = None) -> None:
    """Повод написать израсходован. ig — эпизод, снятый ДО отправки (после неё последнее в личке — её же сообщение)."""
    ig = ig or ignoring(ctx, ctx.cfg.owner_id)
    if ig:
        _mark(ctx, ig["uid"], _state(ctx, ig["uid"], ig["ep"]), "dm")


@every("10m", name="grudge_watch")
async def grudge_watch(ctx):
    """Эпизод владельца мог не попасть ни в группу, ни в личку (спала, кубик) — всё равно в отношения."""
    ig = ignoring(ctx, ctx.cfg.owner_id)
    if ig:
        _log_owner(ctx, ig)


@hook("signals", order=8)
def grudge_signal(ctx):
    """v2: владелец игнорит персону в личке, а в группе пишет — факт."""
    ig = episode(ctx)
    if not ig:
        return None
    # в «сказать» — только правило (структурно, через report), дословного текста лички нет нигде
    ctx.report.setdefault("say_facts", []).append("Do not retell the private chat to the others in the group.")
    return (f"{ctx.cfg.who(ig['uid'])} has not answered you in private since {S.hm(S.his_tz(ctx), ig['ep'])}, "
            "but writes here")
