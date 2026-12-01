---
title: Skills — telemetry and effectiveness
audience: humans and LLMs implementing or modifying the skills subsystem
related: 00_overview.md, 02_lifecycle_and_curation.md, ../memory/07_telemetry_and_observability.md
---

# Skills — telemetry and effectiveness

## 1. Purpose

A skill can be authored, curated, and never used — or used constantly and
never corrected — and neither loop knows about the other unless something
measures it. This document describes the telemetry that closes that gap:
`skill.*` events that instrument the loop end to end (authored → used →
observed → curated → suggested), plus the `memory.dream.*` /
`memory.skill_miss` events that track the skill-related parts of Dream and
search. Together they answer the questions an operator or a
future curation change needs answered empirically, not by inference:

- **Where did a skill come from, and by what route?** — a quick `skill_write`,
  an iterative draft promoted with `skill_publish`, or the unverified-origin
  sweep attributing one to a session after the fact — and whether its bundled
  code scanned clean.
- **Are skills used?** — which skills the agent actually loads, how often, how
  recently.
- **Is feedback flowing?** — is the observation queue receiving corrections
  and gaps, or sitting empty because nothing is being logged.
- **What did curation do?** — on a given run, what was reviewed, what was
  applied, what was deferred, and how the user resolved any suggestions.

## 2. Mental model

**Telemetry is a byproduct, never a dependency.** Every emit call in the
skills subsystem is wrapped in a best-effort try/except — a telemetry
failure must never break an observation write, a curation action, or a skill
mutation. This mirrors the convention already established for Dream's
`memory.dream.*` events (see `../memory/05_dream_cold_path.md` §4).

**One authoring signal, then the use-feedback-judgment loop.**
`skill.authored` marks the *activation* signal: a skill became real, via
whichever ramp produced it (see below). `skill.used` marks the *use* signal (a
skill was loaded, edited, or one of its scripts run during a turn).
`skill.observation_logged` marks the *feedback* signal (something was noted
for later review), and
`skill.observation_resolved` closes a single observation the user resolves by
hand, and `skill.observation_stalled` (`{skill, kind, attempts}`) marks one
curation stopped trying after repeated attempts that landed nothing — it now
waits for a person. `skill.curation_action` and `skill.curation_run` mark the *judgment*
signal (what the daily judge did, item-by-item and in aggregate), and
`skill.curation_stalled` marks a skill whose own review keeps failing, set
aside instead of re-paid every pass; `skill.curation_unrecovered` sums up
once per pass what the review could not recover.
`skill.suggestion_resolved` closes the loop for manual skills specifically —
it records what the *user* decided about a suggestion the judge could not
apply unilaterally.

**The dream and search events cover what the loop-stage events don't.**
`memory.dream.skill_extract` and `memory.dream.skill_signals` instrument the
two dream-side production stages — new skills authored by the dream, and
observations logged in hindsight — and feed the webui Dream digest.
`memory.skill_miss` instruments retrieval failure — a
`memory_search(kinds="skill")` query that found nothing — a
different kind of signal from the rest: absence of a match, not a completed
action.

## 3. Diagram

```mermaid
flowchart TD
    subgraph Authoring["Authoring (write / publish / backstop)"]
        ACT["_finalize_skill\n(skill_write, skill_publish)"]
        SWEEP["sweep_unverified_skills\n(attributed backstop)"]
    end
    ACT -->|ramp=write/publish| AUTHORED["skill.authored"]
    SWEEP -->|ramp=backstop, when attributed| AUTHORED

    subgraph Use["In-session use"]
        VIEW["skill_view / read_file(SKILL.md) / skill_edit\n/ exec of a bundled script"]
    end
    VIEW -->|extract_skill_calls, _state_save| CALLS["session.metadata.skill_calls"]
    CALLS -->|emit_skill_used, per call| USED["skill.used"]

    subgraph Feedback["Feedback"]
        TOOL["skill_observe tool"]
        HINDSIGHT["discover_skill_signals\n(dream extract stage 3)"]
    end
    TOOL -->|log_observation| OBSLOG["skill.observation_logged"]
    HINDSIGHT -->|log_observation, per signal| OBSLOG
    HINDSIGHT -->|per pass| SKILLSIGNALS["memory.dream.skill_signals"]

    subgraph Production["Dream skill-extract"]
        EXTRACT["run_skill_extract_pass"]
    end
    EXTRACT -->|per pass| SKILLEXTRACT["memory.dream.skill_extract"]

    subgraph Judgment["Daily curation"]
        CURATE["curate_catalog"]
    end
    CURATE -->|per applied/attempted action| CURACTION["skill.curation_action"]
    CURATE -->|per pass, summary| CURRUN["skill.curation_run"]
    CURATE -->|per skill set aside| CURSTALL["skill.curation_stalled"]
    CURATE -->|per pass, when any| CURUNREC["skill.curation_unrecovered"]

    subgraph Resolution["Manual-skill suggestions"]
        ACCEPT["accept_suggestion / reject_suggestion\n(SkillsService)"]
    end
    ACCEPT -->|per resolution| SUGRES["skill.suggestion_resolved"]

    subgraph Retrieval["Search"]
        MSEARCH["memory_search(kinds=skill)"]
    end
    MSEARCH -->|zero results| SKILLMISS["memory.skill_miss"]

    AUTHORED --> DIGEST["Telemetry JSONL\n(local, best-effort)"]
    USED --> DIGEST
    OBSLOG --> DIGEST
    SKILLSIGNALS --> DIGEST
    SKILLEXTRACT --> DIGEST
    CURACTION --> DIGEST
    CURRUN --> DIGEST
    CURSTALL --> DIGEST
    CURUNREC --> DIGEST
    SUGRES --> DIGEST
    SKILLMISS --> DIGEST

    DIGEST -->|dream_digest scan| WEBUI["WebUI Dream feed +\nSkills panel usage/backlog"]
```

## 4. How it works

### `skill.authored` — a skill became real

Emitted once by `_finalize_skill` (`durin/agent/skills_store.py`) whenever a
skill completes activation — the quick `skill_write` ramp, an iterative
`skill_publish`, or the unverified-origin sweep successfully attributing a
no-provenance skill to a session (see `02_lifecycle_and_curation.md` /
`00_overview.md` for all three routes). Payload:
`{name, actor, session, model, ramp, composition, scan_verdict, files_count}`.

- `ramp` is `"write"`, `"publish"`, or `"backstop"` — which door produced the
  skill.
- `composition` is `"compliant"` or `"overridden"` — whether the composition
  gate passed cleanly or was skipped by an explicit override. Always
  `"compliant"` for the backstop ramp: a swept skill was never run through the
  gate, since the sweep only attributes it.
- `scan_verdict` is `"safe"` for the write/publish ramps: every new skill is
  scanned, bundled files or not. For the write/publish
  ramps it is never `"caution"`/`"dangerous"` — a risky verdict quarantines the
  skill instead of activating it, and a quarantined skill emits no
  `skill.authored` event at all. The backstop ramp is the exception: it always
  fires with a `"caution"` or `"dangerous"` scan_verdict, because the sweep's
  job is to quarantine whatever it finds regardless of scan outcome — there
  `skill.authored` measures *attribution*, not activation, and fires alongside
  the quarantine rather than instead of it.
- `files_count` is the number of bundled files (0 for a pure-prose skill).

It is the production-side counterpart to the loop-stage events below: without
it, telling a newly authored skill from an edited one takes a diff of the
catalog.

### `skill.used` — the use signal

Emitted once per entry returned by `extract_skill_calls`
(`durin/agent/skill_usage.py`), right after `AgentLoop._state_save` records
those entries into `session.metadata["skill_calls"]`. A "call" is one of these
things the agent did to a skill during a turn:

- `view` — the `skill_view` tool loaded the skill.
- `read` — a raw `read_file` targeted a `skills/<name>/SKILL.md` path (the
  fallback path when the agent reads a skill file directly instead of using
  `skill_view`).
- `edit` — `skill_edit` modified the skill.
- `run` — an `exec` command ran a file inside `skills/<name>/` other than its
  `SKILL.md` (a bundled script): the file is the program of a command segment,
  or the first argument of an interpreter (`python3 -u …`, past env
  assignments and wrappers like `timeout 60`), and it exists in this
  workspace's skills folder. Listing or printing a skill's files is not a run.
  The call carries `ok` from the result's last `Exit code:` line when the
  command is that run alone — in a pipeline or a chain the exit code is
  another command's. The hindsight signal pass shows a failed run next to the
  skill ("script failed"), so a script that keeps failing becomes a
  correction on its skill instead of going unseen.

Each event payload is the call dict itself: `{skill, op, turn}`, plus `ok` on
a `run` whose outcome is known, optionally carrying `iteration` and
`session_key`. `turn` is the 1-based place of the call's message in the
session, the numbering a transcript line is cited by. Because this fires per call rather than
per turn, a turn that views two skills and edits one emits three separate
`skill.used` events. `emit_skill_used` is best-effort and a no-op on an empty
call list. `_state_save` runs after the turn's run has released its telemetry
binding, so the loop passes the session key and the events go to that
session's own log.

### `skill.observation_logged` — the feedback signal

Emitted from `log_observation` (`durin/agent/skill_observations.py`) every
time an observation is appended, an existing OPEN record is bumped by
dedup, an APPLIED record is reopened because its issue came back, or a
sighting is noted on a turned-down gap that stays closed. The
payload — `{skill, kind, dedup_bumped, count}`, plus `reopened: true` on a
reopen and `closed: true` on a closed gap — makes the cases distinguishable: `dedup_bumped=False, count=1` is a
brand-new observation; `dedup_bumped=True, count=N` is the Nth time the same issue (by
the paraphrase-tolerant `_same_issue` match) has recurred for that skill. A
dashboard tracking this event over time can see whether observation volume for
a skill is growing (a real, recurring problem) or was a one-off that never
repeated.

This event fires from both sources that write to the queue: the in-session
`skill_observe` tool and the hindsight `discover_skill_signals` dream pass —
the event itself doesn't distinguish which source logged it (the accompanying
`memory.dream.skill_signals` event, below, is what isolates the hindsight
volume specifically).

### `skill.curation_action` — one applied (or attempted) action

Emitted once per action `curate_catalog` (`durin/agent/skill_curation.py`)
processes, including the deterministic frontmatter backfill that runs before
the LLM judge is invoked. The `action` field takes one of: `backfill`,
`evolve`, `restructure`, `fuse`, `retire`, `principle`, `retire_principle`.
`applied` is a boolean — a judge-proposed action that fails validation (an
out-of-scope skill name, a fuse with a manual source, a principle proposal
past the cap) is still emitted with `applied=false`, so the event stream
captures judge proposals that didn't stick, not only successful mutations.
`skill` names the target when the action has one (absent for a bare `principle`
add).

### Judge parse failures — `memory.dream.parse_failure` with `stage=curation|suggestions`

The judge reviews the selected skills in batches (see
`02_lifecycle_and_curation.md` §4). When a batch's answer cannot be used — one
the model did not finish (any `finish_reason` but `stop`: cut at the output
limit, filtered, refused; never parsed, since a repaired fragment would apply
an edit whose replacement text stops short), a provider error, or output that
cannot be parsed at all (unloadable JSON, wrong top-level type — prose instead
of the action object — or `actions` / `observations` that are not lists of
objects) — the pass emits the
shared `memory.dream.parse_failure` event with `stage=curation` (auto path) or
`stage=suggestions` (manual path), carrying `finish_reason` and, for an
unparseable answer, the parser's `error`. That batch stamps nothing: its skills
keep their stale curation marker and the suggestion cursor does not advance.
The batch is split and retried within the pass; the skills still without a
usable answer re-enter the next run instead of the review being silently
consumed as a no-op. A valid response with empty `actions` is a completed
review and stamps normally. With these two stages the event stays a telemetry
row and does not reach the webui Dream feed — a refusal the split recovers is
routine; what the pass could not recover reaches it once per pass as
`skill.curation_unrecovered` (below). The run's summary carries `failed` (how
many selected skills got no usable answer) and `judge_parse_failed: true`.

### `skill.curation_unrecovered` — what a pass could not recover

Emitted once by a `curate_catalog` or `suggest_manual_skills` pass, and only
when something did not recover: `{stage, failed, stalled, ended_early?,
carried_over?}`. `stage` is `curation` or `suggestions`; `failed` counts the
skills whose review got no usable answer even judged alone, `stalled` the
delta skills set aside, and when the pass ended with skills still to review,
`ended_early` says why — `model_failing` (`_FAILED_IN_A_ROW` single-skill
reviews in a row failed) or `time_cap` (`memory.dream.max_seconds_per_run`) —
and `carried_over` how many it did not reach. A batch whose refusal the split
recovered is in none of these. It is a member of
`dream_digest.DREAM_ACTIVITY_TYPES`: the Dream feed shows it as one `warning`
line per pass.

### `skill.curation_stalled` — a skill set aside

Emitted when a skill's own review — judged alone, after its batch was split
down to it — has failed `skill_curation._STALL_REVIEWS` passes in a row on the
same body under the same curation rules. `{stage, skill, failures}`: `stage` is
`curation` or `suggestions`. From then on the pass leaves the skill out of its
delta (the run summary counts it as `stalled`) until its body or the rules
change, or `skill_curation._STALL_DAYS` pass since its last failure; a retry
that fails sets it aside again at once, and emits again.

### `skill.curation_run` — the pass summary

Emitted once per `curate_catalog` invocation, whether or not the delta was
empty. `{reviewed, applied, deferred, backfilled, failed, stalled}`: `reviewed` is the size of
the selected (budget-capped) delta, `applied` counts the actions from
`skill.curation_action` that succeeded, `deferred` is how much of the delta
exceeded `skill_curation.DEFAULT_BUDGET` and rolled to a later run — a
`deferred > 0` reading is the visible sign that curation throughput is behind
the rate skills are changing — `backfilled` is how many skills got a
deterministic frontmatter repair this run, `failed` how many selected skills
got no usable judge answer, their own or because the pass ended before them
(left unstamped for the next run), and `stalled`
how many delta skills were set aside after repeated failed reviews. An
empty-delta run still emits with
all-zero counts, so a dashboard reading this event can distinguish "curation
ran and found nothing to do" from "curation didn't run at all."

### `skill.suggestion_resolved` — user resolution of a manual-skill suggestion

Emitted from `SkillsService.accept_suggestion` / `.reject_suggestion`
(`durin/service/skills.py`) — the webui Pending-page actions for a
`suggest_manual_skills`-produced suggestion (see
`02_lifecycle_and_curation.md` §4). `{skill, action, resolution}`: `action` is
the suggestion's original type (`evolve` / `retire`), and `resolution` is
`"accepted"` or `"rejected"`. This is the only skill-loop event whose actor is
the **user**, not the dream — it measures how often the judge's manual-skill
proposals actually match what the user wants, which `skill.curation_action`
cannot answer for `auto` skills (those get applied without a human gate).

### Dream and search events this document also covers

**`memory.dream.skill_extract`** (`durin/telemetry/schema.py`:
`MemoryDreamSkillExtractEvent`) is emitted once per `run_skill_extract_pass`
invocation, with `{skills_touched, gaps_closed, gaps_waiting, duration_ms}`
plus one of two fields that say what kind of pass it was. A pass that ran also
carries `gaps_given_up`: gaps closed because the pass was handed them
repeatedly and authored none. `gaps_waiting` is
how many open gaps were not handed to the pass because they were seen on too
few occasions — a queue that only grows shows here. `skipped` marks a pass
that made no model call: `"no_gaps"` when no gap was over the bar,
`"unchanged"` when its whole request matched the last completed run's
(`02_lifecycle_and_curation.md`); its counts are 0. A pass that ran carries
`stop_reason`: the agent runner's stop reason (`completed` when the sub-agent
reached an answer, `error` for a provider failure, `max_iterations` for a
budget stop, or any other value the runner stops with), or `exception` when
the run raised — so a failed night reads apart from a night that found
nothing, both of which report `skills_touched: 0`. `skills_touched`
counts genuine authorings — a `skill_write` call that actually landed a
skill — not every call the tool returned a response for: a
composition-rejected or quarantined call produces the identically-named tool
event with the same runner-level `status: "ok"` (the call itself didn't raise
or return an error string), so counting by tool name and status alone would
over-count. The pass tells a landed skill apart by checking the tool event's
truncated `detail` field for `"ok": true` — the only signal available, since
tool events don't carry the full JSON payload, but `_finalize_skill`'s success
dict always puts `"ok": true` first, so it lands well inside that truncation
window regardless of length. `gaps_closed` is the count
`_resolve_gap_observations` returned for the same pass
(`02_lifecycle_and_curation.md`) — how many logged `new:*` gaps a
newly-authored skill closed. Together they are the production-side
counterpart to the loop-stage events above, answering "how many new skills did
the dream author this run, and how many coverage gaps did that close." The
webui Dream digest (`durin/memory/dream_digest.py::map_dream_event`) surfaces
this only when `skills_touched > 0`, since the pass reports on every dream
cycle and a zero-result or skipped pass is not feed-worthy noise.

**`memory.dream.skill_signals`** (`MemoryDreamSkillSignalsEvent`) is emitted
once per `discover_skill_signals` call with `{proposed, logged, gaps_matched,
skills}`:
`proposed` is how many well-formed signals the LLM's answer parsed into
(malformed items are dropped before the count), `logged` is how many of those
`log_observation` accepted — a new record, a dedup bump or a reopen (a
difference between the two means `log_observation` refused a signal, for
example an invalid skill reference). `gaps_matched` is how many proposed gaps
were recognised as a flagged gap under another name and logged under that
gap's name; `skills` lists the names as logged. This is the aggregate
counterpart to the per-observation `skill.observation_logged` events the same
call produces — `skill.observation_logged` tells you *which* skill and
whether it was a dedup bump; `memory.dream.skill_signals` tells you the
hindsight pass's overall proposal-to-logged yield for one session.

**`memory.skill_miss`** (`MemorySkillMissEvent`,
`durin/telemetry/schema.py`) is emitted whenever a `kinds="skill"`
`memory_search` call returns zero results, with `{query, result_count,
had_skill_candidate}`. `had_skill_candidate=true` distinguishes a real silent
miss — skills exist on disk but the search surfaced none of them, worth
investigating as a ranking or indexing problem — from the expected case of an
empty catalog. Every search's `memory.recall` row also carries
`skill_result_count` — how many of the returned hits were skills — and
`prefetch: true` when the automatic per-turn prefetch ran it, so the rows
count how often a skill reached the model without being asked for. They carry
no skill names. This is a retrieval-health signal, not a loop-production
signal; see `../memory/03_search_pipeline.md` and
`../memory/07_telemetry_and_observability.md` for the broader search
telemetry it belongs to.

### From telemetry to webui

All these events are best-effort JSONL writes via `emit_tool_event`
(`durin/agent/tools/_telemetry.py`), read back by whichever surface needs
them — there is no separate skills-specific telemetry sink.

- The **Dream digest** (`GET /api/v1/memory/dream/digest`,
  `MemoryService.dream_digest` in `durin/service/memory.py`) scans the local
  telemetry JSONL for `memory.dream.*` types and maps them through
  `dream_digest.map_dream_event` into feed items; `memory.dream.skill_extract`
  becomes a `"created"` item ("Created N new skill(s) from session patterns")
  and `memory.dream.skill_signals` becomes an `"improved"` item, each
  deep-linking to the named skill when a specific one is identified. This is
  the same digest DreamView renders for entity merges and discoveries — see
  `../memory/05_dream_cold_path.md` §6 for the full Dream section layout.
- The **Skills panel** (`SkillsView.tsx`) reads `use_count`, `last_used_ms`,
  and `open_observations` per skill from `GET /api/v1/skills`, enriched
  server-side by `_enrich_usage`
  (`durin/service/skills.py`) via `skill_usage.collect_usage_and_last_used` —
  a single glob-and-read pass over `sessions/*.meta.json` within a 30-day
  (720-hour) window, summing all of each skill's op counts (`view`, `read`,
  `edit`, `run`) for `use_count` and tracking the newest matching sidecar
  mtime for `last_used_ms`. `open_observations` is a separate count of OPEN records
  whose `skill` field names that skill exactly (`new:*`/`all` records are not
  attributed to any installed skill). These read-model fields are *derived
  from* the skill-call and observation data the `skill.*` events also
  describe, not from the events themselves — the panel reads current sidecar
  state rather than replaying the telemetry stream. Behind the count badge,
  the skill detail pane lists the OPEN records themselves (issue, proposed
  improvement, recurrence) from `GET /api/v1/skills/observations?skill=<name>`
  and offers manual resolution via
  `POST /api/v1/skills/observations/{id}/resolve` — `applied` marks the issue
  handled, `declined` keeps the record as the curation judge's memory against
  re-proposing it, and `upstream` (offered on builtin skills) records that the
  fix is owed by durin itself.
- **`last_used_ms` is a disclosed approximation.** Session sidecars carry only
  an aggregated `derived.skill_calls` list, not a per-call timestamp, so the
  sidecar file's own mtime is the closest available signal for "when was this
  skill last touched." The webui surfaces this honestly: the "last used" label
  carries a tooltip (`skills.lastUsedApprox`) rather than presenting the value
  as an exact timestamp.
- **`skill.curation_action`** *does* have a dedicated reader: it is a member of
  `dream_digest.DREAM_ACTIVITY_TYPES`, and `map_dream_event` turns each
  *applied* action into a Dream-feed item — `kind: "retired"` for a `retire`,
  `kind: "improved"` for every other verb — deep-linked to the named skill and
  surfaced through the same `GET /api/v1/memory/dream/digest` path as the
  `memory.dream.*` events above. So does **`skill.curation_unrecovered`**,
  one `warning` item per pass that left something unrecovered. The other
  `skill.*` events —
  `skill.authored`, `skill.used`, `skill.observation_logged`,
  `skill.curation_run`, `skill.curation_stalled`, `skill.suggestion_resolved`,
  `skill.observation_resolved`, and `skill.observation_stalled` — have no
  dedicated webui reader; they exist as a queryable telemetry stream (local
  JSONL) for offline analysis of the loop's effectiveness, the same as many `memory.*`
  events with no webui surface.

## 5. Key types & entry points

| Symbol | File | Role |
|---|---|---|
| `SkillAuthoredEvent` | `durin/telemetry/schema.py` | `{name, actor, session?, model?, ramp, composition, scan_verdict?, files_count}` — one skill activation, via write/publish/backstop. |
| `SkillUsedEvent` | `durin/telemetry/schema.py` | `{skill, op, turn, ok?, iteration?, session_key?}` (`op`: view/read/edit/run) — one skill touch. |
| `SkillObservationLoggedEvent` | `durin/telemetry/schema.py` | `{skill, kind, dedup_bumped, count, reopened?}` — one observation append, dedup bump, or reopen. |
| `SkillCurationActionEvent` | `durin/telemetry/schema.py` | `{action, skill?, applied}` — one curation action attempt. |
| `SkillCurationRunEvent` | `durin/telemetry/schema.py` | `{reviewed, applied, deferred, backfilled?, failed?, stalled?}` — one curation pass summary. |
| `SkillCurationStalledEvent` | `durin/telemetry/schema.py` | `{stage, skill, failures}` — a skill whose own review keeps failing, set aside. |
| `SkillCurationUnrecoveredEvent` | `durin/telemetry/schema.py` | `{stage, failed, stalled, ended_early?, carried_over?}` — what one skill-review pass could not recover. |
| `SkillSuggestionResolvedEvent` | `durin/telemetry/schema.py` | `{skill, action, resolution}` — user's accept/reject of a manual-skill suggestion. |
| `SkillObservationResolvedEvent` | `durin/telemetry/schema.py` | `{skill, kind, disposition}` — user's manual resolve/dismiss of an open observation. |
| `SkillObservationStalledEvent` | `durin/telemetry/schema.py` | `{skill, kind, attempts}` — curation stopped trying an OPEN observation (emitted by `apply_dispositions`). |
| `MemoryDreamSkillExtractEvent` | `durin/telemetry/schema.py` | `{skills_touched, gaps_closed?, gaps_waiting?, gaps_given_up?, duration_ms?, stop_reason?, skipped?}` — one skill-extract pass summary; `skipped` (`"no_gaps"` or `"unchanged"`) on a pass that did not run, `stop_reason` on one that did. |
| `MemoryDreamSkillSignalsEvent` | `durin/telemetry/schema.py` | `{proposed, logged, skills?}` — one hindsight-pass summary. |
| `MemorySkillMissEvent` | `durin/telemetry/schema.py` | `{query, result_count, had_skill_candidate, iteration?, session_key?}` — a zero-result skill search. |
| `_finalize_skill` | `durin/agent/skills_store.py` | Emits `skill.authored` (`ramp="write"`/`"publish"`) once a skill clears the shared activation core; a quarantined skill emits nothing. |
| `sweep_unverified_skills` | `durin/agent/skill_lifecycle.py` | Emits `skill.authored` (`ramp="backstop"`) when it can attribute a swept skill to a session; emits nothing when it falls back to `unverified:workspace`. |
| `emit_skill_used` | `durin/agent/skill_usage.py` | Emits `skill.used` per call in a turn's `skill_calls`. |
| `collect_usage_and_last_used` | `durin/agent/skill_usage.py` | Single-pass sidecar scan producing per-skill op counts and last-touched mtime; backs the webui usage line. |
| `log_observation` | `durin/agent/skill_observations.py` | Emits `skill.observation_logged`; the single write path for the observation queue. |
| `curate_catalog` | `durin/agent/skill_curation.py` | Emits `skill.curation_action` per action, `skill.curation_run` once per pass, `skill.curation_stalled` per skill set aside and `skill.curation_unrecovered` once per pass that left something unrecovered (the last two as `suggest_manual_skills` does for manual skills). |
| `_enrich_usage` | `durin/service/skills.py` | Server-side join of usage + observation counts onto the `GET /api/v1/skills` payload. |
| `SkillsService.accept_suggestion` / `.reject_suggestion` | `durin/service/skills.py` | Emit `skill.suggestion_resolved` on user resolution of an Inbox suggestion. |
| `resolve_observation` | `durin/agent/skill_observations.py` | Emits `skill.observation_resolved` on the user's manual resolution of an observation. |
| `discover_skill_signals` | `durin/agent/skill_signals.py` | Emits `memory.dream.skill_signals`; also drives `skill.observation_logged` via `log_observation`. |
| `run_skill_extract_pass` | `durin/memory/dream_passes.py` | Emits `memory.dream.skill_extract`. |
| `map_dream_event` | `durin/memory/dream_digest.py` | Maps `memory.dream.skill_extract` / `.skill_signals` (and other Dream events) into webui feed items. |

## 6. Configuration & surfaces

Telemetry emission for these events is unconditional wherever the underlying
action occurs — there is no separate on/off switch for the `skill.*` events
themselves. What gates whether the *producing* action happens at all is
documented in `02_lifecycle_and_curation.md` §6
(`memory.dream.skill_signals_enabled`, `memory.dream.skill_suggestions_enabled`,
`skill_curation.DEFAULT_BUDGET`).

- **Local JSONL sink** — every event goes through the same
  `emit_tool_event` best-effort writer used across durin's telemetry surface;
  see `../memory/07_telemetry_and_observability.md` for the sink's file
  location and rotation behavior, which is not skills-specific.
- **`GET /api/v1/skills`** (`SkillsService.list`, `durin/service/skills.py`) —
  returns each skill's inventory row enriched with `use_count`,
  `last_used_ms`, and `open_observations`. Run off the event loop
  (`asyncio.to_thread`) because both the catalog scan and the sidecar glob are
  blocking filesystem work.
- **`GET /api/v1/memory/dream/digest`** (`MemoryService.dream_digest`,
  `durin/service/memory.py`) — includes `memory.dream.skill_extract` /
  `.skill_signals` activity in the same feed as entity merges and discoveries;
  see `../memory/05_dream_cold_path.md` §6 for the full digest and live
  websocket (`dream_progress`) behavior shared across all Dream passes.

## 7. Curated rationale

**Why `skill.authored` exists as its own event, separate from
`memory.dream.skill_extract`.** `memory.dream.skill_extract` measures only the
dream's own production (the skill-extract pass) — it cannot see a skill
`skill_write`d or `skill_publish`d by the in-loop agent mid-conversation, or a
skill the unverified-origin sweep manages to attribute after the fact.
`skill.authored` is emitted from the one place all three routes actually
converge — `_finalize_skill` and the sweep — so it is the single source for
"was a skill genuinely activated," regardless of which route produced it.

**Why per-item events in addition to per-run summaries.** `skill.
curation_action` and `skill.used` fire once per item rather than being folded
into a single per-run aggregate, because the interesting question is usually
*which* skill — which one keeps generating corrections, which one nobody
loads, which one the judge keeps trying to evolve. A per-run count alone
cannot answer "which skill" without re-deriving it from raw session data;
emitting the per-item event once is cheaper than reconstructing it later.

**Why `applied=false` actions are still emitted.** A judge proposal that fails
validation (wrong scope, manual fuse source, principle cap) is still useful
signal — it can mean the judge is drifting from the actual delta it was shown,
or that a cap needs raising. Silently dropping failed proposals from the event
stream would make that drift invisible.

**Why `last_used_ms` is disclosed as approximate rather than hidden or made
exact.** The alternative to an honest approximation is either adding a new
per-call timestamp write path (cost: an extra write on every skill touch, for
a UI-only benefit) or hiding the signal (cost: the user loses "roughly how
recently was this used," which is useful even imprecise). Disclosing the
approximation in the UI lets the value stay useful without overstating its
precision.

**Why `skill.suggestion_resolved` exists separately from `skill.
curation_action`.** `curation_action` measures what the *judge* decided to
apply to `auto` skills, unilaterally. `suggestion_resolved` measures what the
*user* decided about a manual-skill proposal the judge could not apply on its
own. Conflating the two would erase the distinction the whole suggestion path
exists to preserve — judge autonomy over `auto` skills, human gate over
`manual` ones — from the telemetry that measures it.

For the underlying observation queue, curation delta, and suggestion lifecycle
these events instrument, see `02_lifecycle_and_curation.md`. For the general
telemetry event-catalog conventions (naming, best-effort emission, schema
registration), see `../memory/07_telemetry_and_observability.md`.
