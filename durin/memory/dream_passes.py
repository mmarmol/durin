"""Cron entry points for the memory dream passes.

There is ONE dream cron — ``memory_dream`` (daily, ``memory.dream.cron``) — plus
the reactive triggers (post-compaction / session-close, ``ReactiveDreamGate``),
which run the extract pass only. The daily cron runs, in order: extract →
derived_from → distill_reference → seed_entities → curate_topics → skill-extract →
refine → consolidate_relations → always_on, then a workflow-improve pass and skill
curation (``curate_catalog`` + manual-skill suggestions). This module hosts
``run_extract_pass``, ``run_derived_from_pass``, ``run_skill_extract_pass`` and
``run_refine_pass``; ``run_always_on_pass`` lives in ``always_on_dream``, the
document passes in ``distill_dream``, ``run_consolidate_relations_pass`` in
``relation_hygiene``, and ``curate_catalog`` in ``agent.skill_curation``.

These replace the removed legacy consolidator (which
consolidated episodic entries into pages via JSON-Patch + working-tree writes —
the obsolete model + the G3 race). All passes write through ``memory_writer``
(plumbing + CAS).
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from datetime import datetime

from loguru import logger

from durin.memory.derived_from_dream import link_derived_from_for_session
from durin.memory.embedding import provider_from_config
from durin.memory.extract_runner import run_extract_for_session
from durin.memory.refine_dream import run_refine
from durin.memory.vector_index import VectorIndex, vector_index_available
from durin.session.manager import is_workflow_session_file

__all__ = [
    "run_extract_pass", "run_skill_extract_pass", "run_refine_pass",
    "run_derived_from_pass", "ReactiveDreamGate",
]

LLMInvoke = Callable[..., Any]


def dream_vector_index(workspace: Path, cfg: Any) -> "VectorIndex | None":
    """Build the entity vector index for one dream run, or None when the
    optional vector backend (lancedb) isn't installed. Built once per run by
    the cron / CLI callers and passed to the refine pass for semantic recall.

    When vector memory is enabled but the backend is unavailable, the run
    silently degrades semantic dedup to alias matching — that degradation
    emits ``memory.dream.vector_unavailable`` (once per run) so the operator
    can distinguish "no duplicates found" from "no vectors to find them with".
    A deliberate ``memory.enabled = false`` stays silent (expected state)."""
    if not vector_index_available():
        if getattr(getattr(cfg, "memory", None), "enabled", False):
            _emit("memory.dream.vector_unavailable")
        return None
    return VectorIndex(workspace, provider_from_config(cfg))


class ReactiveDreamGate:
    """In-process concurrency lock + throttle for the reactive dream triggers.

    The post_compaction / on_session_close triggers fire on a daemon thread per
    event (same gateway process). Without a guard, a burst of session closes
    would spawn a burst of overlapping extract passes — duplicated LLM cost and
    thread pile-up. This replaces the cross-process ``.dream.lock`` + throttle
    the legacy consolidator owned. One instance is shared by
    all reactive triggers in a gateway.

    ``try_begin`` is non-blocking: it returns False (skip this run) when a pass
    is already in progress, or when one completed within ``min_seconds``. The
    per-session cursor makes a skipped run harmless — its turns are picked up by
    the in-flight pass, the next trigger, or the daily cron.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_end = 0.0  # monotonic; 0 → first run always allowed

    def try_begin(self, min_seconds: float) -> str:
        """Return "" when the caller may run, else a skip reason for telemetry:
        ``"locked"`` (a pass is already running) or ``"throttled"`` (one ran
        within ``min_seconds``)."""
        if not self._lock.acquire(blocking=False):
            return "locked"
        if min_seconds and self._last_end and (time.monotonic() - self._last_end) < min_seconds:
            self._lock.release()
            return "throttled"
        return ""

    def end(self) -> None:
        self._last_end = time.monotonic()
        self._lock.release()


def run_extract_pass(
    workspace: Path,
    *,
    llm_invoke: LLMInvoke | None = None,
    model: str | None = None,
    max_seconds: int = 0,
    discover: bool = True,
    skill_signals: bool = True,
    learnings: bool = True,
    confidence_threshold: int = 95,
    semantic_distance_threshold: float = 0.30,
    vector_index: object | None = None,
) -> dict:
    """Run the extract dream over every session that has new turns.

    Per-session cursors make this idempotent — a session with no new turns is
    skipped. Best-effort per session: one bad session doesn't abort the pass.

    ``max_seconds`` (0 = unbounded) is a hard wall-clock cap: when the elapsed
    time crosses it the pass yields after the piece of the session it is
    reading, and the cursor resumes the remainder on the next trigger
    (``memory.dream.max_seconds_per_run``).

    A session whose model call failed stops at the piece that failed and is
    counted in ``errors``; its cursor stays before that piece.
    """
    import time
    t0 = time.perf_counter()
    deadline = t0 + max_seconds if max_seconds else None
    _emit("memory.dream.start", kind="extract")
    from durin.memory.aliases_index import AliasIndex
    _alias_index = AliasIndex(Path(workspace) / "memory")
    _alias_index.build()
    sessions_dir = Path(workspace) / "sessions"
    out: dict[str, Any] = {"sessions": 0, "entities": 0, "discovered": 0,
                           "skill_signals": 0, "errors": [], "yielded": False,
                           "pieces": 0, "span_chars": 0, "sent_chars": 0}

    def _yield() -> None:
        out["yielded"] = True
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        _emit("memory.dream.max_seconds_reached", kind="extract",
              max_seconds=max_seconds, elapsed_ms=elapsed_ms,
              sessions_done=out["sessions"])
        logger.warning(
            "extract dream hit max_seconds_per_run ({}s) after {} session(s) "
            "in {}ms; the per-session cursor resumes the remainder on the "
            "next trigger", max_seconds, out["sessions"], elapsed_ms)

    if sessions_dir.is_dir():
        for jsonl_path in sorted(sessions_dir.glob("*.jsonl")):
            if is_workflow_session_file(jsonl_path):
                continue   # internal workflow execution trace — not mined into memory
            if deadline is not None and time.perf_counter() >= deadline:
                _yield()
                break
            try:
                r = run_extract_for_session(
                    workspace, jsonl_path, llm_invoke=llm_invoke, model=model,
                    discover=discover, skill_signals=skill_signals,
                    learnings=learnings,
                    confidence_threshold=confidence_threshold,
                    semantic_distance_threshold=semantic_distance_threshold,
                    alias_index=_alias_index, vector_index=vector_index,
                    deadline=deadline)
                extracted = r.get("extracted") or []
                discovered = r.get("discovered") or []
                sig = r.get("skill_signals") or []
                learned = r.get("learnings") or []
                if extracted or discovered or sig or learned:
                    out["sessions"] += 1
                    out["entities"] += len(extracted)
                    out["discovered"] += len(discovered)
                    out["skill_signals"] += len(sig)
                for key in ("pieces", "span_chars", "sent_chars"):
                    out[key] += r.get(key) or 0
                if r.get("error"):
                    # The model call failed on a piece: the session stopped
                    # there and its cursor did not move past it.
                    out["errors"].append({"session": jsonl_path.stem, "error": r["error"]})
                    logger.warning(
                        "extract dream: session {} stopped at turn {}, the model "
                        "call failed: {}", jsonl_path.stem, r.get("cursor"),
                        str(r["error"])[:300])
                if r.get("yielded"):
                    # Out of time inside this session: the rest of it, and
                    # the sessions after it, wait for the next pass.
                    _yield()
                    break
            except Exception as exc:  # noqa: BLE001 — never abort the whole pass
                out["errors"].append({"session": jsonl_path.stem, "error": str(exc)})
                # The pass only counts its failures; without this line the
                # CLI's "N session(s) errored (see logs)" pointed at nothing.
                logger.warning(
                    "extract dream: session {} failed: {}",
                    jsonl_path.stem, str(exc)[:300],
                )
    out["duration_ms"] = int((time.perf_counter() - t0) * 1000)
    _emit("memory.dream.end", kind="extract",
          entities_consolidated=out["entities"], entities_discovered=out["discovered"],
          skill_signals=out["skill_signals"], entities_failed=len(out["errors"]),
          sessions=out["sessions"], yielded=out["yielded"],
          pieces=out["pieces"], span_chars=out["span_chars"],
          sent_chars=out["sent_chars"], duration_ms=out["duration_ms"])
    return out


def run_derived_from_pass(
    workspace: Path,
    *,
    llm_invoke: LLMInvoke | None = None,
    model: str | None = None,
    max_seconds: int = 0,
) -> dict:
    """Catch/repair pass: link entities to the source document(s) they were
    distilled from, for sessions where the agent's write-time link is missing.

    Idempotent and cheap: a session whose authored entities are already linked
    (or that ingested no references) is skipped without an LLM call. Best-effort
    per session; ``max_seconds`` (0 = unbounded) caps wall-clock and yields the
    remainder to the next trigger.
    """
    import time
    t0 = time.perf_counter()
    _emit("memory.dream.start", kind="derived_from")
    sessions_dir = Path(workspace) / "sessions"
    out: dict[str, Any] = {"sessions": 0, "links": 0, "errors": [], "yielded": False}
    from durin.memory.derived_from_dream import load_unlinked, save_unlinked

    unlinked = load_unlinked(workspace)
    asked = dict(unlinked)
    if sessions_dir.is_dir():
        for jsonl_path in sorted(sessions_dir.glob("*.jsonl")):
            if is_workflow_session_file(jsonl_path):
                continue   # internal workflow execution trace — not mined into memory
            if max_seconds and (time.perf_counter() - t0) >= max_seconds:
                out["yielded"] = True
                break
            try:
                r = link_derived_from_for_session(
                    workspace, jsonl_path, llm_invoke=llm_invoke, model=model,
                    unlinked=unlinked)
                linked = r.get("linked") or []
                if linked:
                    out["sessions"] += 1
                    out["links"] += len(linked)
            except Exception as exc:  # noqa: BLE001 — never abort the whole pass
                out["errors"].append({"session": jsonl_path.stem, "error": str(exc)})
                logger.warning(
                    "derived-from dream: session {} failed: {}",
                    jsonl_path.stem, str(exc)[:300],
                )
    if unlinked != asked:
        try:
            save_unlinked(workspace, unlinked)
        except OSError as exc:
            logger.warning("derived-from dream: cannot save the unlinked memo: {}", exc)
    out["duration_ms"] = int((time.perf_counter() - t0) * 1000)
    _emit("memory.dream.end", kind="derived_from",
          links=out["links"], sessions=out["sessions"],
          errors=len(out["errors"]), yielded=out["yielded"],
          duration_ms=out["duration_ms"])
    return out


def run_refine_pass(
    workspace: Path,
    *,
    llm_invoke: LLMInvoke | None = None,
    model: str | None = None,
    enabled: bool = True,
    confidence_threshold: int = 95,
    escalate_floor: int = 0,
    tier2_confidence_threshold: int | None = None,
    semantic_distance_threshold: float = 0.30,
    run_started_at: "datetime | None" = None,
    vector_index: object | None = None,
    max_seconds: int = 0,
    judge_concurrency: int = 1,
    recheck_days: int = 7,
    semantic_name_gate: str = "prioritize",
    auto_resolve: bool = True,
    resolve_threshold: int = 85,
    auto_rename: bool = True,
    judge_reasoning_effort: str | None = None,
) -> dict:
    """Run the refine dream (dedup duplicate entities). The daily cron entry.

    ``enabled`` gates the AUTO-merge: when False (the conservative default of
    ``memory.dream.auto_absorb.enabled``) the pass does NOT merge — duplicates
    are surfaced on demand by ``durin memory absorb-suggest`` and merged with
    ``durin memory absorb``. ``confidence_threshold`` is the LLM-judge floor for
    an auto-merge; ``run_started_at`` is the run-scoped quarantine (entities
    created at/after the run start are skipped). Both are wired from config by
    the cron / manual callers. ``vector_index`` enables semantic recall for
    same-thing-different-name pairs. ``escalate_floor`` enables the Tier-2
    sub-agent for borderline pairs (0 = disabled).

    ``max_seconds`` caps the pass (``memory.dream.max_seconds_per_run``; the
    pass yields and resumes next run), ``judge_concurrency`` is how many judge
    calls run at once, ``recheck_days`` how long an unsettled verdict is
    remembered before the pair is judged again (converted to seconds for
    :func:`run_refine`), and ``semantic_name_gate`` how the name signal
    orders or filters embedding-near candidates. ``auto_resolve`` /
    ``resolve_threshold`` / ``auto_rename`` govern the non-merge resolutions
    the judges propose (see :func:`run_refine`). ``judge_reasoning_effort``
    (``memory.dream.auto_absorb.judge_reasoning_effort``) sets the thinking
    effort of the first judge alone; None uses the memory model's own.
    """
    import time
    t0 = time.perf_counter()
    if not enabled:
        logger.info(
            "refine dream skipped: auto_absorb disabled (default). Duplicates are "
            "surfaced by 'durin memory absorb-suggest'; merge with 'durin memory absorb'."
        )
        return {"merged": [], "kept_separate": [], "skipped": [],
                "candidates": 0, "disabled": True, "duration_ms": 0}
    _emit("memory.dream.start", kind="refine")
    out = run_refine(workspace, llm_invoke=llm_invoke, model=model,
                     confidence_threshold=confidence_threshold,
                     escalate_floor=escalate_floor,
                     tier2_confidence_threshold=tier2_confidence_threshold,
                     semantic_distance_threshold=semantic_distance_threshold,
                     run_started_at=run_started_at,
                     vector_index=vector_index,
                     max_seconds=max_seconds,
                     judge_concurrency=judge_concurrency,
                     recheck_cooldown_s=recheck_days * 86400,
                     semantic_name_gate=semantic_name_gate,
                     auto_resolve=auto_resolve,
                     resolve_threshold=resolve_threshold,
                     auto_rename=auto_rename,
                     judge_reasoning_effort=judge_reasoning_effort)
    out["duration_ms"] = int((time.perf_counter() - t0) * 1000)
    # Every pair the pass did not judge, by reason. The settled ones (a
    # remembered verdict, different types, kept apart, user-owned) are only
    # counted here; the rest also wrote an event of their own.
    skipped_by_reason: dict[str, int] = {}
    for item in out.get("skipped", []):
        reason = str(item.get("reason", "")).split(":", 1)[0]
        skipped_by_reason[reason] = skipped_by_reason.get(reason, 0) + 1
    _emit("memory.dream.end", kind="refine",
          merged=len(out.get("merged", [])), kept=len(out.get("kept_separate", [])),
          resolved=len(out.get("resolved", [])),
          candidates=out.get("candidates", 0),
          judged=out.get("judged", 0), yielded=bool(out.get("yielded")),
          stop_reason=out.get("stop_reason"),
          skipped=skipped_by_reason,
          duration_ms=out["duration_ms"],
          **({"judge_reasoning_effort": judge_reasoning_effort}
             if judge_reasoning_effort is not None else {}))
    return out


def _emit(event: str, **data: Any) -> None:
    """Best-effort dream telemetry (reuses the legacy memory.dream.* names)."""
    try:
        from durin.agent.tools._telemetry import emit_tool_event
        emit_tool_event(event, data)
    except Exception:  # pragma: no cover — telemetry must never break the dream
        pass


_SKILL_EXTRACT_PROMPT = """You are durin's skill extractor. Below are LOGGED \
GAPS: procedures the agent carried out with no skill covering them, each seen \
on more than one occasion, with a working name and what its sessions ended \
with. Where a gap is a REUSABLE PROCEDURE for a recurring task — a sequence \
of steps, a how-to to follow again later — capture it as a skill. A skill is \
a step-by-step procedure to FOLLOW, not a fact and not a one-off. Author \
skills only for the gaps listed.

FIRST decide, for each gap, whether a skill you already have covers its \
procedure. EXISTING SKILLS CLOSEST TO EACH GAP below lists the installed \
skills nearest to each gap, each with its whole description; search for more \
with `memory_search` (`kinds="skill"`) and read a candidate's SKILL.md with \
`read_file` before you decide. When one covers the procedure — even under \
another name, or as part of a broader skill — do NOT author: call \
`skill_gap_covered` with the gap and that skill, and pass in `missing` what \
the gap's sessions show working that the skill does not say yet. A second \
skill for a procedure an existing one covers is the worst outcome of this \
pass: the agent then finds two answers and the two drift apart.

Only for a gap no installed skill covers, prefer acquiring an existing \
published skill over writing one from scratch:
1. Call `skill_search` with a short query to see if a registry already has it.
2. If a strong hit exists, call `skill_acquire_seed` with that hit's ref. The \
security gate runs automatically, so you only ever receive SAFE, allowlisted \
content; a risky or un-allowlisted ref returns {{"seed": null}}. If you get a \
seed, adapt it to what the sessions show and save it with `skill_write`.
3. If search finds nothing usable, or `skill_acquire_seed` returns null, AUTHOR \
the skill yourself from the gap and its evidence via `skill_write`.

If a gap holds no reusable procedure, leave it — call no tool for it.

Author every skill entirely in ENGLISH — name, description, body — even when \
the sessions are in another language. Descriptions state that their triggers \
apply regardless of the language the user writes in, instead of duplicating \
trigger phrases per language.

Each gap line gives how many separate occasions it was seen on. When you \
author a skill for a gap, use its working name VERBATIM as the skill name so \
the gap can be closed automatically.

Encode only facts the session shows working: commands and queries that \
succeeded, names and fields confirmed by real output. Never encode a failed \
attempt, a guess, or a reference document's claim that the session did not \
confirm. When EVIDENCE FOR THE GAPS is given, it is what the session finally \
did and what was corrected there — it overrides the gap's own text. If a \
correction shows an existing skill already covers the procedure, do not \
author a new skill for it.

Every skill you write MUST carry YAML frontmatter with `name` and `description`.
The description is the ONLY text the agent later reads to decide when the skill
applies — state what the skill does and its concrete trigger conditions in 1-4
sentences. Keep the whole skill focused: prefer under ~150 lines; link or bundle
reference material instead of inlining it.

COMPOSITION DOCTRINE — how a skill must be built. This is the same contract the
in-session skill author follows; apply it to every skill you write or adapt:

{doctrine}

Concretely, for each step of the procedure you captured:
- A step that an EXISTING WORKFLOW below already automates → the skill's body \
must DELEGATE that step ("run the `<name>` workflow via run_workflow with \
<task shaped like this>"), contributing only the domain layer: how to phrase \
the task, which angles matter, how to shape the output. Never re-describe the \
workflow's procedure as manual steps.
- A recurring orchestration (fan-out over items, producer-vs-checker \
verification, deterministic multi-step) that NO existing workflow covers → \
author the workflow with `workflow_write`, then have the skill delegate to it.
- A deterministic transformation (fixed parsing, conversion, computation) → \
bundle it as a script via `skill_write`'s `files` and have the body invoke it.
- Only knowledge and runtime judgment stay as prose steps.

EXISTING WORKFLOWS (delegate to these; check `list_workflows` for details):
{workflow_catalog}

If you author a NEW workflow with `workflow_write`, this is the definition \
format (note the deterministic `script` node kind — use it for command/check/\
transform steps instead of an agent node):

{workflow_authoring}

EXISTING SKILLS: {existing}{retired}{principles}
"""

_RETIRED_BLOCK = """

RETIRED SKILLS — removed on purpose; never re-create one (the write is \
refused). Extend the replacement instead, when there is one:
{retired}"""

_PRINCIPLES_BLOCK = """

CROSS-CUTTING PRINCIPLES — every skill you author or adapt must comply:
{principles}"""


# A gap is handed to the extractor once it was seen on this many separate
# occasions. One sighting says a procedure happened, not that it will again.
_GAP_MIN_OCCASIONS = 2

# Turns the authoring agent gets. One gap takes several: search the installed
# skills, read the nearest ones, write the skill or close the gap against the
# skill that covers it, then answer. The allowance grows with the gaps handed
# over; a run that ends on the limit instead of on its answer is not recorded
# as settled and counts no gap as turned down.
_SKILL_EXTRACT_TURNS_PER_GAP = 12
_SKILL_EXTRACT_MIN_TURNS = 24
_SKILL_EXTRACT_MAX_TURNS = 96


def _skill_extract_turns(ready_gaps: int) -> int:
    return min(_SKILL_EXTRACT_MAX_TURNS,
               max(_SKILL_EXTRACT_MIN_TURNS, _SKILL_EXTRACT_TURNS_PER_GAP * ready_gaps))


def _memory_model_window() -> int | None:
    """The memory model's context window, so a long authoring run is trimmed
    to fit instead of growing until the endpoint refuses it. None when the
    config cannot say."""
    try:
        from durin.config.loader import load_config
        from durin.memory.model_resolve import resolve_aux_preset
        from durin.providers.factory import preset_context_window

        config = load_config()
        return preset_context_window(config, resolve_aux_preset(config, purpose="memory"))
    except Exception:  # noqa: BLE001
        return None


def _gaps_by_readiness(workspace: Path, min_occasions: int) -> tuple[list[dict], list[dict]]:
    """The open gaps split in two: those seen often enough to author from,
    and those still waiting to be seen again."""
    from durin.agent.skill_observations import open_gaps

    ready: list[dict] = []
    waiting: list[dict] = []
    for gap in open_gaps(workspace):
        (ready if gap["occasions"] >= min_occasions else waiting).append(gap)
    return ready, waiting


def _skill_extract_messages(
        workspace: Path, *, min_gap_occasions: int = _GAP_MIN_OCCASIONS) -> list[dict] | None:
    """Assemble the skill-extract sub-agent's messages, or None when no gap
    was seen often enough to author from.

    The gaps are all the pass reads: a procedure reaches it through the
    signal pass logging a gap, never from a session's text directly, so the
    number of occasions is the one bar every authored skill has passed."""
    from durin.agent.skill_observations import active_principles

    gaps, _waiting = _gaps_by_readiness(workspace, min_gap_occasions)
    if not gaps:
        return None

    principles = active_principles(workspace)
    principles_block = ""
    if principles:
        principles_block = _PRINCIPLES_BLOCK.format(principles="\n".join(
            f"- {p.get('text')}" for p in principles))

    gap_lines = "\n".join(
        f"- {gap['skill']}: {gap['issue']} — {gap['improvement']}"
        f" (seen on {gap['occasions']} occasion(s))"
        for gap in gaps)
    user_parts = [f"=== LOGGED GAPS ===\n{gap_lines}"]
    closest = _gap_closest_skills(workspace, gaps)
    if closest:
        user_parts.append(closest)
    evidence = _gap_evidence(workspace, gaps)
    if evidence:
        user_parts.append(evidence)

    from durin.agent.skill_retirements import retired_skills
    from durin.agent.skills_doctrine import (
        composition_doctrine,
        workflow_authoring_reference,
        workflow_catalog_text,
    )

    existing = _list_skills(workspace)
    retired_block = ""
    retired = retired_skills(workspace)
    if retired:
        retired_block = _RETIRED_BLOCK.format(retired="\n".join(
            f"- {name}"
            + (f" → extend `{r['replaced_by']}`" if r.get("replaced_by") else "")
            + (f" ({r['reason']})" if r.get("reason") else "")
            for name, r in sorted(retired.items())))
    return [
        {"role": "system",
         "content": _SKILL_EXTRACT_PROMPT.format(
             doctrine=composition_doctrine() or "(doctrine unavailable)",
             workflow_catalog=workflow_catalog_text(workspace),
             workflow_authoring=workflow_authoring_reference()
                 or "(authoring reference unavailable — rely on workflow_write's validation errors)",
             existing=", ".join(existing) or "(none)",
             retired=retired_block,
             principles=principles_block)},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


# How many installed skills are shown next to each gap, each in full.
_GAP_CLOSEST_SKILLS = 5


def _gap_closest_skills(workspace: Path, gaps: list[dict]) -> str:
    """The installed skills nearest to each gap, with their whole descriptions.

    The extractor used to see the catalog as names alone, and authored skills
    for procedures existing ones covered under another name. A catalog does
    not fit the prompt once it grows, so the question is put to a search over
    every skill, per gap, and only what comes back is shown in full."""
    from durin.agent.skill_lookup import closest_skills_text

    blocks = []
    for gap in gaps:
        name = str(gap.get("skill") or "")
        text = " ".join([name[4:].replace("-", " "), str(gap.get("issue") or ""),
                         str(gap.get("improvement") or "")])
        found = closest_skills_text(workspace, text, limit=_GAP_CLOSEST_SKILLS)
        blocks.append(f"[{name}]\n{found or '(no installed skill matches)'}")
    return ("=== EXISTING SKILLS CLOSEST TO EACH GAP ===\n"
            "Found by searching every installed skill with the gap's own text. "
            "Decide from these, and from what you search and read yourself, "
            "whether the gap is already covered.\n\n" + "\n\n".join(blocks))


# What the ends of the gaps' sessions may take of the request in all, and the
# least one session's end gets however many gaps share it.
_GAP_EVIDENCE_TOTAL_CHARS = 12000
_GAP_SESSION_TAIL_CHARS = 2000
_GAP_SESSIONS_PER_GAP = 2
_GAP_RELATED_RECORDS = 5


def _session_tail(workspace: Path, ref: str, chars: int) -> str:
    """The last ``chars`` of one session's conversation text, by its reference."""
    from durin.memory.extract_runner import load_session
    from durin.utils.helpers import safe_filename

    path = Path(workspace) / "sessions" / f"{safe_filename(str(ref).replace(':', '_'))}.jsonl"
    if not path.is_file():
        return ""
    _meta, msgs = load_session(path)
    turns = "\n".join(
        f"{str(m.get('role') or '?').upper()}: {m.get('content')}"
        for m in msgs if m.get("content"))
    return turns[-chars:]


def _gap_evidence(workspace: Path, gaps: list[dict]) -> str:
    """What each gap's own sessions ended with, and what was corrected in them.

    A gap is logged from one slice of a session and its text can hold that
    slice's guesses and failed attempts; the facts that held are at the
    session's end and in the corrections recorded from it (often on a skill
    that already covers the area). They go next to the gap, marked as
    overriding its text."""
    from durin.agent.skill_observations import observations_from_sessions

    per_gap = [[str(s) for s in (gap.get("sessions") or []) if s][-_GAP_SESSIONS_PER_GAP:]
               for gap in gaps]
    # The sessions are the only place the procedure itself is shown, so their
    # ends split the whole budget: one gap alone gets long ones. With more
    # sessions than the budget holds at the least share, the gaps past it
    # come with their line and their related records only.
    share = max(_GAP_SESSION_TAIL_CHARS,
                _GAP_EVIDENCE_TOTAL_CHARS // max(1, sum(len(refs) for refs in per_gap)))
    remaining = _GAP_EVIDENCE_TOTAL_CHARS
    blocks: list[str] = []
    for gap, refs in zip(gaps, per_gap):
        if not refs:
            continue
        parts = []
        for ref in refs:
            tail = _session_tail(workspace, ref, min(share, remaining)) if remaining > 0 else ""
            if tail:
                remaining -= len(tail)
                parts.append(f"end of session {ref}:\n{tail}")
        related = observations_from_sessions(workspace, refs)[:_GAP_RELATED_RECORDS]
        if related:
            parts.append("recorded from the same session(s):\n" + "\n".join(
                f"- {r.get('skill')} ({r.get('kind')}): {r.get('issue')} → {r.get('improvement')}"
                for r in related))
        if parts:
            blocks.append(f"[{gap.get('skill')}]\n" + "\n".join(parts))
    if not blocks:
        return ""
    return ("=== EVIDENCE FOR THE GAPS ===\n"
            "What each gap's sessions ended with and what was corrected in them. "
            "Where this contradicts a gap's text, this wins.\n\n" + "\n\n".join(blocks))



def _resolve_gap_observations(workspace: Path) -> int:
    """Mark gap observations APPLIED when their working name now exists as a
    skill (the extractor is told to author under the gap's name verbatim).
    Unmatched gaps stay OPEN and feed the next pass.

    Matching uses both exact and normalized name comparison: a gap "Release Runbook"
    matches skill "release-runbook" via normalization."""
    from durin.agent.skill_observations import apply_dispositions, open_observations
    from durin.agent.skill_retirements import name_key, retired_skills

    existing = set(_list_skills(workspace))
    existing_normalized = {name_key(s): s for s in existing}
    retired_normalized = {name_key(s) for s in retired_skills(workspace)}

    done = []
    for r in open_observations(workspace):
        if not str(r.get("skill", "")).startswith("new:"):
            continue
        gap_name = str(r.get("skill"))[4:]
        # Fast path: exact match
        if gap_name in existing:
            done.append({"id": r.get("id"), "disposition": "applied"})
        # Fallback: normalized match
        elif name_key(gap_name) in existing_normalized:
            done.append({"id": r.get("id"), "disposition": "applied"})
        # A gap asking for a skill someone retired is closed, not kept as a
        # standing request to re-create it.
        elif name_key(gap_name) in retired_normalized:
            done.append({"id": r.get("id"), "disposition": "declined"})

    if not done:
        return 0
    return apply_dispositions(workspace, done).get("applied", 0)


def _list_skills(workspace: Path) -> list[str]:
    sdir = Path(workspace) / "skills"
    if not sdir.is_dir():
        return []
    return sorted(p.name for p in sdir.iterdir()
                  if p.is_dir() and (p / "SKILL.md").is_file())


def _build_skill_extract_tools(workspace: Path, fs: Any,
                               gap_names: list[str] | None = None) -> Any:
    """Toolset for the skill-extract sub-agent.

    Two ways to land a skill: AUTHOR from the conversation (Read/Edit/SkillWrite)
    or ACQUIRE a published one autonomously — Path B of acquire-on-gap:
    ``skill_search`` finds a candidate, ``skill_acquire_seed`` pulls a SAFE seed.
    The seed gate runs in code (allowlist + scan), so a risky / un-allowlisted ref
    is never handed back; the default empty allowlist means nothing auto-seeds and
    the dream just authors from scratch. Path B previously lived in the deleted 2h
    ``Dream`` phase-2; the daily ``memory_dream`` skill-extract pass is its new home.
    """
    from durin.agent.tools.dependents import DependentsTool
    from durin.agent.tools.filesystem import EditFileTool, ReadFileTool
    from durin.agent.tools.list_workflows import ListWorkflowsTool
    from durin.agent.tools.memory_search import MemorySearchTool
    from durin.agent.tools.registry import ToolRegistry
    from durin.agent.tools.skill_acquire_seed import SkillAcquireSeedTool
    from durin.agent.tools.skill_gap_covered import SkillGapCoveredTool
    from durin.agent.tools.skill_search import SkillSearchTool
    from durin.agent.tools.skill_write import SkillWriteTool
    from durin.agent.tools.workflow_script_write import WorkflowScriptWriteTool
    from durin.agent.tools.workflow_write import WorkflowWriteTool

    registries: list = []
    allowlist: list[str] = []
    limit = 10
    try:
        from durin.config.loader import load_config
        sk = load_config().skills
        registries = list(sk.discovery.registries)
        limit = int(sk.discovery.search_limit)
        allowlist = list(sk.security.allowlist)
    except Exception:  # noqa: BLE001
        pass  # default config (empty allowlist) → acquire is a no-op, author-only

    tools = ToolRegistry()
    tools.register(ReadFileTool(workspace=workspace, allowed_dir=workspace, file_states=fs))
    tools.register(EditFileTool(workspace=workspace, allowed_dir=workspace, file_states=fs))
    # Autonomous authoring: the composition gate has no override here — a
    # narration-only body is rejected absolutely and the subagent must
    # restructure (delegate / bundle) before the skill can land.
    # It writes skills for the gaps it was handed and no others: the bar on
    # how often a gap was seen holds only if nothing else can be authored.
    tools.register(SkillWriteTool(workspace=workspace, gate_mode="hard",
                                  only_names=gap_names))
    # Deciding that a gap is already covered: search the installed skills the
    # way the agent does, and close the gap against the one that covers it.
    try:
        tools.register(MemorySearchTool(workspace=workspace))
    except Exception:  # noqa: BLE001 — the closest skills are in the prompt either way
        pass
    tools.register(SkillGapCoveredTool(workspace=workspace, gap_names=gap_names))
    tools.register(SkillSearchTool(workspace=workspace, registries=registries,
                                   allowlist=allowlist, limit=limit))
    tools.register(SkillAcquireSeedTool(workspace=workspace, allowlist=allowlist))
    # Composition doctrine: the extractor can see the workflow catalog and author
    # a new workflow for a skill to delegate to, instead of narrating it in prose —
    # including the deterministic script a script node runs, which the generic file
    # tools may not write (workflows/ is guarded, like skills/).
    tools.register(ListWorkflowsTool(workspace=workspace))
    tools.register(WorkflowWriteTool(workspace=workspace))
    tools.register(WorkflowScriptWriteTool(workspace=workspace))
    # The reverse edges: what a workflow or loop already depends on. Without this
    # the pass can only discover a dependency by being refused mid-mutation.
    tools.register(DependentsTool(workspace=workspace))
    return tools


# The fingerprint of what the last COMPLETED skill-extract run sent its model.
# The pass re-reads the same open gaps every night, so on a night where
# nothing moved a run can only repeat itself; the
# fingerprint lets the pass skip that run. A run that failed, raised or hit its
# iteration budget is not recorded, so the next run tries again.
_SKILL_EXTRACT_INPUT_FILE = ".skill_extract_input.json"


def _skill_extract_input_path(workspace: Path) -> Path:
    return Path(workspace) / "memory" / _SKILL_EXTRACT_INPUT_FILE


def _skill_extract_fingerprint(messages: list[dict], tool_defs: list[dict],
                               model: str | None) -> str:
    """Hash of the whole request the sub-agent starts from: its messages (the
    assembled system prompt and the sessions/gaps/evidence block), the tool
    schemas it is offered, and the model that answers. Hashing the assembled
    request rather than its sources means every input reaching the prompt is
    covered, and nothing that does not reach it can force a run."""
    import hashlib
    import json

    payload = json.dumps({"model": model or "", "messages": messages, "tools": tool_defs},
                         sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _last_skill_extract_fingerprint(workspace: Path) -> str | None:
    import json

    try:
        data = json.loads(_skill_extract_input_path(workspace).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("fingerprint") if isinstance(data, dict) else None


def _record_skill_extract_fingerprint(workspace: Path, fingerprint: str) -> None:
    """Replace the stored fingerprint atomically. Best-effort: a failed write
    keeps the previous file whole, which only costs one more run."""
    import json

    from durin.utils import atomic_write

    path = _skill_extract_input_path(workspace)
    try:
        atomic_write.atomic_write_text(path, json.dumps({"fingerprint": fingerprint}))
    except OSError as exc:
        logger.warning("skill-extract: could not record its input fingerprint: {}", exc)


def run_skill_extract_pass(
    workspace: Path,
    *,
    provider: Any | None = None,
    model: str | None = None,
    min_gap_occasions: int = _GAP_MIN_OCCASIONS,
) -> dict:
    """Turn the logged gaps that keep coming back into skills.

    The skills arm of the extract dream: an agentic sub-agent with
    ``skill_write`` writes a SKILL.md for a logged gap once it was seen on
    ``min_gap_occasions`` separate occasions; until then the gap waits in the
    queue, and with none ready the pass makes no model call. Sync wrapper
    over the async AgentRunner flow (the cron calls it in a thread)."""
    import asyncio
    return asyncio.run(_skill_extract_async(
        workspace, provider=provider, model=model,
        min_gap_occasions=min_gap_occasions))


async def _skill_extract_async(
    workspace: Path, *, provider: Any | None, model: str | None,
    min_gap_occasions: int = _GAP_MIN_OCCASIONS,
) -> dict:
    t0 = time.perf_counter()
    gaps_waiting = len(_gaps_by_readiness(workspace, min_gap_occasions)[1])
    messages = _skill_extract_messages(workspace, min_gap_occasions=min_gap_occasions)
    if messages is None:
        duration_ms = int((time.perf_counter() - t0) * 1000)
        _emit("memory.dream.skill_extract", skills_touched=0, gaps_closed=0,
              gaps_waiting=gaps_waiting, duration_ms=duration_ms, skipped="no_gaps")
        return {"skills_touched": 0, "gaps_closed": 0, "duration_ms": duration_ms,
                "skipped": "no_gaps"}

    from durin.agent.runner import AgentRunner, AgentRunSpec
    from durin.agent.tools.file_state import FileStates

    fs = FileStates()
    ready, _waiting = _gaps_by_readiness(workspace, min_gap_occasions)
    tools = _build_skill_extract_tools(
        workspace, fs, gap_names=[str(gap["skill"])[4:] for gap in ready])

    if provider is None or not model:
        from durin.config.loader import load_config
        from durin.memory.model_resolve import resolve_aux_preset
        from durin.providers.factory import make_provider
        config = load_config()
        # Model and provider travel together: pairing the memory preset's model
        # with the default preset's provider sent it to the wrong endpoint.
        preset = resolve_aux_preset(config, purpose="memory")
        if not model:
            model = preset.model
        if provider is None:
            provider = make_provider(config, preset=preset)

    fingerprint = _skill_extract_fingerprint(messages, tools.get_definitions(), model)
    if fingerprint == _last_skill_extract_fingerprint(workspace):
        duration_ms = int((time.perf_counter() - t0) * 1000)
        _emit("memory.dream.skill_extract", skills_touched=0, gaps_closed=0,
              gaps_waiting=gaps_waiting, duration_ms=duration_ms, skipped="unchanged")
        logger.info("skill-extract dream: skipped, input unchanged since the last "
                    "completed run")
        return {"skills_touched": 0, "gaps_closed": 0, "duration_ms": duration_ms,
                "skipped": "unchanged"}

    try:
        result = await AgentRunner(provider).run(AgentRunSpec(
            initial_messages=messages, tools=tools, model=model,
            max_iterations=_skill_extract_turns(len(ready)),
            max_tool_result_chars=8000,
            context_window_tokens=_memory_model_window(),
            fail_on_tool_error=False, workspace=Path(workspace),
        ))
    except Exception as exc:  # noqa: BLE001
        _emit("memory.dream.skill_extract", skills_touched=0, gaps_closed=0,
              gaps_waiting=gaps_waiting,
              duration_ms=int((time.perf_counter() - t0) * 1000),
              stop_reason="exception")
        return {"skills_touched": 0, "error": str(exc)}

    # Only a run that reached its answer settles this input; a provider
    # error, an empty reply or the iteration budget leaves it open.
    if result.stop_reason == "completed":
        _record_skill_extract_fingerprint(workspace, fingerprint)

    def _authored(ev: dict) -> bool:
        # A composition-reject or quarantine also produces a skill_write/
        # skill_publish tool_event with runner status "ok" — the call itself
        # didn't raise or return an "Error"-prefixed string, it returned a
        # JSON payload describing the outcome. Only that payload tells a
        # landed skill ({"ok": true, ...}) apart from a reject
        # ({"error": ..., "composition_rejected": true}) or a quarantine
        # ({"quarantined": true, ...}). tool_events don't carry the full
        # JSON, only `detail` — a copy of the tool's return value truncated
        # to 120 chars — but the activation core always puts "ok" first in
        # the success dict, so '"ok": true' lands well inside that window
        # whenever it's actually there.
        if ev.get("name") not in ("skill_write", "skill_publish"):
            return False
        if ev.get("status") != "ok":
            return False
        return '"ok": true' in (ev.get("detail") or "")

    touched = sum(1 for ev in (result.tool_events or []) if _authored(ev))
    gaps_covered = sum(1 for ev in (result.tool_events or [])
                       if ev.get("name") == "skill_gap_covered" and ev.get("status") == "ok"
                       and '"ok": true' in (ev.get("detail") or ""))
    gaps_closed = _resolve_gap_observations(workspace)
    # A run that reached its answer and left a gap unauthored turned it down;
    # a run that failed says nothing about the gap.
    gaps_given_up = 0
    attempted = sum(1 for ev in (result.tool_events or [])
                    if ev.get("name") in ("skill_write", "skill_publish"))
    # A write that was tried and refused is not a gap turned down either.
    if result.stop_reason == "completed" and attempted == touched:
        from durin.agent.skill_observations import note_gap_handovers
        gaps_given_up = note_gap_handovers(
            workspace, [str(gap["skill"])[4:] for gap in ready])
    duration_ms = int((time.perf_counter() - t0) * 1000)
    _emit("memory.dream.skill_extract", skills_touched=touched,
          gaps_closed=gaps_closed, gaps_waiting=gaps_waiting,
          gaps_given_up=gaps_given_up, gaps_covered=gaps_covered,
          duration_ms=duration_ms, stop_reason=result.stop_reason)
    logger.info("skill-extract dream: {} skill(s) touched, {} gap(s) closed, {} given up "
                "in {}ms ({})", touched, gaps_closed, gaps_given_up, duration_ms,
                result.stop_reason)
    return {"skills_touched": touched, "gaps_closed": gaps_closed,
            "gaps_given_up": gaps_given_up, "gaps_covered": gaps_covered,
            "duration_ms": duration_ms, "stop_reason": result.stop_reason}
