"""NO_REPLY never reaches the chat as text, whatever wraps it in the model's answer.

The answer is silent or not by the bubble that would really go out — after reply tags and quotes are stripped —
not by the raw text: the raw "[[reply_to:N]] NO_REPLY" is not a silence line, but its bubble is a bare "NO_REPLY".
"""
from __future__ import annotations

import pytest

from app.llm.base import ChatResult, ToolCall
from app.text import Bubble, split_bubbles
from tests.test_engine import OWNER, make, msg


@pytest.mark.parametrize("text", [
    "[[reply_to:123]] NO_REPLY",        # the live case: a reply tag on the same line as the service word
    "[[reply_to_current]] NO_REPLY",
    "<reply_to:123> NO_REPLY",          # another tag form the parser accepts
    "[reply_to:123] NO_REPLY",
    "[[reply_to:123]]   no_reply  ",    # other case, extra spaces
    "«NO_REPLY»",                       # in quotes
    "\"NO_REPLY\"",
    "[[reply_to:123]] «NO_REPLY»",
])
def test_a_bubble_that_is_only_the_service_word_is_not_sent(text):
    assert split_bubbles(text) == []


@pytest.mark.parametrize("text, kept", [
    ("ладно\n[[reply_to:5]] NO_REPLY", ["ладно"]),               # in the middle of a multi-line answer
    ("[[reply_to:5]] NO_REPLY\nладно", ["ладно"]),
    ("ладно / NO_REPLY", ["ладно"]),                              # « / » splits it into its own bubble
    ("ладно\n\n<reply_to:5> NO_REPLY\n\nпока", ["ладно", "пока"]),
])
def test_the_service_word_is_dropped_and_the_rest_stays(text, kept):
    assert [b.text for b in split_bubbles(text)] == kept


def test_words_around_the_service_word_are_not_touched():
    """Only a bubble that is the service word as a whole goes; a sentence that mentions it is a sentence."""
    assert split_bubbles("[[reply_to:7]] это не NO_REPLY") == [Bubble("это не NO_REPLY", 7)]


def test_the_other_silence_words_follow_the_same_rule():
    """`is_silent` also knows NOREPLY and «молчу»/«[молчу]»: as a whole answer they were already silence; now a bubble
    made only of one of them is dropped inside a longer answer too, and a sentence with the word is kept."""
    assert [b.text for b in split_bubbles("ладно\n[молчу]")] == ["ладно"]
    assert [b.text for b in split_bubbles("ладно\nNOREPLY")] == ["ладно"]
    assert [b.text for b in split_bubbles("молчу как рыба")] == ["молчу как рыба"]


async def test_after_a_tool_the_tagged_silence_sends_nothing(tmp_path):
    """The live turn: a tool went out (a sticker or a reaction), then the model answered "[[reply_to:N]] NO_REPLY"."""
    eng, ch = make(tmp_path, [ChatResult("", [ToolCall("c", "secret", {})], "x:y"),
                              ChatResult("[[reply_to:1]] NO_REPLY", [], "x:y")])
    assert await eng.reply([msg(OWNER, "ок")]) == []
    assert ch.sent == []
    assert [r["text"] for r in eng.db.recent_messages(OWNER, 5) if r["direction"] == "out"] == []
