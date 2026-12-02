"""OpenAI-compatible provider for all non-Anthropic LLM APIs."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import re
import secrets
import string
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx
import json_repair
from loguru import logger

from durin.telemetry.logger import current_telemetry
from durin.utils.tool_argument_repair import parse_tool_call_arguments

if os.environ.get("LANGFUSE_SECRET_KEY") and importlib.util.find_spec("langfuse"):
    from langfuse.openai import AsyncOpenAI
else:
    if os.environ.get("LANGFUSE_SECRET_KEY"):
        logger.warning(
            "LANGFUSE_SECRET_KEY is set but langfuse is not installed; "
            "install with `pip install langfuse` to enable tracing"
        )
    from openai import AsyncOpenAI

from durin.providers.base import (
    LLMProvider,
    LLMResponse,
    ToolCallRequest,
    format_provider_error_content,
    stream_idle_timeout_s,
)
from durin.providers.openai_responses import (
    consume_sdk_stream,
    convert_messages,
    convert_tools,
    parse_response_output,
)

if TYPE_CHECKING:
    from durin.providers.registry import ProviderSpec

_ALLOWED_MSG_KEYS = frozenset({
    "role", "content", "tool_calls", "tool_call_id", "name",
    "reasoning_content", "extra_content",
})
_ALNUM = string.ascii_letters + string.digits

# Sentinel meaning "omit this parameter entirely from the request". Set by the
# reactive strip-on-error recovery when an endpoint rejects a param it otherwise
# lists as supported — distinct from None, which some providers treat as an
# explicit "use the default" rather than "don't send".
_OMIT: Any = object()

_STANDARD_TC_KEYS = frozenset({"id", "type", "index", "function"})
_STANDARD_FN_KEYS = frozenset({"name", "arguments"})
# OpenRouter attribution. HTTP-Referer + X-Title are the headers OpenRouter
# documents for app attribution (X-Title, NOT a vendor-prefixed variant).
_DEFAULT_OPENROUTER_HEADERS = {
    "HTTP-Referer": "https://github.com/HKUDS/durin",
    "X-Title": "durin",
    "X-OpenRouter-Categories": "cli-agent,personal-agent",
}


def _durin_user_agent() -> str:
    """Return durin's own ``durin/<version>`` User-Agent for the LLM wire.

    Replaces the raw ``AsyncOpenAI/Python`` SDK default so durin identifies
    itself honestly (and isn't lumped in with anonymous SDK traffic).
    """
    try:
        from durin import __version__ as _ver
        return f"durin/{_ver}"
    except Exception:
        return "durin"


def _host_of(api_base: str | None) -> str:
    raw = (api_base or "").strip().lower()
    if not raw:
        return ""
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    try:
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def _build_default_headers(
    spec: "ProviderSpec | None", api_base: str | None
) -> dict[str, str]:
    """Assemble the per-provider default headers for the OpenAI-compatible client.

    Every endpoint gets durin's own ``durin/<ver>`` User-Agent plus a random
    session-affinity marker, with OpenRouter attribution / NVIDIA NIM billing
    headers layered on by host.
    """
    headers = {
        "User-Agent": _durin_user_agent(),
        "x-session-affinity": uuid.uuid4().hex,
    }
    if _uses_openrouter_attribution(spec, api_base):
        headers.update(_DEFAULT_OPENROUTER_HEADERS)
    if _host_of(api_base) == "integrate.api.nvidia.com":
        # NVIDIA NIM cloud billing attribution (host-gated: on-prem NIM
        # endpoints via a custom base URL must not carry this).
        headers["X-BILLING-INVOKE-ORIGIN"] = "durin"
    return headers


_KIMI_THINKING_MODELS: frozenset[str] = frozenset({
    "kimi-k2.5",
    "kimi-k2.6",
    "k2.6-code-preview",
})
# Thinking-capable MiMo models per Xiaomi docs (see
# tests/providers/test_xiaomi_mimo_thinking.py). mimo-v2-flash is omitted
# because it does not support thinking.
_MIMO_THINKING_MODELS: frozenset[str] = frozenset({
    "mimo-v2.5-pro",
    "mimo-v2.5",
    "mimo-v2-pro",
    "mimo-v2-omni",
})
_OPENAI_COMPAT_REQUEST_TIMEOUT_S = 120.0

# Maps ProviderSpec.thinking_style → extra_body builder.
# Each builder takes a bool (thinking_enabled) and returns the dict to
# merge into extra_body, keeping the style→wire-format mapping in one place.
_THINKING_STYLE_MAP: dict[str, Any] = {
    "thinking_type": lambda on: {"thinking": {"type": "enabled" if on else "disabled"}},
    "enable_thinking": lambda on: {"enable_thinking": on},
    "reasoning_split": lambda on: {"reasoning_split": on},
}


def _is_kimi_thinking_model(model_name: str) -> bool:
    """Return True if model_name refers to a Kimi thinking-capable model.

    Supports two forms:
    - Exact match: e.g. kimi-k2.5 / kimi-k2.6 in _KIMI_THINKING_MODELS
    - Slug match:  moonshotai/kimi-k2.5 -> the part after the last "/"
                   is checked against _KIMI_THINKING_MODELS

    This covers both the native Moonshot provider (bare slug) and
    OpenRouter-style names (``"publisher/slug"``).
    """
    name = model_name.lower()
    if name in _KIMI_THINKING_MODELS:
        return True
    if "/" in name and name.rsplit("/", 1)[1] in _KIMI_THINKING_MODELS:
        return True
    return False


def _is_mimo_thinking_model(model_name: str) -> bool:
    """Return True if model_name refers to a MiMo thinking-capable model.

    Mirrors _is_kimi_thinking_model: gateway providers (e.g. OpenRouter
    routing ``xiaomi/mimo-v2.5-pro``) have no ``thinking_style`` on their
    spec, so the spec-driven branch in _build_kwargs misses them. The
    model-name path catches those cases.
    """
    name = model_name.lower()
    if name in _MIMO_THINKING_MODELS:
        return True
    if "/" in name and name.rsplit("/", 1)[1] in _MIMO_THINKING_MODELS:
        return True
    return False


_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def _scrub_surrogates(value: str) -> str:
    """Replace lone UTF-16 surrogate code points with U+FFFD.

    Byte-level reasoning models (GLM, Kimi, MiMo) occasionally emit an unpaired
    surrogate in content or reasoning text. It rides along fine inside a Python
    str, but the moment the HTTP client encodes the request body as UTF-8 it
    raises ``UnicodeEncodeError`` — turning one malformed token into a hard,
    non-retryable request failure. Scrubbing at the wire boundary keeps a single
    bad code point from sinking the whole call.
    """
    if _SURROGATE_RE.search(value):
        return _SURROGATE_RE.sub("�", value)
    return value


def _scrub_message_surrogates(msg: dict[str, Any]) -> None:
    """Scrub lone surrogates from every string field of a wire message in place."""
    content = msg.get("content")
    if isinstance(content, str):
        msg["content"] = _scrub_surrogates(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                part["text"] = _scrub_surrogates(part["text"])
    for key in ("reasoning_content", "name"):
        value = msg.get(key)
        if isinstance(value, str):
            msg[key] = _scrub_surrogates(value)
    tool_calls = msg.get("tool_calls")
    if isinstance(tool_calls, list):
        for tc in tool_calls:
            fn = tc.get("function") if isinstance(tc, dict) else None
            if isinstance(fn, dict):
                for key in ("name", "arguments"):
                    value = fn.get(key)
                    if isinstance(value, str):
                        fn[key] = _scrub_surrogates(value)


def _blank_assistant_tool_call_content(
    messages: list[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """Return a copy of *messages* with assistant content blanked on every
    message that carries tool_calls, or ``None`` if there is nothing to blank.

    The recovery for the minority of gateways that reject content and tool_calls
    in the same assistant message. Kept off the default path so models that
    accept the mix — the majority, including GLM — keep their narration visible.
    """
    if not isinstance(messages, list):
        return None
    changed = False
    out: list[dict[str, Any]] = []
    for msg in messages:
        if (
            isinstance(msg, dict)
            and msg.get("role") == "assistant"
            and msg.get("tool_calls")
            and msg.get("content") not in (None, "")
        ):
            msg = {**msg, "content": None}
            changed = True
        out.append(msg)
    return out if changed else None


# How endpoints word "this message field is not part of my schema" (Groq,
# Cerebras: unsupported; Mistral: extra inputs are not permitted).
_FIELD_REJECTED_MARKERS = (
    "unsupported", "not supported", "not permitted", "not allowed",
    "unknown", "unrecognized",
)
# How endpoints word "this field is required" (Kimi: missing; DeepSeek: must be
# passed back, not empty) — the opposite case, which stripping cannot fix.
_FIELD_REQUIRED_MARKERS = ("missing", "required", "must", "empty")


def _with_tool_result_names(
    messages: list[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """Return a copy of *messages* whose tool results carry the name of the
    call they answer, or ``None`` when none was missing."""
    if not isinstance(messages, list):
        return None
    names: dict[str, str] = {}
    changed = False
    out: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") if isinstance(tc, dict) else None
                if isinstance(fn, dict) and tc.get("id") and fn.get("name"):
                    names[tc["id"]] = fn["name"]
        elif (
            isinstance(msg, dict)
            and msg.get("role") == "tool"
            and not msg.get("name")
            and msg.get("tool_call_id") in names
        ):
            msg = {**msg, "name": names[msg["tool_call_id"]]}
            changed = True
        out.append(msg)
    return out if changed else None


def _strip_reasoning_content(
    messages: list[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """Return a copy of *messages* without ``reasoning_content``, or ``None``
    when no message carries it."""
    if not isinstance(messages, list):
        return None
    changed = False
    out: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, dict) and "reasoning_content" in msg:
            msg = {k: v for k, v in msg.items() if k != "reasoning_content"}
            changed = True
        out.append(msg)
    return out if changed else None


def _openai_compat_timeout_s() -> float:
    """Return the bounded request timeout used for OpenAI-compatible providers."""
    return _float_env("DURIN_OPENAI_COMPAT_TIMEOUT_S", _OPENAI_COMPAT_REQUEST_TIMEOUT_S)


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("Ignoring invalid {}={!r}; using {}", name, raw, default)
        return default
    if value <= 0:
        logger.warning("Ignoring non-positive {}={!r}; using {}", name, raw, default)
        return default
    return value


def _short_tool_id() -> str:
    """9-char alphanumeric ID compatible with all providers (incl. Mistral)."""
    return "".join(secrets.choice(_ALNUM) for _ in range(9))


def _get(obj: Any, key: str) -> Any:
    """Get a value from dict or object attribute, returning None if absent."""
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _coerce_dict(value: Any) -> dict[str, Any] | None:
    """Try to coerce *value* to a dict; return None if not possible or empty."""
    if value is None:
        return None
    if isinstance(value, dict):
        return value if value else None
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump()
        if isinstance(dumped, dict) and dumped:
            return dumped
    return None


def _extract_tc_extras(tc: Any) -> tuple[
    dict[str, Any] | None,
    dict[str, Any] | None,
    dict[str, Any] | None,
]:
    """Extract (extra_content, provider_specific_fields, fn_provider_specific_fields).

    Works for both SDK objects and dicts.  Captures Gemini ``extra_content``
    verbatim and any non-standard keys on the tool-call / function.
    """
    extra_content = _coerce_dict(_get(tc, "extra_content"))

    tc_dict = _coerce_dict(tc)
    prov = None
    fn_prov = None
    if tc_dict is not None:
        leftover = {k: v for k, v in tc_dict.items()
                    if k not in _STANDARD_TC_KEYS and k != "extra_content" and v is not None}
        if leftover:
            prov = leftover
        fn = _coerce_dict(tc_dict.get("function"))
        if fn is not None:
            fn_leftover = {k: v for k, v in fn.items()
                          if k not in _STANDARD_FN_KEYS and v is not None}
            if fn_leftover:
                fn_prov = fn_leftover
    else:
        prov = _coerce_dict(_get(tc, "provider_specific_fields"))
        fn_obj = _get(tc, "function")
        if fn_obj is not None:
            fn_prov = _coerce_dict(_get(fn_obj, "provider_specific_fields"))

    return extra_content, prov, fn_prov


def _uses_openrouter_attribution(spec: "ProviderSpec | None", api_base: str | None) -> bool:
    """Apply Durin attribution headers to OpenRouter requests by default."""
    if spec and spec.name == "openrouter":
        return True
    return bool(api_base and "openrouter" in api_base.lower())


_RESPONSES_FAILURE_THRESHOLD = 3
_RESPONSES_PROBE_INTERVAL_S = 300  # 5 minutes


def _is_local_endpoint(
    spec: "ProviderSpec | None",
    api_base: str | None,
) -> bool:
    """Return True when the endpoint is a local or LAN model server.

    Matches either the provider spec's ``is_local`` flag or common private-
    network patterns in the base URL (localhost, 127.x, 192.168.x, 10.x,
    172.16-31.x, Docker ``host.docker.internal``).
    """
    if spec and spec.is_local:
        return True
    if not api_base:
        return False
    raw = api_base.strip().lower()
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    try:
        host = parsed.hostname
    except ValueError:
        return False
    if host in {"localhost", "host.docker.internal"}:
        return True
    if not host:
        return False
    try:
        addr = ip_address(host)
    except ValueError:
        return False
    return addr.is_loopback or addr.is_private


def _is_direct_openai_base(api_base: str | None) -> bool:
    """Return True for direct OpenAI endpoints, not generic OpenAI-compatible gateways."""
    if not api_base:
        return True
    raw = api_base.strip()
    # Compare the parsed host exactly: a substring check would let a look-alike
    # domain or a path segment (e.g. https://evil.com/api.openai.com,
    # https://api.openai.com.evil.com) spoof a direct-endpoint match.
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    return (parsed.hostname or "").lower() == "api.openai.com"


def _responses_circuit_key(
    model: str | None,
    default_model: str,
    reasoning_effort: str | None,
) -> str:
    model_name = (model or default_model).lower()
    effort = reasoning_effort.lower() if isinstance(reasoning_effort, str) else ""
    return f"{model_name}:{effort}"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge *override* into *base*, returning a new dict.

    Nested dicts are merged key-by-key; all other types in *override*
    replace the corresponding key in *base*.
    """
    merged = dict(base)
    for key, value in override.items():
        if (
            key in merged
            and isinstance(merged[key], dict)
            and isinstance(value, dict)
        ):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


class OpenAICompatProvider(LLMProvider):
    """Unified provider for all OpenAI-compatible APIs.

    Receives a resolved ``ProviderSpec`` from the caller — no internal
    registry lookups needed.
    """

    supports_native_streaming = True

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
        default_model: str = "gpt-4o",
        extra_headers: dict[str, str] | None = None,
        spec: ProviderSpec | None = None,
        extra_body: dict[str, Any] | None = None,
        parallel_tool_calls_overrides: dict[str, bool] | None = None,
        request_timeout_s: float | None = None,
    ):
        super().__init__(api_key, api_base)
        self.default_model = default_model
        self.extra_headers = extra_headers or {}
        self._spec = spec
        self._extra_body = extra_body or {}
        # Per-model gating for the OpenAI ``parallel_tool_calls``
        # request parameter. Some models (e.g. certain glm/qwen builds, some
        # Kimi configurations) misbehave when told they may emit parallel tool
        # calls — they over-emit, hallucinate args, or return 400. The dict
        # maps a substring of the model name to the value to inject:
        # ``{"glm-5.1": False}`` disables it for any model whose name contains
        # "glm-5.1". Empty / None preserves the provider's default (no
        # injection). First match wins.
        self._parallel_tool_calls_overrides: dict[str, bool] = (
            parallel_tool_calls_overrides or {}
        )
        # Audit follow-up P1.2a: track which (model, value, needle) triples
        # have already been logged so we emit the injection telemetry once
        # per unique combo per process — enough to verify the config is
        # firing in production without per-request spam.
        self._parallel_tool_calls_logged: set[tuple[str, bool, str]] = set()
        # Models whose endpoint rejected reasoning_content on input messages;
        # their later requests leave it out instead of failing once per call.
        self._reasoning_rejected_models: set[str] = set()
        # Models whose endpoint needs the function name on each tool result
        # (a proxy that translates to Gemini's native API).
        self._tool_names_required_models: set[str] = set()

        if api_key and spec and spec.env_key:
            self._setup_env(api_key, api_base)

        effective_base = api_base or (spec.default_api_base if spec else None) or None
        self._effective_base = effective_base
        default_headers = _build_default_headers(spec, effective_base)
        if extra_headers:
            default_headers.update(extra_headers)

        # Local model servers (Ollama, llama.cpp, vLLM) often close idle
        # HTTP connections before the client-side keepalive expires.  When
        # two LLM calls happen seconds apart (e.g. heartbeat _decide then
        # process_direct), the second call may grab a now-dead pooled
        # connection, causing a transient APIConnectionError on every first
        # attempt.  Disabling keepalive for local endpoints avoids this by
        # opening a fresh connection for each request, which is cheap on a
        # LAN.  Cloud providers benefit from keepalive, so we leave the
        # default pool settings for them.
        timeout_s = request_timeout_s if request_timeout_s is not None else _openai_compat_timeout_s()
        self._timeout_s = timeout_s
        self._is_local = _is_local_endpoint(spec, effective_base)

        # Lazy + per-loop client cache.
        #
        # `AsyncOpenAI` wraps an `httpx.AsyncClient` which, when constructed,
        # captures the running asyncio loop (via anyio) on first request.
        # If we eagerly create it here (during AgentLoop.from_config(),
        # which runs in the outer event loop), and then the TUI swaps in a
        # different loop (Textual's `app.run_async()` creates its own),
        # the next request fails with `BrokenResourceError` because the
        # socket transport is tied to a loop that's no longer current.
        #
        # Solution: stash the constructor kwargs and build one client per
        # event loop on first use.
        self._client_kwargs: dict[str, Any] = {
            "api_key": api_key or "no-key",
            "base_url": effective_base,
            "default_headers": default_headers,
            "max_retries": 0,
            "timeout": timeout_s,
        }
        self._client_cache: dict[int, AsyncOpenAI] = {}

        # Responses API circuit breaker: skip after repeated failures,
        # probe again after _RESPONSES_PROBE_INTERVAL_S seconds.
        self._responses_failures: dict[str, int] = {}
        self._responses_tripped_at: dict[str, float] = {}

    @property
    def _client(self) -> AsyncOpenAI:
        """Per-loop AsyncOpenAI client.

        See the comment in ``__init__`` for why we cache by loop id instead
        of holding a single eager client. Called only from async code, so
        ``asyncio.get_running_loop()`` is the right primitive.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No running loop — caller is in sync code (e.g. tests). Use
            # the cache key 0 so we still get a stable single client.
            loop_id = 0
        else:
            loop_id = id(loop)

        client = self._client_cache.get(loop_id)
        if client is not None:
            return client

        http_client: httpx.AsyncClient | None = None
        if self._is_local:
            http_client = httpx.AsyncClient(
                limits=httpx.Limits(keepalive_expiry=0),
                timeout=self._timeout_s,
            )
        client = AsyncOpenAI(http_client=http_client, **self._client_kwargs)
        self._client_cache[loop_id] = client
        return client

    def _setup_env(self, api_key: str, api_base: str | None) -> None:
        """Set environment variables based on provider spec."""
        spec = self._spec
        if not spec or not spec.env_key:
            return
        if spec.is_gateway:
            os.environ[spec.env_key] = api_key
        else:
            os.environ.setdefault(spec.env_key, api_key)
        effective_base = api_base or spec.default_api_base
        for env_name, env_val in spec.env_extras:
            resolved = env_val.replace("{api_key}", api_key).replace("{api_base}", effective_base)
            os.environ.setdefault(env_name, resolved)

    @classmethod
    def _apply_cache_control(
        cls,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None]:
        """Inject cache_control markers for prompt caching."""
        cache_marker = {"type": "ephemeral"}
        new_messages = list(messages)

        def _mark(msg: dict[str, Any]) -> dict[str, Any]:
            content = msg.get("content")
            if isinstance(content, str):
                return {**msg, "content": [
                    {"type": "text", "text": content, "cache_control": cache_marker},
                ]}
            if isinstance(content, list) and content:
                nc = list(content)
                nc[-1] = {**nc[-1], "cache_control": cache_marker}
                return {**msg, "content": nc}
            return msg

        if new_messages and new_messages[0].get("role") == "system":
            new_messages[0] = _mark(new_messages[0])
        if len(new_messages) >= 3:
            new_messages[-2] = _mark(new_messages[-2])

        new_tools = tools
        if tools:
            new_tools = list(tools)
            for idx in cls._tool_cache_marker_indices(new_tools):
                new_tools[idx] = {**new_tools[idx], "cache_control": cache_marker}
        return new_messages, new_tools

    @staticmethod
    def _normalize_tool_call_id(tool_call_id: Any) -> Any:
        """Normalize to a provider-safe 9-char alphanumeric form."""
        if not isinstance(tool_call_id, str):
            return tool_call_id
        if len(tool_call_id) == 9 and tool_call_id.isalnum():
            return tool_call_id
        return hashlib.sha1(tool_call_id.encode()).hexdigest()[:9]

    @staticmethod
    def _normalize_tool_call_arguments(arguments: Any) -> str:
        """Force function.arguments into a valid JSON object string."""
        if isinstance(arguments, str):
            stripped = arguments.strip()
            if not stripped:
                return "{}"
            try:
                parsed = json_repair.loads(stripped)
            except Exception:
                return "{}"
            if isinstance(parsed, dict):
                return json.dumps(parsed, ensure_ascii=False)
            return "{}"
        if isinstance(arguments, dict):
            return json.dumps(arguments, ensure_ascii=False)
        return "{}"

    @staticmethod
    def _coerce_content_to_string(content: Any) -> str | None:
        """Coerce block/list content into plain text for strict string-only APIs."""
        if content is None or isinstance(content, str):
            return content
        text = OpenAICompatProvider._extract_text_content(content)
        if isinstance(text, str) and text:
            return text
        try:
            dumped = json.dumps(content, ensure_ascii=False)
        except Exception:
            dumped = str(content)
        return dumped or "(empty)"

    def _sanitize_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Strip non-standard keys, normalize tool_call IDs."""
        sanitized = LLMProvider._sanitize_request_messages(messages, _ALLOWED_MSG_KEYS)
        id_map: dict[str, str] = {}
        force_string_content = bool(self._spec and self._spec.name == "deepseek")

        def map_id(value: Any) -> Any:
            if not isinstance(value, str):
                return value
            return id_map.setdefault(value, self._normalize_tool_call_id(value))

        for clean in sanitized:
            if isinstance(clean.get("tool_calls"), list):
                normalized = []
                for tc in clean["tool_calls"]:
                    if not isinstance(tc, dict):
                        normalized.append(tc)
                        continue
                    tc_clean = dict(tc)
                    tc_clean["id"] = map_id(tc_clean.get("id"))
                    function = tc_clean.get("function")
                    if isinstance(function, dict):
                        function_clean = dict(function)
                        if "arguments" in function_clean:
                            function_clean["arguments"] = self._normalize_tool_call_arguments(
                                function_clean.get("arguments")
                            )
                        else:
                            function_clean["arguments"] = "{}"
                        tc_clean["function"] = function_clean
                    normalized.append(tc_clean)
                clean["tool_calls"] = normalized
                # Assistant content is kept alongside tool_calls — the OpenAI
                # standard allows it and models like GLM emit both together, so
                # blanking it here hid the model's own narration across tool
                # steps and made it re-narrate the same reply every step. The
                # rare gateway that rejects the mix is handled reactively by
                # _recover_request_for_error, not by muting every model.
            if "tool_call_id" in clean and clean["tool_call_id"]:
                clean["tool_call_id"] = map_id(clean["tool_call_id"])
            if clean.get("role") == "tool":
                # The Chat Completions tool message has no ``name`` (the call
                # id ties the result to its call) and strict endpoints reject
                # it; ``name`` stays valid on user and assistant messages.
                clean.pop("name", None)
            if (
                force_string_content
                and not (clean.get("role") == "assistant" and clean.get("tool_calls"))
            ):
                clean["content"] = self._coerce_content_to_string(clean.get("content"))
            _scrub_message_surrogates(clean)
        return self._enforce_role_alternation(sanitized)

    def _recover_request_for_error(
        self, kw: dict[str, Any], response: LLMResponse,
    ) -> dict[str, Any] | None:
        """Reactively strip the piece of the request an endpoint just rejected.

        Runs on a non-transient error so the retry loop can try once more with a
        request shape the endpoint accepts. This is what lets us send the
        OpenAI-standard shape by default and degrade only where an endpoint
        proves it must — instead of per-model allowlists that rot as providers
        ship new models. Returns a mutated copy of *kw* or ``None``.
        """
        text = (response.content or "").lower()
        # Endpoint whose message schema has no reasoning_content (a custom
        # base URL the registry knows nothing about): send the history without
        # it, now and on that model's later requests. Checked first because
        # the field name also contains "content". An error saying the field is
        # missing, required or empty (Kimi, DeepSeek) is the opposite case and
        # keeps it.
        if (
            "reasoning_content" in text
            and any(marker in text for marker in _FIELD_REJECTED_MARKERS)
            and not any(marker in text for marker in _FIELD_REQUIRED_MARKERS)
        ):
            stripped = _strip_reasoning_content(kw.get("messages"))
            if stripped is not None:
                if isinstance(kw.get("model"), str):
                    self._reasoning_rejected_models.add(kw["model"])
                return {**kw, "messages": stripped}
        # Endpoint that needs the function name on each tool result, which
        # durin leaves out by default (Gemini's native API, behind a proxy).
        if "function_response.name" in text:
            named = _with_tool_result_names(kw.get("messages"))
            if named is not None:
                if isinstance(kw.get("model"), str):
                    self._tool_names_required_models.add(kw["model"])
                return {**kw, "messages": named}
        # Gateway rejects assistant content sent alongside tool_calls: blank it
        # (the old unconditional behavior, now applied only where it's needed).
        if ("tool_call" in text or "tool call" in text) and "content" in text:
            blanked = _blank_assistant_tool_call_content(kw.get("messages"))
            if blanked is not None:
                return {**kw, "messages": blanked}
        # Endpoint rejects a sampling / token-limit param it otherwise advertises:
        # strip the named one so the retry can succeed without it.
        if "temperature" in text and kw.get("temperature") not in (None, _OMIT):
            return {**kw, "temperature": _OMIT}
        if (
            ("max_tokens" in text or "max_completion_tokens" in text)
            and kw.get("max_tokens") not in (None, _OMIT)
        ):
            return {**kw, "max_tokens": _OMIT}
        return None

    # ------------------------------------------------------------------
    # Build kwargs
    # ------------------------------------------------------------------

    @staticmethod
    def _supports_temperature(
        model_name: str,
        reasoning_effort: str | None = None,
    ) -> bool:
        """Return True when the model accepts a temperature parameter.

        GPT-5 family and reasoning models (o1/o3/o4) reject temperature
        when reasoning_effort is set to anything other than ``"none"``.
        """
        if reasoning_effort and reasoning_effort.lower() != "none":
            return False
        name = model_name.lower()
        return not any(token in name for token in ("gpt-5", "o1", "o3", "o4"))

    def _build_kwargs(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        model: str | None,
        max_tokens: int,
        temperature: float,
        reasoning_effort: str | None,
        tool_choice: str | dict[str, Any] | None,
        *,
        top_p: float | None = None,
        top_k: int | None = None,
        repeat_penalty: float | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        model_name = model or self.default_model
        spec = self._spec

        if spec and spec.supports_prompt_caching:
            model_name = model or self.default_model
            if any(model_name.lower().startswith(k) for k in ("anthropic/", "claude")):
                messages, tools = self._apply_cache_control(messages, tools)

        if spec and spec.strip_model_prefix:
            model_name = model_name.split("/")[-1]

        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": self._sanitize_messages(self._sanitize_empty_content(messages)),
        }

        # GPT-5 and reasoning models (o1/o3/o4) reject temperature when
        # reasoning_effort is active.  Only include it when safe. ``_OMIT`` is
        # the recovery signal that this endpoint rejected the param outright.
        if temperature is not _OMIT and self._supports_temperature(model_name, reasoning_effort):
            kwargs["temperature"] = temperature
            # top_p is a standard nucleus-sampling param gated the same way as
            # temperature (the same reasoning models reject it when thinking).
            if top_p is not None:
                kwargs["top_p"] = top_p

        if max_tokens is _OMIT:
            pass  # endpoint rejected an explicit cap — let it apply its default
        elif spec and getattr(spec, "supports_max_completion_tokens", False):
            kwargs["max_completion_tokens"] = max(1, max_tokens)
        else:
            kwargs["max_tokens"] = max(1, max_tokens)

        if spec:
            model_lower = model_name.lower()
            for pattern, overrides in spec.model_overrides:
                if pattern in model_lower:
                    kwargs.update(overrides)
                    break

        # Normalize reasoning_effort into a semantic form (OpenAI vocab)
        # used for internal decisions, and a wire form actually sent out.
        # "minimum" is accepted as a DashScope-native alias for "minimal".
        semantic_effort: str | None = None
        if isinstance(reasoning_effort, str):
            semantic_effort = reasoning_effort.lower()
            if semantic_effort == "minimum":
                semantic_effort = "minimal"

        wire_effort = reasoning_effort
        if spec and spec.name == "dashscope" and semantic_effort == "minimal":
            # DashScope accepts none/minimum/low/medium/high/xhigh; "minimal" 400s.
            wire_effort = "minimum"

        if wire_effort and semantic_effort != "none":
            kwargs["reasoning_effort"] = wire_effort

        # Provider-specific thinking parameters.
        # Only sent when reasoning_effort is explicitly configured so that
        # the provider default is preserved otherwise.
        # The mapping is driven by ProviderSpec.thinking_style so that adding
        # a new provider never requires touching this function.
        if spec and spec.thinking_style and reasoning_effort is not None:
            thinking_enabled = semantic_effort not in ("none", "minimal")
            extra = _THINKING_STYLE_MAP.get(spec.thinking_style, lambda _: None)(thinking_enabled)
            if extra:
                kwargs.setdefault("extra_body", {}).update(extra)

        # Model-level thinking injection for Kimi thinking-capable models.
        # Strip any provider prefix (e.g. "moonshotai/") before the set lookup
        # so that OpenRouter-style names like "moonshotai/kimi-k2.5" are handled
        # identically to bare names like "kimi-k2.5".
        if reasoning_effort is not None and _is_kimi_thinking_model(model_name):
            thinking_enabled = semantic_effort not in ("none", "minimal")
            kwargs.setdefault("extra_body", {}).update(
                {"thinking": {"type": "enabled" if thinking_enabled else "disabled"}}
            )

        # Model-level thinking injection for MiMo thinking-capable models.
        # Same shape as Kimi: gateway providers (OpenRouter, etc.) lack the
        # xiaomi_mimo spec's thinking_style, so the spec-driven branch above
        # misses them — match by model name to catch "xiaomi/mimo-v2.5-pro"
        # and friends. (Direct xiaomi_mimo requests are also covered here;
        # both branches write the same payload, so the dict update is a
        # safe no-op for already-handled cases.)
        if reasoning_effort is not None and _is_mimo_thinking_model(model_name):
            thinking_enabled = semantic_effort not in ("none", "minimal")
            kwargs.setdefault("extra_body", {}).update(
                {"thinking": {"type": "enabled" if thinking_enabled else "disabled"}}
            )

        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice or "auto"

        # Backfill reasoning_content on assistants missing it: DeepSeek
        # thinking mode rejects a tool request whose earlier assistant turns
        # lack it (#3554, #3584). DeepSeek's API thinks by default on every
        # current model, so the backfill follows the API (the deepseek spec or
        # its host) and runs without an explicit effort; only deepseek-chat,
        # the legacy non-thinking alias, is left alone. Other hosts serving
        # DeepSeek weights keep their own contract.
        explicit_thinking = (
            reasoning_effort is not None
            and semantic_effort not in ("none", "minimal")
            and (
                (spec and spec.thinking_style)
                or _is_kimi_thinking_model(model_name)
                or _is_mimo_thinking_model(model_name)
            )
        )
        implicit_deepseek_thinking = (
            (
                (spec is not None and spec.name == "deepseek")
                or _host_of(self._effective_base) == "api.deepseek.com"
            )
            and semantic_effort not in ("none", "minimal", "minimum")
            and "deepseek-chat" not in model_name.lower()
        )
        if explicit_thinking or implicit_deepseek_thinking:
            for msg in kwargs["messages"]:
                if msg.get("role") != "assistant":
                    continue
                rc = msg.get("reasoning_content")
                if rc is None or rc == "":
                    # DeepSeek V4 Pro rejects an empty-string reasoning_content
                    # on replayed thinking-mode turns ("must be passed back to
                    # the API"); a single space clears the non-empty check
                    # without fabricating chain-of-thought. Covers both the
                    # absent key and a legacy "" persisted before this fix.
                    msg["reasoning_content"] = " "

        # Earlier reasoning stays off the request where the message schema
        # rejects it: a provider whose spec says so, or a model whose endpoint
        # already refused it in this process (_recover_request_for_error).
        if (spec is not None and not spec.echo_reasoning) or (
            model_name in self._reasoning_rejected_models
        ):
            for msg in kwargs["messages"]:
                msg.pop("reasoning_content", None)
        if model_name in self._tool_names_required_models:
            named = _with_tool_result_names(kwargs["messages"])
            if named is not None:
                kwargs["messages"] = named

        # Non-standard sampling params ride in extra_body: ollama / LM Studio
        # read top_k and repeat_penalty there (the OpenAI schema has no
        # top-level slot for them). Only sent when explicitly configured.
        if top_k is not None:
            kwargs.setdefault("extra_body", {})["top_k"] = top_k
        if repeat_penalty is not None:
            kwargs.setdefault("extra_body", {})["repeat_penalty"] = repeat_penalty

        # A caller-supplied extra_body (e.g. from the runner's request kwargs)
        # merges over anything above but under the provider-configured
        # extra_body below, so user config still wins.
        if extra_body:
            kwargs["extra_body"] = _deep_merge(kwargs.get("extra_body", {}), extra_body)

        # Merge user-configured extra_body last so it can override or
        # extend provider-specific defaults (e.g. chat_template_kwargs,
        # guided_json, repetition_penalty).  Uses recursive merge so
        # nested dicts like {"chat_template_kwargs": {"enable_thinking": false}}
        # do not clobber sibling keys already set by thinking-style logic.
        if self._extra_body:
            existing = kwargs.get("extra_body", {})
            kwargs["extra_body"] = _deep_merge(existing, self._extra_body)

        # Per-model gating for the OpenAI ``parallel_tool_calls`` parameter.
        # Only injected for models that have an
        # explicit override AND only when tools are present (the API rejects
        # the param when tools is null).
        match = self._resolve_parallel_tool_calls(model)
        if match is not None and tools:
            resolved_parallel, match_needle = match
            kwargs["parallel_tool_calls"] = resolved_parallel
            self._maybe_log_parallel_injection(model, resolved_parallel, match_needle)

        return kwargs

    def _resolve_parallel_tool_calls(
        self, model: str | None,
    ) -> tuple[bool, str] | None:
        """Return the configured ``parallel_tool_calls`` ``(value, needle)``
        pair for *model*, or ``None`` to leave the provider's default in
        place.

        Matches by substring on the resolved model name. First match wins
        (dict insertion order). Returning the needle as well as the value
        lets telemetry surface WHICH config entry fired — useful when
        several substrings could plausibly match the same model.
        """
        if not self._parallel_tool_calls_overrides:
            return None
        candidate = (model or self.default_model or "").lower()
        if not candidate:
            return None
        for needle, value in self._parallel_tool_calls_overrides.items():
            if needle.lower() in candidate:
                return bool(value), needle
        return None

    def _maybe_log_parallel_injection(
        self, model: str | None, value: bool, match_needle: str,
    ) -> None:
        """Emit ``provider.parallel_tool_calls_injected`` once per unique
        ``(model, value, needle)`` triple per process — visibility into
        which override entries are actually firing in production without
        per-request spam."""
        resolved_model = model or self.default_model or ""
        key = (resolved_model, value, match_needle)
        if key in self._parallel_tool_calls_logged:
            return
        self._parallel_tool_calls_logged.add(key)
        logger_obj = current_telemetry()
        if logger_obj is None:
            return
        with suppress(Exception):
            logger_obj.log("provider.parallel_tool_calls_injected", {
                "model": resolved_model,
                "value": value,
                "match_needle": match_needle,
            })

    def _should_use_responses_api(
        self,
        model: str | None,
        reasoning_effort: str | None,
    ) -> bool:
        """Use Responses API only for direct OpenAI requests that benefit from it."""
        if self._spec and self._spec.name not in ("openai", "github_copilot"):
            return False
        if self._spec is None or self._spec.name != "github_copilot":
            if not _is_direct_openai_base(self._effective_base):
                return False

        model_name = (model or self.default_model).lower()
        wants = False
        if reasoning_effort and reasoning_effort.lower() != "none":
            wants = True
        elif any(token in model_name for token in ("gpt-5", "o1", "o3", "o4")):
            wants = True
        if not wants:
            return False

        # Circuit breaker: skip after repeated failures, probe periodically.
        key = _responses_circuit_key(model, self.default_model, reasoning_effort)
        failures = self._responses_failures.get(key, 0)
        if failures >= _RESPONSES_FAILURE_THRESHOLD:
            tripped = self._responses_tripped_at.get(key, 0.0)
            if (time.monotonic() - tripped) < _RESPONSES_PROBE_INTERVAL_S:
                return False
            # Half-open: allow one probe attempt
        return True

    def _record_responses_failure(self, model: str | None, reasoning_effort: str | None) -> None:
        key = _responses_circuit_key(model, self.default_model, reasoning_effort)
        count = self._responses_failures.get(key, 0) + 1
        self._responses_failures[key] = count
        if count >= _RESPONSES_FAILURE_THRESHOLD:
            self._responses_tripped_at[key] = time.monotonic()
            logger.warning(
                "Responses API circuit open for {} — falling back to Chat Completions",
                key,
            )

    def _record_responses_success(self, model: str | None, reasoning_effort: str | None) -> None:
        key = _responses_circuit_key(model, self.default_model, reasoning_effort)
        self._responses_failures.pop(key, None)
        self._responses_tripped_at.pop(key, None)

    @staticmethod
    def _should_fallback_from_responses_error(e: Exception) -> bool:
        """Fallback only for likely Responses API compatibility errors."""
        response = getattr(e, "response", None)
        status_code = getattr(e, "status_code", None)
        if status_code is None and response is not None:
            status_code = getattr(response, "status_code", None)
        if status_code not in {400, 404, 422}:
            return False

        body = (
            getattr(e, "body", None)
            or getattr(e, "doc", None)
            or getattr(response, "text", None)
        )
        body_text = str(body).lower() if body is not None else ""
        compatibility_markers = (
            "responses",
            "response api",
            "max_output_tokens",
            "instructions",
            "previous_response",
            "unsupported",
            "not supported",
            "unknown parameter",
            "unrecognized request argument",
        )
        return any(marker in body_text for marker in compatibility_markers)

    def _build_responses_body(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        model: str | None,
        max_tokens: int,
        temperature: float,
        reasoning_effort: str | None,
        tool_choice: str | dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Build a Responses API body for direct OpenAI requests."""
        model_name = model or self.default_model
        if self._spec and self._spec.strip_model_prefix:
            model_name = model_name.split("/")[-1]
        sanitized_messages = self._sanitize_messages(self._sanitize_empty_content(messages))
        instructions, input_items = convert_messages(sanitized_messages)

        body: dict[str, Any] = {
            "model": model_name,
            "instructions": instructions or None,
            "input": input_items,
            "max_output_tokens": max(1, max_tokens),
            "store": False,
            "stream": False,
        }

        if self._supports_temperature(model_name, reasoning_effort):
            body["temperature"] = temperature

        if reasoning_effort and reasoning_effort.lower() != "none":
            body["reasoning"] = {"effort": reasoning_effort}
            body["include"] = ["reasoning.encrypted_content"]

        if tools:
            body["tools"] = convert_tools(tools)
            body["tool_choice"] = tool_choice or "auto"

        return body

    # ------------------------------------------------------------------
    # Response parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _maybe_mapping(value: Any) -> dict[str, Any] | None:
        if isinstance(value, dict):
            return value
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            dumped = model_dump()
            if isinstance(dumped, dict):
                return dumped
        return None

    @classmethod
    def _extract_text_content(cls, value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            parts: list[str] = []
            for item in value:
                item_map = cls._maybe_mapping(item)
                if item_map:
                    text = item_map.get("text")
                    if isinstance(text, str):
                        parts.append(text)
                        continue
                text = getattr(item, "text", None)
                if isinstance(text, str):
                    parts.append(text)
                    continue
                if isinstance(item, str):
                    parts.append(item)
            return "".join(parts) or None
        return str(value)

    @classmethod
    def _extract_usage(cls, response: Any) -> dict[str, int]:
        """Extract token usage from an OpenAI-compatible response.

        Handles both dict-based (raw JSON) and object-based (SDK Pydantic)
        responses.  Provider-specific ``cached_tokens`` fields are normalised
        under a single key; see the priority chain inside for details.
        """
        # --- resolve usage object ---
        usage_obj = None
        response_map = cls._maybe_mapping(response)
        if response_map is not None:
            usage_obj = response_map.get("usage")
        elif hasattr(response, "usage") and response.usage:
            usage_obj = response.usage

        usage_map = cls._maybe_mapping(usage_obj)
        if usage_map is not None:
            result = {
                "prompt_tokens": int(usage_map.get("prompt_tokens") or 0),
                "completion_tokens": int(usage_map.get("completion_tokens") or 0),
                "total_tokens": int(usage_map.get("total_tokens") or 0),
            }
        elif usage_obj:
            result = {
                "prompt_tokens": getattr(usage_obj, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(usage_obj, "completion_tokens", 0) or 0,
                "total_tokens": getattr(usage_obj, "total_tokens", 0) or 0,
            }
        else:
            return {}

        # --- cached_tokens (normalised across providers) ---
        # Try nested paths first (dict), fall back to attribute (SDK object).
        # Priority order ensures the most specific field wins.
        for path in (
            ("prompt_tokens_details", "cached_tokens"),  # OpenAI/Zhipu/MiniMax/Qwen/Mistral/xAI
            ("cached_tokens",),                          # StepFun/Moonshot (top-level)
            ("prompt_cache_hit_tokens",),                # DeepSeek/SiliconFlow
        ):
            cached = cls._get_nested_int(usage_map, path)
            if not cached and usage_obj:
                cached = cls._get_nested_int(usage_obj, path)
            if cached:
                result["cached_tokens"] = cached
                break

        return result

    @staticmethod
    def _get_nested_int(obj: Any, path: tuple[str, ...]) -> int:
        """Drill into *obj* by *path* segments and return an ``int`` value.

        Supports both dict-key access and attribute access so it works
        uniformly with raw JSON dicts **and** SDK Pydantic models.
        """
        current = obj
        for segment in path:
            if current is None:
                return 0
            if isinstance(current, dict):
                current = current.get(segment)
            else:
                current = getattr(current, segment, None)
        return int(current or 0) if current is not None else 0

    def _parse(self, response: Any) -> LLMResponse:
        if isinstance(response, str):
            return LLMResponse(content=response, finish_reason="stop")

        response_map = self._maybe_mapping(response)
        if response_map is not None:
            choices = response_map.get("choices") or []
            if not choices:
                content = self._extract_text_content(
                    response_map.get("content") or response_map.get("output_text")
                )
                reasoning_content = self._extract_text_content(
                    response_map.get("reasoning_content")
                )
                if content is not None:
                    return LLMResponse(
                        content=content,
                        reasoning_content=reasoning_content,
                        finish_reason=str(response_map.get("finish_reason") or "stop"),
                        usage=self._extract_usage(response_map),
                    )
                return LLMResponse(content="Error: API returned empty choices.", finish_reason="error")

            choice0 = self._maybe_mapping(choices[0]) or {}
            msg0 = self._maybe_mapping(choice0.get("message")) or {}
            content = self._extract_text_content(msg0.get("content"))
            finish_reason = str(choice0.get("finish_reason") or "stop")

            raw_tool_calls: list[Any] = []
            # StepFun: fallback to reasoning field when content is empty
            if not content and msg0.get("reasoning") and self._spec and self._spec.reasoning_as_content:
                content = self._extract_text_content(msg0.get("reasoning"))
            reasoning_content = msg0.get("reasoning_content")
            if not reasoning_content and msg0.get("reasoning"):
                reasoning_content = self._extract_text_content(msg0.get("reasoning"))
            for ch in choices:
                ch_map = self._maybe_mapping(ch) or {}
                m = self._maybe_mapping(ch_map.get("message")) or {}
                tool_calls = m.get("tool_calls")
                if isinstance(tool_calls, list) and tool_calls:
                    raw_tool_calls.extend(tool_calls)
                    if ch_map.get("finish_reason") in ("tool_calls", "stop"):
                        finish_reason = str(ch_map["finish_reason"])
                if not content:
                    content = self._extract_text_content(m.get("content"))
                if not reasoning_content:
                    reasoning_content = m.get("reasoning_content")

            parsed_tool_calls = []
            for tc in raw_tool_calls:
                tc_map = self._maybe_mapping(tc) or {}
                fn = self._maybe_mapping(tc_map.get("function")) or {}
                args = fn.get("arguments", {})
                if isinstance(args, str):
                    args = parse_tool_call_arguments(args)
                ec, prov, fn_prov = _extract_tc_extras(tc)
                parsed_tool_calls.append(ToolCallRequest(
                    id=_short_tool_id(),
                    name=str(fn.get("name") or ""),
                    arguments=args if isinstance(args, dict) else {},
                    extra_content=ec,
                    provider_specific_fields=prov,
                    function_provider_specific_fields=fn_prov,
                ))

            return LLMResponse(
                content=content,
                tool_calls=parsed_tool_calls,
                finish_reason=finish_reason,
                usage=self._extract_usage(response_map),
                reasoning_content=reasoning_content if isinstance(reasoning_content, str) else None,
            )

        if not response.choices:
            return LLMResponse(content="Error: API returned empty choices.", finish_reason="error")

        choice = response.choices[0]
        msg = choice.message
        content = msg.content
        finish_reason = choice.finish_reason

        raw_tool_calls: list[Any] = []
        for ch in response.choices:
            m = ch.message
            if hasattr(m, "tool_calls") and m.tool_calls:
                raw_tool_calls.extend(m.tool_calls)
                if ch.finish_reason in ("tool_calls", "stop"):
                    finish_reason = ch.finish_reason
            if not content and m.content:
                content = m.content
            if not content and getattr(m, "reasoning", None) and self._spec and self._spec.reasoning_as_content:
                content = m.reasoning

        tool_calls = []
        for tc in raw_tool_calls:
            args = tc.function.arguments
            if isinstance(args, str):
                args = parse_tool_call_arguments(args)
            ec, prov, fn_prov = _extract_tc_extras(tc)
            tool_calls.append(ToolCallRequest(
                id=_short_tool_id(),
                name=tc.function.name,
                arguments=args,
                extra_content=ec,
                provider_specific_fields=prov,
                function_provider_specific_fields=fn_prov,
            ))

        reasoning_content = getattr(msg, "reasoning_content", None) or None
        if not reasoning_content and getattr(msg, "reasoning", None):
            reasoning_content = msg.reasoning

        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            finish_reason=finish_reason or "stop",
            usage=self._extract_usage(response),
            reasoning_content=reasoning_content,
        )

    @classmethod
    def _parse_chunks(cls, chunks: list[Any]) -> LLMResponse:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tc_bufs: dict[int, dict[str, Any]] = {}
        finish_reason = "stop"
        usage: dict[str, int] = {}

        def _accum_tc(tc: Any, idx_hint: int) -> None:
            """Accumulate one streaming tool-call delta into *tc_bufs*."""
            tc_index: int = _get(tc, "index") if _get(tc, "index") is not None else idx_hint
            buf = tc_bufs.setdefault(tc_index, {
                "id": "", "name": "", "arguments": "",
                "extra_content": None, "prov": None, "fn_prov": None,
            })
            tc_id = _get(tc, "id")
            if tc_id:
                buf["id"] = str(tc_id)
            fn = _get(tc, "function")
            if fn is not None:
                fn_name = _get(fn, "name")
                if fn_name:
                    buf["name"] = str(fn_name)
                fn_args = _get(fn, "arguments")
                if fn_args:
                    buf["arguments"] += str(fn_args)
            ec, prov, fn_prov = _extract_tc_extras(tc)
            if ec:
                buf["extra_content"] = ec
            if prov:
                buf["prov"] = prov
            if fn_prov:
                buf["fn_prov"] = fn_prov

        for chunk in chunks:
            if isinstance(chunk, str):
                content_parts.append(chunk)
                continue

            chunk_map = cls._maybe_mapping(chunk)
            if chunk_map is not None:
                choices = chunk_map.get("choices") or []
                if not choices:
                    usage = cls._extract_usage(chunk_map) or usage
                    text = cls._extract_text_content(
                        chunk_map.get("content") or chunk_map.get("output_text")
                    )
                    if text:
                        content_parts.append(text)
                    continue
                choice = cls._maybe_mapping(choices[0]) or {}
                if choice.get("finish_reason"):
                    finish_reason = str(choice["finish_reason"])
                delta = cls._maybe_mapping(choice.get("delta")) or {}
                text = cls._extract_text_content(delta.get("content"))
                if text:
                    content_parts.append(text)
                text = cls._extract_text_content(delta.get("reasoning_content"))
                if not text:
                    text = cls._extract_text_content(delta.get("reasoning"))
                if text:
                    reasoning_parts.append(text)
                for idx, tc in enumerate(delta.get("tool_calls") or []):
                    _accum_tc(tc, idx)
                usage = cls._extract_usage(chunk_map) or usage
                continue

            if not chunk.choices:
                usage = cls._extract_usage(chunk) or usage
                continue
            choice = chunk.choices[0]
            if choice.finish_reason:
                finish_reason = choice.finish_reason
            delta = choice.delta
            if delta and delta.content:
                content_parts.append(delta.content)
            if delta:
                reasoning = getattr(delta, "reasoning_content", None)
                if not reasoning:
                    reasoning = getattr(delta, "reasoning", None)
                if reasoning:
                    reasoning_parts.append(reasoning)
            for tc in (delta.tool_calls or []) if delta else []:
                _accum_tc(tc, getattr(tc, "index", 0))

        return LLMResponse(
            content="".join(content_parts) or None,
            tool_calls=[
                ToolCallRequest(
                    id=b["id"] or _short_tool_id(),
                    name=b["name"],
                    arguments=parse_tool_call_arguments(b["arguments"]) if b["arguments"] else {},
                    extra_content=b.get("extra_content"),
                    provider_specific_fields=b.get("prov"),
                    function_provider_specific_fields=b.get("fn_prov"),
                )
                for b in tc_bufs.values()
            ],
            finish_reason=finish_reason,
            usage=usage,
            reasoning_content="".join(reasoning_parts) or None,
        )

    @classmethod
    def _extract_error_metadata(cls, e: Exception) -> dict[str, Any]:
        response = getattr(e, "response", None)
        headers = getattr(response, "headers", None)
        payload = (
            getattr(e, "body", None)
            or getattr(e, "doc", None)
            or getattr(response, "text", None)
        )
        if payload is None and response is not None:
            response_json = getattr(response, "json", None)
            if callable(response_json):
                try:
                    payload = response_json()
                except Exception:
                    payload = None
        error_type, error_code = LLMProvider._extract_error_type_code(payload)

        status_code = getattr(e, "status_code", None)
        if status_code is None and response is not None:
            status_code = getattr(response, "status_code", None)

        should_retry: bool | None = None
        if headers is not None:
            raw = headers.get("x-should-retry")
            if isinstance(raw, str):
                lowered = raw.strip().lower()
                if lowered == "true":
                    should_retry = True
                elif lowered == "false":
                    should_retry = False

        error_kind: str | None = None
        error_name = e.__class__.__name__.lower()
        if "timeout" in error_name:
            error_kind = "timeout"
        elif "connection" in error_name:
            error_kind = "connection"

        return {
            "error_status_code": int(status_code) if status_code is not None else None,
            "error_kind": error_kind,
            "error_type": error_type,
            "error_code": error_code,
            "error_retry_after_s": cls._extract_retry_after_from_headers(headers),
            "error_should_retry": should_retry,
        }

    @staticmethod
    def _handle_error(
        e: Exception,
        *,
        spec: ProviderSpec | None = None,
        api_base: str | None = None,
    ) -> LLMResponse:
        body = (
            getattr(e, "doc", None)
            or getattr(e, "body", None)
            or getattr(getattr(e, "response", None), "text", None)
        )
        body_text = body if isinstance(body, str) else str(body) if body is not None else ""
        msg = format_provider_error_content(body, e)

        text = f"{body_text} {e}".lower()
        if spec and spec.is_local and ("502" in text or "connection" in text or "refused" in text):
            msg += (
                "\nHint: this is a local model endpoint. Check that the local server is reachable at "
                f"{api_base or spec.default_api_base}, and if you are using a proxy/tunnel, make sure it "
                "can reach your local Ollama/vLLM service instead of routing localhost through the remote host."
            )

        response = getattr(e, "response", None)
        retry_after = LLMProvider._extract_retry_after_from_headers(getattr(response, "headers", None))
        if retry_after is None:
            retry_after = LLMProvider._extract_retry_after(msg)
        return LLMResponse(
            content=msg,
            finish_reason="error",
            retry_after=retry_after,
            **OpenAICompatProvider._extract_error_metadata(e),
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        repeat_penalty: float | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> LLMResponse:
        try:
            if self._should_use_responses_api(model, reasoning_effort):
                try:
                    body = self._build_responses_body(
                        messages, tools, model, max_tokens, temperature,
                        reasoning_effort, tool_choice,
                    )
                    result = parse_response_output(await self._client.responses.create(**body))
                    self._record_responses_success(model, reasoning_effort)
                    return result
                except Exception as responses_error:
                    if self._spec and self._spec.name == "github_copilot":
                        # Copilot gateway exposes GPT-5/o-series only via /responses;
                        # falling back to /chat/completions cannot succeed and would
                        # hide the real error.
                        raise
                    if not self._should_fallback_from_responses_error(responses_error):
                        raise
                    self._record_responses_failure(model, reasoning_effort)

            kwargs = self._build_kwargs(
                messages, tools, model, max_tokens, temperature,
                reasoning_effort, tool_choice,
                top_p=top_p, top_k=top_k, repeat_penalty=repeat_penalty,
                extra_body=extra_body,
            )
            return self._parse(await self._client.chat.completions.create(**kwargs))
        except Exception as e:
            return self._handle_error(e, spec=self._spec, api_base=self.api_base)

    def _resolve_stream_idle_timeout(self) -> float | None:
        """Idle-stall watchdog window; local endpoints default to disabled."""
        return stream_idle_timeout_s(is_local=self._is_local)

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        on_content_delta: Callable[[str], Awaitable[None]] | None = None,
        on_thinking_delta: Callable[[str], Awaitable[None]] | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        repeat_penalty: float | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> LLMResponse:
        idle_timeout_s = self._resolve_stream_idle_timeout()
        try:
            if self._should_use_responses_api(model, reasoning_effort):
                try:
                    body = self._build_responses_body(
                        messages, tools, model, max_tokens, temperature,
                        reasoning_effort, tool_choice,
                    )
                    body["stream"] = True
                    stream = await self._client.responses.create(**body)

                    async def _timed_stream():
                        stream_iter = stream.__aiter__()
                        while True:
                            try:
                                yield await asyncio.wait_for(
                                    stream_iter.__anext__(),
                                    timeout=idle_timeout_s,
                                )
                            except StopAsyncIteration:
                                break

                    content, tool_calls, finish_reason, usage, reasoning_content = await consume_sdk_stream(
                        _timed_stream(),
                        on_content_delta,
                    )
                    self._record_responses_success(model, reasoning_effort)
                    return LLMResponse(
                        content=content or None,
                        tool_calls=tool_calls,
                        finish_reason=finish_reason,
                        usage=usage,
                        reasoning_content=reasoning_content,
                    )
                except Exception as responses_error:
                    if self._spec and self._spec.name == "github_copilot":
                        # Copilot gateway exposes GPT-5/o-series only via /responses;
                        # falling back to /chat/completions cannot succeed and would
                        # hide the real error.
                        raise
                    if not self._should_fallback_from_responses_error(responses_error):
                        raise
                    self._record_responses_failure(model, reasoning_effort)

            kwargs = self._build_kwargs(
                messages, tools, model, max_tokens, temperature,
                reasoning_effort, tool_choice,
                top_p=top_p, top_k=top_k, repeat_penalty=repeat_penalty,
                extra_body=extra_body,
            )
            kwargs["stream"] = True
            kwargs["stream_options"] = {"include_usage": True}
            if tools and self._spec and self._spec.stream_tool_args_body:
                # Under the request's own extra_body, so a configured value
                # (the user's provider config included) still wins.
                kwargs["extra_body"] = _deep_merge(
                    dict(self._spec.stream_tool_args_body), kwargs.get("extra_body") or {})
            stream = await self._client.chat.completions.create(**kwargs)
            chunks: list[Any] = []
            stream_iter = stream.__aiter__()
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        stream_iter.__anext__(),
                        timeout=idle_timeout_s,
                    )
                except StopAsyncIteration:
                    break
                chunks.append(chunk)
                if chunk.choices:
                    delta_obj = chunk.choices[0].delta
                    if on_content_delta:
                        text = getattr(delta_obj, "content", None)
                        if text:
                            await on_content_delta(text)
                    if on_thinking_delta:
                        reasoning = getattr(delta_obj, "reasoning_content", None) or getattr(
                            delta_obj, "reasoning", None,
                        )
                        r_text = self._extract_text_content(reasoning)
                        if r_text:
                            await on_thinking_delta(r_text)
            return self._parse_chunks(chunks)
        except asyncio.TimeoutError:
            return LLMResponse(
                content=(
                    f"Error calling LLM: stream stalled for more than "
                    f"{idle_timeout_s:g} seconds"
                ),
                finish_reason="error",
                error_kind="timeout",
            )
        except Exception as e:
            return self._handle_error(e, spec=self._spec, api_base=self.api_base)

    def get_default_model(self) -> str:
        return self.default_model
