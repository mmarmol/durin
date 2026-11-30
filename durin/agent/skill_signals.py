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
            "skills": [s["skill"] for s in logged]})
    except Exception:  # pragma: no cover — telemetry must never break the dream
        pass
    return logged
