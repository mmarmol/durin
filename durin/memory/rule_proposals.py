"""Shorter versions of the pinned rules, proposed by the dream and decided by a
person.

Every pinned rule is rendered into every prompt, so its length is paid on
every turn. Rules grow: a merge appends the absorbed page's text, the agent
appends what a person adds in conversation, and a learning written over a
person's text is appended rather than replacing it. Nothing in that path
shortens a rule again.

The nightly pass asks a model, once per version of each pinned rule, for the
shortest text that keeps every instruction: the attributes that are part of
the rule folded in, the history of how it came to be left out. A version that
saves enough is recorded as a proposal; the rule is not changed. A person
reads the current rule next to the proposed one and accepts or rejects it.

Accepting rewrites the rule as a person: the proposed text becomes its body
and every attribute but the pin flag is removed, so the page renders exactly
the text that was approved. A person's text outranks the dream's, so no later
pass rewrites it silently — what the dream learns afterwards is appended and
shows up as a new, longer version, which gets its own proposal. Rejecting
records the version, and that version is not proposed again; the rule changing
is what brings a new proposal.

A proposal is tied to the version of the rule it was made from. When the rule
changes, or stops being pinned, the proposal is dropped, and accepting one
whose rule has changed is refused.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from durin.memory.entity_page import EntityPage
from durin.memory.field_patch import FieldPatch
from durin.memory.memory_writer import write_entity
from durin.memory.pins import PIN_KEY, PIN_TYPES, pin_cost, pin_owner
from durin.memory.principal import _render_pinned_block
from durin.utils.atomic_write import atomic_write_text

__all__ = [
    "MIN_RULE_TOKENS", "MIN_SAVED_TOKENS", "MAX_KEPT_RATIO",
    "accept_proposal", "list_proposals", "reject_proposal", "run_rule_proposals_pass",
    "version",
]

LLMInvoke = Callable[..., Any]

_STORE = ".rule_proposals.json"

# A rule this short is not worth a model call: a shorter wording saves a few
# tokens at most.
MIN_RULE_TOKENS = 60
# A proposal must save at least this many tokens, and keep at most this share
# of the rule's cost: a rewording that saves a handful of tokens is not worth
# a person's review.
MIN_SAVED_TOKENS = 20
MAX_KEPT_RATIO = 0.8

_KEEP = "KEEP"

_PROMPT = """You are condensing one standing rule that durin injects into EVERY \
prompt, so every word of it is paid on every turn. Rewrite it as the shortest \
text that still gives every instruction it gives today.

- Keep every instruction, constraint, exception and value a reader must act on: \
numbers, limits, field names, commands, channels, defaults, phrases to match.
- Fold into the text each ATTRIBUTE below that is part of the rule. Leave out what \
is history about how the rule came to be: tickets, dates, incidents, who reported \
it, quotes of the correction, pending decisions, whether it is pinned.
- Leave out markers like <!-- ... -->.
- Write in the language of the rule text. Plain imperative sentences; no heading, \
no preamble.
- If it cannot be made shorter without losing an instruction, answer exactly: KEEP

Output ONLY the rewritten rule text.

RULE NAME: {name}

ATTRIBUTES:
{attributes}

RULE TEXT:
{body}
"""


# --- the store -----------------------------------------------------------------


def _path(workspace: Path) -> Path:
    return Path(workspace) / "memory" / _STORE


def _lock(workspace: Path) -> AbstractContextManager:
    """Cross-process lock around every read-modify-write of the store: the
    nightly pass, the API and the CLI all change it, and an unlocked rewrite
    would drop a person's decision made in between."""
    from durin.utils.file_lock import cross_process_lock
    return cross_process_lock(Path(workspace) / "memory" / ".rule_proposals")


def _load(workspace: Path) -> dict[str, Any]:
    p = _path(workspace)
    data: dict[str, Any] = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    if not isinstance(data, dict):
        data = {}
    return {
        "proposals": [r for r in data.get("proposals") or [] if isinstance(r, dict)],
        # ref -> the version of the rule last shown to the model
        "checked": dict(data.get("checked") or {}),
        # ref -> versions a person rejected a proposal for
        "rejected": {k: list(v) for k, v in (data.get("rejected") or {}).items()},
    }


def _save(workspace: Path, data: dict[str, Any]) -> None:
    p = _path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(p, json.dumps(data, indent=2, ensure_ascii=False))


# --- the rules -----------------------------------------------------------------


def version(page: EntityPage) -> str:
    """The version of a rule: a hash of exactly what the prompt carries for it."""
    return hashlib.sha256(_render_pinned_block(page).encode("utf-8")).hexdigest()[:16]


def _rule_text(page: EntityPage, body: str) -> EntityPage:
    """The page as it renders once ``body`` is accepted: that text alone."""
    flag = {PIN_KEY: page.attributes[PIN_KEY]} if PIN_KEY in page.attributes else {}
    return replace(page, body=body, attributes=flag)


def _pinned_rules(workspace: Path):
    root = Path(workspace) / "memory" / "entities"
    for t in PIN_TYPES:
        d = root / t
        if not d.is_dir():
            continue
        for md in sorted(d.glob("*.md")):
            page = EntityPage.from_file(md)
            if page is not None and (page.attributes or {}).get(PIN_KEY):
                yield f"{t}:{md.stem}", page


def _load_page(workspace: Path, ref: str) -> EntityPage | None:
    t, _, slug = ref.partition(":")
    path = Path(workspace) / "memory" / "entities" / t / f"{slug}.md"
    return EntityPage.from_file(path) if path.is_file() else None


def _clean(text: str) -> str:
    s = text.strip()
    m = re.fullmatch(r"```[a-zA-Z]*\s*(.*?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    return re.sub(r"<!--.*?-->", "", s, flags=re.DOTALL).strip()


def _ask(page: EntityPage, llm_invoke: LLMInvoke, model: str | None) -> str | None:
    """The model's shorter text for ``page``; ``""`` when it says the rule is
    as short as it gets or its answer was cut off; ``None`` when no answer
    came (the version is then asked again on the next run)."""
    attrs = {k: v for k, v in (page.attributes or {}).items() if k != PIN_KEY}
    prompt = _PROMPT.format(
        name=page.name,
        attributes="\n".join(f"- {k}: {v}" for k, v in attrs.items()) or "(none)",
        body=(page.body or "").strip() or "(empty)",
    )
    try:
        resp = llm_invoke(prompt, model=model) if model else llm_invoke(prompt)
    except Exception as exc:  # noqa: BLE001 — a failed call is retried next run
        logger.warning("rule proposals: model call failed: {}", str(exc)[:200])
        return None
    reason = getattr(resp, "finish_reason", "stop")
    if reason == "error":
        return None
    if reason == "length":   # cut short: not a text to propose, and not worth retrying
        return ""
    text = _clean(resp.text if hasattr(resp, "text") else str(resp))
    return "" if text.upper() == _KEEP else text


def run_rule_proposals_pass(
    workspace: Path,
    *,
    llm_invoke: LLMInvoke | None = None,
    model: str | None = None,
    max_seconds: float | None = None,
) -> dict[str, Any]:
    """Propose a shorter version of each pinned rule whose current version
    has not been looked at yet.

    A rule below ``MIN_RULE_TOKENS``, or one whose version a person rejected,
    is not sent to the model. A proposal is kept only when it saves at least
    ``MIN_SAVED_TOKENS`` and keeps at most ``MAX_KEPT_RATIO`` of the cost.
    Proposals for a rule that changed or is no longer pinned are dropped."""
    if llm_invoke is None:
        from durin.memory.llm_invoke import default_llm_invoke
        llm_invoke = default_llm_invoke
    t0 = time.perf_counter()
    rules = dict(_pinned_rules(workspace))
    current = {ref: version(page) for ref, page in rules.items()}

    with _lock(workspace):
        data = _load(workspace)
        kept = [r for r in data["proposals"] if current.get(r.get("ref")) == r.get("version")]
        dropped = len(data["proposals"]) - len(kept)
        data["proposals"] = kept
        _save(workspace, data)
    pending = {r["ref"] for r in kept}

    asked = proposed = 0
    for ref, page in rules.items():
        if max_seconds is not None and time.perf_counter() - t0 > max_seconds:
            break
        v = current[ref]
        if ref in pending or data["checked"].get(ref) == v or v in data["rejected"].get(ref, []):
            continue
        before = pin_cost(page)
        if before < MIN_RULE_TOKENS:
            continue
        text = _ask(page, llm_invoke, model)
        if text is None:
            continue
        asked += 1
        after = pin_cost(_rule_text(page, text)) if text else before
        good = bool(text) and before - after >= MIN_SAVED_TOKENS and after <= before * MAX_KEPT_RATIO
        with _lock(workspace):
            data = _load(workspace)
            data["checked"][ref] = v
            if good and not any(r.get("ref") == ref for r in data["proposals"]):
                data["proposals"].append({
                    "id": uuid.uuid4().hex[:12],
                    "ref": ref,
                    "name": page.name,
                    "owner": pin_owner(page) or "auto",
                    "version": v,
                    "current": _render_pinned_block(page),
                    "proposed": text,
                    "tokens_before": before,
                    "tokens_after": after,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                })
                proposed += 1
            _save(workspace, data)

    out = {"pinned": len(rules), "asked": asked, "proposed": proposed,
           "dropped": dropped, "pending": len(_load(workspace)["proposals"]),
           "duration_ms": int((time.perf_counter() - t0) * 1000)}
    try:
        from durin.agent.tools._telemetry import emit_tool_event
        emit_tool_event("memory.dream.rule_proposals", out)
    except Exception:  # pragma: no cover — telemetry never breaks the dream
        pass
    return out


def list_proposals(workspace: Path) -> list[dict[str, Any]]:
    """The proposals waiting on a person, oldest first."""
    return sorted(_load(workspace)["proposals"], key=lambda r: str(r.get("created_at", "")))


def accept_proposal(workspace: Path, proposal_id: str, *, source: str) -> dict[str, Any]:
    """Rewrite the rule as the proposal says, as a person.

    Returns ``{"ok": True, "ref", "tokens"}``, or ``{"error": "not_found"}``,
    or ``{"error": "stale"}`` when the rule changed or was removed since the
    proposal was made (the proposal is dropped then)."""
    with _lock(workspace):
        data = _load(workspace)
        rec = next((r for r in data["proposals"] if r.get("id") == proposal_id), None)
        if rec is None:
            return {"error": "not_found"}
        ref = rec["ref"]
        page = _load_page(workspace, ref)
        if page is None or version(page) != rec["version"]:
            data["proposals"].remove(rec)
            _save(workspace, data)
            return {"error": "stale", "ref": ref}
        now = datetime.now(timezone.utc)
        patches = [FieldPatch(kind="body_replace", value=rec["proposed"], author="user",
                              source_ref=source, at=now)]
        patches += [FieldPatch(kind="attribute_unset", key=k, author="user",
                               source_ref=source, at=now)
                    for k in page.attributes if k != PIN_KEY]
        write_entity(workspace, ref, patches, create=False)
        after = _load_page(workspace, ref)
        data["proposals"].remove(rec)
        if after is not None:
            data["checked"][ref] = version(after)
        _save(workspace, data)
    # A shorter rule frees budget: let the nightly pass's own choice refit.
    from durin.memory.always_on_dream import run_always_on_pass
    from durin.memory.pins import configured_budget
    run_always_on_pass(workspace, token_budget=configured_budget())
    return {"ok": True, "ref": ref,
            "tokens": pin_cost(after) if after is not None else rec["tokens_after"]}


def reject_proposal(workspace: Path, proposal_id: str) -> dict[str, Any]:
    """Drop the proposal; the same version of the rule is not proposed again."""
    with _lock(workspace):
        data = _load(workspace)
        rec = next((r for r in data["proposals"] if r.get("id") == proposal_id), None)
        if rec is None:
            return {"error": "not_found"}
        data["proposals"].remove(rec)
        seen = data["rejected"].setdefault(rec["ref"], [])
        if rec["version"] not in seen:
            seen.append(rec["version"])
        _save(workspace, data)
    return {"ok": True, "ref": rec["ref"]}
