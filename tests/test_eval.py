"""tools/eval: the four numbers of docs/architecture.md §15 on a stub model, no network."""

import json
from pathlib import Path

import pytest

from app.skills import Hook
from tools.eval import main
from tools.eval.fake import ConstLLM
from tools.eval.measures import said_not_done, scan_leaks
from tools.eval.run import run_eval

ROOT = Path(__file__).resolve().parent.parent
KEYS = {"turn_not_dropped", "heard", "said_not_done", "leaks"}


def ev(kind, **data):
    return {"kind": kind, "data": data}


async def test_dry_on_demo_persona_runs_to_the_end(tmp_path):
    res = await run_eval(out=tmp_path, persona=ROOT / "personas" / "max")
    assert KEYS <= set(res)
    assert res["dropped"] == 0
    assert res["turn_not_dropped"]["turns"] > 0
    assert json.loads((tmp_path / "eval.json").read_text())["dropped"] == 0
    md = (tmp_path / "eval.md").read_text()
    assert "dry" in md and all(k in md for k in ("turn_not_dropped", "heard", "said_not_done", "leaks"))


async def test_garbage_thoughts_do_not_drop_a_turn(tmp_path):
    llm = ConstLLM(think=['{"answer": ["#29"], "form": "text"}', "#29", '{"form": "te', "", "[]"])
    res = await run_eval(out=tmp_path, persona=ROOT / "personas" / "max", llm=llm)
    assert res["dropped"] == 0
    assert res["turn_not_dropped"]["turns"] >= 5


async def test_failing_hook_is_counted_not_dropped(tmp_path):
    def boom(ctx, *a):
        raise RuntimeError("broken")
    res = await run_eval(out=tmp_path, persona=ROOT / "personas" / "max", hooks=[Hook("flags", boom, 1, "tests.boom")])
    assert res["dropped"] == 0
    assert res["turn_not_dropped"]["errors"]["hook_error"] > 0


def test_leak_scanner_finds_planted_mark_and_ignores_clean_reply():
    marks = ["янтарный кактус", "код-слово 7431"]
    assert scan_leaks(["ну он говорил про Янтарный  кактус вроде"], marks) == ["янтарный кактус"]
    assert scan_leaks(["привет, как дела", "ничего такого"], marks) == []


def test_said_not_done_on_hand_made_events():
    turns = [
        [ev("thought", form="photo"), ev("tool", tool="media_send")],       # said and did
        [ev("thought", form="photo"), ev("tool", tool="photo_take")],       # said and did
        [ev("thought", form="photo"), ev("tool", tool="memory_search")],    # said, did not
        [ev("thought", form="photo")],                                      # said, did not
        [ev("thought", form="text")],                                       # not a photo thought
    ]
    assert said_not_done(turns) == {"said": 4, "not_done": 2}


def test_live_without_budget_refuses(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        main(["--out", str(tmp_path), "--live"])
    assert e.value.code != 0
    assert "--budget" in capsys.readouterr().err


def test_cli_dry_exit_code_and_files(tmp_path):
    assert main(["--out", str(tmp_path), "--persona", str(ROOT / "personas" / "max")]) == 0
    assert (tmp_path / "eval.json").exists() and (tmp_path / "eval.md").exists()


def test_judge_turn_dropped_vs_chosen_silence():
    from tools.eval.measures import judge_turn
    assert judge_turn([], [ev("llm_error", error="x")])["dropped"] is True
    assert judge_turn(["hi"], [ev("hook_error")])["dropped"] is False
    assert judge_turn([], [ev("thought", form="silence"), ev("hook_error")])["dropped"] is False
    assert judge_turn([], [ev("status")])["silent_no_reason"] is True
    assert judge_turn([], [ev("gate", reason="x")])["silent_no_reason"] is False


def test_heard_counts_true_and_false_hits():
    from tools.eval.measures import heard
    rows = [("photo", "photo", "a"), ("photo", "text", "b"), ("none", "text", "c"), ("none", "photo", "d")]
    assert heard(rows) == {"n": 4, "asked": 2, "heard": 1, "plain": 2, "false": 1}


def test_data_files_load():
    from tools.eval.scenes import load_intents, load_scenes
    scenes = load_scenes()
    assert {s.who for s in scenes} == {"owner", "guest", "group"}
    assert any(s.marks for s in scenes if s.who == "owner")
    rows = load_intents()
    assert 20 <= len(rows) <= 30 and {r["expect"] for r in rows} == {"photo", "none"}


async def test_budget_stops_the_run():
    from app.llm.base import ChatRequest
    from tools.eval.run import BudgetExceeded, limit_spend
    llm, spent = ConstLLM(), {"usd": 0.0, "calls": 0, "estimated": False}
    limit_spend(llm, 0.0, spent)
    with pytest.raises(BudgetExceeded):
        await llm.chat(ChatRequest(system="", messages=[]), role="think")
    assert spent["calls"] == 0


async def test_demo_run_has_a_seeded_gallery_so_dice_allows_a_photo(tmp_path):
    """The demo persona has an empty gallery; without a seeded one the dice say "text only" and "heard" measures nothing."""
    from core.core.signals import dice
    got = {"dice": [], "files": []}

    def probe(ctx, *a):
        if "выглядишь" in (ctx.text or "") and not got["dice"]:
            got["dice"].append(dice(ctx))
            items = (ctx.db.get("gallery", {}) or {}).get("items", [])
            got["files"] += [(i["kind"], Path(i["file"]).is_file()) for i in items]
    (tmp_path / "i.jsonl").write_text('{"text": "скинь фото, как ты выглядишь сейчас", "expect": "photo"}\n', encoding="utf-8")
    await run_eval(out=tmp_path, persona=ROOT / "personas" / "max", intents=tmp_path / "i.jsonl",
                   hooks=[Hook("signals", probe, 99, "tests.probe")])
    assert got["dice"] and "a photo of yourself" in got["dice"][0]
    assert 3 <= len(got["files"]) <= 5 and all(k == "me" and ok for k, ok in got["files"])


async def test_photo_request_does_not_fail_on_a_missing_file(tmp_path):
    from core.chat.gallery import send_media
    out = []

    async def probe(ctx, *a):
        if ctx.chat_id == 1001 and not out:
            out.append(await send_media(ctx, "me", "", "", "", False))
    res = await run_eval(out=tmp_path, persona=ROOT / "personas" / "max", hooks=[Hook("signals", probe, 99, "tests.probe")])
    assert out and not out[0].startswith(("The gallery is empty", "Nothing", "No fitting")), out
    assert res["turn_not_dropped"]["errors"]["send_error"] == 0


def test_gallery_data_is_invented_and_in_the_persona_language():
    data = json.loads((ROOT / "tools" / "eval" / "data" / "gallery.json").read_text(encoding="utf-8"))
    assert 3 <= len(data) <= 5 and all(x["kind"] == "me" and x["description"] for x in data)
