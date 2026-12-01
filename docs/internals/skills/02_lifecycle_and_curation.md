---
title: Skills — cold-path lifecycle and curation
audience: humans and LLMs implementing or modifying the skills subsystem
related: 00_overview.md, 01_format_and_interop.md, 03_telemetry_and_effectiveness.md
---

# Skills — cold-path lifecycle and curation

## 1. Purpose

**00_overview.md** describes the skills subsystem as it appears in a single
turn: create, import, retrieve. This document is the **cold path** — the
asynchronous machinery that keeps the catalog usable over weeks of drift: a
sub-agent that mines conversations for reusable procedures, a feedback queue
that captures live corrections, and a daily judge that decides what to evolve,
fuse, retire, or leave alone.

It exists because a skill's quality is only visible in hindsight. Whether a
skill's steps are still accurate, whether two skills have drifted into
duplicates, whether a skill is obsolete — none of that is
knowable at write time. (Disuse alone retires nothing: the judge reads a
skill's content, and a skill that is never used and never reported on is not
brought back for review.) The cold path answers those questions asynchronously,
off the interactive turn, the same way Dream's memory passes consolidate the
entity graph (see `../memory/05_dream_cold_path.md`).

## 2. Mental model

**1. Two feedback channels feed one judge.** A skill can drift for two
reasons: its own body goes stale, or live usage surfaces a problem. The
curation judge in `durin/agent/skill_curation.py` is the single place both
converge — a changed body pulls a skill into the review delta, and so does an
open observation, even when the body itself is untouched.

**2. Observations are logged in the moment, judged later.** The
`skill_observe` tool and a hindsight dream pass both write to the same
append-only queue (`skills/.observations.jsonl`). Logging is cheap and
non-judgmental — deciding whether an observation warrants a change is deferred
to the daily curation pass, which has the whole catalog and the whole day's
signal in view.

**3. Create derives; import rejects.** The two paths that bring a skill's
frontmatter into existence make an opposite trust call. `skill_write` /
`dream_create_skill` and `dream_fuse_skills` **derive** a missing `name` /
`description` from the body — self-authored content is repaired, because the
author is durin itself and the content is already trusted. `skills_import.py`
does the reverse: `validate_skill` treats a missing name or description as a
hard error and `install_imported_skill` raises `SkillImportRefused` rather
than guessing — third-party content is refused, not patched, because inventing
metadata for text durin didn't write would launder an untrusted skill into the
catalog under a fabricated description.

**4. Curation reviews the delta, not the catalog.** `needs_curation` per skill
plus the open-observation set define what changed since the last pass. A
stable skill costs nothing to leave alone; curation's cost scales with how
much changed, not with how large the catalog has grown.

## 3. Diagram

```mermaid
flowchart TD
    subgraph Signal["Signal sources"]
        SESS["sessions/*.jsonl (new turns)"]
        OBS_TOOL["skill_observe tool\n(in-session, explicit)"]
        GAP_LOG["logged gap observations\n(new:<name>)"]
    end

    subgraph Extract["Dream extract pass (per session, reactive + cron)"]
        SIG["discover_skill_signals\n(hindsight correction/gap detection,\ntail-windowed)"]
    end

    OBS_TOOL --> OBSQ
    SESS --> SIG
    SIG -->|log_observation| OBSQ[".observations.jsonl\nOPEN / APPLIED / DECLINED / UPSTREAM\nJaccard dedup, count>=2"]

    subgraph SkillExtract["Skill-extract pass (daily cron, agentic)"]
        SE["run_skill_extract_pass\nsub-agent: search -> acquire seed -> write,\nor author from scratch"]
    end
    SESS --> SE
    GAP_LOG --> SE
    OBSQ -->|"new:* gaps"| GAP_LOG
    SE -->|skill_write| SKILLS["workspace/skills/<name>/"]
    SE -->|"gap closed"| OBSQ

    subgraph Curation["curate_catalog (daily cron, final step)"]
        BACKFILL["backfill_surface_frontmatter\n(deterministic, pre-judge)"]
        DELTA["delta = needs_curation OR open-observation OR backfilled\n(minus skills set aside)"]
        JUDGE["LLM judge, batch by batch\n(a cut or unreadable answer splits the batch):\nevolve / restructure / fuse / retire /\nprinciple / retire_principle"]
        DRIFT["check_upstream_drift\n(re-fetch + re-scan)"]
    end
    SKILLS --> BACKFILL --> DELTA
    OBSQ -->|open records pull skill in| DELTA
    DELTA --> JUDGE
    DRIFT -.->|safe upstream body, as evidence| JUDGE
    JUDGE -->|auto skills| SKILLS
    JUDGE -->|manual skills, gated by\nskill_suggestions_enabled| SUGG[".suggestions.json\n+ expiring tombstones"]
    JUDGE -->|per-observation disposition| OBSQ
    JUDGE -->|principle| PRIN[".principles.jsonl (cap 12)"]
```

## 4. How it works

### Skill-extract: recurring gaps to reusable procedures

`run_skill_extract_pass` (`durin/memory/dream_passes.py`) is the only agentic
dream pass in the skills subsystem — it spins up an `AgentRunner` sub-agent
rather than making a single structured LLM call. Its only input is the queue
of **logged gaps**: OPEN observations whose `skill` field starts with `new:`,
coverage gaps flagged in hindsight by the signal pass (see below) or by the
agent in session. It never reads a session's text to look for a procedure by
itself, and its `skill_write` door refuses any name that is not one of the
gaps it was handed (`only_names`), so every skill it authors has passed the
same bar.

**One gap per working name.** A procedure seen again is logged under the same
working name, but its issue text is written afresh and seldom matches the
earlier one, so one gap is usually several records. `open_gaps`
(`durin/agent/skill_observations.py`) reads them as one, grouped by normalized
name: the sessions it was seen in, the days it was logged on, and the newest
record's issue and improvement.

**The bar: seen on more than one occasion.** A gap is handed to the sub-agent
once it was seen on `memory.dream.skill_gap_min_occasions` separate occasions
(default 2). The number of occasions is the larger of its distinct sessions and
its distinct days: a chat kept open for weeks is a single session, and two
slices of one conversation read on the same night are a single day. A gap
below the bar waits in the queue, untouched; one sighting says a procedure
happened, not that it will happen again. Setting the bar to 1 authors from a
single sighting. `_skill_extract_messages` returns `None` when no gap is over
the bar, and the pass then makes no model call (`skipped: "no_gaps"`). A person
who wants a skill for something done once asks for it in the conversation;
that path does not go through this pass.

**An existing skill comes before a new one.** A catalog does not fit a prompt
once it grows, so the pass is not asked to read it: for each gap,
`_gap_closest_skills` searches every installed skill with the gap's own text
(`closest_skills`, `durin/agent/skill_lookup.py`) and puts the nearest few in
the request with their whole descriptions. The search ranks name, description
and body from the `SKILL.md` files themselves, so it needs no index and sees a
skill written a moment ago; with a vector index it asks the `memory_search`
pipeline first. The sub-agent can search further itself (`memory_search`,
`kinds="skill"`) and read a candidate. When a skill covers the gap — under
another name, or as part of a broader skill — it calls `skill_gap_covered`
instead of authoring: the gap closes at once as one `DECLINED` record carrying
`covered_by`, and whatever the gap's sessions showed that the skill lacks is
logged as an `improvement` on that skill for curation to apply. The event
counts these as `gaps_covered`.

**A gap the pass keeps turning down is closed.** The sub-agent leaves a gap
unauthored when a skill or a workflow already covers the procedure, and the
gap would be handed to it again on every new sighting. After a run that
reached its answer (`stop_reason: "completed"`) and tried no write that was
refused, `note_gap_handovers` counts one handover for each gap still open —
once per time the gap was seen again, so a rerun caused by something else (a
new skill, another gap) is not a second verdict. At `GAP_HANDOVERS` (3) the
gap is closed: its records collapse into one `DECLINED` record for the name
(the newest, so observation ids are never reused), carrying every session and
a `closed_reason`. A failed run counts nothing. From then on `log_observation`
notes a sighting of that name on the closed record (`seen_since_closed`,
`last_seen`) instead of opening a gap, so the pass is not handed it again. A
gap a person declines closes the same way, whichever of its records was
declined. Nothing reopens a closed gap, and the dashboard's observation list
shows open records only — a closed gap is read in `skills/.observations.jsonl`;
a person who wants the skill asks for it in a conversation.
Matching is by normalized name only: the same procedure logged under a
different name is a different gap.

Each gap over the bar is one line of the `LOGGED GAPS` block — its working
name, the newest issue text and the number of occasions — followed by its
evidence (`_gap_evidence`): the end of the last sessions it was seen in and the
observations recorded from those sessions about existing skills, marked as
overriding the gap's text. The session ends share one budget
(`_GAP_EVIDENCE_TOTAL_CHARS`), so a single ready gap gets long ones; with more
sessions than the budget holds, the gaps past it come with their line and
related records only. A gap logged mid-session can carry that slice's
failed guesses; the prompt tells the extractor to encode only facts a session
shows working.

The sub-agent (`ToolRegistry` built by `_build_skill_extract_tools`) carries
`ReadFileTool`, `EditFileTool`, `SkillWriteTool`, `SkillSearchTool`,
`SkillAcquireSeedTool`, `ListWorkflowsTool`, `WorkflowWriteTool`,
`WorkflowScriptWriteTool`, and `DependentsTool`, and runs
with a bounded `max_iterations=8`. Its system prompt
(`_SKILL_EXTRACT_PROMPT`) fixes a strict frontmatter and size contract
before it ever writes: every skill it authors MUST carry `name` and
`description` in YAML frontmatter, the description is described as the *only*
text the agent later reads to decide when a skill applies, and the skill
should stay under roughly 150 lines — reference material bundled or linked
rather than inlined. The prompt also instructs the sub-agent to prefer
*acquiring* a published skill (`skill_search` then `skill_acquire_seed`) over
authoring from scratch, and — when closing a logged gap — to use the gap's
working name **verbatim**, which is what lets gap-resolution match by name
afterward. Authorship must always be in English, with descriptions stating that
their triggers apply regardless of the conversation's language, even when the
mined conversation was not in English.

The prompt also embeds the **composition doctrine**, the workspace's
**workflow catalog**, and the **workflow authoring reference**
(`durin/agent/skills_doctrine.py`). None of these are paraphrases:
`composition_doctrine()` loads the "Before building: is a skill even the right
tool?" section of the builtin `skill-creator` skill verbatim at assembly time,
and `workflow_authoring_reference()` loads the builtin `workflows` skill's
authoring schema (every node kind, including the deterministic `script` node)
the same way — the sub-agents' file tools are workspace/staging-scoped and
cannot read the packaged skill, so the schema travels in the prompt instead of
as an unreachable pointer. Both authoring surfaces (the skill-extract pass and
the agentic restructure) read the same single source. The
instruction it carries: a step an existing workflow automates must be
*delegated* (the skill contributes the domain layer and calls `run_workflow`);
a recurring orchestration no workflow covers is authored with `workflow_write`
and then delegated to; deterministic transformations become bundled scripts
(`skill_write`'s `files`); only knowledge and judgment stay as prose. The
extract sub-agent's `SkillWriteTool` runs the composition gate (below) in
`hard` mode — an autonomous write of a narration-only body is rejected
absolutely, with no override.

After the sub-agent run, `_resolve_gap_observations` walks the OPEN `new:*`
observations and marks a gap `APPLIED` when a skill now exists under its
working name. Matching is **tolerant**, not exact-only: an exact match closes
the gap, and failing that, both the gap's working name and every existing
skill name are passed through `name_key` (`durin/agent/skill_retirements.py`:
lowercase, non-alphanumeric collapsed to hyphens, trimmed) for a normalized
comparison — so a gap logged as `"Release Runbook"` still closes against a
skill authored as `release-runbook`. A gap whose name is a retired skill is
declined. Any other unmatched gap stays OPEN and is offered again to the next
pass. The count of gaps closed this way travels on the pass's own telemetry
event as
`gaps_closed` (`03_telemetry_and_effectiveness.md`), alongside `skills_touched`.

**Unchanged input is not re-run.** Because the gaps stay OPEN until they
close, a quiet night would send the model the same request as the previous
one. Just before starting the sub-agent, the pass
hashes the whole request it is about to send — the assembled messages (system
prompt with the doctrine, workflow catalog, authoring reference, existing and
retired skill names and active principles; the gaps over the bar with their
occasions and evidence), the tool schemas and the model id — and
compares it with the fingerprint stored in `memory/.skill_extract_input.json`.
A match means no model call and no sub-agent: the pass returns at once and its
event carries `skipped: "unchanged"`, with `skills_touched` and `gaps_closed`
at 0. Any input reaching the prompt that changes (a gap crossing the bar, closed or seen
again, one of its sessions moving on, a new skill, retirement, principle or workflow, a different model or tool set)
re-runs the pass. The fingerprint is replaced, with an atomic write, only when
the sub-agent reached its answer (`stop_reason: "completed"`); a provider
error, an exception, an empty reply or the iteration budget leaves the stored
one in place, so the next night tries again. The iteration budget follows the
work (`_skill_extract_turns`): a fixed number of turns per gap handed over,
between a floor and a ceiling, because one gap takes several turns — search
the installed skills, read the nearest, write or close, answer — and a run
that ends on the budget settles nothing and turns no gap down. The run is
given the memory model's context window, so a long one is trimmed to fit. A productive run changes its own
input (a new skill, a closed gap), so the night after it runs once more.
There is no separate skill-extract command: `durin memory dream` runs the same
pass with the same check.

`run_skill_extract_pass` is a sync wrapper (`asyncio.run`) over the async
`AgentRunner` flow so the cron loop, which calls dream passes from a thread,
can invoke it without an event loop of its own.

### skill_write and skill_publish: bundled files, the scan, and the composition gate

`skill_write` accepts optional bundled `files` (path → content) next to
SKILL.md, and a draft promoted via `skill_publish` carries whatever files the
agent already wrote under `skill-drafts/<name>/` — either way, this is the
authoring path for scripts the doctrine prefers over prose steps. Bundled
paths are confined to the skill directory (relative-only, no parent escapes),
and `_finalize_skill` (`00_overview.md` §4) runs `scan_skill` on every new
skill, bundled files or not — the same scanner imports pass through — **before the
skill activates**: a `safe` verdict installs with the verdict stamped in
provenance; `caution`/`dangerous` relocates the whole directory to the import
quarantine with a `.scan.json` (`source: "authored:agent"`), where the
existing approve/reject surfaces review it. Self-authored prose and code both
pass the same scan third-party skills do, whichever ramp produced them.

A quarantined skill whose `SKILL.md` is itself **invalid** (unparseable YAML
frontmatter — classically an unquoted `": "` inside a plain multi-line
description — or a missing `name`/`description`) gates the approve action:
installing a file the loader cannot parse fixes nothing. The quarantine
listing carries `validation_errors`, the dashboard card disables approve and
offers **repair** instead (`repair_quarantined`,
`durin/agent/skills_import.py`; `POST /api/v1/skills/{name}/repair`). Repair
is strictly deterministic — salvage and re-serialize the broken frontmatter,
derive a missing name from the directory, extract a missing description from
the body's first paragraph — previewed as a diff before anything is written,
and never invents content: an unparseable nested block is dropped with a
note, not guessed at. Once repaired and valid, the normal approve gate takes
over.

Prompts are guidance; the **composition gate** (`judge_composition`,
`durin/agent/skills_doctrine.py`) is the enforced invariant — the same pattern
as the plan-verification lint and the import scan gate. At create time
(`dream_create_skill`) or publish time (`publish_draft_skill`), a judge model
(the `judge` aux preset; injectable in tests) checks the body for the two
doctrine violations: a prose-only `NARRATION` of a workflow-shaped procedure —
manual multi-source fan-out, gathering, synthesis or a verification loop —
with nothing delegated and nothing bundled, or `INLINE_CODE`, a deterministic
transformation inlined into the body that should be a bundled script. Either
verdict rejects the save and returns the judge's reason, so the author retries
with feedback. The gate is deliberately narrow (it errs toward accepting
judgment-heavy bodies) and **failure-open**: no judge configured, a judge
error, or an unparseable reply all accept — infrastructure trouble must never
cost a skill.

Before either gate runs, both `dream_create_skill` and `publish_draft_skill`
apply the same body/description integrity floor — an empty body, one with
no derivable description, or a frontmatter block that fails to parse as YAML
(an unquoted `:` in a plain scalar) is refused outright (`_skill_md_integrity`
for publish; the equivalent inline check for create), draft or fresh content
left untouched. The iterative ramp does not get to skip a check the quick one
enforces just because the body was assembled over several tool calls instead
of one. Bounded edits (`apply_skill_edit`) bypass the whole-body floor but
carry the one check a single-occurrence replace still needs: an edit whose
result breaks a previously-valid SKILL.md frontmatter is refused before
anything is written.

Who may override differs by door. The in-session `SkillWriteTool` runs in
`override` mode: after a rejection, the agent surfaces the reason, and if the
user explicitly insists on prose, a retry with `override_composition=true`
saves it — the system warns, the user's word wins (the import gate's trust
model). `skill_publish` shares this same override door and trust model —
there is no dream-side "hard" variant for it, because drafts are only ever
built by the in-loop agent. The dream's `skill_write` instance runs in `hard`
mode instead: the override parameter is ignored and an autonomous
narration-only write cannot land — but the bounce is never silently lost. The
hard door queues the rejected body in the suggestions inbox as a `create`
card (`skill_suggestions.add_gate_bounce`): the full body as a diff, the
gate's reason, and an accept action that IS the user's explicit override
(`apply_suggestion` replays it with `composition_override=True`, actor=user).
A later compliant landing of the same skill name clears the stale card
(`clear_gate_bounces`), so only genuinely unresolved bounces await review. Curation's own
`fuse` and `restructure` run the gate too, on the model curation itself runs on
(the `memory` aux preset), not the `judge` preset. Curation `evolve`
output is not re-gated for composition: the curation judge itself carries the doctrine and the
catalog in its prompt, so gating its output would re-judge the same judge. It is security-scanned,
though: an `evolve` whose result needs review is not written — the skills judge may clear a
`caution` one, otherwise it waits as a pending `skill_edit` request for the Pending page or `durin approvals`
(`../security.md`, Re-scan on skill writes).

### Skill signals: hindsight corrections and gaps

The agent rarely calls `skill_observe` mid-task — judging whether a correction
*generalizes* beyond the current task is hard to do in the moment. Stage 3 of
the memory extract pass (`discover_skill_signals`, `durin/agent/skill_signals.py`)
compensates by re-reading a session's turns after the fact, once the whole
trajectory (including the user's reaction) is visible.

The prompt distinguishes two kinds of signal, both required to **generalize**
— a one-off nitpick specific to the current task is explicitly excluded:

- **`correction`** — while a skill was loaded (visible in the turns'
  `SKILLS LOADED` list, built from turn-indexed `skill_calls` numbered like
  the turns the pass reads — by place in the whole session; a skill opened
  with `skill_view` and one whose `SKILL.md` was read both count, and a run of
  one of its scripts shows with its outcome), the user redirected or corrected
  the output — or its script failed — in a way that implies the skill itself
  should change.
- **`gap`** — the agent completed a multi-step procedure that no existing skill
  covers and that looks likely to recur; its `skill` field is normalized to
  `new:<working-name>`. The prompt carries the catalog (every skill's name and
  a one-line description) and the gaps already flagged — the open ones and
  the ones that were turned down, one line per working name, most recently
  seen first — so a procedure that comes back is logged under the name it
  already has: an open gap counts as seen again, a closed one stays closed. The catalog's size budget is a
  share of the memory model's context window (`_catalog_budget`), never under
  a fixed floor, so a model with room reads every description whole. It
  never drops a name — a skill the pass cannot see would read as a gap — so
  where the catalog outgrows the budget it is the descriptions that shrink,
  all alike, down to names alone. For that case, and for any catalog, the
  prompt also carries the few skills nearest to the turns
  (`closest_skills`), each with its whole description. A procedure a skill
  already covers, even in part, is a `correction` on that skill — whether or
  not the session loaded it; the record does not say which — and a
  procedure an open gap names reuses that gap's name.

**A recurrence under another name is still the same gap.** Occasions are
counted per working name, and the signal prompt names a gap after the
conversation in front of it, so the rule above is not enough by itself: the
same procedure comes back under a second name and neither record ever counts
as seen twice. For every proposed gap whose name is not already a flagged
gap's, `match_flagged_gap` therefore asks one separate question
(`_GAP_MATCH_PROMPT`): is this the same procedure as one of the flagged gaps —
would one skill be the right home for both? The question carries the new gap
and each flagged gap (open or turned down, the same list the signal prompt
shows) with its issue and its improvement text, since the improvement is where
the procedure is written. The answer must be the exact name of a flagged gap;
then the signal is logged under that name and counts as one more occasion of
it. `NONE`, any other text, or a failed call leaves the signal under the name
it came with. The call is made before the store is touched, so it never holds
the store's lock, and it is skipped when nothing is flagged or the pass reused
a name by itself. `memory.dream.skill_signals` counts these as `gaps_matched`.
Gaps logged in-session with `skill_observe` do not go through this step.

Unlike entity discovery (which **head**-truncates, because identity facts tend
to appear early), the skill-signal prompt **tail**-truncates the turns —
corrections land at the end of an interaction, where the user reacts to what
the agent just did. Each parsed signal is written via `log_observation`, so
signals inherit the same dedup and recurrence semantics as directly-logged
observations.

### Observations: the live feedback queue

`durin/agent/skill_observations.py` is a task-observer pattern: log at the
moment feedback occurs, judge later. Records live in
`skills/.observations.jsonl`, committed through the same skills `GitStore`
subtree used for the skills themselves, so every append or status change has
provenance.

- **Kinds.** `correction`, `gap`, `improvement`, `simplify`.
- **Sources.** The `skill_observe` core tool (explicit, in-session); an
  auto-logged `improvement` observation whenever `skill_edit` modifies an
  `auto` skill; and the hindsight `discover_skill_signals` pass above.
- **Dedup.** `log_observation` compares a new observation's issue text against
  every OPEN record for the same skill via `_same_issue`: exact/substring
  containment catches short rewordings, and a Jaccard word-overlap ratio (over
  a similarity threshold) catches paraphrases — LLMs rarely phrase a recurring
  complaint identically twice. A match bumps `count` and `last_seen` on the
  existing record instead of creating a duplicate; `count >= 2` is the
  recurrence signal curation looks for. An issue that matches an `APPLIED`
  record — still active, or already archived — is a regression. That record
  comes back `OPEN` (out of the archive when needed) with its count bumped
  and the new report's improvement (the old one is the fix that did not
  hold), so it reads as recurring, not as a first report. `DECLINED` records
  are not reopened.
- **Concurrency.** The gateway (`skill_observe`, the webui) and the dream
  worker (signal pass, curation) both update these files, so every
  read-modify-write of observations, principles and retirements holds the
  skills store's write lock (`GitStore.write_lock`, the lock its commits
  take).
- **Routing.** A `new:<name>` gap whose name is an existing skill is logged as
  an `improvement` on that skill rather than as a request for a duplicate. A
  gap for a retired skill whose replacement exists is routed to that
  replacement; any other gap for a retired name is declined by the next
  skill-extract pass (Retired skills stay retired, below).
- **Lifecycle.** `OPEN` → `APPLIED`, `DECLINED` or `UPSTREAM`. The first two are
  set in bulk by `apply_dispositions` from the curation judge's per-observation
  verdicts, or one at a time by `resolve_observation` when the user resolves a
  record by hand (see the API surface below); `UPSTREAM` is a manual-only exit.
  `DECLINED` and `UPSTREAM` records are kept **active** (not archived) — together
  they are the judge's memory against re-proposing something already settled,
  which `suppressed_observations` reads (turned-down gaps excepted: they are
  about no existing skill, and `closed_gaps` lists them). `APPLIED` records are moved to
  `.observations.archive.jsonl` by `archive_resolved`, called at the **start** of
  the next curation pass so an applied record gets one full cycle of visibility
  (e.g. in the webui backlog) before leaving the active file.
- **The `UPSTREAM` exit — the one route curation cannot take.** Curation only
  reviews `auto` **workspace** skills, so an observation logged against a skill
  durin *ships* is never shown to the judge and never resolves: it stays `OPEN`
  forever, and the only exits on offer would be a lie (`APPLIED` claims a local
  change that never happened) or a distortion (`DECLINED` rejects a note that is
  usually correct). Applying such a note locally is worse than it looks — a
  builtin can only be edited by forking it into the workspace, and that copy
  shadows the packaged one, so the install stops receiving that skill's
  improvements from every later release for the sake of a gap that belongs to
  durin itself. `UPSTREAM` records that fact: the note is accepted, the fix is
  owed by durin rather than by this workspace, and the record leaves the OPEN
  queue while still holding the judge back from re-proposing it. The webui offers
  it only on rows whose `source` is `builtin`.
- **Skill-ref validity.** A `skill` value is either an existing skill name,
  the literal `"all"` (a cross-cutting record not scoped to one skill), or
  `new:<name>` (a coverage gap, consumed by skill-extract rather than
  curation, once it was seen on more than one occasion).

**Cross-cutting principles.** The curation judge can promote a generalizable
lesson into `skills/.principles.jsonl` via the `principle` action (and retract
one via `retire_principle`). Active principles are capped at
`skill_observations.PRINCIPLES_CAP` — retiring one is required to add another
past the cap — and the active set is injected into both the curation prompt
and the skill-extract prompt, so newly authored and newly evolved skills are
born compliant with standing rules rather than learning them one violation at
a time.

### Curation: the daily delta judge

`curate_catalog` (`durin/agent/skill_curation.py`) runs as the final step of
the daily dream cron, after the consolidation passes. It reviews only
`mode="auto"` **workspace** skills — dream-created and forked-from-builtin
skills, never pristine builtins and never `manual` skills (those go through
the suggestion path below).

**Step 1 — deterministic backfill, before the judge sees anything.** For every
candidate `auto` skill whose frontmatter `description` is empty,
`skills_store.backfill_surface_frontmatter` derives one from the body (see
`_derive_description` below) and commits the fix with `Attribution(actor=
"curation")`. This runs first and unconditionally — a skill with no
description is invisible to the agent (the description is the only text used
to decide when a skill applies), so this repair happens before any LLM
judgment, not as one of its proposals. A skill backfilled this way is added to
the delta explicitly, since the fix only touches frontmatter, not the body,
and so does not itself flip `needs_curation`.

**Step 2 — build the delta.** A skill enters the day's review set if any of:
- `needs_curation` is true for it (see the rules-version + body-hash gate
  below);
- it was just backfilled in step 1;
- it has at least one OPEN observation record.

A skill whose own review keeps failing is set aside and left out (see "When
the judge's answer cannot be used" below). An empty delta returns immediately
with `reviewed=0` and no LLM call.

**Step 3 — cap and defer.** `selected = delta[:budget]` (`budget` defaults to
`skill_curation.DEFAULT_BUDGET`). Anything beyond the cap is **deferred**, not
dropped — it remains in `needs_curation` / the observation queue and is
naturally picked up by a later run. A deferral is logged and reflected in the
run's `deferred` count.

**Step 4 — optional upstream drift, as evidence only.** When a `drift_check`
callable is supplied (wired to `check_upstream_drift` — see below), each
selected skill's upstream source is re-fetched. A body whose re-fetch gate
says `allow` is handed to the judge as `upstream_json` context, to be
incorporated via `evolve` if the judge chooses; a `confirm`/`block` outcome is
left for human review and never auto-incorporated.

**Step 5 — build the prompts and call the judge, batch by batch.** The
selected skills are packed, in order, into batches of at most
`_BATCH_SKILLS` skills and `_BATCH_CHARS` characters of skill text (`SKILL.md`
plus the bundled files shown); a larger skill is a batch alone. The sizes are
set by the judge's answer, not its prompt: an `evolve` carries the text it
replaces and its replacement, so a review that rewrites everything it was
shown (English normalization does) answers about twice the skill text shown,
and a batch is kept to an answer inside the default output limit of a model
preset. Each batch is its own call, answer, apply and stamp.

For each batch, `_build_prompt` renders
`templates/agent/skill_curation.md` with: the batch's skills' full content,
their bundled text files (`_bundle_views`: each file cut to a bounded head,
within a per-skill total and one total for the batch, skills with open
observations first, so a fix that belongs in a script is reviewable; a file
past the budget shows only a "not shown this pass" marker), light
usage context, the upstream drift bodies (if any), the OPEN observations
scoped to the batch's skills plus any `"all"` cross-cutting record (these ride
with the batches until one's answer is used), a compact
DECLINED history (so the judge doesn't re-propose something already rejected),
active principles (read for each batch, so one an earlier batch's answer added
or retired is in force for the next), the **composition doctrine and workflow catalog** (the same
runtime-loaded `skill-creator` section the extract pass embeds). The judge is
told the two doctrine violations it may repair, exactly like the
English-normalization rule: a prose narration of a workflow-shaped procedure
(licensed to `evolve` into a delegating wrapper when a workflow exists, or to
`restructure` — authoring the workflow first — when none does), and inline
deterministic code that should be a bundled script (licensed to `restructure`,
lifting the code into a `scripts/…` file the body invokes). And — critically —
**user hand-edits since the last curation**.

`user_edits_since_curation` (`durin/agent/skills_store.py`) walks the skill's
git subtree log newest-first, stopping at the last `curated @` stamp, and
returns every `Actor: user` commit found in between **together with its
unified diff** (capped per commit at `_USER_EDIT_DIFF_CAP` characters). The
judge is told to treat these as intentional: `auto` mode means dream *may*
improve a skill, not that a user hand-edit is provisional — the judge may still
propose a change for a concrete, stated reason, but must not revert or
overwrite a user's edit silently. A user can edit an `auto` skill directly (see
`01_format_and_interop.md`'s web-editor note); the edit stays `auto`, so dream
keeps curating it going forward.

**Step 6 — apply actions.** The judge's parsed JSON response lists actions,
each validated to stay in scope (its named skill(s) must be in the batch the
judge was shown — so a `fuse` joins only skills reviewed in the same batch)
before it is applied:

| Action | Effect | Guard |
|---|---|---|
| `evolve` | `apply_skill_edit` — bounded find/replace on the skill body, or on one bundled file named in `file`; scanned first, and a riskier result is filed for approval instead of written | target must be in the batch |
| `restructure` | `restructure_skill_agentic` — the judge supplies only an `intent`; an agentic sub-agent authors the fix (bundle a script, author a workflow to delegate to) in an **isolated staging copy** using real tools, the result is validated (integrity floor + composition gate + security scan), and only a validated, complete skill is applied to live via the locked commit — else discarded, live untouched; a result the scan flags is refused and live is untouched | target must be in the batch; requires a non-empty `intent`; the judge never emits whole artifacts inline (that shape corrupted a skill when a completion truncated) |
| `fuse` | `dream_fuse_skills` — merge multiple skills into a new one, preserving source bundled scripts | every source must be in the batch; `dream_fuse_skills` itself refuses any `manual` source, refuses a source anything **depends on** (below), and runs the composition gate + scan on the merged result |
| `retire` | `remove_skill` — delete outright (git-recoverable) and record it as retired, with the optional `replaced_by` | target must be in the batch, and nothing may depend on it (below) |
| `principle` | `add_principle` | capped at `PRINCIPLES_CAP` |
| `retire_principle` | `retire_principle` | id must reference an active principle |

**Nothing autonomous may restructure, fuse away or retire a skill something
depends on.** A workflow work
node names skills in `skills: [...]`, so a skill is not a leaf: rewriting one
changes what that workflow does, and removing one leaves the node pointing at a
name that does not resolve. `_dependency_refusal` (`durin/agent/skills_store.py`)
consults the reverse graph (`durin/registry_graph.py`) and refuses
`dream_restructure_skill` and any `dream_fuse_skills` source that is referenced;
`retire` is guarded at its curation call site rather than inside `remove_skill`,
because a user deleting their own skill from the CLI or the webui is entitled to.
An `evolve` is not refused: a bounded text edit to a skill a workflow names
lands like any other.
The refusal carries the `dependents` back to the caller so the work can be
surfaced to the user as a suggestion instead of discarded. This is a different
question from the `manual` check beside it: that one answers *who may change
this*, this one answers *what breaks if it changes*. The `dependents` tool
(`durin/agent/tools/dependents.py`) exposes the same query read-only, so a pass
can check before attempting rather than discovering a dependency by being refused.

`restructure` exists as a distinct action from `evolve` because a text
find/replace cannot add bundled files or author a workflow — the two moves the
composition doctrine requires to lift inline code into a script or convert a
narration into a delegating wrapper when no workflow yet exists. Unlike `evolve`,
`restructure` is executed by an agentic sub-agent with tools (read the skill's
files, write a script, author a workflow) working in isolation and validated
before it touches live — the judge decides the intent, it does not hand-write the
artifacts. The sub-agent's file tools run against that isolated tempdir copy
with the generic `skills/` write-guard (`00_overview.md`) turned off for the
copy specifically: the copy mirrors `skills/<name>/` only so the sub-agent's
path references line up, and the guard exists to protect the live registry,
which this copy never touches directly — the validated result reaches
`skills/` only through the locked commit above. A restructure the security scan
flags is refused outright rather than filed as a pending approval — a
whole-body rewrite is not one bounded edit, so there is no approval kind that
fits it — and the refusal is logged as an `improvement` observation carrying
the judge's `intent`, so it re-enters the next curation pass instead of being
silently lost. `retire`
exists as a distinct action from `evolve` because an `evolve`-only model can only
push a fully-obsolete skill toward an empty body, leaving dead clutter;
`remove_skill` is the same git-recoverable delete used by the manual admin
removal path.

**Retired skills stay retired.** Removing a workspace skill records it in
`skills/.retired.jsonl` (`durin/agent/skill_retirements.py`) in the same
commit: when, by whom, why, and what replaces it. That covers a person's
removal, a curation `retire` (whose `replaced_by` names the skill that covers it
now) and the workspace sources of a fuse (replaced by the target). A store
whose removals predate these records gets them from its skills history the
first time they are read: `skill(<name>): remove` commits and fuse sources,
unless the name exists again. Names are compared in one form (`name_key`:
`athena_logs` and `Athena Logs` are `athena-logs`). No path brings a retired
skill back without a person:
- the dream's `skill_write` door refuses a retired name, with the notice;
- the in-session `skill_write` and `skill_publish` refuse it too, unless the
  call carries `override_retired` — set only on the user's explicit word,
  after the refusal was shown to them, like `override_composition`;
- a `skill_import` install of a retired name takes no shortcut (no `allow`
  auto-install, no judge): a person decides, shown why it was retired;
- `log_observation` turns a `new:<retired>` gap into an `improvement` on the
  replacement, when one is recorded and exists;
- `_resolve_gap_observations` declines any other open gap for a retired name;
- the skill extractor's prompt lists the retired skills and their replacements.

A skill that lands again — created, published or imported, and committed —
clears its record in that same commit. One that goes to quarantine does not
exist, so its record stands.

**Step 7 — resolve observation dispositions.** The judge's response also
carries a per-observation verdict (`applied` / `declined` / `keep`) for each
OPEN record it was shown; dispositions for ids the judge was **not** shown are
ignored, and `apply_dispositions` writes each answer's dispositions in one
commit.

An `applied` verdict is checked against what this pass actually did. It stands
when a change landed on that record's skill:
- an `evolve` that committed something;
- an applied `restructure`;
- a `fuse` (target and sources);
- a `retire`;
- for `skill: "all"`, a principle change, or a proposed principle that is
  already active (the lesson is in force).

For "the skill already had the fix", it stands when the judge quotes
`evidence` that `_applied_holds` finds, whitespace-insensitive, in the skill's
current files — for `"all"`, in an active principle. Otherwise the record stays
OPEN and gets an `attempts` note (the last few kept) saying what was tried: the
failed edit's error, or the approval it was filed as. The next pass shows the
judge that note.

A record never stays OPEN forever by itself:
- **An edit filed for approval** is settled by the person's decision: at the
  start of each pass (`_settle_decided_edits`) an applied request makes the
  record APPLIED and a rejected one DECLINED. While the request is open, the
  record is not shown to the judge and does not pull its skill in, so the
  same edit is not proposed again.
- **A record nothing can land** — `_STALL_ATTEMPTS` failed attempts — gets
  `stalled_at` (event `skill.observation_stalled`) and stops pulling its skill
  into every pass. It stays OPEN for a person to resolve by hand; a new report
  of the same issue clears the mark and curation tries again.

**Step 8 — stamp.** Every skill of a batch whose answer was used, still
present after its actions run, gets `mark_curated`, which stamps
`provenance.dream_processed_through` (the current body hash) and
`curation_rules` (the current `CURATION_RULES_VERSION`) into its frontmatter.

### When the judge's answer cannot be used

The judge is handed the provider's whole response, not only its text, and
only an answer the model finished (`finish_reason: "stop"`) is parsed. Any
other finish reason refuses the batch's answer unparsed — cut at the output
limit (`length`), stopped by a content filter or a refusal, or a provider
error (`error`, the provider's own retries spent, the text its error
message): a JSON repair of a partial answer yields a well-formed `evolve`
whose replacement text stops short, and applying it would corrupt the skill.
A finished answer is refused when it does not parse, or when its `actions` /
`observations` are not lists of objects (a null list counts as empty). The
whole answer goes to JSON repair, which finds the object behind a preamble,
a reasoning block or a markdown fence by itself; nothing is cut out first,
since an `evolve` quoting a skill's code block carries fences of its own and
a cut aimed at a fence around the answer can end inside a quoted one. Every
refusal emits `memory.dream.parse_failure` (see
`03_telemetry_and_effectiveness.md`).

A refused batch applies nothing and stamps nothing; nor does one whose
answer raises while being applied (a malformed field the shape check does
not cover). It is split in halves and retried within the same pass, down to
single skills, so one skill whose review does not fit, does not parse, or
makes the provider refuse the request never holds back the rest. A provider
error is split like the rest: a request refused for its content (past the
model's context, caught by an input filter) or answered too slowly for the
request timeout fails for that batch and not for a smaller one.

The pass ends early in two cases, and what it did not reach carries over,
unstamped and charged to no skill:

- **The model, not a skill, is failing.** Once `_FAILED_IN_A_ROW`
  single-skill reviews in a row got no usable answer — an outage, a preset
  whose answers never parse — splitting further would only multiply calls
  that fail. The same stop the refine pass makes on consecutive judge
  failures.
- **Its time is up.** `memory.dream.max_seconds_per_run` caps the pass like
  every other dream pass: past it, no new batch starts, and the pass emits
  `memory.dream.max_seconds_reached` (`kind: "curation"` or `"suggestions"`,
  with the `remaining` skills).

Whatever got no usable answer stays unstamped and re-enters the next run; the
run reports it as `failed`.

A refusal the split recovers is routine and stays out of the Dream feed. The
feed gets one `warning` line per pass that left something unrecovered —
skills whose review failed even judged alone, skills set aside (below), or an
early end with skills still to review (event `skill.curation_unrecovered`).

A skill whose review fails even judged alone is recorded in
`skills/.curation_failures.json`, keyed to its body hash and the curation
rules version, and goes after the other delta skills in the next pass — so a
pass that ends early on failing skills has reviewed the rest first. After
`_STALL_REVIEWS` such passes in a row it is **set aside** (event
`skill.curation_stalled`; the run counts it as `stalled`): left out of the
delta, so it does not re-pay the failing calls every pass, until its body or
the rules change — a different review — or `_STALL_DAYS` have passed since
its last failure, so a failure the model caused rather than the skill heals
by itself. A retry that fails sets it aside again at once; a review that
succeeds clears its record.

### The rules-version recheck

`needs_curation` (`durin/agent/skills_store.py`) is true when **either**:

- the skill's body hash no longer matches the hash stored in
  `provenance.dream_processed_through` at the last curation (the ordinary
  change-detection path), **or**
- the skill's stored `curation_rules` value is absent, or older than the
  module constant `CURATION_RULES_VERSION`.

The second condition exists so that adding a new curation rule (a new judge
instruction, a new action type, a new evidence channel) doesn't silently skip
every skill whose body happens to be unchanged — bumping
`CURATION_RULES_VERSION` pulls the entire `auto` catalog back through the
judge exactly once, on the next run after the bump, even for skills whose body
hash still matches. A skill only pays this recheck cost once per rules-version
bump; after `mark_curated` stamps the current version, the body-hash check
alone governs until the constant changes again.

### Frontmatter derivation and anti-collision

`_derive_description` (`durin/agent/skills_store.py`) builds a description
from a skill body when the author (self-authored: the in-loop agent or the
skill-extract sub-agent) omitted one: the first prose paragraph after the H1
title, plus a collapsed rendering of a `## Triggers` section if present,
capped at 500 characters. Two details matter:

- **Whitespace collapse.** The derived description joins the paragraph's
  internal newlines into a single line (`" ".join(prose.split())`) rather than
  keeping the wrapped markdown as-is. A multi-line paragraph landing verbatim
  in the frontmatter would create a **second, identical occurrence** of that
  text in the file (once in the body, once in the frontmatter); a later
  `skill_edit` targeting that paragraph by exact-match text would then find
  two matches and fail the uniqueness check `apply_skill_edit` enforces. The
  fix is a formatting change to the *derived copy* only — the body itself is
  untouched. Where a real duplicate still occurs (e.g. the author quoted the
  same line twice), `apply_skill_edit` returns a descriptive error pointing at
  the frontmatter/body ambiguity rather than a bare "not unique".
- **`_ensure_surface_frontmatter`** is the single function that fills a
  missing `name` (from the skill's directory name) and/or `description` (via
  `_derive_description`). It runs inside `_finalize_skill` (`00_overview.md`
  §4), so every path that converges there — `dream_create_skill` and
  `publish_draft_skill` alike — backfills the frontmatter before the security
  scan and provenance stamp; it also runs directly in `dream_restructure_skill`
  and `dream_fuse_skills` (neither routes through `_finalize_skill`), and via
  `backfill_surface_frontmatter` for curation's deterministic repair step.
  `dream_create_skill` additionally refuses outright when neither the raw
  frontmatter nor the derived fallback yields any usable description — an
  empty derivation means the body itself has no prose to summarize, which is
  a stronger signal than a merely-missing frontmatter field.

### Skill suggestions: the manual-skill path

`suggest_manual_skills` (`durin/agent/skill_curation.py`) is a parallel
curation pass over `mode="manual"` workspace skills, gated by
`memory.dream.skill_suggestions_enabled` (default on). It runs the same kind
of LLM judge as `curate_catalog`, but **never applies an action directly** —
manual mode means the skill is the user's to control. Instead:

1. The delta is `manual` skills where `skill_suggestions.needs_suggestion` is
   true (an evaluation cursor tracks what's already been proposed, without
   ever writing to the user's skill file).
2. The judge proposes only `evolve` or `retire` for manual skills — `fuse`
   (merging skills) and `principle` stay actions available only to the
   auto-curation path, since fusing or asserting a cross-cutting rule against
   a user-owned skill without consent is a stronger claim than adjusting one.
3. Each proposal is reduced to a stable `fingerprint` (action type + target +
   a normalized signature of the change, deliberately independent of the
   judge's rationale wording, since the judge may phrase the same conclusion
   differently run to run) and checked against
   `skill_suggestions.is_tombstoned` before being enqueued.
4. A surviving proposal is written to `.suggestions.json` with a rendered
   unified diff (`make_patch`) for `evolve`, and surfaced on the webui Pending
   page for the user to accept or reject.

The judge reviews the manual delta in the same batches as `curate_catalog`,
with the same refusal of an unfinished or unreadable answer, split-and-retry,
early end, time cap and set-aside (recorded under the `suggestions` stage);
the cursor advances only for the skills of a batch whose answer was used.

Accepting a suggestion replays the recorded action against the live skill
(`skill_suggestions.apply_suggestion`) and removes it from the queue. An
accepted `evolve` is a person's write: it lands on a `manual` skill (the
acceptance is the owner's consent) with an `Approved-by` trailer naming who
accepted it (`decider_of`'s kind — `user` for a dashboard session, `operator`
for a token or a local caller), but one that makes the skill `dangerous` is
refused with its findings (a 409), and a `caution` one lands. A failed
replay leaves the suggestion queued (retriable) and surfaces the concrete
reason as a 409 whose `detail` the webui shows verbatim. One failure mode gets
a machine-readable shape: when the suggestion's skill has meanwhile been swept
into the import quarantine, the accept endpoint answers with
`details.reason = "skill_quarantined"` and the webui renders a localized
"approve or reject it in Skills first, then retry" message — the suggestion
becomes applicable again the moment the skill is approved back in.
Rejecting writes an entry to `.suggestion_tombstones.json` with a
**`DEFAULT_TTL_DAYS`-day expiry** (`skill_suggestions.py`) — a fixed window
after which the same conclusion may be re-proposed, distinct from the refine
pass's permanent `do_not_absorb` tombstone (see
`../memory/05_dream_cold_path.md`). The expiry exists because a rejected
skill suggestion may become correct later — the skill's content or the user's
needs can change — whereas a rejected entity-merge decision about two distinct
real-world things does not become more correct with time.

### Upstream drift

`check_upstream_drift` (`durin/agent/skill_drift.py`) is the function curation
wires in as its optional `drift_check` callable. For a skill whose
`provenance.source` names a real upstream repository, it re-fetches and
re-scans that source. If the content has changed since the skill was
installed **and** the re-scan gate result is `allow`, the fresh upstream body
is handed to the curation judge as evidence for an `evolve` action that
merges the upstream change while preserving the skill's local edits. A
`confirm` or `block` gate result on the re-fetch is **not** auto-incorporated
— it is logged and left for a human to review through the ordinary import
surfaces, the same asymmetry the import gate enforces everywhere else: trust
decisions about external content are never made silently.

## 5. Key types & entry points

| Symbol | File | Role |
|---|---|---|
| `run_skill_extract_pass` / `_skill_extract_async` | `durin/memory/dream_passes.py` | Agentic dream pass: author or acquire skills for the logged gaps over the bar, via a sub-agent. |
| `_skill_extract_messages` | `durin/memory/dream_passes.py` | Assembles the sub-agent's input (the gaps over the bar and their evidence); returns `None` when no gap is over it. |
| `open_gaps` | `durin/agent/skill_observations.py` | The open gaps, one per working name, with sessions, days and `occasions`; newest first. |
| `closest_skills` | `durin/agent/skill_lookup.py` | The installed skills nearest to a text, with whole descriptions: BM25 over each `SKILL.md`'s name, description and body, after the search pipeline when a vector index is given. |
| `close_gap_as_covered` / `SkillGapCoveredTool` | `durin/agent/skill_observations.py`, `durin/agent/tools/skill_gap_covered.py` | Close a gap against the installed skill that covers it (`covered_by`) and log what that skill lacks as an improvement on it. Dream-only tool. |
| `note_gap_handovers` / `closed_gaps` | `durin/agent/skill_observations.py` | Count a handover for each gap the extractor left unauthored and close it at `GAP_HANDOVERS`; list the closed gaps. |
| `_recent_sessions_text` | `durin/memory/dream_passes.py` | Head+tail windowing of recent session transcripts for the extract prompt. |
| `_resolve_gap_observations` | `durin/memory/dream_passes.py` | Closes `new:*` gaps by exact or `name_key` match; declines a gap for a retired name. |
| `discover_skill_signals` | `durin/agent/skill_signals.py` | Hindsight pass: detects generalizing corrections/gaps from a session's turns, tail-truncated; logs via `log_observation`. |
| `log_observation` / `open_observations` / `suppressed_observations` | `durin/agent/skill_observations.py` | Append-with-dedup, and read the OPEN view plus the settled (DECLINED + UPSTREAM) view the curation judge consumes. |
| `apply_dispositions` / `archive_resolved` | `durin/agent/skill_observations.py` | Bulk status transition from judge verdicts; move APPLIED records to the archive file at the next pass's start. |
| `resolve_observation` | `durin/agent/skill_observations.py` | Single-record manual resolution (`applied`/`declined`/`upstream`) behind `POST /api/v1/skills/observations/{id}/resolve`; emits `skill.observation_resolved`. |
| `add_principle` / `retire_principle` / `active_principles` | `durin/agent/skill_observations.py` | Cross-cutting principles store, capped at `PRINCIPLES_CAP`. |
| `curate_catalog` | `durin/agent/skill_curation.py` | Daily delta curation over `auto` workspace skills: backfill, delta build, then judge, apply and stamp batch by batch. |
| `_ask` / `_review_in_batches` | `durin/agent/skill_curation.py` | One judge call that refuses an unfinished or unparseable answer; the batch driver that splits a refused batch and retries it within the pass, and ends the pass early when the model keeps failing or the time cap is reached. |
| `_triage` / `_record_reviews` | `durin/agent/skill_curation.py` | The repeated-failure guard over `skills/.curation_failures.json`: orders skills whose review failed last, sets aside the ones that keep failing, and records each pass's outcome. |
| `suggest_manual_skills` | `durin/agent/skill_curation.py` | Parallel curation pass over `manual` skills that enqueues suggestions instead of applying them. |
| `backfill_surface_frontmatter` | `durin/agent/skills_store.py` | Deterministic pre-judge repair of a missing frontmatter `name`/`description`. |
| `_derive_description` / `_ensure_surface_frontmatter` | `durin/agent/skills_store.py` | Body-derived description (whitespace-collapsed to avoid edit-uniqueness collisions) and the shared frontmatter fill, run by `_finalize_skill` for both authoring ramps. |
| `needs_curation` / `mark_curated` | `durin/agent/skills_store.py` | Delta gate (body-hash mismatch OR stale `curation_rules`) and the post-curation stamp. |
| `CURATION_RULES_VERSION` | `durin/agent/skills_store.py` | Module constant; bump to pull the whole `auto` catalog back through curation once. |
| `user_edits_since_curation` | `durin/agent/skills_store.py` | Reads `Actor: user` commits (with diffs) since the last curation stamp, for the judge prompt. |
| `dream_fuse_skills` / `apply_skill_edit` / `remove_skill` | `durin/agent/skills_store.py` | The mutation primitives curation actions call into (fuse / evolve / retire). |
| `fingerprint` / `is_tombstoned` / `add_tombstone` / `apply_suggestion` | `durin/agent/skill_suggestions.py` | Manual-skill suggestion identity, expiring-tombstone check, and accept-time replay. |
| `check_upstream_drift` | `durin/agent/skill_drift.py` | Re-fetch + re-scan a skill's upstream source; feeds a safe changed body to curation as evidence. |
| `SkillImportRefused` / `validate_skill` | `durin/agent/skills_import.py` | The import-side rejection path — the deliberate asymmetry with the create-side derivation described above. |

## 6. Configuration & surfaces

| Setting | Default | Effect |
|---|---|---|
| `memory.dream.skill_signals_enabled` | `true` | Gates Stage 3 of the memory extract pass (`discover_skill_signals`) — hindsight correction/gap detection. |
| `memory.dream.skill_gap_min_occasions` | `2` | Separate occasions (distinct sessions or distinct days) a logged gap must be seen on before skill-extract may author a skill for it; `1` authors from a single sighting. |
| `memory.dream.skill_suggestions_enabled` | `true` | Gates `suggest_manual_skills`; when off, manual skills are excluded from curation review entirely (they still receive no direct mutation regardless). |
| `skill_curation.DEFAULT_BUDGET` | 50 | Per-day cap on how many delta-selected `auto` skills `curate_catalog` reviews; the rest defer to a later run. |
| `skill_curation._BATCH_CHARS` / `_BATCH_SKILLS` | (module constants) | Size of one judge call's batch — skill text characters and skill count — chosen so the answer fits a preset's default output limit. |
| `skill_curation._STALL_REVIEWS` / `_STALL_DAYS` | (module constants) | How many passes in a row a skill's own review may fail before it is set aside, and how long it stays aside unless its body or the curation rules change. |
| `skill_curation._FAILED_IN_A_ROW` | (module constant) | How many single-skill reviews in a row may get no usable answer before the pass ends, the model rather than a skill failing. |
| `memory.dream.max_seconds_per_run` | `3600` | Wall-clock cap per pass, the skill review included: past it the review starts no new batch; `0` = no cap. |
| `skill_observations.PRINCIPLES_CAP` | 12 | Max active cross-cutting principles; adding past the cap requires retiring one first. |
| `skill_suggestions.DEFAULT_TTL_DAYS` | 30 | Expiry window for a rejected manual-skill suggestion's tombstone. |
| `skills_store.CURATION_RULES_VERSION` | (module constant, bumped per rules change) | Forces a one-time recheck of every `auto` skill through curation when incremented. |

**Surfaces.**

- **Cron** — the daily `memory_dream` system job runs the dream consolidation
  passes (including skill-extract), then `curate_catalog` and
  `suggest_manual_skills` as the final steps. See `../memory/05_dream_cold_path.md` for the cron/
  reactive/manual trigger paths shared with the rest of Dream.
- **In-session tool** — `skill_observe` (`scope="core"`) is the only
  in-loop entry point that writes to the observation queue directly; it logs
  only and never mutates a skill (see `00_overview.md`'s tool table).
- **WebUI** — manual-skill suggestions (accept/reject) wait on the Pending
  page with the dream's flagged memory pairs, and the Dream section counts
  both and links there; see `../memory/05_dream_cold_path.md` §6. The Skills panel (`SkillsView`) shows each skill's open-observation
  count as a badge and 30-day usage summary (see
  `03_telemetry_and_effectiveness.md` for what feeds those numbers).
- **CLI** — `durin memory dream` runs the core consolidation passes but **not**
  `curate_catalog` / `suggest_manual_skills` — those run only from the cron
  job, matching the note already in `00_overview.md`'s CLI surfaces table.

## 7. Curated rationale

**Why derive on create but reject on import.** The two paths differ in what
they're trusting. A create-path skill's *content* was already accepted the
moment it was written — by the in-loop agent acting on the user's session, or
by the skill-extract sub-agent acting on durin's own conversation history. A
missing description there is a formatting gap, not a trust question, so
deriving one is the right repair. An import-path skill's content has not been
vetted at all yet; inventing a plausible-looking description for text durin
did not write would let an under-specified or adversarial skill glide past the
one signal (`description`) the agent uses to decide when to invoke it.
Rejecting forces a human or the explicit confirm flow to look at it instead.

**Why observations are dedup'd by paraphrase, not exact text.** An LLM
re-describing the same correction on its second occurrence in slightly
different words is not a new problem — it's the same problem recurring, which
is exactly the signal curation should treat as evidence. Requiring exact text
match would systematically undercount recurrence and delay legitimate
curation action; Jaccard overlap on top of containment catches the common
paraphrase case without needing a second LLM call just to dedup.

**Why curation is delta-only.** A catalog that hasn't changed costs nothing to
leave alone. Reviewing every skill on every run would make the daily cron's
cost scale with catalog size rather than with how much actually happened that
day, and would burn LLM budget re-confirming skills nobody touched. The
rules-version recheck is the deliberate exception: a new curation rule needs
to see the whole catalog once, but only once, not forever.

**Why the review is batched, and a cut answer never parsed.** The judge
answers one object for everything it is shown, and that answer grows with
every skill reviewed. Past the output limit it comes back cut, and an answer
that cannot be used stamps nothing — so a single call over a large delta (a
rules-version bump puts the whole catalog in it) would return the same
selection every run and never make progress. Batches bound each answer;
splitting a refused batch isolates the one skill whose review does not fit;
putting that skill last keeps it from standing in front of the others; the
set-aside keeps it from costing the same failing calls every pass; and the
early end keeps a model that answers nothing usable from paying a split-down
of every batch. A partial answer is refused on the provider's finish reason
rather than on parse failure because JSON repair turns it into a
well-formed object — one whose last edit carries a replacement cut mid-text.

**Why manual skills get suggestions instead of direct action.** `manual` is
the user's explicit signal that they own a skill's content. Curation still
reviews manual skills for the same value it reviews auto ones — surfacing
staleness or a dedup opportunity — but the trust asymmetry means the judge's
conclusion is a proposal, not an action, mirroring the same never-silently
principle the import gate enforces for external content.

For how skills reach the agent's context (always/hot/searchable tiers) and how
the security gate is enforced in code, see `00_overview.md`. For the
underlying Dream trigger machinery (cron/reactive/manual, cursor semantics,
telemetry conventions) shared across the dream passes, see
`../memory/05_dream_cold_path.md`.
