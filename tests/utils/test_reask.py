"""The one rule for a model answer that code has to read: ask, read, and when
it cannot be read ask again saying why — a bounded number of times, every
unreadable answer reported."""
import asyncio

import pytest

from durin.utils.reask import (
    READ_ATTEMPTS,
    UnreadableError,
    aask_until_readable,
    ask_until_readable,
)


def _parse(raw: str) -> int:
    if not raw.isdigit():
        raise ValueError(f"not a number: {raw!r}")
    return int(raw)


def test_a_readable_answer_is_returned_without_asking_again():
    asked = []

    def ask(error):
        asked.append(error)
        return "7", "stop"

    assert ask_until_readable(ask, _parse, unreadable=ValueError) == 7
    assert asked == [None]


def test_an_unreadable_answer_is_asked_for_again_with_what_was_wrong():
    answers = ["seven", "7"]
    asked, reported = [], []

    def ask(error):
        asked.append(error)
        return answers[len(asked) - 1], "stop"

    out = ask_until_readable(
        ask, _parse, unreadable=ValueError,
        on_unreadable=lambda raw, finish, error, attempt: reported.append((raw, finish, str(error), attempt)))
    assert out == 7
    assert asked[0] is None and "not a number: 'seven'" in str(asked[1])
    assert reported == [("seven", "stop", "not a number: 'seven'", 1)]


def test_it_gives_up_after_the_attempts_and_says_how_many_and_why():
    asked, reported = [], []

    def ask(error):
        asked.append(error)
        return "nope", None

    with pytest.raises(UnreadableError) as caught:
        ask_until_readable(ask, _parse, unreadable=ValueError,
                           on_unreadable=lambda *a: reported.append(a))
    assert len(asked) == READ_ATTEMPTS == 3
    assert caught.value.attempts == 3
    assert isinstance(caught.value.error, ValueError)
    assert len(reported) == 3, "the last unreadable answer is reported too"


def test_a_failure_to_ask_is_not_an_unreadable_answer():
    """Only what the reader refuses is retried: a provider that fails already
    ran its own retries, and asking again would multiply an outage."""
    asked = []

    def ask(error):
        asked.append(error)
        raise ValueError("provider down")

    with pytest.raises(ValueError, match="provider down"):
        ask_until_readable(ask, _parse, unreadable=ValueError)
    assert len(asked) == 1


def test_a_reporter_that_fails_never_costs_the_answer():
    answers = iter(["x", "3"])

    def boom(*a):
        raise RuntimeError("telemetry down")

    assert ask_until_readable(lambda e: (next(answers), None), _parse,
                              unreadable=ValueError, on_unreadable=boom) == 3


def test_the_async_form_follows_the_same_rule():
    answers = ["x", "y", "5"]
    asked, reported = [], []

    async def ask(error):
        asked.append(error)
        return answers[len(asked) - 1], None

    out = asyncio.run(aask_until_readable(
        ask, _parse, unreadable=ValueError, on_unreadable=lambda *a: reported.append(a)))
    assert out == 5 and len(asked) == 3 and len(reported) == 2

    async def never(error):
        return "x", None

    with pytest.raises(UnreadableError) as caught:
        asyncio.run(aask_until_readable(never, _parse, unreadable=ValueError, attempts=2))
    assert caught.value.attempts == 2
