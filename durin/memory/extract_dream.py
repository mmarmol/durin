"""Extract dream (frequent) — the experience → knowledge bridge.

Reads raw conversation turns about an entity and extracts STRUCTURED
ATTRIBUTES, applying them as field author ``dream`` via ``memory_writer``
(dream owns the attribute schema; the agent owns name/aliases/relations/body).
Per-field precedence (user > dream > agent) means a user-set attribute is
never overwritten by extraction.

This is the CORE extractor: ``extract_entity(workspace, ref, turns)``. The
discovery/orchestration (which sessions, which entities, the per-session
cursor) is a thin follow-on layer.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from json_repair import repair_json

from durin.memory.aliases_index import AliasIndex
from durin.memory.entities import SUGGESTED_TYPES_ORDERED
from durin.memory.entity_manifest import build_entity_manifest, full_body_entries
from durin.memory.entity_page import EntityPage
from durin.memory.field_patch import FieldPatch
from durin.memory.llm_invoke import default_llm_invoke, emit_parse_failure
from durin.memory.memory_writer import WriteResult, write_entity
from durin.memory.pins import PIN_TYPES
from durin.memory.query_router import MAX_QUERY_CHARS

# The page types that hold a standing rule. A rule is its text; the occasion
# it was stated on — the ticket, the date, who asked, what is still pending —
# is history, and history belongs on the page about that occasion (an event
# or an artifact). Attributes mined onto a rule from a conversation are that
# history, and a pinned rule renders every attribute into every prompt: one
# chat turn about a rule once took it from 133 to 578 tokens. So the
# attribute stage never mines a rule page, and discovery adds no attribute to
# a rule that already states itself in a body. A rule page discovery creates
# keeps its attributes: there they may be the rule itself ("at most 7
# nodes"), next to a one-line body.
RULE_TYPES = PIN_TYPES


def _rule_with_body(workspace: Path, ref: str) -> bool:
    """True when ``ref`` is an existing rule page whose body states the rule."""
    type_, _, slug = ref.partition(":")
    if type_ not in RULE_TYPES:
        return False
    path = Path(workspace) / "memory" / "entities" / type_ / f"{slug}.md"
    page = EntityPage.from_file(path) if path.is_file() else None
    return page is not None and bool((page.body or "").strip())


def _mine_emit_tool_event(name: str, payload: dict) -> None:
    """Thin wrapper so tests can monkeypatch without patching the real emit."""
    from durin.agent.tools._telemetry import emit_tool_event
    emit_tool_event(name, payload)


__all__ = [
    "PIECE_CHARS", "ProviderError",
    "build_extract_prompt", "parse_attributes", "extract_entity",
    "build_discover_prompt", "parse_discoveries", "discover_entities",
    "mine_learnings",
]

LLMInvoke = Callable[..., Any]

# Characters of conversation one stage prompt carries. The runner cuts a
# session's unread span into pieces of at most this size, so a prompt holds
# its piece whole; only a single message larger than this is cut to it.
PIECE_CHARS = 12000


class ProviderError(Exception):
    """A stage's model call produced no answer: it raised, or the provider
    gave up after its own retries and returned its error text in place of
    one. That is a property of the moment, not of the turns, so the caller
    must not count the turns as read. A reply that cannot be parsed is not
    this: the model read the turns."""


def _ask(llm_invoke: LLMInvoke, prompt: str, model: str | None) -> tuple[str, Any]:
    """Send one stage prompt; returns ``(text, response)``.

    Raises :class:`ProviderError` when the call raises or the response's
    ``finish_reason`` is ``"error"`` — the provider layer reports a failure
    it stopped retrying as a response whose text is the error message, and
    parsing that text would read as "nothing found"."""
    try:
        resp = llm_invoke(prompt, model=model) if model else llm_invoke(prompt)
    except Exception as exc:  # noqa: BLE001 — whatever the call raised, no answer came
        raise ProviderError(str(exc)[:300]) from exc
    raw = resp.text if hasattr(resp, "text") else str(resp)
    if getattr(resp, "finish_reason", "stop") == "error":
        raise ProviderError(raw[:300])
    return raw, resp

_EXTRACT_PROMPT = """You are durin's memory extractor. From the conversation turns \
below, extract STRUCTURED ATTRIBUTES about the entity {ref} ({name}).

Rules:
- Only include facts explicitly stated in the turns. Do not invent or infer.
- Reuse an existing attribute key when the meaning matches (see EXISTING).
- Values are scalars or short lists of scalars — NO prose, NO nested objects.
- Output ONLY a JSON object mapping attribute_key -> value. No markdown, no commentary.

EXISTING ATTRIBUTE KEYS: {existing}

ENTITY BODY (prose the agent wrote — extract structure FROM it too):
{body}

CONVERSATION TURNS:
{turns}

JSON:"""


def build_extract_prompt(page: EntityPage, turns: str) -> str:
    return _EXTRACT_PROMPT.format(
        ref=page.entity_ref,
        name=page.name,
        existing=", ".join(sorted(page.attributes.keys())) or "(none)",
        body=(page.body or "(empty)")[:4000],
        turns=turns[:PIECE_CHARS],
    )


def parse_attributes(raw: str) -> dict[str, Any] | None:
    """Tolerant parse of the LLM's JSON attribute object.

    Strips code fences, repairs small-model JSON quirks, and keeps only
    scalar / list-of-scalar values (drops prose blobs and nested dicts).
    Returns ``None`` when the output cannot be parsed at all (unloadable
    JSON or wrong top-level type) — distinct from ``{}`` for a valid
    object with nothing usable.
    """
    s = raw.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    try:
        obj = json.loads(repair_json(s))
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    out: dict[str, Any] = {}
    for k, v in obj.items():
        if isinstance(v, (str, int, float, bool)):
            out[str(k)] = v
        elif isinstance(v, list) and all(isinstance(x, (str, int, float)) for x in v):
            out[str(k)] = v
    return out


def extract_entity(
    workspace: Path,
    entity_ref: str,
    turns: str,
    *,
    llm_invoke: LLMInvoke | None = None,
    model: str | None = None,
    source_ref: str | None = None,
) -> WriteResult:
    """Extract attributes for ``entity_ref`` from ``turns`` and apply as dream.

    A rule page (``RULE_TYPES``) is never mined, and no model is called for
    it: its text is written by the agent and the learnings stage, and what
    the turns add about it is the history of the occasion.

    A model call that fails raises :class:`ProviderError`."""
    if entity_ref.partition(":")[0] in RULE_TYPES:
        return WriteResult(entity_ref, committed=False, retries=0)
    llm_invoke = llm_invoke or default_llm_invoke
    # The extract dream respects a delete tombstone — it never re-creates
    # an entity the user deleted (the user overrides by explicitly re-authoring).
    from durin.memory.deletion import is_deleted
    if is_deleted(workspace, entity_ref):
        return WriteResult(entity_ref, committed=False, retries=0)
    root = Path(workspace) / "memory"
    type_, _, slug = entity_ref.partition(":")
    page_path = root / "entities" / type_ / f"{slug}.md"
    page = (
        EntityPage.from_file(page_path)
        if page_path.exists()
        else EntityPage(type=type_, name=slug)
    )

    prompt = build_extract_prompt(page, turns)
    raw, resp = _ask(llm_invoke, prompt, model)
    attrs = parse_attributes(raw)
    if attrs is None:
        emit_parse_failure("extract", source=entity_ref, raw=raw,
                           finish_reason=getattr(resp, "finish_reason", None))
        attrs = {}
    if not attrs:
        return WriteResult(entity_ref, committed=False, retries=0)

    now = datetime.now(timezone.utc)
    src = source_ref or "extract_dream"
    patches = [
        FieldPatch(kind="attribute", key=k, value=v, author="dream",
                   source_ref=src, at=now)
        for k, v in attrs.items()
    ]
    result = write_entity(workspace, entity_ref, patches, create=True)
    # Dream telemetry: reuse the legacy event so existing dashboards keep
    # counting consolidations. Best-effort.
    try:
        from durin.agent.tools._telemetry import emit_tool_event
        emit_tool_event("memory.dream.patch_applied", {
            "entity_ref": entity_ref,
            "ops_applied": len(attrs),
            "trigger": "extract",
            "committed": result.committed,
            "source_ref": src,
        })
    except Exception:  # pragma: no cover
        pass
    return result


_DISCOVER_PROMPT = """You are durin's memory discovery pass. From the conversation \
turns below, identify entities (people, organizations, places, projects, topics) that \
carry a DURABLE fact worth remembering long-term, and output them as structured proposals.

Rules:
- Include ONLY durable, identity-defining facts: who/what an entity is, stable roles or
  relationships, lasting preferences, commitments and deadlines, life events.
- EXCLUDE ephemeral task details, transient state, speculation, and small talk.
- EXCLUDE content the user merely SHOWED rather than asserted as their own
  durable fact: third-party quotes or reviews, advertisements/marketing copy,
  transcribed audio samples, and pasted documents. Capture a fact only when the
  user states it about themselves or their world.
- Only facts explicitly stated in the turns. Do not invent or infer.
- Each entity is an object with:
  - "ref": "<type>:<slug>" — lowercase ascii slug; type one of
    {types}
  - "name": the display name
  - "aliases": optional array of OTHER names/spellings for this entity that appear
    in the turns (e.g. the conversation used both "Torrent" and "Torrente"). Do
    not invent names that are not present.
  - "relations": optional array of {{"to": "<type>:<slug>", "type": "<relation>"}}
    linking this entity to ANOTHER entity mentioned in the turns
    (e.g. {{"to": "place:valencia", "type": "located_in"}}).
  - "significance": optional ONE sentence on WHY this entity matters to the user /
    their relationship to it (e.g. "a place the user tracks the weather for").
    Omit it unless the turns state such a reason. Do NOT restate the attributes.
  - "turn": the turn number (the [turn-N] tag) where this entity's durable fact
    appears.
  - "attributes": a JSON object of scalar or short-list values — NO prose, NO nested objects
- Output ONLY a JSON array of these objects. If nothing durable is stated, output [].

KNOWN ENTITIES — reuse, do not duplicate:
If a durable fact below is about an entity in this list, output its EXACT ref
(do not mint a new slug or a different type). Only create a new ref for a
genuinely new entity.

EXISTING ENTITIES:
{existing}

CONVERSATION TURNS:
{turns}

JSON:"""


def build_discover_prompt(turns: str, existing: str = "") -> str:
    return _DISCOVER_PROMPT.format(
        turns=turns[:PIECE_CHARS],
        types="/".join(SUGGESTED_TYPES_ORDERED),
        existing=existing.strip() or "(none yet)",
    )


def parse_discoveries(raw: str) -> list[dict[str, Any]] | None:
    """Tolerant parse of the discovery LLM's JSON array of entity proposals.

    Each item needs a well-formed ``ref`` (``<type>:<slug>``) and a non-empty
    ``name``; ``attributes`` are filtered through :func:`parse_attributes`
    (scalars / lists of scalars only). Optional fields ``aliases``, ``relations``,
    ``significance``, and ``turn`` are included with malformed sub-values dropped.
    Malformed items are dropped, not raised.
    Returns ``None`` when the output cannot be parsed at all (unloadable
    JSON or wrong top-level type) — distinct from ``[]`` for a valid
    array with no usable items.
    """
    s = raw.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    try:
        obj = json.loads(repair_json(s))
    except Exception:
        return None
    if not isinstance(obj, list):
        return None
    out: list[dict[str, Any]] = []
    for item in obj:
        if not isinstance(item, dict):
            continue
        ref = str(item.get("ref") or "").strip()
        name = str(item.get("name") or "").strip()
        if not ref or ":" not in ref or not name:
            continue
        attrs_raw = item.get("attributes")
        attrs = (
            parse_attributes(json.dumps(attrs_raw)) or {}
            if isinstance(attrs_raw, dict) else {}
        )
        aliases = [a.strip() for a in (item.get("aliases") or [])
                   if isinstance(a, str) and a.strip()]
        relations = [
            {"to": r["to"].strip(), "type": str(r.get("type") or "").strip()}
            for r in (item.get("relations") or [])
            if isinstance(r, dict) and isinstance(r.get("to"), str)
            and ":" in r.get("to", "") and str(r.get("type") or "").strip()
        ]
        sig_raw = item.get("significance")
        significance = sig_raw.strip() if isinstance(sig_raw, str) and sig_raw.strip() else None
        turn_raw = item.get("turn")
        # Accept integer-valued floats (small models emit 16.0); reject bools
        # (bool is an int subclass in Python — True/False are not turn numbers)
        # and fractional floats (16.5 has no meaning as a turn index).
        if (isinstance(turn_raw, (int, float))
                and not isinstance(turn_raw, bool)
                and turn_raw > 0
                and float(turn_raw).is_integer()):
            turn = int(turn_raw)
        else:
            turn = None
        out.append({"ref": ref, "name": name, "attributes": attrs,
                    "aliases": aliases, "relations": relations,
                    "significance": significance, "turn": turn})
    return out


def _resolve_semantic_ref(
    workspace: Path, vector_index: object, proposed_ref: str, name: str,
    attributes: dict, *, llm_invoke, model, confidence_threshold: int,
    distance_threshold: float,
) -> str | None:
    """An embedding-near existing same-type entity the judge confirms is the
    same identity as this proposal — else None. Catches a variant-name
    duplicate at birth when lexical name matching missed it. Best-effort:
    any vector/judge failure falls back to None (create).

    The index is the run's start-of-pass snapshot, so an entity created
    earlier in the SAME run isn't visible here — same-run cross-session
    variants are caught by the nightly refine pass instead."""
    from durin.memory.absorb_judge import JudgeError, judge_pair
    from durin.memory.deletion import is_deleted
    from durin.memory.scope import ScopePredicate
    from durin.memory.vector_index import VectorIndex
    type_ = proposed_ref.split(":", 1)[0]
    if not type_:
        return None  # no type to build the entity-pages predicate from
    query = VectorIndex._compose_entity_page_text(
        name=name, aliases=[], body="", attributes=attributes, relations=[])
    try:
        # top_k=5: the nearest few same-type entity-page neighbours (the
        # predicate below asks the index directly, so no in-Python filter
        # is needed to keep those five meaningful).
        rows = vector_index.search(
            query, top_k=5, where=ScopePredicate.entity_pages(type_).vector_where)
    except Exception:  # noqa: BLE001
        return None
    for row in rows:
        ref = row.get("id")
        if not isinstance(ref, str) or ref == proposed_ref:
            continue
        if float(row.get("_distance", 1.0)) > distance_threshold:
            return None  # nearest same-type neighbour already too far
        if is_deleted(workspace, ref):
            continue
        ctype, _, cslug = ref.partition(":")
        candidate = EntityPage.from_file(
            Path(workspace) / "memory" / "entities" / ctype / f"{cslug}.md")
        if candidate is None:
            continue
        transient = EntityPage(type=type_, name=name, attributes=dict(attributes))
        try:
            judged = judge_pair(
                candidate, transient, [], llm_invoke=llm_invoke, model=model,
                canonical_ref=ref, absorbed_ref=proposed_ref)
        except JudgeError:
            return None
        return ref if (judged.verdict == "same"
                       and judged.confidence >= confidence_threshold) else None
    return None


def _has_body(workspace: Path, ref: str) -> bool:
    """Whether ``ref`` names a page with text in its body — a body a
    ``body_replace`` would discard."""
    type_, _, slug = ref.partition(":")
    if not type_ or not slug:
        return False
    path = Path(workspace) / "memory" / "entities" / type_ / f"{slug}.md"
    page = EntityPage.from_file(path) if path.is_file() else None
    return page is not None and bool((page.body or "").strip())


def _page_exists(workspace: Path, ref: str) -> bool:
    type_, _, slug = ref.partition(":")
    if not type_ or not slug:
        return False
    path = Path(workspace) / "memory" / "entities" / type_ / f"{slug}.md"
    # The exact name, not only is_file(): a case-insensitive disk (macOS)
    # reports "Acme.md" for a page stored as "acme.md", but the writer reads
    # pages from git by their exact path, so that ref has no page to update.
    return path.is_file() and path.name in os.listdir(path.parent)


def _resolve_existing_ref(
    index, proposed_ref: str, name: str, *, workspace: Path,
) -> str | None:
    """The single existing same-type entity that already owns this name/slug,
    or None. None when there is no match OR when the match is ambiguous (>1
    existing entity shares the name) — ambiguity defers to refine + the judge,
    preserving deliberate same-name disambiguation (person:marcelo_marmol vs
    person:marcelo_diaz).

    Only a ref that owns a page counts. The alias index also carries the raw
    ``entities:`` refs of session summaries and other entries — display-name
    spellings the model wrote, ``person:Kojiro Kubo`` next to the page
    ``person:kojiro-kubo`` — and such a ref has nothing to update: resolving
    to it made the write fail, and the whole session's extract with it, on
    every run."""
    type_, _, slug = proposed_ref.partition(":")
    matches: set[str] = set()
    for key in (name, slug):
        if not key:
            continue
        for ref in index.lookup(key):
            if (
                ref != proposed_ref
                and ref.split(":", 1)[0] == type_
                and _page_exists(workspace, ref)
            ):
                matches.add(ref)
    return next(iter(matches)) if len(matches) == 1 else None


def discover_entities(
    workspace: Path,
    turns: str,
    *,
    existing_refs: Iterable[str] = (),
    llm_invoke: LLMInvoke | None = None,
    model: str | None = None,
    source_ref: str | None = None,
    alias_index: "AliasIndex | None" = None,
    vector_index: object | None = None,
    confidence_threshold: int = 95,
    semantic_distance_threshold: float = 0.30,
) -> list[dict[str, Any]]:
    """Discover entities mentioned in ``turns`` that the agent did NOT upsert and
    write them as dream-authored pages.

    Skips refs already handled by the precise extract stage (``existing_refs``)
    and refs under a delete tombstone (a user-deleted entity is never re-created).
    Discovered ``name`` is set via ``write_entity(name=...)`` (last-writer-wins,
    so a later agent/user correction simply overwrites it); attributes are
    ``author="dream"`` so user/agent values keep precedence.

    A model call that fails raises :class:`ProviderError`.
    """
    from durin.memory.deletion import is_deleted
    llm_invoke = llm_invoke or default_llm_invoke
    if not turns.strip():
        return []
    skip = set(existing_refs)
    # The manifest query seeds "which existing entities are relevant" — the
    # raw turns text is NOT a query (the router would keep its head, i.e.
    # the OLDEST turns). Pass the most recent window instead, sized to the
    # router's own bound so one constant governs both ends.
    existing = build_entity_manifest(
        workspace, query=turns[-MAX_QUERY_CHARS:], limit=20,
        vector_index=vector_index)
    prompt = build_discover_prompt(turns, existing=existing)
    raw, resp = _ask(llm_invoke, prompt, model)
    proposals = parse_discoveries(raw)
    if proposals is None:
        emit_parse_failure("discover", source=source_ref, raw=raw,
                           finish_reason=getattr(resp, "finish_reason", None))
        proposals = []
    if not proposals:
        return []

    index = alias_index
    if index is None:
        index = AliasIndex(Path(workspace) / "memory")
        index.build()

    now = datetime.now(timezone.utc)
    src = source_ref or "discover_dream"
    out: list[dict[str, Any]] = []
    for prop in proposals:
        ref = prop["ref"]
        if ref in skip or is_deleted(workspace, ref):
            continue
        # Per-entity provenance: tag the turn the fact came from, not the
        # window-end watermark. Fall back to the batch src when absent.
        prop_turn = prop.get("turn")
        if isinstance(prop_turn, int) and prop_turn > 0:
            stem = src.split("/")[-1].split(".md")[0] if "sessions/" in src else None
            entity_src = (f"[[sessions/{stem}.md#turn-{prop_turn}]]"
                          if stem else src)
        else:
            entity_src = src
        patches = [
            FieldPatch(kind="attribute", key=k, value=v, author="dream",
                       source_ref=entity_src, at=now)
            for k, v in prop["attributes"].items()
        ]
        for al in prop.get("aliases", []):
            patches.append(FieldPatch(kind="alias", value=al, author="dream",
                                      source_ref=entity_src, at=now))
        for rel in prop.get("relations", []):
            patches.append(FieldPatch(kind="relation", value=rel, author="dream",
                                      source_ref=entity_src, at=now))
        sig = prop.get("significance")
        if sig:
            patches.append(FieldPatch(kind="body_if_absent", value=sig, author="dream",
                                      source_ref=entity_src, at=now))
        target = _resolve_existing_ref(index, ref, prop["name"], workspace=workspace)
        if target is None and vector_index is not None:
            target = _resolve_semantic_ref(
                workspace, vector_index, ref, prop["name"], prop["attributes"],
                llm_invoke=llm_invoke, model=model,
                confidence_threshold=confidence_threshold,
                distance_threshold=semantic_distance_threshold)
        if _rule_with_body(workspace, target or ref):
            patches = [p for p in patches if p.kind != "attribute"]
        if target is not None:
            # Existing same-type entity already owns this name — update it in
            # place instead of minting a duplicate slug. Leave its name alone.
            result = write_entity(workspace, target, patches, create=False)
            written = target
        else:
            result = write_entity(
                workspace, ref, patches, create=True, name=prop["name"])
            written = ref
        # Best-effort: keep the index current so a later proposal in this same
        # pass resolves against what we just wrote. A failed re-read is harmless
        # — the next call's build() rebuilds the index from disk.
        type_, _, slug = written.partition(":")
        try:
            page = EntityPage.from_file(
                Path(workspace) / "memory" / "entities" / type_ / f"{slug}.md")
        except OSError:
            page = None
        if page is not None:
            index.refresh_for(page, slug)
        out.append({"ref": written, "committed": result.committed})

    try:
        from durin.agent.tools._telemetry import emit_tool_event
        emit_tool_event("memory.dream.discover", {
            "proposed": len(proposals),
            "written": sum(1 for r in out if r["committed"]),
            "skipped": len(proposals) - len(out),
            "refs": [r["ref"] for r in out],
        })
    except Exception:  # pragma: no cover
        pass
    return out


# ---------------------------------------------------------------------------
# mine_learnings — sweep session turns for durable preferences / corrections
# ---------------------------------------------------------------------------

# Only these types may be written by the learnings sweep. This guard prevents
# the sweep from ever creating a person: (principal) or other entity type, even
# if the LLM hallucinates one.
_LEARNING_TYPES = ("feedback", "stance", "practice")
# How many existing learnings the sweep's prompt shows in full.
_LEARNINGS_SHOWN = 40


def _parse_learnings(raw: str) -> list[dict[str, Any]] | None:
    """Tolerant parse of the learnings LLM's JSON array.

    Strips code fences, repairs small-model JSON quirks, and keeps only items
    that are dicts with a colon-bearing ``ref``, a non-empty ``name``, and a
    non-empty ``body``. Malformed items and any non-list output yield ``[]``.
    Returns ``None`` when the output cannot be parsed at all (unloadable
    JSON or wrong top-level type) — distinct from ``[]`` for a valid
    array with no usable items.
    """
    s = raw.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    try:
        obj = json.loads(repair_json(s))
    except Exception:
        return None
    if not isinstance(obj, list):
        return None
    out: list[dict[str, Any]] = []
    for item in obj:
        if not isinstance(item, dict):
            continue
        ref = str(item.get("ref") or "").strip()
        name = str(item.get("name") or "").strip()
        body = str(item.get("body") or "").strip()
        if not ref or ":" not in ref or not name or not body:
            continue
        out.append({"ref": ref, "name": name, "body": body[:400]})
    return out


def mine_learnings(
    workspace: Path,
    text: str,
    *,
    llm_invoke: LLMInvoke | None = None,
    model: str | None = None,
    source_ref: str | None = None,
    alias_index: "AliasIndex | None" = None,
    vector_index: object | None = None,
    confidence_threshold: int = 95,
    semantic_distance_threshold: float = 0.30,
) -> list[dict[str, Any]]:
    """Mine durable learnings (preferences/corrections) from a session-turn span
    and write them as feedback/stance/practice entities.

    The prompt is seeded with existing learning-type entities, full body each,
    so the LLM reuses a known ref instead of minting a new slug. Each proposed
    ref is also resolved against the alias index (and optionally the vector
    index) before writing — a re-worded fact updates the existing entity rather
    than creating a duplicate slug. The refine pass remains the cross-run
    backstop.

    A body is only ever replaced by an answer that was shown it. The seed holds
    a bounded number of pages, so a learning can resolve to a page that was not
    among them; such a learning is not written from the first answer. The span
    is asked again with exactly those pages shown, and only what that second
    answer says about them is written — a page it does not mention keeps its
    body.

    Empty text or an unparseable reply yield []; a model call that fails
    raises :class:`ProviderError`. Never writes a principal or other
    non-learning type.
    """
    from durin.utils.prompt_templates import render_template
    llm_invoke = llm_invoke or default_llm_invoke
    if not text.strip():
        return []
    # The learnings write is a body_replace on the matched ref, so the LLM must
    # see each existing learning's FULL body to refine it rather than overwrite
    # content it never saw (a one-line manifest lost nuance).
    shown_entries = full_body_entries(
        workspace, types=list(_LEARNING_TYPES), limit=_LEARNINGS_SHOWN)
    shown = {ref for ref, _ in shown_entries}

    def _ask_learnings(entries: list[tuple[str, str]]) -> list[dict[str, str]]:
        existing = "\n".join(entry for _, entry in entries)
        prompt = (render_template("agent/consolidator_learnings.md",
                                  existing=existing or "(none yet)")
                  + "\n\nCONVERSATION SPAN:\n" + text[:PIECE_CHARS])
        raw, resp = _ask(llm_invoke, prompt, model)
        parsed = _parse_learnings(raw)
        if parsed is None:
            emit_parse_failure("learnings", source=source_ref, raw=raw,
                               finish_reason=getattr(resp, "finish_reason", None))
            return []
        return parsed

    learnings = _ask_learnings(shown_entries)
    if not learnings:
        return []

    index = alias_index
    if index is None:
        index = AliasIndex(Path(workspace) / "memory")
        index.build()

    now = datetime.now(timezone.utc)
    src = source_ref or "learnings_sweep"
    out: list[dict[str, Any]] = []

    def _resolve(it: dict[str, str]) -> tuple[str, str | None] | None:
        """``(ref to write, existing target or None)``; None for a type the
        sweep never writes."""
        ref = it["ref"]
        if ref.split(":", 1)[0] not in _LEARNING_TYPES:
            return None
        target = _resolve_existing_ref(index, ref, it["name"], workspace=workspace)
        if target is None and vector_index is not None:
            target = _resolve_semantic_ref(
                workspace, vector_index, ref, it["name"], {},
                llm_invoke=llm_invoke, model=model,
                confidence_threshold=confidence_threshold,
                distance_threshold=semantic_distance_threshold)
        return (target or ref), target

    def _write(it: dict[str, str], write_ref: str, target: str | None) -> None:
        result = write_entity(
            workspace, write_ref,
            [FieldPatch(kind="body_replace", value=it["body"], author="dream",
                        source_ref=src, at=now)],
            create=(target is None), name=it["name"])
        # Keep the alias index current so a later proposal in this same sweep
        # resolves against what we just wrote.
        type_, _, slug = write_ref.partition(":")
        page = EntityPage.from_file(
            Path(workspace) / "memory" / "entities" / type_ / f"{slug}.md")
        if page is not None:
            index.refresh_for(page, slug)
        out.append({"ref": write_ref, "committed": result.committed})

    # Pages a learning resolved to whose body the answer was never shown.
    unseen: list[str] = []
    for it in learnings:
        resolved = _resolve(it)
        if resolved is None:
            continue
        write_ref, target = resolved
        if write_ref not in shown and _has_body(workspace, write_ref):
            if write_ref not in unseen:
                unseen.append(write_ref)
            continue
        _write(it, write_ref, target)

    if unseen:
        for it in _ask_learnings(full_body_entries(workspace, refs=unseen)):
            resolved = _resolve(it)
            if resolved is None:
                continue
            write_ref, target = resolved
            # The second answer was asked about these pages only; what it says
            # about anything else was already settled by the first.
            if write_ref in unseen:
                _write(it, write_ref, target)
    try:
        _mine_emit_tool_event("memory.dream.learnings", {
            "proposed": len(learnings),
            "written": sum(1 for r in out if r["committed"]),
            "refs": [r["ref"] for r in out],
            "reasked": len(unseen),
        })
    except Exception:  # pragma: no cover
        pass
    return out
