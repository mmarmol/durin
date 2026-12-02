"""The Z.ai Coding Plan endpoint streams a tool call's arguments only when the
request asks for it.

Without ``tool_stream`` the endpoint holds the arguments until the call is
complete and sends nothing meanwhile, so a model writing a long argument — a
whole report passed to a write tool — leaves the stream silent past the idle
watchdog and the call fails as stalled. A streamed request that offers tools
must carry the switch; nothing else changes.
"""

from __future__ import annotations

import asyncio
from typing import Any

from durin.providers.openai_compat_provider import OpenAICompatProvider
from durin.providers.registry import find_by_name

_TOOLS = [{"type": "function", "function": {"name": "write_file", "description": "w",
           "parameters": {"type": "object", "properties": {"content": {"type": "string"}}}}}]
_MESSAGES = [{"role": "user", "content": "write the report"}]


class _EmptyStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


def _capture(provider: OpenAICompatProvider, monkeypatch) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def create(**kwargs):
        sent.append(kwargs)
        if kwargs.get("stream"):
            return _EmptyStream()
        raise RuntimeError("non-streamed call reached the fake")

    client = type("C", (), {})()
    client.chat = type("Ch", (), {})()
    client.chat.completions = type("Co", (), {"create": staticmethod(create)})()
    monkeypatch.setattr(type(provider), "_client", property(lambda self: client))
    return sent


def _provider(name: str = "zai_coding_plan", extra_body: dict | None = None) -> OpenAICompatProvider:
    return OpenAICompatProvider(api_key="k", default_model="glm-test", spec=find_by_name(name),
                                extra_body=extra_body)


def test_a_streamed_request_with_tools_asks_for_streamed_arguments(monkeypatch):
    provider = _provider()
    sent = _capture(provider, monkeypatch)

    asyncio.run(provider.chat_stream(_MESSAGES, tools=_TOOLS))

    assert sent[0]["extra_body"]["tool_stream"] is True


def test_a_streamed_request_without_tools_is_unchanged(monkeypatch):
    provider = _provider()
    sent = _capture(provider, monkeypatch)

    asyncio.run(provider.chat_stream(_MESSAGES))

    assert "tool_stream" not in (sent[0].get("extra_body") or {})


def test_a_request_that_is_not_streamed_is_unchanged(monkeypatch):
    provider = _provider()
    sent = _capture(provider, monkeypatch)

    asyncio.run(provider.chat(_MESSAGES, tools=_TOOLS))

    assert "tool_stream" not in (sent[0].get("extra_body") or {})


def test_other_providers_are_unchanged(monkeypatch):
    provider = _provider("deepseek")
    sent = _capture(provider, monkeypatch)

    asyncio.run(provider.chat_stream(_MESSAGES, tools=_TOOLS))

    assert "tool_stream" not in (sent[0].get("extra_body") or {})


def test_the_switch_travels_with_the_thinking_switch_and_config_still_wins(monkeypatch):
    provider = _provider(extra_body={"tool_stream": False})
    sent = _capture(provider, monkeypatch)

    asyncio.run(provider.chat_stream(_MESSAGES, tools=_TOOLS, reasoning_effort="high"))

    assert sent[0]["extra_body"]["thinking"] == {"type": "enabled"}
    assert sent[0]["extra_body"]["tool_stream"] is False
