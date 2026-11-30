"""Ask a model for an answer code has to read, and ask again when it cannot.

A model's answer is a request honoured most of the time, never a guarantee: a
block goes missing, a field is left out, whatever format is asked for. So every
caller that reads a model answer needs the same rule — ask, read, and when the
reading fails ask again saying what was wrong, a bounded number of times, with
every unreadable answer reported. Callers that each wrote that loop themselves
drifted apart, and one path that never asked again sent decided work to a
person. This is the one place the rule lives.

The caller supplies ``ask(error)`` — ``error`` is None on the first call and
the reader's last refusal after that, so the caller words its own correction —
returning ``(raw, finish_reason)``, and ``parse(raw)``, which raises
``unreadable`` when it cannot read the answer. Only ``parse`` is retried: an
``ask`` that raises has already been through the provider's own retries.
"""
from __future__ import annotations

from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")

# How many answers are read before giving up, the first one included.
READ_ATTEMPTS = 3

Answer = tuple[str, "str | None"]
# (raw answer, provider finish reason, the reader's refusal, attempt number from 1)
OnUnreadable = Callable[[str, "str | None", Exception, int], None]


class UnreadableError(Exception):
    """No answer could be read. ``error`` is the reader's last refusal and
    ``attempts`` how many answers were read."""

    def __init__(self, error: Exception, attempts: int) -> None:
        super().__init__(f"no readable answer after {attempts} attempt(s): {error}")
        self.error = error
        self.attempts = attempts


def _refused(raw: str, finish: str | None, error: Exception, attempt: int,
             on_unreadable: OnUnreadable | None) -> None:
    if on_unreadable is None:
        return
    try:
        on_unreadable(raw, finish, error, attempt)
    except Exception:  # noqa: BLE001 — reporting must never cost the answer
        pass


def ask_until_readable(
    ask: Callable[[Exception | None], Answer],
    parse: Callable[[str], T],
    *,
    unreadable: type[Exception] | tuple[type[Exception], ...],
    attempts: int = READ_ATTEMPTS,
    on_unreadable: OnUnreadable | None = None,
) -> T:
    """The parsed answer, or :class:`UnreadableError` after ``attempts`` answers."""
    error: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        raw, finish = ask(error)
        try:
            return parse(raw)
        except unreadable as exc:
            error = exc
            _refused(raw, finish, exc, attempt, on_unreadable)
    assert error is not None
    raise UnreadableError(error, max(1, attempts))


async def aask_until_readable(
    ask: Callable[[Exception | None], Awaitable[Answer]],
    parse: Callable[[str], T],
    *,
    unreadable: type[Exception] | tuple[type[Exception], ...],
    attempts: int = READ_ATTEMPTS,
    on_unreadable: OnUnreadable | None = None,
) -> T:
    """:func:`ask_until_readable` for an ``ask`` that is awaited."""
    error: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        raw, finish = await ask(error)
        try:
            return parse(raw)
        except unreadable as exc:
            error = exc
            _refused(raw, finish, exc, attempt, on_unreadable)
    assert error is not None
    raise UnreadableError(error, max(1, attempts))
