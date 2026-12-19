"""Самопроверка зрения: модель, которая не видит картинок, не выдумывает их содержимое."""
from app.channels.base import Media
from app.engine import Ctx
from app.llm.base import ChatResult, LLMError
from core.chat import vision
from tests.test_skills import OWNER, make, msg


def ctx_of(eng):
    return Ctx(eng, OWNER, "owner", OWNER)


def test_number_card_is_png():
    a, b = vision.number_card("4829"), vision.number_card("1111")
    assert a.startswith(b"\x89PNG\r\n\x1a\n") and a != b


async def test_selfcheck_ok_remembered(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, [ChatResult("The number is 4829.", [], "x:y")])
    monkeypatch.setattr(vision.random, "randint", lambda a, b: 4829)
    ctx = ctx_of(eng)
    await vision.vision_selfcheck(ctx)
    req = eng.llm.reqs[0]
    assert any(p.get("type") == "image_url" for p in req.messages[0]["content"])
    assert eng.db.get("vision:check")["ok"] is True and not vision.blind(ctx)
    await vision.vision_selfcheck(ctx)                            # те же модели — второй раз не спрашивает
    assert len(eng.llm.reqs) == 1


async def test_selfcheck_blind_stops_describing(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, [ChatResult("I can see a cat on a sofa.", [], "x:y")])
    monkeypatch.setattr(vision.random, "randint", lambda a, b: 4829)
    ctx = ctx_of(eng)
    await vision.vision_selfcheck(ctx)
    assert vision.blind(ctx)
    assert vision.vision_status(ctx)[0] == "👁 vision"
    monkeypatch.setattr(vision, "frames", lambda path, kind: [(b"jpg", "image/jpeg")])
    f = tmp_path / "p.jpg"
    f.write_bytes(b"0")
    m = msg(OWNER, "", mid=3, media=[Media("photo", path=str(f))])
    await vision.see(ctx, m)
    assert "description" not in m.media[0].meta and len(eng.llm.reqs) == 1   # модель про фото не спрашивалась
    eng.llm.models_cfg["vision"] = "other:model"                  # сменили модель — старый вердикт не действует
    assert not vision.blind(ctx)


async def test_selfcheck_network_error_is_not_a_verdict(tmp_path):
    eng, _ = make(tmp_path)

    async def boom(req, role="chat", prefer=None):
        raise LLMError("timeout")
    eng.llm.chat = boom
    ctx = ctx_of(eng)
    await vision.vision_selfcheck(ctx)
    assert eng.db.get("vision:check") is None and not vision.blind(ctx)


async def test_selfcheck_model_without_images_is_blind(tmp_path):
    eng, _ = make(tmp_path)

    async def no_img(req, role="chat", prefer=None):
        raise LLMError("openrouter:x: Error code: 404 - No endpoints found that support image input")
    eng.llm.chat = no_img
    ctx = ctx_of(eng)
    await vision.vision_selfcheck(ctx)
    assert vision.blind(ctx)


async def test_selfcheck_off(tmp_path):
    eng, _ = make(tmp_path, extra={"vision": {"selfCheck": False}})
    await vision.vision_selfcheck(ctx_of(eng))
    assert eng.llm.reqs == [] and eng.db.get("vision:check") is None


def test_duration_from_ffmpeg_output(monkeypatch):
    class R:
        stderr = "Input #0, gif, from 'a.gif':\n  Duration: 00:01:03.20, start: 0.000000, bitrate: 1 kb/s\n"
    monkeypatch.setattr(vision.subprocess, "run", lambda *a, **k: R())
    assert vision.duration("a.gif") == 63.2
    R.stderr = "a.gif: Invalid data found"
    assert vision.duration("a.gif") == 0.0
