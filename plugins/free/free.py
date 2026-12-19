"""Освободить персону из пульта: занята по плану или спит, а поговорить надо сейчас."""
import time

from app.sdk import button as B, hook, state as S, thoughts


@hook("menu")
def menu_button(ctx):
    """Пульт (по-английски): «😴 Asleep until 06:05 · wake up» / «💼 Busy until 14:00 · free now»."""
    tz = S.his_tz(ctx)
    if S.asleep(ctx.db):
        return [B(f"😴 Asleep until {S.hm(tz, S.sleep_state(ctx.db).get('wakeAt'))} · wake up", "free:now", "success")]
    if S.busy(ctx.db):
        return [B(f"💼 Busy until {S.hm(tz, S.busy_state(ctx.db)['until'])} · free now", "free:now", "success")]
    return None


@hook("panel")
def on_press(ctx, data: str):
    if data != "free:now":
        return None
    was = S.free_now(ctx.db)
    if S.asleep(ctx.db):
        st = S.sleep_state(ctx.db)
        ctx.db.set("sleep", {**st, "asleep": False, "wakeAt": time.time(), "greeted": True})
    thoughts.decision(ctx, "free", "free", "владелец освободил персону из пульта")
    text = ("🔓 <b>Free now</b> — replies as usual until the end of this plan block; then the plan goes on."
            if was else "☀️ <b>Woken up</b> — replies as usual.")
    return (text, [[B("‹ Menu", "main")]]), "🔓 done"
