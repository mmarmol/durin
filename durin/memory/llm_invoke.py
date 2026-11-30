"""LLM invocation helpers for out-of-loop callers (memory dream, skill judge).

Every call resolves a full ``ModelPresetConfig`` via
:func:`durin.memory.model_resolve.resolve_aux_preset` — the purpose-specific
model when configured (``aux_models.memory`` / ``dream.model_override`` /
``skills.security.llm_judge.model``), otherwise the user's default preset
(provider + model + endpoint + key) — and runs the prompt through that provider.
No model name or endpoint is hardcoded.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

logger = logging.getLogger(__name__)

__all__ = [
    "DreamError",
    "LLMResponse",
    "LLMInvoke",
    "aux_llm_invoke",
    "aux_llm_invoke_astream",
    "default_llm_invoke",
    "emit_parse_failure",
    "judge_llm_invoke",
    "judge_llm_invoke_astream",
    "parse_failure_reporter",
]


class DreamError(Exception):
    """Raised when an LLM invocation can't proceed (missing key, bad output, IO)."""


def emit_parse_failure(stage: str, *, source: str | None = None, raw: str = "",
                       finish_reason: str | None = None, error: str | None = None) -> None:
    """Telemetry for an unparseable dream-pass LLM response.

    Carries the answer's length and both of its ends — a head alone cannot
    tell an answer cut at the output limit (its tail stops mid-value) from a
    malformed one — plus the provider's finish reason and the parser's error
    when the caller has them.

    Best-effort: telemetry must never break a dream pass. Callers keep
    their empty-result behavior; this only makes the failure visible.
    """
    try:
        from durin.agent.tools._telemetry import emit_tool_event
        data = {
            "stage": stage,
            "source": source,
            "raw_len": len(raw),
            "raw_head": raw[:200],
            "raw_tail": raw[-200:],
        }
        if finish_reason is not None:
            data["finish_reason"] = finish_reason
        if error:
            data["error"] = str(error)[:200]
        emit_tool_event("memory.dream.parse_failure", data)
    except Exception:  # pragma: no cover — never break the dream
        pass


def parse_failure_reporter(stage: str, source: str | None = None):
    """The ``on_unreadable`` callback for :mod:`durin.utils.reask`: each answer
    the reader refuses becomes one parse-failure event for ``stage``."""
    def report(raw: str, finish_reason: str | None, error: Exception, attempt: int) -> None:
        emit_parse_failure(stage, source=source, raw=raw, finish_reason=finish_reason,
                           error=str(error))
    return report


@dataclass
class LLMResponse:
    """Outcome of one LLM call: generated text + best-effort token accounting."""

    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # The provider's finish reason. ``"error"`` means the provider's own
    # retry policy gave up and ``text`` is its error message, not a model
    # answer — consumers that parse the text must not mistake it for one.
    finish_reason: str = "stop"

    @property
    def content(self) -> str:
        """The answer under the name the provider layer's response uses.

        Two response shapes cross the memory boundary: this one (``text``)
        and ``durin.providers.base.LLMResponse`` (``content``). A consumer
        written against either name reads the same string here, so a pass
        that takes ``.content`` off a dream reply no longer sees nothing —
        the mismatch that silenced the workflow-improve pass for months.
        """
        return self.text


class LLMInvoke(Protocol):
    """Any callable taking ``prompt`` + ``model`` → :class:`LLMResponse`."""

    def __call__(self, prompt: str, *, model: str) -> LLMResponse: ...


def _run_blocking(make_coro):
    """Run a coroutine to completion from SYNC code. Off-loop only.

    The invariant: no synchronous LLM invoke may run on the event loop thread.
    Blocking the loop to await an LLM round-trip freezes every session, subagent,
    and in-flight workflow that shares the single gateway loop. So when this is
    reached with a loop already running on THIS thread it RAISES — the on-loop
    caller must hop through ``asyncio.to_thread(...)`` (where this then sees no
    running loop and takes the ``asyncio.run`` branch) or use the async invoke
    path (``await``). Failing loud turns a silent gateway freeze into a clean,
    immediately-visible error that surfaces the offending caller in dev/tests.

    Off the loop (a worker thread / the CLI) it runs the coroutine on this
    thread's own loop. ``make_coro`` is a zero-arg factory so a coroutine is
    created only on the path that awaits it (no "never awaited" warning).
    """
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(make_coro())

    raise RuntimeError(
        "sync LLM invoke called on the event loop thread — this would freeze the "
        "gateway loop for the whole round-trip. Call it via asyncio.to_thread(...), "
        "or use the async invoke path."
    )


def _retry_mode(config) -> str:
    try:
        return config.agents.defaults.provider_retry_mode
    except Exception:  # noqa: BLE001 — config optional; default to standard
        return "standard"


def aux_llm_invoke(prompt, *, preset, config, temperature: float = 0.1) -> LLMResponse:
    """Provider-aware single-prompt completion for out-of-loop callers. Builds the
    provider from ``preset`` — the user's resolved provider / model / endpoint /
    key — and runs one user turn through the provider's own retry policy. No
    hardcoded model or endpoint. Loop-safe (see :func:`_run_blocking`)."""
    from durin.providers.factory import make_provider

    provider = make_provider(config, preset=preset)
    mode = _retry_mode(config)

    resp = _run_blocking(
        lambda: provider.chat_with_retry(
            messages=[{"role": "user", "content": prompt}],
            tools=None,
            model=preset.model,
            temperature=temperature,
            retry_mode=mode,
        )
    )
    usage = getattr(resp, "usage", None) or {}
    content = getattr(resp, "content", None)
    if content is None:
        logger.warning(
            "aux LLM (%s) returned no content (refusal or empty); treating as empty",
            preset.model,
        )
    return LLMResponse(
        text=content or "",
        prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
        completion_tokens=int(usage.get("completion_tokens", 0) or 0),
        finish_reason=str(getattr(resp, "finish_reason", "stop") or "stop"),
    )


async def aux_llm_invoke_astream(
    prompt,
    *,
    preset,
    config,
    temperature: float = 0.1,
    on_reasoning=None,
    on_content=None,
) -> str:
    """Streaming mirror of :func:`aux_llm_invoke`. Forwards reasoning deltas to
    ``on_reasoning`` and content deltas to ``on_content`` (each an async callable),
    returning the assembled answer text. Provider built from ``preset``; the stream
    open is retried per the provider's policy. No hardcoded model or endpoint."""
    from durin.providers.factory import make_provider

    provider = make_provider(config, preset=preset)
    resp = await provider.chat_stream_with_retry(
        messages=[{"role": "user", "content": prompt}],
        tools=None,
        model=preset.model,
        temperature=temperature,
        on_content_delta=on_content,
        on_thinking_delta=on_reasoning,
        retry_mode=_retry_mode(config),
    )
    return getattr(resp, "content", None) or ""


def _emit_invoke_failure(purpose: str, preset, exc: BaseException) -> None:
    """Telemetry for a failed purpose invoke. Most consumers are failure-open
    (a broken judge or dream model degrades silently), so the failure MUST
    leave a visible trace naming the (provider, model) that failed."""
    try:
        from durin.agent.tools._telemetry import emit_tool_event
        emit_tool_event("aux.invoke_failure", {
            "purpose": purpose,
            "provider": getattr(preset, "provider", None),
            "model": getattr(preset, "model", None),
            "error_head": str(exc)[:200],
        })
    except Exception:  # pragma: no cover — telemetry must never mask the real error
        pass


def _purpose_invoke(prompt, *, purpose: str, model=None, temperature: float = 0.1,
                    reasoning_effort: str | None = None) -> LLMResponse:
    """Resolve the ``purpose`` preset (specific-or-default, never hardcoded) and run
    ``prompt`` through it. A truthy ``model`` overrides only the model name on the
    resolved provider (legacy per-call override); a non-None ``reasoning_effort``
    overrides only the preset's thinking effort, the same way."""
    from durin.config.loader import load_config
    from durin.memory.model_resolve import resolve_aux_preset

    config = load_config()
    preset = resolve_aux_preset(config, purpose=purpose)
    if model:
        preset = preset.model_copy(update={"model": str(model)})
    if reasoning_effort is not None:
        preset = preset.model_copy(update={"reasoning_effort": reasoning_effort})
    try:
        return aux_llm_invoke(prompt, preset=preset, config=config, temperature=temperature)
    except Exception as exc:
        _emit_invoke_failure(purpose, preset, exc)
        raise


async def _purpose_astream(
    prompt, *, purpose: str, model=None, temperature: float = 0.1, on_reasoning=None, on_content=None
) -> str:
    from durin.config.loader import load_config
    from durin.memory.model_resolve import resolve_aux_preset

    config = load_config()
    preset = resolve_aux_preset(config, purpose=purpose)
    if model:
        preset = preset.model_copy(update={"model": str(model)})
    try:
        return await aux_llm_invoke_astream(
            prompt,
            preset=preset,
            config=config,
            temperature=temperature,
            on_reasoning=on_reasoning,
            on_content=on_content,
        )
    except Exception as exc:
        _emit_invoke_failure(purpose, preset, exc)
        raise


def default_llm_invoke(prompt: str, *, model: str | None = None, temperature: float = 0.1,
                       reasoning_effort: str | None = None) -> LLMResponse:
    """Memory-dream default invoke. Resolves the memory preset (``aux_models.memory``
    → ``dream.model_override`` → the user's default preset) and runs through that
    provider. No hardcoded z.ai endpoint, no hardcoded glm-5.1. A non-None
    ``reasoning_effort`` replaces the preset's own for this call only."""
    return _purpose_invoke(prompt, purpose="memory", model=model, temperature=temperature,
                           reasoning_effort=reasoning_effort)


def judge_llm_invoke(prompt: str, *, model: str | None = None, temperature: float = 0.1) -> LLMResponse:
    """Skill-judge default invoke. Resolves the judge preset
    (``skills.security.llm_judge.model`` → the user's default preset) — never
    glm-5.1."""
    return _purpose_invoke(prompt, purpose="judge", model=model, temperature=temperature)


async def judge_llm_invoke_astream(
    prompt: str,
    *,
    model: str | None = None,
    temperature: float = 0.1,
    on_reasoning=None,
    on_content=None,
) -> str:
    """Streaming skill-judge invoke (websocket on-demand audit). Resolves the judge
    preset and forwards reasoning deltas to ``on_reasoning`` as they arrive."""
    return await _purpose_astream(
        prompt,
        purpose="judge",
        model=model,
        temperature=temperature,
        on_reasoning=on_reasoning,
        on_content=on_content,
    )
