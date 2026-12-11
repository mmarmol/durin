"""Who owns a page's place in the always-on guidance, and the one door a
person's choice comes through.

The pinned block of every prompt lists the pages whose ``always_on``
attribute is true. Two parties set that attribute. The nightly pass fills the
budget by itself with what it finds, and may take its own choices back. A
person — in the dashboard, or by telling the agent — pins or unpins a page on
purpose, and that choice stands: the pass never sets or clears it, and it
never pins a page a person unpinned.

The owner is read from the attribute's own provenance entry, the record every
attribute write leaves: an entry authored ``user`` is a person's choice, any
other is the pass's. A person's entry outranks the pass's in the writer, so
the pass cannot overwrite it even by mistake.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from durin.memory.entity_page import EntityPage
from durin.memory.field_patch import FieldPatch
from durin.memory.memory_writer import write_entity
from durin.memory.principal import _render_pinned_block
from durin.utils.helpers import estimate_text_tokens

__all__ = [
    "PIN_KEY", "PIN_TYPES", "configured_budget", "merged_pin", "pin_cost",
    "pin_entry", "pin_overview", "pin_owner", "pin_state", "set_pin",
]

PIN_KEY = "always_on"

# The page types that can be pinned: standing behavioural guidance, never
# facts about a person or a company.
PIN_TYPES = ("stance", "practice", "feedback")

_DEFAULT_BUDGET = 1500


def configured_budget() -> int:
    """``memory.dream.always_on_token_budget``, or its default when no config
    can be read (tests, ad-hoc tools)."""
    try:
        from durin.config.loader import load_config

        return int(load_config().memory.dream.always_on_token_budget)
    except Exception:  # noqa: BLE001
        return _DEFAULT_BUDGET


def pin_entry(page: EntityPage) -> dict | None:
    """The provenance entry of the page's pin flag, when it has one."""
    entry = ((page.provenance or {}).get("attributes") or {}).get(PIN_KEY)
    return entry if isinstance(entry, dict) else None


def pin_owner(page: EntityPage) -> str | None:
    """``"person"`` when a person set the flag — on or off — ``"auto"`` when
    the nightly pass did or nothing records who, ``None`` when the page
    carries no flag at all."""
    if PIN_KEY not in (page.attributes or {}):
        return None
    entry = pin_entry(page)
    return "person" if entry and entry.get("author") == "user" else "auto"


def pin_cost(page: EntityPage) -> int:
    """Tokens the page takes in the pinned block."""
    return estimate_text_tokens(_render_pinned_block(page))


def merged_pin(canonical: EntityPage, absorbed: EntityPage) -> tuple[bool, dict | None] | None:
    """The pin flag of a page that absorbs another, with its provenance entry.

    The flag is one fact made of a value and of who set it, so the two travel
    together. A person's choice beats the pass's; the surviving page's own
    choice beats the absorbed page's when both are a person's. Between two
    flags the pass set, pinned wins: the text of a pinned rule now lives in
    the surviving page, and an "off" the pass wrote on that page earlier only
    meant the budget was full that night. ``None`` when neither page carries
    a flag.
    """
    sides = [(p, pin_owner(p)) for p in (canonical, absorbed)]
    sides = [(p, owner) for p, owner in sides if owner is not None]
    if not sides:
        return None
    people = [p for p, owner in sides if owner == "person"]
    if people:
        chosen = people[0]
    else:
        chosen = next((p for p, _ in sides if p.attributes.get(PIN_KEY)), sides[0][0])
    return bool(chosen.attributes.get(PIN_KEY)), pin_entry(chosen)


def _pages(workspace: Path):
    root = Path(workspace) / "memory" / "entities"
    for t in PIN_TYPES:
        d = root / t
        if not d.is_dir():
            continue
        for md in sorted(d.glob("*.md")):
            page = EntityPage.from_file(md)
            if page is not None:
                yield f"{t}:{md.stem}", page


def _load(workspace: Path, ref: str) -> EntityPage | None:
    t, _, slug = ref.partition(":")
    path = Path(workspace) / "memory" / "entities" / t / f"{slug}.md"
    return EntityPage.from_file(path) if path.is_file() else None


def pin_state(ref: str, page: EntityPage) -> dict[str, Any]:
    """One page's pin, for the page's own view."""
    return {
        "eligible": ref.partition(":")[0] in PIN_TYPES,
        "pinned": bool((page.attributes or {}).get(PIN_KEY)),
        "owner": pin_owner(page),
        "tokens": pin_cost(page),
    }


def pin_overview(workspace: Path, token_budget: int | None = None) -> dict[str, Any]:
    """Every pinned page with its cost and owner, and the budget they share.

    ``over_budget`` is true when the pages people pinned cost more than the
    budget by themselves: they all stay — a person's choice is not dropped —
    and the pass pins nothing of its own until there is room."""
    budget = configured_budget() if token_budget is None else int(token_budget)
    pins = []
    for ref, page in _pages(workspace):
        if not (page.attributes or {}).get(PIN_KEY):
            continue
        pins.append({"ref": ref, "name": page.name, "type": ref.partition(":")[0],
                     "tokens": pin_cost(page), "owner": pin_owner(page)})
    pins.sort(key=lambda p: (p["owner"] != "person", p["ref"]))
    person_tokens = sum(p["tokens"] for p in pins if p["owner"] == "person")
    return {
        "budget": budget,
        "tokens": sum(p["tokens"] for p in pins),
        "person_tokens": person_tokens,
        "over_budget": person_tokens > budget,
        "pins": pins,
    }


def set_pin(workspace: Path, ref: str, pinned: bool, *, source: str,
            token_budget: int | None = None) -> dict[str, Any]:
    """Record a person's choice to pin or unpin ``ref``, then let the pass
    refit its own pins around it.

    ``source`` says where the choice came from (the dashboard, or the session
    turn in which the person asked the agent). A pin is refused when the
    pages people pinned would no longer fit the budget together: something
    has to be unpinned first, and that is the person's call, not a silent
    drop. Returns ``{"ok": True, ...overview}`` or ``{"error": code, ...}``
    with ``not_found``, ``not_eligible`` or ``over_budget``.
    """
    workspace = Path(workspace)
    budget = configured_budget() if token_budget is None else int(token_budget)
    if ref.partition(":")[0] not in PIN_TYPES:
        return {"error": "not_eligible", "types": list(PIN_TYPES)}
    page = _load(workspace, ref)
    if page is None:
        return {"error": "not_found"}
    if pinned:
        cost = pin_cost(page)
        # The person's other pins, named: a refusal asks them to take one
        # out, and they can only choose from a list they are shown.
        person_pins = [{"ref": r, "name": p.name, "tokens": pin_cost(p)}
                       for r, p in _pages(workspace)
                       if r != ref and p.attributes.get(PIN_KEY) and pin_owner(p) == "person"]
        others = sum(p["tokens"] for p in person_pins)
        if cost + others > budget:
            return {"error": "over_budget", "tokens": cost, "person_tokens": others,
                    "budget": budget, "person_pins": person_pins}
    try:
        # A curation write: the choice says where the page is shown, not what
        # it says, so the page keeps its date and its author.
        write_entity(
            workspace, ref,
            [FieldPatch(kind="attribute", key=PIN_KEY, value=bool(pinned), author="user",
                        source_ref=source, at=datetime.now(timezone.utc))],
            create=False, curation=True)
    except FileNotFoundError:
        return {"error": "not_found"}
    from durin.memory.always_on_dream import run_always_on_pass

    run_always_on_pass(workspace, token_budget=budget)
    return {"ok": True, "ref": ref, "pinned": bool(pinned),
            **pin_overview(workspace, budget)}
