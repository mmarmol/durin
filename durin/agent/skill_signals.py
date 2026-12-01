"""Hindsight skill-signal extraction — the dream feeds the observation queue.

The agent rarely calls ``skill_observe`` at runtime (judging mid-task whether a
correction *generalizes* is hard), so the observation queue starves. This pass
detects skill **corrections** and coverage **gaps** in HINDSIGHT — from a
session's full turn trajectory, at dream time — and logs them as observations
the daily curation pass consumes. It is the skill analogue of memory's
``discover_entities``: the agent creates by initiative; the dream discovers in
hindsight. Attribution rides the turn-indexed ``skill_calls`` (which skill was
loaded at which turn), so the prompt does not depend on parsing skill bodies.

Detection only — never mutates a skill. ``log_observation`` dedups and the daily
curation judge (recurrence-weighted, content-judging) decides what to act on.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Callable

from json_repair import repair_json

logger = logging.getLogger(__name__)

LLMInvoke = Callable[..., Any]

_VALID_KINDS = ("correction", "gap")

_SKILL_SIGNAL_PROMPT = """You are durin's skill-signal pass. From the conversation \
turns below, identify SKILL feedback worth acting on later — ONLY signals that \
GENERALIZE to future runs, never one-off task nitpicks.

Two kinds:
- "correction": while a skill was loaded (see "SKILLS LOADED" and the SKILL.md \
read in the turns), the user corrected or redirected the output in a way that \
means the SKILL ITSELF should change — or one of the skill's scripts failed \
(marked "script failed") because of the skill itself: a wrong default, a \
missing API, a wrong column or path. Set "skill" to that skill's name and \
say in the improvement what made it work, if the turns show it.
- "gap": the agent completed a multi-step procedure that NO existing skill \
covers and that is likely to recur. Set "skill" to "new:<short-working-name>".

Rules:
- Only signals that generalize. A correction specific to THIS task (a particular \
value, name, or one-off preference) is NOT a skill signal — skip it.
- A gap is only for work no skill covers. Check SKILLS CLOSEST TO THIS \
CONVERSATION first — the installed skills nearest to these turns, each with \
its whole description — then EXISTING SKILLS. If one covers the work, even in \
part or under another name, report a "correction" on that skill instead; a \
procedure carried out without loading the skill that covers it is not a gap. If a gap under \
GAPS ALREADY FLAGGED is the same procedure, use its name. At most one gap per \
procedure.
- Ground every signal in the turns. Do not invent.
- For a gap, the improvement states only what the turns show working in the \
end — the commands, queries and names that succeeded — never an attempt that \
failed or a guess the turns did not confirm.
- Each signal is an object with:
  - "skill": the loaded skill's name, or "new:<working-name>" for a gap
  - "kind": "correction" or "gap"
  - "issue": what happened — specific enough to act on weeks later
  - "improvement": the concrete change to the skill (or scope for a new one)
- Output ONLY a JSON array of these objects. If nothing generalizes, output [].

SKILLS LOADED (name @ turn):
{loads}

SKILLS CLOSEST TO THIS CONVERSATION (name: whole description):
{closest}

EXISTING SKILLS (name: what it covers):
{catalog}

GAPS ALREADY FLAGGED (not a skill):
{open_gaps}

CONVERSATION TURNS:
{turns}

JSON:"""

# Bounds on the catalog the pass reads: every skill by name, each described
# in a line, without letting a large catalog crowd out the turns. The names
# are never cut — a skill the pass cannot see reads as a gap — so when the
# catalog outgrows the budget it is the descriptions that shrink, all alike.
#
# The budget follows the model: a fixed one left each of some 150 skills
# twenty-odd characters of description on a model with a million tokens of
# room, and the pass logged gaps for procedures those skills covered. It is a
# share of the memory model's context window, never less than the floor, so a
# small model still gets the shrunken list and a large one the whole text.
_CATALOG_DESCRIPTION_CHARS = 1024
_CATALOG_CHARS = 8000
_CATALOG_WINDOW_SHARE = 0.05
_CHARS_PER_TOKEN = 3
# Below this a description is too short to say anything; the name stands alone.
_CATALOG_DESCRIPTION_FLOOR = 20
_OPEN_GAPS_SHOWN = 20
# The skills shown in full whatever the catalog's size: the nearest to the turns.
_CLOSEST_SKILLS = 8


def _catalog_budget() -> int:
    """Characters the catalog may take: a share of the memory model's window."""
    try:
        from durin.config.loader import load_config
        from durin.memory.model_resolve import resolve_aux_preset
        from durin.providers.factory import preset_context_window

        config = load_config()
        window = preset_context_window(config, resolve_aux_preset(config, purpose="memory"))
    except Exception:  # noqa: BLE001 — no usable config: the floor
        return _CATALOG_CHARS
    return max(_CATALOG_CHARS, int(window * _CHARS_PER_TOKEN * _CATALOG_WINDOW_SHARE))


def _catalog_text(workspace: Path, budget: int | None = None) -> str:
    from durin.agent.skills_store import list_skills_info

    budget = _catalog_budget() if budget is None else budget
    skills = sorted(
        ((str(info["name"]), " ".join(str(info.get("description") or "").split()))
         for info in list_skills_info(workspace)),
        key=lambda s: s[0])
    if not skills:
        return "(none)"
    # "- name: description\n" — what the names alone cost, then what is left
    # for each description.
    names_cost = sum(len(name) + 5 for name, _ in skills)
    allowance = min(_CATALOG_DESCRIPTION_CHARS,
                    max(0, (budget - names_cost) // len(skills)))
    if allowance < _CATALOG_DESCRIPTION_FLOOR:
        allowance = 0
    lines = []
    for name, desc in skills:
        desc = desc[:allowance].rstrip()
        lines.append(f"- {name}: {desc}" if desc else f"- {name}")
    return "\n".join(lines)


def _open_gaps_text(workspace: Path) -> str:
    """The gaps the pass may name again, one line per working name, most
    recently seen first: the open ones and the ones that were turned down. A
    gap it is not shown gets a fresh name when the procedure comes back —
    an open one then never counts as seen twice, and a turned-down one
    starts over as if it were new."""
    from durin.agent.skill_observations import closed_gaps, open_gaps

    gaps = sorted(open_gaps(workspace) + closed_gaps(workspace),
                  key=lambda g: str(g.get("last_seen") or ""), reverse=True)
    return "\n".join(f"- {str(gap['skill'])[4:]}: {str(gap.get('issue') or '')[:120]}"
                     for gap in gaps[:_OPEN_GAPS_SHOWN]) or "(none)"


_GAP_MATCH_PROMPT = """A NEW GAP was just flagged: a multi-step procedure no \
installed skill covers. Below it are the gaps ALREADY FLAGGED. Decide whether \
the new gap is the SAME PROCEDURE as one of them.

It is the same procedure when ONE skill would be the right home for both: \
they answer the same kind of question about the same feature or object, so \
a person looking for help with either would open the same skill. One \
occurrence may have needed other evidence, another branch or extra steps — \
a skill holds those as variants. A different customer, ticket, date or \
wording is still the same procedure.

It is NOT the same procedure when the two only share a tool, a data source, \
a channel or a broad product area: two different questions that both end in \
a log search are two procedures.

Answer with the exact name of the matching flagged gap, alone on one line, or \
NONE when no flagged gap is the same procedure.

NEW GAP
{new}

GAPS ALREADY FLAGGED
{flagged}
"""

# What one gap may take of the matching prompt: enough to carry the procedure
# (the improvement text), not the whole incident narrative.
_GAP_MATCH_FIELD_CHARS = 1200


def _flagged_gaps(workspace: Path) -> list[dict]:
    """The gaps a new one may be a recurrence of: the open ones and the ones
    turned down, most recently seen first."""
    from durin.agent.skill_observations import closed_gaps, open_gaps

    gaps = sorted(open_gaps(workspace) + closed_gaps(workspace),
                  key=lambda g: str(g.get("last_seen") or ""), reverse=True)
    return gaps[:_OPEN_GAPS_SHOWN]


def _gap_block(name: str, issue: str, improvement: str) -> str:
    return (f"name: {name}\n"
            f"what happened: {issue[:_GAP_MATCH_FIELD_CHARS]}\n"
            f"procedure: {improvement[:_GAP_MATCH_FIELD_CHARS]}")


def match_flagged_gap(workspace: Path, signal: dict, *,
                      llm_invoke: LLMInvoke, model: str | None = None) -> str | None:
    """The ref of the flagged gap that ``signal`` is a recurrence of, or None.

    A gap is authored into a skill once it was seen on separate occasions, and
    occasions are counted per working name. The pass that flags a gap is
    asked to reuse the name of a flagged gap, but it writes a name that fits
    the conversation in front of it, so the same procedure came back under a
    second name and never counted as seen twice. Here the question is asked
    on its own, with each flagged gap's whole text, and the answer is a name
    from the list or nothing: anything else, and any failure, leaves the
    signal under the name it came with.

    No call is made when the signal already carries a flagged gap's name, or
    when nothing is flagged.
    """
    from durin.agent.skill_retirements import name_key
    from durin.memory.llm_invoke import LLMResponse

    by_key = {name_key(str(g["skill"])[4:]): g for g in _flagged_gaps(workspace)}
    if not by_key or name_key(str(signal["skill"])[4:]) in by_key:
        return None
    prompt = _GAP_MATCH_PROMPT.format(
        new=_gap_block(str(signal["skill"])[4:], signal["issue"], signal["improvement"]),
        flagged="\n\n".join(
            _gap_block(str(g["skill"])[4:], str(g.get("issue") or ""),
                       str(g.get("improvement") or ""))
            for g in by_key.values()))
    try:
        resp = llm_invoke(prompt, model=model) if model else llm_invoke(prompt)
    except Exception as exc:  # noqa: BLE001 — a missed match costs one occasion
        logger.warning("gap matching failed; the gap keeps its own name: %s", exc)
        return None
    raw = resp.text if isinstance(resp, LLMResponse) else str(resp)
    lines = [ln.strip().strip("`*\"' ").removeprefix("new:") for ln in raw.splitlines()]
    answer = next((ln for ln in reversed(lines) if ln), "")
    match = by_key.get(name_key(answer)) if _safe_gap_name(answer) else None
    return str(match["skill"]) if match else None


def _safe_gap_name(text: str) -> bool:
    """Whether the answer can be a working name at all (NONE and prose are not)."""
    return bool(text) and text.upper() != "NONE" and " " not in text


def build_skill_signal_prompt(turns: str, skill_loads: list[dict], *,
                              catalog: str = "(none)", open_gaps: str = "(none)",
                              closest: str = "(none)") -> str:
    # A skill counts as loaded whether the agent opened it with skill_view or
    # read its SKILL.md directly; missing either makes a covered procedure
    # look like a gap. A run of one of its scripts shows with its outcome, so
    # a script that keeps failing reaches the skill as feedback.
    entries: list[str] = []
    for c in skill_loads:
        if not c.get("skill"):
            continue
        if c.get("op") in ("read", "view"):
            entries.append(f"{c.get('skill')}@{c.get('turn')}")
        elif c.get("op") == "run":
            outcome = {True: "script ran", False: "script failed"}.get(
                c.get("ok"), "script ran, outcome unknown")
            entries.append(f"{c.get('skill')}@{c.get('turn')} ({outcome})")
    loads = ", ".join(entries) or "(none recorded)"
    # Tail-truncate: a correction lands AT THE END of an interaction (the user
    # reacts to what the agent just did), so keep the most recent turns — unlike
    # entity discovery, which head-truncates because identity facts come early.
    return _SKILL_SIGNAL_PROMPT.format(loads=loads, catalog=catalog, open_gaps=open_gaps,
                                       closest=closest,
                                       turns=turns[-12000:])


def parse_skill_signals(raw: str) -> list[dict]:
    """Tolerant parse of the LLM's JSON array of skill-signal proposals.

    Each item needs a valid ``kind`` (correction|gap) and non-empty
    ``skill``/``issue``/``improvement``; a ``gap`` is normalized to a
    ``new:<name>`` skill ref and a ``correction`` may not be a ``new:`` ref.
    Malformed items are dropped, not raised.
    """
    s = raw.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    try:
        obj = json.loads(repair_json(s))
    except (ValueError, TypeError):
        return []
    if not isinstance(obj, list):
        return []
    out: list[dict] = []
    for item in obj:
        if not isinstance(item, dict):
            continue
        skill = str(item.get("skill", "")).strip()
        kind = str(item.get("kind", "")).strip()
        issue = str(item.get("issue", "")).strip()
        improvement = str(item.get("improvement", "")).strip()
        if kind not in _VALID_KINDS or not skill or not issue or not improvement:
            continue
        if kind == "gap" and not skill.startswith("new:"):
            skill = f"new:{skill}"
        if kind == "correction" and skill.startswith("new:"):
            continue
        out.append({"skill": skill, "kind": kind,
                    "issue": issue, "improvement": improvement})
    return out


def discover_skill_signals(
    workspace: Path,
    turns: str,
    *,
    skill_loads: list[dict] | None = None,
    llm_invoke: LLMInvoke | None = None,
    model: str | None = None,
    session: str | None = None,
    vector_index: Any | None = None,
) -> list[dict]:
    """Detect skill corrections/gaps in ``turns`` and log them as observations.

    Returns the list of logged signals (``{skill, kind, id}``). Empty ``turns``
    makes no LLM call. Each logged signal is deduped by ``log_observation``.
    """
    from durin.agent.skill_observations import log_observation
    from durin.memory.llm_invoke import LLMResponse, default_llm_invoke

    llm_invoke = llm_invoke or default_llm_invoke
    if not turns.strip():
        return []
    from durin.agent.skill_lookup import closest_skills_text

    prompt = build_skill_signal_prompt(
        turns, skill_loads or [],
        catalog=_catalog_text(workspace), open_gaps=_open_gaps_text(workspace),
        closest=closest_skills_text(workspace, turns, limit=_CLOSEST_SKILLS,
                                    vector_index=vector_index) or "(none)")
    resp = llm_invoke(prompt, model=model) if model else llm_invoke(prompt)
    raw = resp.text if isinstance(resp, LLMResponse) else str(resp)
    signals = parse_skill_signals(raw)

    # A gap that is a flagged gap under another name takes that gap's name,
    # so the sighting counts as one more occasion of it. Asked before the
    # store is touched: the model call must not hold the store's lock.
    matched = 0
    for sig in signals:
        if sig["kind"] != "gap":
            continue
        ref = match_flagged_gap(workspace, sig, llm_invoke=llm_invoke, model=model)
        if ref:
            sig["skill"] = ref
            matched += 1

    logged: list[dict] = []
    for sig in signals:
        r = log_observation(
            workspace, skill=sig["skill"], kind=sig["kind"],
            issue=sig["issue"], improvement=sig["improvement"], session=session)
        # A sighting noted on a turned-down gap opened nothing.
        if r.get("ok") and not r.get("closed"):
            logged.append({**sig, "id": r.get("id")})

    try:
        from durin.agent.tools._telemetry import emit_tool_event
        emit_tool_event("memory.dream.skill_signals", {
            "proposed": len(signals), "logged": len(logged),
            "gaps_matched": matched,
            "skills": [s["skill"] for s in logged]})
    except Exception:  # pragma: no cover — telemetry must never break the dream
        pass
    return logged
