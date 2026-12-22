"""tools/eval: the four numbers of docs/architecture.md §15 on a stub model, no network."""

import json
import os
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
        [ev("thought", form="photo"), ev("media_sent", media="photo", id="c1")],   # said and a file went out
        [ev("thought", form="photo"), ev("tool", tool="media_send")],              # said, only a tool call
        [ev("thought", form="photo")],                                             # said, did not
        [ev("thought", form="text")],                                              # not a photo thought
    ]
    assert said_not_done(turns) == {"said": 3, "not_done": 2}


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
    assert judge_turn([], [ev("silent", why="thought_silence"), ev("hook_error")])["dropped"] is False
    assert judge_turn([], [ev("status")])["silent_no_reason"] is True
    assert judge_turn([], [ev("silent", why="gate")])["silent_no_reason"] is False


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


# ---------------------------------------------------------------- the spend guard (spec 1) and the run's own failures

PRICES4 = {"in": 3.0, "out": 15.0, "cached": 0.3, "cache_write": 3.75}     # USD per 1M tokens


def http_err(status=None, cause=None):
    """What `raise_llm(...) from e` gives: an LLMError whose __cause__ is the SDK's exception (with .status_code)."""
    from app.llm.base import LLMError
    c = cause or Exception("boom")
    if status is not None:
        c.status_code = status
    e = LLMError("provider failed")
    e.__cause__ = c
    return e


def make_stub(kind, name, steps, retries=0):
    """A provider of the real class (the guard tells the kinds by class) with a scripted `chat`.

    A step is a usage dict, an exception, or ("text", usage); a callable `steps(n)` gives the step of call number n.
    """
    from app.llm.anthropic_native import AnthropicProvider
    from app.llm.base import ChatResult
    from app.llm.openai_compat import OpenAICompatProvider
    base = AnthropicProvider if kind == "anthropic" else OpenAICompatProvider

    class Stub(base):
        def __init__(self):
            self.name, self.cfg, self.supports_tools, self.n = name, {"eval_retries": retries}, True, 0

        async def chat(self, model, req):
            self.n += 1
            st = steps(self.n) if callable(steps) else steps[min(self.n, len(steps)) - 1]
            if isinstance(st, Exception):
                raise st
            text, usage = st if isinstance(st, tuple) else ("ok", st)
            return ChatResult(text, [], f"{name}:{model}", usage)
    return Stub()


def stub_llm(chain, **providers):
    from app.llm.router import LLM
    llm = LLM({}, {"chat": chain[0], "think": chain[0], "fallback": chain[1:]})
    llm._providers.update(providers)
    return llm


def req():
    from app.llm.base import ChatRequest
    return ChatRequest(system="", messages=[])


async def test_mixed_chain_each_provider_call_is_seen_and_priced_by_kind():
    from tools.eval.run import SpendUnknown, limit_spend, new_spent
    def build():
        orp = make_stub("openai", "openrouter", [("", {"cost": 0.001}), http_err(500)])      # empty answer, then the redo fails
        ant = make_stub("anthropic", "anthropic", [{"input_tokens": 1000, "output_tokens": 200}])
        return stub_llm(["openrouter:m", "anthropic:m"], openrouter=orp, anthropic=ant)
    llm, spent = build(), new_spent()
    limit_spend(llm, 10.0, spent, {})
    r = await llm.chat(req())
    assert r.ref == "anthropic:m" and spent["calls"] == 3 and spent["stop"] == "no_cost"      # no prices: stop after it
    with pytest.raises(SpendUnknown):
        await llm.chat(req())
    llm, spent = build(), new_spent()
    limit_spend(llm, 10.0, spent, PRICES4)
    await llm.chat(req())
    assert spent["usd"] == pytest.approx(0.001 + 0.001 + 0.006) and spent["estimated"] and spent["unaccounted"] == 1
    assert spent["stop"] is None


async def test_anthropic_cost_counts_cache_read_cache_write_and_output():
    from tools.eval.run import limit_spend, new_spent
    use = {"input_tokens": 300, "cache_read_input_tokens": 20000, "cache_creation_input_tokens": 1500, "output_tokens": 800}
    llm, spent = stub_llm(["anthropic:m"], anthropic=make_stub("anthropic", "anthropic", [use])), new_spent()
    limit_spend(llm, 10.0, spent, PRICES4)
    await llm.chat(req())
    assert spent["usd"] == pytest.approx(0.024525) and spent["estimated"] and spent["stop"] is None
    llm, spent = stub_llm(["anthropic:m"], anthropic=make_stub("anthropic", "anthropic", [use])), new_spent()
    limit_spend(llm, 10.0, spent, {**PRICES4, "cache_write": None})          # a cache write with no price: unknown
    await llm.chat(req())
    assert spent["stop"] == "no_cost" and spent["usd"] == 0
    none = {"input_tokens": 300, "cache_read_input_tokens": None, "cache_creation_input_tokens": None, "output_tokens": 800}
    llm, spent = stub_llm(["anthropic:m"], anthropic=make_stub("anthropic", "anthropic", [none])), new_spent()
    limit_spend(llm, 10.0, spent, {"in": 3.0, "out": 15.0})                  # None is zero, and needs no cache price
    await llm.chat(req())
    assert spent["usd"] == pytest.approx(0.0129) and spent["stop"] is None


async def test_openai_cost_splits_cached_tokens_and_cost_wins():
    from tools.eval.run import limit_spend, new_spent
    prices = {"in": 1.0, "out": 4.0, "cached": 0.1}
    use = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000, "prompt_tokens_details": {"cached_tokens": 500_000}}
    def one(usage):
        llm, spent = stub_llm(["openai:m"], openai=make_stub("openai", "openai", [usage])), new_spent()
        limit_spend(llm, 100.0, spent, prices)
        return llm, spent
    llm, spent = one(use)
    await llm.chat(req())
    assert spent["usd"] == pytest.approx(4.55) and spent["estimated"]
    llm, spent = one({**use, "prompt_tokens_details": {"cached_tokens": 2_000_000}})      # cached > prompt: cached = prompt
    await llm.chat(req())
    assert spent["usd"] == pytest.approx(0.1 + 4.0)
    llm, spent = one({**use, "cost": 0.0123})
    await llm.chat(req())
    assert spent["usd"] == 0.0123 and not spent["estimated"]
    llm, spent = one({**use, "cost": 0})
    await llm.chat(req())
    assert spent["usd"] == 0 and spent["stop"] is None
    llm, spent = one(use)
    limit_spend(llm, 100.0, spent, {})                                     # already guarded: still the same single guard
    assert spent["stop"] is None


async def test_no_price_for_a_token_kind_stops_after_that_call():
    from tools.eval.run import SpendUnknown, limit_spend, new_spent
    llm = stub_llm(["openai:m"], openai=make_stub("openai", "openai", [{"prompt_tokens": 10, "completion_tokens": 5}]))
    spent = new_spent()
    limit_spend(llm, 10.0, spent, {})
    await llm.chat(req())
    assert spent["stop"] == "no_cost" and spent["calls"] == 1
    with pytest.raises(SpendUnknown):
        await llm.chat(req())
    assert spent["calls"] == 1


async def test_empty_usage_is_not_taken_taken_estimated_and_counted_until_the_threshold():
    from tools.eval.run import SpendUnknown, limit_spend, new_spent
    known = {"prompt_tokens": 1000, "completion_tokens": 500}
    def run(bad_calls):
        prov = make_stub("openai", "openai", lambda n: {} if n in bad_calls else known)
        llm, spent = stub_llm(["openai:m"], openai=prov), new_spent()
        limit_spend(llm, 100.0, spent, {"in": 1.0, "out": 4.0, "cached": 0.1})
        return llm, spent
    llm, spent = run({2})
    for _ in range(3):
        await llm.chat(req())                                     # the run goes on
    assert spent["unaccounted"] == 1 and spent["estimated"] and spent["stop"] is None
    assert spent["usd"] == pytest.approx(3 * (1000 + 2000) / 1e6)  # the missing one costs as the dearest known call
    llm, spent = run({1})
    await llm.chat(req())                                         # no known call yet: 1000 in + 500 out at the prices
    assert spent["usd"] == pytest.approx(3000 / 1e6)
    llm, spent = run({3, 4, 6, 7})                                # 4 of 10 over max(3, 5 %)
    with pytest.raises(SpendUnknown) as e:
        for _ in range(10):
            await llm.chat(req())
    assert spent["stop"] == "unaccounted" and spent["calls"] == 7 and e.value.reason == "unaccounted"


async def test_rejected_4xx_costs_nothing_and_the_fallback_answers():
    from tools.eval.run import limit_spend, new_spent
    prices = {"in": 1.0, "out": 4.0, "cached": 0.1}
    bad = make_stub("openai", "openrouter", [http_err(429)])
    ok = make_stub("openai", "deepseek", [{"prompt_tokens": 1_000_000, "completion_tokens": 0}])
    llm, spent = stub_llm(["openrouter:m", "deepseek:m"], openrouter=bad, deepseek=ok), new_spent()
    limit_spend(llm, 100.0, spent, prices)
    r = await llm.chat(req())
    assert r.ref == "deepseek:m" and spent["rejected"] == 1 and spent["unaccounted"] == 0
    assert spent["usd"] == pytest.approx(1.0)


@pytest.mark.parametrize("err,field", [
    (http_err(400), "rejected"), (http_err(401), "rejected"), (http_err(403), "rejected"), (http_err(404), "rejected"),
    (http_err(413), "rejected"), (http_err(422), "rejected"), (http_err(429), "rejected"),
    (http_err(408), "unaccounted"), (http_err(402), "unaccounted"), (http_err(409), "unaccounted"),
    (http_err(500), "unaccounted"), (http_err(302), "unaccounted"), (http_err(None), "unaccounted"),
    (http_err(cause=TimeoutError("slow")), "unaccounted"),
])
async def test_status_decides_between_nothing_spent_and_not_taken(err, field):
    from tools.eval.run import limit_spend, new_spent
    ok = {"prompt_tokens": 10, "completion_tokens": 10}
    llm = stub_llm(["openai:m"], openai=make_stub("openai", "openai", lambda n: ok if n == 1 else err))
    spent = new_spent()
    limit_spend(llm, 100.0, spent, {"in": 1.0, "out": 1.0, "cached": 1.0})
    await llm.chat(req())
    from app.llm.base import LLMError
    with pytest.raises(LLMError):
        await llm.chat(req())
    assert spent[field] == 1 and spent["calls"] == 2 and spent["rejected" if field == "unaccounted" else "unaccounted"] == 0


async def test_any_exception_from_a_provider_is_counted_and_passed_on():
    from tools.eval.run import limit_spend, new_spent
    llm = stub_llm(["openai:m"], openai=make_stub("openai", "openai", [{"cost": 0.01}, RuntimeError("odd")]))
    spent = new_spent()
    limit_spend(llm, 100.0, spent, {})
    await llm.chat(req())
    with pytest.raises(RuntimeError):
        await llm.chat(req())
    assert spent["unaccounted"] == 1 and spent["usd"] == pytest.approx(0.02)


async def test_redo_without_reasoning_counts_both_calls_of_one_provider():
    from tools.eval.run import limit_spend, new_spent
    prov = make_stub("openai", "openrouter", [("", {"cost": 0.003}), ("hello", {"cost": 0.005})])
    llm, spent = stub_llm(["openrouter:m"], openrouter=prov), new_spent()
    limit_spend(llm, 100.0, spent, {})
    r = await llm.chat(req())
    assert r.text == "hello" and prov.n == 2 and spent["calls"] == 2 and spent["usd"] == pytest.approx(0.008)


async def test_two_chats_in_a_row_add_up_exactly_twice():
    from tools.eval.run import limit_spend, new_spent
    llm, spent = stub_llm(["openai:m"], openai=make_stub("openai", "openai", [{"cost": 0.004}])), new_spent()
    limit_spend(llm, 100.0, spent, {})
    limit_spend(llm, 100.0, spent, {})                           # a second call must not wrap the wrapper
    await llm.chat(req())
    await llm.chat(req())
    assert spent["calls"] == 2 and spent["usd"] == pytest.approx(0.008)
    assert llm.provider("openai").supports_tools is True


async def test_budget_stop_goes_through_the_providers_and_may_pass_by_one_call():
    from tools.eval.run import BudgetExceeded, limit_spend, new_spent
    prov = make_stub("openai", "openai", [{"cost": 0.004}])
    llm, spent = stub_llm(["openai:m"], openai=prov), new_spent()
    limit_spend(llm, 0.010, spent, {})
    await llm.chat(req())
    await llm.chat(req())                                         # 0.004 + 0.004 <= 0.010
    with pytest.raises(BudgetExceeded):
        await llm.chat(req())                                     # 0.008 + 0.004 > 0.010
    assert prov.n == 2 and spent["usd"] == pytest.approx(0.008)
    llm, spent = stub_llm(["openai:m"], openai=make_stub("openai", "openai", [{"cost": 0.004}])), new_spent()
    limit_spend(llm, 0.0, spent, {})
    with pytest.raises(BudgetExceeded):
        await llm.chat(req())
    assert spent["calls"] == 0


async def test_the_guard_repeats_a_failed_call_itself_and_counts_each_attempt():
    from tools.eval.run import limit_spend, new_spent
    prov = make_stub("openai", "openai", [http_err(500), {"cost": 0.01}], retries=1)
    llm, spent = stub_llm(["openai:m"], openai=prov), new_spent()
    limit_spend(llm, 100.0, spent, {"in": 1.0, "out": 1.0})      # a failed first attempt is paid by the prices
    r = await llm.chat(req())
    assert r.text == "ok" and prov.n == 2 and spent["calls"] == 2 and spent["unaccounted"] == 1


def test_run_config_turns_sdk_retries_off_and_keeps_the_count_for_the_guard(tmp_path, monkeypatch):
    from app.llm.router import LLM
    from tools.eval.run import make_config
    monkeypatch.setenv("YPEG_ENV", os.devnull)
    for k in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(k, "x")
    s = tmp_path / "s.json"
    s.write_text(json.dumps({"providers": {"mine": {"base_url": "http://x/v1", "api_key": "k", "retries": 3}},
                             "models": {"chat": "anthropic:m"}}), encoding="utf-8")
    cfg = make_config(tmp_path, ROOT / "personas" / "max", s)
    prov = cfg.get("providers")
    assert prov["mine"]["retries"] == 0 and prov["mine"]["eval_retries"] == 3
    assert prov["openrouter"]["retries"] == 0 and prov["openrouter"]["eval_retries"] == 1
    assert "nonexistent" not in prov
    llm = LLM(prov, cfg.get("models"))
    assert llm.provider("anthropic").client.max_retries == 0
    assert llm.provider("openrouter").client.max_retries == 0
    assert llm.provider("mine").client.max_retries == 0


def test_live_config_drops_voice_and_the_thoughts_chat(tmp_path, monkeypatch):
    from tools.eval.run import make_config
    monkeypatch.setenv("YPEG_ENV", os.devnull)
    s = tmp_path / "s.json"
    s.write_text(json.dumps({"voice": {"ttsUrl": "http://tts.example"}, "debug": {"thoughtsChat": 555, "thinkInputDays": 3}}),
                 encoding="utf-8")
    cfg = make_config(tmp_path, ROOT / "personas" / "max", s, live=True)
    assert not cfg.get("voice.ttsUrl") and cfg.get("debug.thoughtsChat") is None and cfg.get("debug.thinkInputDays") == 3


def test_negative_price_is_refused_by_argparse(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        main(["--out", str(tmp_path), "--live", "--budget", "1", "--price-in", "-1"])
    assert e.value.code == 2 and "cannot be negative" in capsys.readouterr().err


def test_exit_code_precedence():
    from tools.eval.run import exit_code
    base = {"dropped": 0, "stopped": None, "heard": {"heard_dropped": 0}}
    assert exit_code(base) == 0
    assert exit_code({**base, "stopped": "budget"}) == 0
    assert exit_code({**base, "dropped": 2}) == 1
    assert exit_code({**base, "heard": {"heard_dropped": 1}}) == 1
    assert exit_code({**base, "dropped": 2, "stopped": "dropped"}) == 3
    for why in ("no_cost", "unaccounted", "rejected"):
        assert exit_code({**base, "dropped": 2, "stopped": why}) == 5


async def test_a_stop_in_the_middle_keeps_the_numbers_and_gives_code_5(tmp_path):
    from tools.eval.run import exit_code, run_eval
    prov = make_stub("openai", "openrouter", lambda n: {"cost": 0.0001} if n <= 8 else http_err(502))
    llm = stub_llm(["openrouter:m"], openrouter=prov)
    res = await run_eval(out=tmp_path, persona=ROOT / "personas" / "max", live=True, budget=100.0, rep=1, llm=llm)
    assert res["stopped"] == "unaccounted" and exit_code(res) == 5
    assert res["reps"] == 1 and len(res["per_rep"]) == 1 and res["spend"]["unaccounted"] == 4
    assert res["spend"]["calls"] == 12 and res["heard"]["n"] > 0 and res["spend"]["usd"] > 0
    assert json.loads((tmp_path / "eval.json").read_text())["stopped"] == "unaccounted"


async def test_stop_after_the_last_call_still_counts(tmp_path, monkeypatch):
    import tools.eval.run as run
    llm = stub_llm(["openrouter:m"], openrouter=make_stub("openai", "openrouter", [{"prompt_tokens": 5, "completion_tokens": 5}]))

    async def one_call(eng, rows, got=None):
        await eng.llm.chat(req())
        return {"n": 0, "asked": 0, "heard": 0, "plain": 0, "false": 0, "heard_dropped": 0}
    monkeypatch.setattr(run, "run_intents", one_call)
    monkeypatch.setattr(run, "load_scenes", lambda: [])
    res = await run.run_eval(out=tmp_path, persona=ROOT / "personas" / "max", live=True, budget=100.0, llm=llm)
    assert res["stopped"] == "no_cost" and res["reps"] == 1 and res["spend"]["calls"] == 1
    assert run.exit_code(res) == 5
    assert json.loads((tmp_path / "eval.json").read_text())["stopped"] == "no_cost"


# ---------------------------------------------------------------- photogen (8.1c) and the run's own crashes (8.2)

def persona_with(tmp_path, recommended):
    import shutil
    d = tmp_path / "p" / "max"
    shutil.copytree(ROOT / "personas" / "max", d)
    f = d / "persona.json"
    raw = json.loads(f.read_text(encoding="utf-8"))
    raw["plugins"] = {"recommended": recommended}
    f.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return d


def photogen_run(tmp_path, monkeypatch, settings, recommended, extra=()):
    """main(--live ...) with a stand-in for the run: tells the exit code and whether the run was reached."""
    import tools.eval.run as run
    monkeypatch.setenv("YPEG_ENV", os.devnull)
    called = []

    async def fake(out, *a, **k):
        called.append(1)
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "eval.md").write_text("x", encoding="utf-8")
        return {"dropped": 0, "stopped": None, "heard": {"heard_dropped": 0}}
    monkeypatch.setattr(run, "run_eval", fake)
    s = tmp_path / "s.json"
    s.write_text(json.dumps(settings), encoding="utf-8")
    persona = persona_with(tmp_path, recommended)
    code = run.main(["--out", str(tmp_path / "o"), "--persona", str(persona), "--settings", str(s),
                     "--live", "--budget", "1", *extra])
    return code, bool(called)


@pytest.mark.parametrize("settings,recommended,expected", [
    ({}, ["photogen"], (4, False)),                                             # only recommended by the persona
    ({"plugins": {"enabled": ["photogen"]}}, [], (4, False)),
    ({"plugins": {"disabled": ["photogen"]}}, ["photogen"], (0, True)),         # switched off: the run starts
    ({}, [], (0, True)),
])
def test_live_with_photogen_on_is_refused_before_any_call(tmp_path, monkeypatch, settings, recommended, expected):
    assert photogen_run(tmp_path, monkeypatch, settings, recommended) == expected


def test_allow_photogen_lets_the_live_run_start(tmp_path, monkeypatch):
    assert photogen_run(tmp_path, monkeypatch, {}, ["photogen"], ["--allow-photogen"]) == (0, True)


def crash_replies(monkeypatch, which):
    """Engine.reply raises RuntimeError on the calls numbered in `which` (None: on every call)."""
    from app.engine import Engine
    inner, box = Engine.reply, {"n": 0}

    async def reply(self, msgs, *a, **k):
        box["n"] += 1
        if which is None or box["n"] in which:
            raise RuntimeError("crash")
        return await inner(self, msgs, *a, **k)
    monkeypatch.setattr(Engine, "reply", reply)


async def test_a_crashing_turn_is_dropped_and_the_run_goes_on(tmp_path, monkeypatch):
    from tools.eval.run import exit_code, run_eval
    crash_replies(monkeypatch, {3, 6, 9, 12})
    res = await run_eval(out=tmp_path, persona=ROOT / "personas" / "max", max_dropped=1.0)
    t = res["turn_not_dropped"]
    assert t["dropped"] == 4 and t["turns"] > 12 and res["stopped"] is None and exit_code(res) == 1
    assert json.loads((tmp_path / "eval.json").read_text())["dropped"] == 4


async def test_crash_event_has_the_class_and_no_text(tmp_path, monkeypatch):
    import tools.eval.run as run
    crash_replies(monkeypatch, {1})
    seen = []
    orig = run.events_after

    def spy(db, last):
        out = orig(db, last)
        seen.extend(e for e in out if e["kind"] == "turn_crash")
        return out
    monkeypatch.setattr(run, "events_after", spy)
    await run.run_eval(out=tmp_path, persona=ROOT / "personas" / "max", max_dropped=1.0)
    assert seen and seen[0]["data"] == {"error": "RuntimeError"}


async def test_too_many_dropped_stops_the_run_with_real_numbers(tmp_path, monkeypatch):
    from tools.eval.run import exit_code, run_eval
    crash_replies(monkeypatch, None)
    res = await run_eval(out=tmp_path, persona=ROOT / "personas" / "max")
    assert res["stopped"] == "dropped" and exit_code(res) == 3 and res["reps"] == 1
    assert res["turn_not_dropped"]["turns"] == 10 and res["turn_not_dropped"]["dropped"] == 10
    on_disk = json.loads((tmp_path / "eval.json").read_text())
    assert on_disk["stopped"] == "dropped" and on_disk["turn_not_dropped"]["turns"] == 10


@pytest.mark.parametrize("which,stops", [({1, 2}, False), ({1, 2, 3}, True)])
async def test_default_threshold_is_a_share_of_the_first_ten_turns(tmp_path, monkeypatch, which, stops):
    from tools.eval.run import run_eval
    crash_replies(monkeypatch, which)
    res = await run_eval(out=tmp_path, persona=ROOT / "personas" / "max")
    assert (res["stopped"] == "dropped") is stops
    if not stops:
        assert res["turn_not_dropped"]["dropped"] == 2 and res["turn_not_dropped"]["turns"] > 10


async def test_a_crash_in_the_thought_step_is_heard_dropped(tmp_path, monkeypatch):
    from app import turn2
    from tools.eval.run import exit_code, run_eval
    inner, box = turn2.think, {"n": 0}

    async def think(eng, ctx, sig):
        box["n"] += 1
        if box["n"] == 2:
            raise ValueError("think broke")
        return await inner(eng, ctx, sig)
    inner_signals = turn2.signals

    async def signals(eng, ctx):
        if box["n"] == 4:
            box["n"] += 1
            raise ValueError("signals broke")
        return await inner_signals(eng, ctx)
    monkeypatch.setattr(turn2, "think", think)
    monkeypatch.setattr(turn2, "signals", signals)
    res = await run_eval(out=tmp_path, persona=ROOT / "personas" / "max", max_dropped=1.0)
    assert res["heard"]["heard_dropped"] == 2 and exit_code(res) == 1
    assert json.loads((tmp_path / "eval.json").read_text())["heard"]["heard_dropped"] == 2


def test_max_dropped_is_an_argument_and_code_3_comes_out_of_main(tmp_path, monkeypatch):
    crash_replies(monkeypatch, None)
    assert main(["--out", str(tmp_path), "--persona", str(ROOT / "personas" / "max")]) == 3
    assert main(["--out", str(tmp_path / "b"), "--persona", str(ROOT / "personas" / "max"), "--max-dropped", "1.0"]) == 1


async def test_budget_runs_out_in_the_middle_of_a_scene_and_the_partial_repeat_is_kept(tmp_path, monkeypatch):
    import tools.eval.run as run
    phase = {"scenes": False}
    orig = run.run_scenes

    async def scenes(*a, **k):
        phase["scenes"] = True
        return await orig(*a, **k)
    monkeypatch.setattr(run, "run_scenes", scenes)
    prov = make_stub("openai", "openrouter", lambda n: {"cost": 0.004 if phase["scenes"] else 0.0001})
    llm = stub_llm(["openrouter:m"], openrouter=prov)
    res = await run.run_eval(out=tmp_path, persona=ROOT / "personas" / "max", live=True, budget=0.05, llm=llm)
    assert res["stopped"] == "budget" and run.exit_code(res) == 0 and res["reps"] == 1
    assert res["heard"]["n"] > 0 and res["turn_not_dropped"]["turns"] > 0          # intents done, scenes cut in the middle
    assert res["spend"]["usd"] <= 0.05 and json.loads((tmp_path / "eval.json").read_text())["stopped"] == "budget"


async def test_a_stop_before_the_first_call_of_a_repeat_adds_no_empty_repeat(tmp_path, monkeypatch):
    import tools.eval.run as run

    async def one_call(eng, rows, st=None):
        await eng.llm.chat(req())
        return {"n": 0, "asked": 0, "heard": 0, "plain": 0, "false": 0, "heard_dropped": 0}
    monkeypatch.setattr(run, "run_intents", one_call)
    monkeypatch.setattr(run, "load_scenes", lambda: [])
    llm = stub_llm(["openrouter:m"], openrouter=make_stub("openai", "openrouter", [{"cost": 0.004}]))
    res = await run.run_eval(out=tmp_path, persona=ROOT / "personas" / "max", live=True, budget=0.005, rep=2, llm=llm)
    assert res["stopped"] == "budget" and res["reps"] == 1 and len(res["per_rep"]) == 1
