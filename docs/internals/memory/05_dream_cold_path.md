---
title: Dream — cold-path consolidation
audience: humans and LLMs implementing or modifying the memory subsystem
related: 00_overview.md, 01_data_and_entities.md, 02_indexing.md, 03_search_pipeline.md, 04_agent_tools.md, design_rationale.md
---

# Dream — cold-path consolidation

## 1. Purpose

**Dream** is the memory subsystem's **cold path**: an asynchronous process that
turns raw session transcripts into structured knowledge — entity pages,
curated skills, and standing guidance — without ever blocking the agent's
hot-path search or tool calls.

It exists because the agent should not pay a write-time latency or token cost to
keep its long-term memory tidy. Distilling a conversation into entity
attributes, linking entities to their source documents, mining reusable
procedures, deduplicating near-identical pages, and choosing which guidance to
pin all require LLM work. Doing that inline would tax every turn. Dream batches
it off the critical path instead.

**Core invariant: nothing Dream does blocks the hot path.** Search and tool
calls run against whatever state Dream has produced so far; Dream only improves
that state over time. A run can be skipped, throttled, time-boxed, or fail
mid-pass without losing data — the next run picks up where it left off.

## 2. Mental model

Three ideas explain the whole subsystem.

**1. Two-track memory — entities vs fragments.** durin keeps two disjoint
memory tracks, and Dream operates on only one of them.

| | Entity track (Dream's domain) | Fragment track (raw, append-only) |
|---|---|---|
| Storage | `memory/entities/<type>/<slug>.md` | `memory/episodic/*.md` + references in `memory/references/` |
| Producer | the agent authors name / aliases / relations / body via `memory_upsert_entity`; **Dream extracts attributes** | `/remember` (user-written facts) + session-close summaries |
| Consolidated by Dream? | **yes** — the dream passes refine and dedup the graph | **no** — fragments are never folded into pages |
| Lifecycle | pages evolve via CAS writes; duplicates merged via absorb | append-only; removed only by explicit `memory_forget` / webui |

Both tracks are searchable from write time (vector + lexical + grep — see
`02_indexing.md`, `03_search_pipeline.md`). Dream improves the *entity* track; it
does not gate recall of either. See `design_rationale.md` for why fragments stay
raw.

**2. Sequential passes, three trigger paths.** Dream runs passes in a fixed
order — **extract → derived_from → session_summary → distill → seed-entities →
curate-topics → skill-extract → refine → consolidate-relations → always_on** —
each reading sessions, reference documents, or entity pages and applying
structured updates.
They are reached three ways: the **daily cron** runs the full sequence (and then
a workflow-improve pass, the vector-index compaction, skill curation and the
manual-skill suggestions); the two **reactive hooks**
(post-compaction / session-close) run the extract pass only, throttled; the
**manual** `durin memory dream` runs a smaller core — extract → derived_from →
skill-extract → refine → always_on.

**Execution model: a worker subprocess, never the gateway.** The pass
orchestration lives in `durin/memory/dream_orchestrator.py` as plain sync
functions (`run_full_dream`, `run_reactive_dream`). The gateway never calls
them in-process: its cron handler and reactive hooks spawn
`durin memory dream-worker` (a re-exec of the same Python), supervised by
`durin/memory/dream_supervisor.py`. The worker prints one JSON object per line
on stdout — the same `run_started` / `activity` / `run_finished` payloads the
websocket dream feed consumes — and the gateway re-broadcasts them; telemetry
JSONL and the durable run record are written by the worker itself. The worker
holds `<workspace>/.dream.lock` for the whole run (non-blocking; exit code 3 =
another dream is running), so gateway dreams and manual CLI dreams exclude each
other. After the worker exits the gateway rebuilds its in-process alias index
from disk on a background thread, since the child's writes bypassed the
in-process updates; searches keep the previous index until the rebuilt one
swaps in (see [03_search_pipeline.md](03_search_pipeline.md), Step 4). Killing the
worker at any point is safe: memory writes are short flock+CAS critical
sections and the cursor resumes the remainder on the next trigger.

**Containment and observability.** The worker is spawned in its own process
group, and the supervisor runs an **RSS watchdog**: it samples the worker
tree's resident set and terminates the whole group above a cap
(`memory.dream.max_rss_mb`; 0 = a fraction of total RAM) — a runaway dream
dies alone instead of dragging the host into swap. Reactive triggers
additionally pass a **memory gate** before spawning at all
(`memory.dream.min_available_mb`): with system memory tight, the spawn is
skipped (`memory.dream.throttled` telemetry, reason `low_memory`) and the
turns are picked up later. The worker persists its own rotating log
(`logs/dream-worker.log`, same rotation knobs as the gateway log) and the
orchestrator emits **RSS waypoints** after the heavy passes — `{"kind":
"rss", phase, rss_mb, children_mb}` on the progress feed plus a
`memory.dream.rss` telemetry event — so a ballooning pass is attributable
after the fact. The nightly run also **compacts the LanceDB table**
(`compact_index`): every index write commits a new table version and nothing
else prunes them. Compaction is verify-or-rollback — optimize, probe a real
vector search, restore the pre-optimize version and rebuild the table from
its current rows if the fragment rewrite corrupted the vector read path (a
real lance 4.0 failure mode on tables written by older formats). The worker
compacts while the gateway's file watcher, in its own process, is still
indexing the pages the dream just wrote, and lance refuses to commit a
rewrite over a commit it did not see (`Retryable commit conflict`). So
compaction first waits for the table to go quiet (no new version for ten
seconds, capped at three minutes), takes its row count and rollback version
only then, and when a write lands during the rewrite anyway waits again and
retries up to four times; the version prune that follows a verified rewrite
is skipped, not failed, if a writer commits in between. The
`memory.index.compacted` event carries `attempts` and `quiet_wait_ms`.

**3. Per-session cursor → idempotent, and it only passes what was read.** The
extract pass tracks progress with a single integer **per-session cursor** (turns
already processed). The unread span is read in pieces that each fit one stage
prompt, and the cursor moves past a piece only once the model has answered for
it: a re-run re-processes nothing already read, and a run that stops — a model
call that failed, the time budget spent — leaves the rest for the next run. The
pass reads what the user and the assistant said; the texts it marks done without
reading are tool output and the tail of a single message larger than a piece. Combined with per-field author precedence on writes
(user > dream > agent), re-running over the same turns never corrupts a page.

## 3. Diagram

```mermaid
flowchart TD
    subgraph Triggers
        CRON["daily cron (memory.dream.cron)"]
        REACT["reactive hooks (post_compaction / session_close)"]
        MANUAL["manual (durin memory dream)"]
    end

    GATE["ReactiveDreamGate (in-process lock + throttle)"]
    REACT --> GATE

    subgraph Passes["Passes (fixed order)"]
        direction TB
        EX["1. extract: sessions to entity attributes (Stage 1 agent-upserted refs, Stage 2 discovered entities)"]
        DF["2. derived_from: link entities to ingested reference docs"]
        SS["3. session_summary: idle conversations to session records"]
        DOC["4. documents: distill outlines, seed entities, curate the topic map"]
        SK["5. skill-extract: agentic sub-agent mines reusable procedures"]
        RF["6. refine: alias-overlap candidates to judge_pair to auto-merge (gated by auto_absorb.enabled)"]
        REL["7. relations: canonicalise the edge vocabulary"]
        AO["8. always_on: rank feedback entities, fit token budget, flip flags"]
        RP["9. rule proposals: a shorter version of each pinned rule, for a person"]
        EX --> DF --> SS --> DOC --> SK --> RF --> REL --> AO --> RP
    end

    CRON --> EX
    MANUAL --> EX
    GATE -->|"begin (extract only)"| EX

    SESS["sessions/*.jsonl (metadata + turns)"] --> EX
    CURSOR["per-session extract_cursor (.meta.json)"] -. "read then advance" .- EX

    EX -->|"FieldPatch author=dream"| WRITER["memory_writer.write_entity (read-apply-CAS)"]
    DF -->|"derived_from FieldPatch"| WRITER
    RF -->|"three-file CAS commit"| ABSORB["EntityAbsorption.absorb"]
    WRITER --> PAGES["memory/entities/*.md"]
    ABSORB --> PAGES
    SK -->|"skill_write"| SKILLS["skills/<name>/SKILL.md"]
    AO -->|"mark_always_on"| PAGES
```

## 4. How it works

The pass entry points live in `durin/memory/dream_passes.py`
(`run_extract_pass`, `run_derived_from_pass`, `run_skill_extract_pass`,
`run_refine_pass`), `durin/memory/always_on_dream.py` (`run_always_on_pass`),
`durin/memory/rule_proposals.py` (`run_rule_proposals_pass`),
`durin/memory/distill_dream.py` (the document passes), and
`durin/memory/relation_hygiene.py` (`run_consolidate_relations_pass`).
Each pass reads from `<workspace>/sessions/*.jsonl` or from `memory/entities/`,
writes through the shared CAS write path, and is best-effort per item: one bad
session or pair never aborts the whole pass. A session the extract or
derived-from pass could not process is counted in the pass result and named
in one warning line with the error, so the CLI's "N session(s) errored" can
be traced to a transcript.

### Pass 1 — extract: sessions to entity attributes

`run_extract_pass(workspace, *, llm_invoke, model, max_seconds, discover,
skill_signals, learnings, confidence_threshold, semantic_distance_threshold,
vector_index)` iterates `sessions/*.jsonl` — skipping workflow-run sessions
(`workflow_` stems, `is_workflow_session_file`), as the derived-from and
skill-extract passes also do — and calls
`run_extract_for_session` (`durin/memory/extract_runner.py`) per session:

1. Load the session jsonl into `(metadata, messages)`; `messages[i]` is turn
   `i + 1`.
2. Read the **per-session cursor** via `get_extract_cursor`. If the total turn
   count is at or below the cursor, skip — no new turns. A cursor *past* the
   end of the file is the exception: the file shrank (`/new` emptied it, or the
   file cap trimmed it) without resetting the cursor, so the turns there now
   are a new conversation and the cursor restarts at zero.
3. Render the new turns (`messages[cursor:]`) and cut them into **pieces**.
   The pass reads what the user and the assistant said: one line per `user`
   or `assistant` message that has content, in the shape
   `[timestamp] ROLE [tools: …]: content` the session-summary pass (Pass 2e)
   uses, with the placeholders of turns that produced no answer left out;
   here each line is prefixed with its `[turn-N]` tag, which Stage 2 reads.
   **Tool output is not read**: a message of any other role contributes no
   text. It stays in the piece of the message before it, so the cursor still
   passes it; a piece with no text at all makes no model call and the cursor
   moves past it. A fact that appears only in a tool's output, and that the
   assistant never states, does not reach an entity page through this pass;
   the raw transcript and the session summary (which renders every role)
   still hold it. Stage 1 still finds the entities the agent upserted, since
   it reads the `tool_calls` of the piece's assistant messages. The splitter is the one that pass and compaction
   use (`runs_that_fit`): the lines are cut at message boundaries into pieces
   of at most `PIECE_CHARS` characters (`durin/memory/extract_dream.py`), the
   length of conversation a stage prompt carries. A single message larger
   than that is a piece of its own and the stage prompts keep its head; its
   tail is the only text the pass does not read.

   Steps 4, 5 and 7 run **once per piece**, in order, on that piece's text.
   When they have answered, the cursor is set to the piece's last turn. Two
   things stop a session before its last piece, and in both the cursor stays
   at the last completed piece, where the next run resumes:

   - **A model call that fails.** A stage raises `ProviderError` when its
     call raises or when the response's `finish_reason` is `"error"` — the
     provider layer reports a failure it stopped retrying as a response whose
     text is the error message. The session's result carries
     `stopped="provider_error"` and the error; the pass counts the session
     in `errors` and logs it, then goes on to the next session. A reply that
     cannot be parsed is a different thing: the model read the piece, so
     `memory.dream.parse_failure` is emitted, the stage yields nothing and
     the cursor advances.
   - **The time budget.** `max_seconds` is checked before every piece after
     a session's first.
4. **Stage 1 (extract).** `entity_refs_in_messages` scans the piece's
   `tool_calls` for `memory_upsert_entity` and collects each call's `ref`. For
   each ref, `extract_entity` (`durin/memory/extract_dream.py`) loads (or
   creates) the `EntityPage`, builds a prompt from the entity's name, its
   *existing* attribute keys (for key reuse), its body, and the turns, invokes
   the LLM, and tolerantly parses a JSON object of scalar / list-of-scalar
   attributes (`parse_attributes` strips code fences and runs `json_repair`,
   dropping prose blobs and nested dicts). Each attribute becomes a
   `FieldPatch(kind="attribute", author="dream", source_ref=...)` applied via
   `memory_writer.write_entity(..., create=True)`. A deleted entity is honored
   (`is_deleted`) and never re-created. A rule page (`stance:`, `practice:`,
   `feedback:` — `RULE_TYPES`) is never mined, and no model is called for it:
   a rule is its text, written by the agent and by Stage 4, and what a
   conversation adds about it — the ticket it came from, the date, what is
   still pending — is the history of the occasion, which belongs on the event
   or artifact page about it. A pinned rule renders every attribute into every
   prompt, so mining one would grow the cost of every turn with that history.
5. **Stage 2 (discover, when `discover=True`).** `discover_entities` makes one
   LLM call over the *same* piece for durable identity-class facts (identity,
   roles, relationships, commitments, life events — ephemeral chatter and
   shown-not-asserted third-party content excluded by prompt rules)
   about entities the agent did **not** upsert, and writes them as
   `author="dream"` pages, skipping refs already handled in Stage 1 and
   tombstoned refs. Each proposal from the discovery prompt is a **rich
   composite**: it includes the entity `name` and `attributes`, plus optional
   `aliases` (other names or spellings the turns use for this entity),
   `relations` (typed links to other entities mentioned in the turns), and a
   `significance` sentence that captures *why this entity is in the user's
   memory* — their relationship to it — rather than restating the attributes.
   Because significance is source-local prose, both the discovery and the
   document-seeding passes write it as `body_if_absent`: it becomes the body
   only when the page has none, and never competes with an existing
   description (a same-rank `body_replace` would win by recency, leaving the
   body as whichever source happened to be processed last).
   The prompt requests all four components from the source turns only; none are
   invented. The proposal also includes a `turn` field: the turn number where
   the entity's durable fact first appears. A proposal that lands on an
   existing rule page whose body already states the rule loses its attributes
   (its aliases, relations and significance still apply); a rule page the pass
   creates keeps them, since there they may carry the rule itself next to a
   one-line body ("at most 7 nodes"). Each patch written by `discover_entities`
   carries a `source_ref` of `[[sessions/<stem>.md#turn-N]]` using that turn
   number, falling back to the piece-end marker when the proposal omits `turn`,
   so provenance points to the turn the fact came from rather than the end of
   the piece. Before creating a new page, each proposal
   is resolved against the existing graph by name within the same entity type
   (via the alias index): a **unique** match updates that entity in place instead
   of minting a new slug; an **ambiguous** match (more than one candidate) creates
   a new page, deferring disambiguation to the refine pass. Only refs that own a
   page count as candidates: the alias index also carries the raw `entities:`
   refs of session summaries and other entries — display-name spellings such as
   `person:Ada Lovelace` next to the page `person:ada-lovelace` — and resolving a
   proposal to one of those left nothing to update, failing the whole session's
   extract on every run. When lexical matching
   yields **no** match, discovery additionally queries the vector index —
   scoped to entity pages of the proposal's type via
   `ScopePredicate.entity_pages` — for an **embedding-near same-type entity**
   (L2 distance within `semantic_distance_threshold`) and runs the LLM judge to
   confirm whether the proposal is the same entity under a variant name; a
   confirmed match reuses the existing entity instead of minting a new slug,
   preventing variant-name duplicates at birth. This semantic step is a no-op
   when the vector index is unavailable. The discover prompt is **seeded with
   an `EXISTING ENTITIES` manifest** (up to 20 entries, retrieved by a
   query-mode search scoped to entity pages using the conversation turns): the
   LLM is instructed to reuse the exact ref of a known
   entity when the fact is about it, and to mint a new ref only for genuinely new
   entities. This prompt-level seeding is a first-pass guard that reduces
   duplicate slugs before any post-write resolution is attempted. The discovered
   `name` is set via `write_entity(name=...)`, which is **last-writer-wins** — a
   later explicit agent/user correction simply overwrites a discovered guess.
   Per-field precedence applies to *attributes*, not to the name. The extract
   pass builds a **single `AliasIndex`** once per pass (refreshed across all
   sessions processed in that run) and passes it to each `discover_entities`
   call; callers that omit it fall back to building their own.
6. **Stage 3 (skill signals, when `skill_signals=True`).** Not per piece: one
   call per session, after the last piece, over the text this run read (the
   user and assistant lines of the pieces, no tool output). Its
   prompt keeps the last `12,000` characters of that text — a correction lands
   at the end of an interaction — and does not read the rest. Skill
   corrections and gaps found there are logged as observations for later skill
   curation (out of scope here — see the skills internals docs). A proposed
   gap whose name no flagged gap carries costs one more short call, which asks
   whether it is a flagged gap under another name. A session
   that stopped before its last piece runs this step on the run that reaches
   it.
7. **Stage 4 (learnings sweep, when `learnings=True`).** `mine_learnings`
   (`durin/memory/extract_dream.py`) makes one LLM call over the same piece —
   reusing the compaction learnings prompt — to extract durable learnings:
   preferences, corrections, standing constraints, and stable project facts. It
   writes each result as a `feedback`, `stance`, or `practice` entity with
   `author="dream"` (never a `person` or other principal type). The prompt is
   **seeded with existing learning-type entities, each with its full body**
   (`full_body_entries`, `durin/memory/entity_manifest.py`) so the LLM can reuse a
   known ref instead of minting a new slug. The seed is bounded: it lists the
   types in order (`feedback`, `stance`, `practice`), each in slug order, and keeps
   the first 40, so a workspace with more than 40 `feedback` pages shows no
   `stance` or `practice` page.
   Each proposed ref is additionally resolved against the alias index (and
   optionally the vector index) using the same lexical+semantic canonical
   resolution the discover path applies: a re-worded fact updates the existing
   entity in place rather than creating a duplicate slug.

   The write is a `body_replace`, so **a body is replaced only by an answer that
   was shown it**. A learning can resolve to a page that was not in the seed. Such
   a learning is not written from that answer: the piece is asked again with
   exactly those pages shown, and only what the second answer says about them is
   written. A page the second answer does not mention keeps its body. The refine
   pass remains the cross-run backstop for any duplicates that slip through. Gated by
   `memory.dream.learnings_sweep_enabled` (default true). An empty piece or a
   parse failure yields an empty list without aborting the session.
8. After the last piece, set the cursor to the total turn count via
   `set_extract_cursor` (what can follow the last piece is placeholders of
   turns that produced no answer).

The `source_ref` in each patch's provenance points to the turn the fact came from.
Stage 1 (extract) and Stage 4 (learnings) use the piece-end marker
`[[sessions/<stem>.md#turn-<N>]]`.
Stage 2 (discover) uses the per-entity `turn` from the LLM proposal when present,
producing a more precise `[[sessions/<stem>.md#turn-<M>]]` that anchors to the
specific turn where the entity's durable fact first appears; when the proposal
omits `turn`, it falls back to the same piece-end marker. `max_seconds`
(0 = unbounded) is a hard wall-clock cap: when elapsed time crosses it the pass
yields **after the piece it is reading**, emits
`memory.dream.max_seconds_reached`, and the cursor resumes the remainder on the
next trigger.

**Coverage.** Each session's result, and the pass's `memory.dream.end` event
summed over sessions, carry `pieces` (pieces with text, read and marked done),
`span_chars` (their characters of user and assistant text) and `sent_chars` (the characters of them the
stage prompts carried). The two character counts differ only by the tails of
messages larger than a piece.

### Pass 2 — derived_from: link entities to source documents

`run_derived_from_pass` is a catch/repair pass. The agent's own
`memory_upsert_entity(derived_from=...)` is the primary write-time link; this
pass fills gaps. Per session, `link_derived_from_for_session`
(`durin/memory/derived_from_dream.py`) finds entities the agent authored whose
`derived_from` is still empty, harvests the `reference:<slug>` ids ingested in
that session (confirmed against `memory/references/<slug>.md`), and asks the LLM
which document(s) each entity was distilled from — reasoning over the
conversation, not temporal adjacency. The parsed `entity → [reference]` map is
applied as `derived_from` `FieldPatch`es (author `dream`). It is idempotent and
cheap: a session whose authored entities are already linked, or that ingested no
references, is skipped with no LLM call. A session the model answered with no
links keeps its pages unlinked, so the pass would send it the same question
every night; `memory/.derived_from_unlinked.json` records, per session, a
fingerprint of that exact question (prompt and model), and the session is
skipped until the question changes — a new turn, a changed page, a new
document. An unreadable answer is not recorded and is asked again. **This pass
runs only on the cron and manual paths — never on the reactive hooks.**

### Pass 2b — distill: reference documents to outlines

`run_distill_reference_pass` (`durin/memory/distill_dream.py`) builds the "know
the book" index. For each ingested reference document it groups the
structure-aware chunks by breadcrumb (`Chapter › Section`), then a single LLM
call produces a whole-document abstract plus a one-to-two-sentence summary per
section. The result is written to a `memory/references/<slug>.outline.json`
sidecar, each section carrying the chunk indices it summarizes so a reader can
drill from a summary into the source chunks. Idempotent per document: the
outline records the `chunk_count` it was built from and a document is
re-distilled only when it is re-ingested (its chunk count changes). Gated by
`memory.dream.distill_references_enabled` (default on).

### Pass 2c — seed entities: documents to the entity graph

`run_seed_entities_pass` (same module) is the bridge that carries document
knowledge into the entity graph. It asks one selective LLM call for the KEY
entities the document is *about* (capped per document so a single book cannot
flood the graph) over the document's **actual section text** (the same chunks the
distil pass read) — not the outline's one-line summaries, so in-text aliases and
central entities are visible; the `outline.json` supplies the abstract and the
idempotency marker. It writes the entities as
dream-authored entity pages stamped `derived_from` = the document (a
`FieldPatch` of kind `derived_from`). Because distilled entities are first-class
in default recall while raw chunks are not, this is what lets a normal query
surface "durin knows this document is about X" and drill from there. Idempotent
via an `entities_seeded_chunk_count` marker on the outline; the refine pass
dedups the seeded entities against existing ones. Gated by
`memory.dream.seed_entities_from_docs_enabled` (default on).

### Pass 2d — curate topics: the library's subject map

`run_curate_topics_pass` (same module) maintains the library's topic index at
`memory/references/_topics.json` — the clean, stable `Covers:` map the always-on
Library awareness reads. One LLM call over the distilled abstracts produces
coherent **theme** labels (folding synonyms/translations, rolling granular
topics up) with the documents under each. The current index is fed back into the
prompt so the LLM **reuses** existing labels rather than regenerating — curation,
not drift. This is the quality tier over the on-the-fly `_library_subjects`
heuristic (which stays as the cold-start fallback until the first curation).
Idempotent: skipped when the set of distilled documents is unchanged (signature =
each document's slug + chunk_count). Gated by `memory.dream.curate_topics_enabled`
(default on).

### Pass 2e — session summaries: idle conversations to session records

`run_session_summary_pass` (`durin/memory/session_summary_dream.py`) executes
between Pass 2 (derived_from) and Pass 2b (distill) — earlier in the run than
its section number suggests. It operates on `sessions/*.jsonl`, not on
entities or references, so it has no ordering dependency on Pass 2b/2c/2d; it
is documented here, after the whole derived_from/document family, so that
family's narrative reads as one block.

Only conversations qualify: sessions are skipped by file stem (`workflow_`,
`subagent_`, `cron_`, `automation_`, `bench_`) or when the line-0 metadata
carries an `origin_type` marker (a workflow-node session keyed like a normal
conversation). A conversation qualifies once it has been idle at least
`memory.dream.session_summary_idle_hours` (default 6 hours) — a still-live
session is left to the compactor, which already summarizes it on compaction.
The span to summarize starts after the greater of this pass's own cursor and
the compactor's `last_consolidated`, so a session that compacted recently is
not re-summarized from turn zero, and the pass requires at least four new
user/assistant messages before it spends an LLM call. The placeholders of
turns that produced no answer are left out of the span, as compaction leaves
them out (`without_failure_placeholders`): both write into the same bounded
summary. The user's own messages always stay.

The cursor names the message the pass ended on — its timestamp, role and a
hash of its content — besides the position it held then, and every reader
resolves it against the session as it is now (`summarized_count`): the
covered part ends right after that message. `/new` empties a session and the
file cap drops its head, both without touching the cursor, and a bare
position would then cover messages no call ever summarized, in the
conversation after a `/new` once it grew past the old count, or as many
messages as the cap dropped. A message that is gone covers nothing. One held
twice resolves to the last match at or before the recorded position: a
message only moves toward the head, so a match past that position is a later
copy the pass never saw. A cursor written as a bare position, before it
named its message, covers nothing — one more summary of the same turns,
never a loss.

The exclusion runs both ways, since the two writers advance different cursors
over the same message list. The pass never re-summarizes a span the compactor
already archived, because its start respects `last_consolidated`. And when an
idle-then-summarized session resumes and compacts, `Consolidator._unsummarized`
trims the head of the compaction chunk that this pass's `summary_cursor`
already covers — an entirely covered chunk means no LLM call and no block
appended. `/compact` and the record `/new` files apply the same trim.

The span is rendered as one line per message (timestamp + role + content)
and run through the **same archive prompt the compactor uses**
(`agent/consolidator_archive.md`), so both paths produce the same shape of
bullet summary plus trailing entity/topic tags. It goes to the summarizer
whole, sized as compaction sizes its calls but by the model the dream
summarizes with: the dream passes the memory model's input budget
(`memory_input_budget`: its window less its output ceiling and compaction's
safety buffer), and the span is cut at message boundaries by the splitter
compaction uses (`runs_that_fit`, `summary_token_count`) into pieces that
each fit it, summarized one call per piece, in order, each summary its own
block. A single message larger than the budget is a piece of its own, cut
to it exactly as compaction cuts one (`truncate_to_tokens`) and summarized:
sent whole, it would fail its call every night on a memory model that
cannot take it, the cursor would stay before it, and the session would
never be summarized again. The cursor moves past
each piece once its call answered, so a call that fails, or the pass's time
budget (`memory.dream.max_seconds_per_run`, checked between pieces as well as
between sessions), leaves the rest of the span for the next pass instead of
skipping it: compaction skips whatever the cursor covers. Each block is
appended to
`memory/session_summary/<key>.md` via `append_session_summary_block` — the
same bounded, block-based store the compactor writes (oldest blocks evicted
past the size cap, their path trailers carried forward into a synthetic head
block). The tags go with it: the entry accumulates a recency-bounded union of
every span's `entities` and `topics` — the most recently (re)confirmed tags
kept, the rest dropped once the cap is reached — which the FTS and vector
composers index, so the summary stays reachable by a name or subject its
prose never spells out — including one whose span the cap later evicted.
New tags alone are reason to
rewrite, so a degraded round that repeats the previous block still contributes
them. The append itself runs under the summary file's own
`cross_process_lock`: the compactor writes from the gateway process and this
pass from the dream worker subprocess, and an interleaved read-rebuild-rewrite
would drop one side's block. The cursor is a top-level `summary_cursor` key in
the session's `.meta.json`, written under the same `cross_process_lock` the
extract cursor uses, so `SessionManager.save()` — which only ever replaces the
`derived` block — cannot erase it. Best-effort per session: one bad session logs a
warning and is skipped, never aborting the pass. Gated by
`memory.dream.session_summaries_enabled` (default on).

### Pass 3 — skill-extract: recurring gaps to reusable procedures

`run_skill_extract_pass(workspace, *, provider, model, min_gap_occasions=2)` is the
**only agentic pass**: it spins up an `AgentRunner` sub-agent with
`ReadFileTool`, `EditFileTool`, `SkillWriteTool`, `SkillSearchTool`,
`SkillAcquireSeedTool`, `ListWorkflowsTool`, `WorkflowWriteTool`,
`WorkflowScriptWriteTool`, and `DependentsTool`, working from the logged
skill gaps for a recurring step-by-step **procedure**. It reads the gaps one
per working name and is handed only those seen on `min_gap_occasions` separate
occasions (`memory.dream.skill_gap_min_occasions`: distinct sessions or
distinct days, whichever is larger); a gap seen once waits in the queue, and
with none over the bar the pass makes no model call (`skipped: "no_gaps"`). It
does not read sessions to find procedures by itself. A gap it is handed three
times and never authors is closed, and later sightings of that name are noted
on the closed record instead of reopening it
(`../skills/02_lifecycle_and_curation.md`). Each gap brings its own
evidence (`_gap_evidence`): the end of the last sessions it was seen in, and the
observations recorded from those sessions about existing skills
(`observations_from_sessions`), marked as overriding the gap's text. A gap
logged mid-session can carry that slice's failed guesses; the corrections that
held are often on a skill that already covers the area. The prompt tells the
extractor to encode only facts a session shows working, and not to author a
skill for a procedure a correction shows an existing skill already covers.
When it finds a procedure worth a skill, it prefers
acquiring a published skill (search a registry, pull a safe allowlisted seed)
over authoring from scratch, then calls `skill_write`. Its prompt lists the
retired skills with their replacements, and its `skill_write` door refuses a
retired name (`../skills/02_lifecycle_and_curation.md`). It does nothing on a
one-off. It cannot edit a local skill. A duplicate is stopped at three points:
the signal pass sees the catalog and the skills nearest to the turns; a gap
named after an existing skill is logged as an improvement on that skill; and
before authoring, the pass is shown the installed skills nearest to each gap
with their whole descriptions and closes a covered gap with
`skill_gap_covered`, which logs what the covering skill lacks as an
improvement on it. Curation makes those changes. It
is a sync wrapper over the async runner so the cron can call it in a thread.

The gaps stay open until they close, so on a quiet night the pass would send
its model the same request as the night before. Before starting the sub-agent it hashes that whole request — the
assembled messages (system prompt with doctrine, workflow catalog, authoring
reference, existing and retired skills and principles; the gaps over the bar and their
evidence), the tool schemas and the model — and compares it with
the fingerprint in `memory/.skill_extract_input.json`. On a match it makes no
model call and its `memory.dream.skill_extract` event carries
`skipped: "unchanged"`. The fingerprint is replaced (atomic write) only after a
run whose sub-agent reached its answer (`stop_reason: "completed"`); a provider
error, an exception or the iteration budget leaves the previous one, so the
next run tries again. What the sub-agent would fetch through its tools during a
run (a registry search, a file read) is not part of the request and does not
re-open it. The manual `durin memory dream` command runs the same pass, so the
same check applies there.

### Pass 4 — refine: dedup duplicate entities

`run_refine_pass(workspace, *, llm_invoke, model, enabled, confidence_threshold,
run_started_at, vector_index=None, escalate_floor=0, tier2_confidence_threshold=None,
semantic_distance_threshold=0.30, max_seconds=0, judge_concurrency=1, recheck_days=7,
semantic_name_gate="prioritize", auto_resolve=True, resolve_threshold=85,
auto_rename=True, judge_reasoning_effort=None)` is the graph-hygiene pass,
gated by `enabled` (wired from `memory.dream.auto_absorb.enabled`, **ON by
default**). When disabled it short-circuits — **no judge, no merge** — and logs
the manual path (`durin memory absorb-suggest` to surface, `durin memory absorb`
to merge). When enabled it delegates to `run_refine` (`durin/memory/refine_dream.py`).
`vector_index` is built once per run by the cron and CLI callers via
`dream_vector_index(workspace, cfg)` (`durin/memory/dream_passes.py`) and
threaded through; it is `None` when the vector index is unavailable.

`run_refine` assembles the candidate set from two sources:

1. `EntityAbsorption.find_candidates` (`durin/memory/absorption.py`) returns
   pairs that share at least one alias, strongest signal first. Only refs
   that own a page are paired: the alias index also holds the raw
   `entities:` refs entries were written with (`person:Ada Lovelace` next to
   the page `person:ada-lovelace`), which search resolves through but which
   have no page to merge.
2. When `vector_index` is provided, `EntityAbsorption.find_semantic_candidates`
   reads the stored vector of every entity page from the index in one bulk
   call (`VectorIndex.entity_page_vectors`) — nothing is re-embedded for a
   page the index already holds; a page the index lacks is embedded once, as
   a passage — and computes each page's nearest same-type neighbours in
   memory. It supplements the set with **embedding-near same-type pairs**
   whose squared L2 distance (the `_distance` LanceDB reports) falls within
   `semantic_distance_threshold` (default 0.30), deduped against the alias
   pairs. Pages are compared passage-to-passage, the symmetric measure for
   "are these two pages the same thing". This catches duplicates that share
   no alias — same entity, different name — and feeds them through the same
   judge. When the vector index is unavailable this step is a no-op.
3. Each pair is filtered out (with a `memory.absorb.skipped` reason) when:
   `cross_type` (different entity types), `tombstoned` (the user previously
   rejected the merge — recorded in `.refine_tombstones.json`), `load_failed` (a page that vanished or could not be read since the candidates were built),
   `user_managed` (either page is `author == "user_authored"`), or `quarantine`
   (`run_started_at` is set and either page was created at or after the run
   started, checked via `created_at` then `updated_at`; no timestamp = treated
   as old, fail-open) — the run never merges its own fresh output; cross-run
   duplicates converge on the next pass — or `cached_verdict` / `cached_error`
   (see the verdict cache below).
4. For survivors, `judge_pair` (`durin/memory/absorb_judge.py`) — the
   **Tier 1 cheap judge** — renders **the whole entity page** via
   `page.to_markdown()` (body capped at a configurable char budget; the full
   frontmatter, attributes, and relations are always included before the cap
   applies). Rendering the whole page rather than a curated field subset means a
   new field is visible to the judge by default: the failure mode is an extra line
   of context, not a silent blind spot. The judge returns `same`, `different`,
   `related` (two distinct identities where one is a part, version, edition or
   specialization of the other) or `unclear` plus a confidence — and a proposed
   **resolution** for the pair (see *Pair resolutions* below).
5. **Tier 2 escalation:** when `escalate_floor > 0` (the default is 70), a pair the
   Tier 1 judge cannot settle — verdict `"unclear"`, verdict `"same"` with
   confidence in `[escalate_floor, confidence_threshold)`, or a proposed
   non-merge resolution with confidence in `[escalate_floor, resolve_threshold)`
   — is handed to a
   **bounded sub-agent** (`durin/memory/tier2_judge.py`). The sub-agent
   (`escalate_judge`) spins up an `AgentRunner` with read-only tools —
   `memory_read_entity`, `memory_entity_lineage`, `memory_source_session`,
   `memory_source_document` and `memory_search` — and a fixed iteration ceiling.
   It investigates both entities in depth and returns the same `JudgeResult`
   envelope as the Tier 1 judge. Most pages the document passes seed from the
   Library are one-sentence stubs whose facts live in the document they were
   extracted from, so `memory_source_document` hands the sub-agent that
   document: for each reference a page cites (its `derived_from` and
   `[[references/…]]` source refs), a bounded excerpt around the places the
   document names the entity, or its opening when it names it nowhere —
   reading only files that resolve inside `memory/references/`. The sub-agent is
   told to read the source document of a thin page (a sentence or two, no
   relations) before deciding, and to answer `unclear` with low confidence
   rather than guess when the evidence is still insufficient. Its guide draws
   the merge line on facts, not descriptive names — `same` only when every
   fact on each page belongs to the one thing, `related` when one page carries
   a fact, scope or abstraction the other does not share — and types a
   `related` edge by what links the two (is-a, part, nested data, usage or
   implementation) instead of defaulting to `specialization_of`;
   `06_prompts_and_instructions.md` §5.4 has the rules.
   The ceiling always ends in an answer: when the agent spends every iteration
   on tools (its final text is then the runner's stop message, not a verdict)
   or answers without the envelope, the judge spends **one more call with no
   tools** — a brief carrying the agent's own investigation notes (the tool
   calls it made and what they returned) and the envelope contract — and reads
   the verdict from that. A judge answer that cannot be read is asked for
   again with what it lacked, the same rule the Tier 1 judge follows
   (`durin/utils/reask.py`): three answers are read at most, each refused one
   is reported as a parse failure, and only then does the escalation fail. `escalate_floor=0` disables this path.
6. The pair is merged only when the deciding judge returns `verdict == "same"`
   **and** its confidence reaches the floor for its tier: `confidence_threshold`
   for the Tier 1 judge, `tier2_confidence_threshold` for the investigating
   sub-agent — it has read both pages and their lineage before answering, so
   its "same" earns a lower bar. The merge goes into the survivor the judge
   proposed (the clearer key), optionally under a clearer key still; a proposal
   that does not fit the pair falls back to merging into the first ref. When
   the deciding judge proposed a non-merge resolution that changes something,
   the dream applies it itself (`auto_resolve`, on by default) — no tombstone,
   the verdict remembered against the pages as they are after the change — and
   emits `memory.absorb.auto_resolved`: a Tier 1 proposal when its confidence
   reaches `auto_absorb.resolve_threshold` (85), and the investigating
   sub-agent's whatever its confidence, since an edge, an alias's owner or a
   clearer key removes nothing and `durin memory revert` undoes it. Every
   other outcome keeps the pair as is.
7. **Flag surface:** when the Tier 2 sub-agent investigated a pair and neither
   merged it, applied a resolution nor confidently settled it as distinct
   (`different` / `related` with nothing to change is settled and cached like
   a Tier 1 `different`, not flagged; an `unclear` or a `same` below the merge
   floor is not settled), a borderline
   pair hit the per-run escalation cap before it could be investigated, the
   sub-agent failed outright (no verdict came back), or a confident resolution
   could not be applied (e.g. its new key is taken), the pair is recorded in
   `memory/.flagged_pairs.json` with the verdict that stands — the Tier 1 one
   when Tier 2 produced none — plus the judge's `proposal` and the `source`
   (`tier1` / `tier2` / `rereview`). With `auto_resolve` off, confident
   proposals are flagged instead of applied.
   `durin memory absorb-suggest` and the dashboard's Pending page surface these
   so the operator can accept the proposal, edit it, merge or keep the pair.
   Each decision a person makes is recorded as
   `memory.absorb.person_resolved`, next to the judge's verdict, confidence
   and proposal — the evidence the confidence floors are moved with. A Tier 2 failure
   also emits `memory.absorb.escalation_failed` and is remembered by the
   verdict cache for the recheck cooldown like any other unsettled pair, so a
   pair the investigating judge cannot settle is not re-judged and re-escalated
   on every run.

**Judge effort.** Most of what a judgment costs is the model's hidden reasoning,
and how much the answers change with less of it depends on the model.
`auto_absorb.judge_reasoning_effort` (wired to `run_refine_pass` by the dream
orchestrator and by `durin memory dream`) sets the thinking effort of the first
judge alone. Unset, the judge runs on the memory preset exactly as every other
pass does. Set, `run_refine` binds it onto `default_llm_invoke`, which resolves
the memory preset as usual and replaces only its `reasoning_effort` (provider,
model and the rest stay as resolved), the same way a per-call model override
works. An injected `llm_invoke` is used as given. The investigating judge and
every other dream pass call the invoke unbound, so they keep the memory model's
setting. Less reasoning is faster and can change the answers depending on the
model, so an operator should check it on the instance's own pairs. Each
remembered verdict records the setting it was given under as `effort` (absent
when unset); it is not part of the cache key or the judge identity, so
changing the setting never re-judges a settled pair, and an entry without the
field stays valid. The refine pass's `memory.dream.end` carries
`judge_reasoning_effort` when the setting is in force.

**Bounds.** The pass is budgeted like every other dream pass: `max_seconds`
(wired from `memory.dream.max_seconds_per_run`) runs from the start of the pass,
candidate generation included, and is checked before every pair; when crossed
the pass emits `memory.dream.max_seconds_reached` (`kind="refine"`, with
`judged` so far and `remaining` candidates), reports `yielded` with
`stop_reason="max_seconds"` on its `memory.dream.end`, and leaves the rest to
the next run. Judge calls run `judge_concurrency` at a time
(`auto_absorb.judge_concurrency`) in one thread pool for the run, each worker
in a copy of the pass's context so the provider's own `provider.call` rows keep
their telemetry sink. A chunk never holds two pairs that share a page, so a
merge is applied before any later pair touching the same page is judged;
everything that changes state — tombstone checks (loaded once per run),
merges, cache writes, telemetry — is applied one pair at a time in candidate
order after each chunk. The verdict cache is flushed every few pairs, on a
timer, and on exit, so an interrupted run — a kill, a deploy, a budget stop —
keeps what it judged.

**Provider failures stop the run; they are never remembered against a pair.**
The judge tells a parse failure (the model answered outside the envelope — a
property of this pair and prompt) from a provider failure (the call raised, or
the provider returned an error after its own retries — a property of the
moment): `JudgeError.kind` is `parse` or `provider`. A provider failure is not
retried by the judge (the provider already applied its retry policy) and is
not cached; after a few in a row the pass stops with
`memory.absorb.judge_unavailable` and `stop_reason="judge_unavailable"`, so an
expired key or an outage costs one night, not a week of pairs marked as
unanswerable.

**Name signal on embedding-near candidates.** The typed semantic window
returns, for every page, its nearest same-type neighbours; on a large workspace
most of those pairs are near but different, and their distances do not
separate the duplicates from the rest. `find_semantic_candidates` therefore
computes, from the pages it already parsed, whether the two names show
structural overlap — a shared token across slug, name and aliases (each reduced
by `slugify_name`, so accents, scripts and punctuation do not hide it; an
acronym counts), or one compact form contained in the other (`email-flow` /
`emailflow`, `auto-filling` / `acme-autofilling-system`, `xy` / `xy-inc`) — and
`auto_absorb.semantic_name_gate` decides what to do with it: `prioritize` (the
default) judges overlapping pairs first and the rest after, by distance, so a
budgeted run spends its calls on the likelier duplicates without ever excluding
a different-name duplicate; `require` judges only overlapping pairs; `off`
orders by distance alone. Every judged pair carries `name_overlap` on
`memory.absorb.judged`, so the signal's precision and recall can be read from
the verdicts themselves. Alias-overlap pairs are never gated: sharing an alias
is already the evidence. No vocabulary or language list is involved.

**Parsing and retries.** `judge_pair` extracts each block of the
`===VERDICT=== … ===END===` envelope as the text between its marker and the
next, so prose between blocks, emphasis around a word, a fenced reply, a
percent or fractional confidence and a missing closing marker all parse on the
first call. The slips judges make on the markers themselves parse too: a
marker repeated with nothing after it never erases the value an earlier copy
carried, and a marker name one letter off (`RESONING`), cut short (`REASON`)
or fenced with one `=` too few still names its block when it could name no
other. A block that is absent or holds no usable value is still an error — a
repeat that says something else is the model's last word, and a marker
translated into another language is not read as one — so the judge never
guesses. When a reply cannot be parsed the retry appends the parser's
complaint to the prompt (the envelope is restated) instead of re-sending the
same prompt blind. The template fingerprint the cache keys on does not include
the appended note. The investigating judge (Tier 2) reads its answer with the
same parser, and every reply it could not read is reported as a
`memory.dream.parse_failure` (stage `tier2_judge`), since a failed escalation
sends the pair to a person.

**Verdict cache.** A standing candidate pair whose members haven't changed
re-emerges every run (alias overlap and embedding distance are deterministic),
and a "different" verdict changes nothing on disk — so without memory of the
verdict the judge would re-answer the same question nightly. Settled plain
Tier-1 `"different"` verdicts are memoized in `memory/.refine_verdicts.json`,
keyed by a fingerprint of both pages' judgment-bearing content (type, name,
aliases, attributes, relations, body — deliberately excluding provenance,
`derived_from`, and timestamps, so source accrual does not reopen a settled
pair, and the relations the dream wrote while resolving another pair as
related, recognized by their provenance: drawn from pages already judged,
such an edge holds no evidence about the page's other pairs, yet before it
was excluded each one reopened all of them) plus the judge identity (the prompt-template hash). A cache hit
skips the pair with reason `cached_verdict`; a change to either page's
content or to the template re-judges. A change of model does not: a verdict
answers "these two pages, by these criteria", and re-judging every
remembered pair on a model upgrade would cost a large workspace months of
nightly passes, so the model that judged is recorded in the entry
(`model`) and not compared. The template is the Tier 1
judge's (`absorb_judge.md`), and its hash (`judge_template_fingerprint`)
covers the rendered `{relation_guide}` placeholder too, not just the file on
disk: the merge-versus-relate rule and the relation-type guide it injects
(`pair_resolution.MERGE_VS_RELATE_RULE` / `RELATION_TYPE_GUIDE`) are the same
constants the Tier 2 judge's guide is built from, so editing them re-judges
the cache exactly like a template edit, even though the constants themselves
live in `pair_resolution.py`, not in `absorb_judge.md`. The rest of the
Tier 2 judge's prompt — its task wrapper, investigation tools and envelope —
is not part of the identity, so a change to them re-judges nothing by itself — it reaches
the pairs escalated once their recheck cooldown expires and the Inbox through
`durin memory rereview`, while a pair the Tier 2 judge already settled stays
settled until one of its pages changes. Outcomes without a settled
verdict — an unparseable reply (cached as `error`, skipped as `cached_error`),
an `unclear`, a `same` below the merge threshold, an escalated pair — are
remembered with an expiry `auto_absorb.recheck_days` ahead and skipped as
`cached_verdict` until then, so a budgeted run advances through the candidate
list instead of re-answering the same unsettled pairs at its head every night;
they are re-examined once the cooldown expires, and `0` re-judges them every
run. Provider failures are never cached (see above). Merged pairs disappear on
their own. The user's tombstones are a
separate, permanent mechanism checked before the cache.

`EntityAbsorption.absorb` does a deterministic structural merge (union of
aliases / attributes / relations / provenance; canonical wins attribute
conflicts; the absorbed body is appended under an `## Absorbed from <ref>`
section) and commits **in one atomic CAS commit** via `write_files_cas`: the
canonical page updated, the absorbed page deleted, an archived copy written to
`memory/archive/entities/<type>/<slug>.md` with an `archived_into` marker, and
every inbound reference to the absorbed key redirected to the canonical —
other pages' relations (duplicates collapse, an edge between the two merged
pages is dropped) and earlier archives whose `archived_into` named the absorbed
key. The commit carries the bytes each change was derived from
(`write_files_cas(expect=…)`): if the agent or a hand edit changed one of those
pages during the merge, the merge is recomputed on top of it instead of
overwriting it. Memory entries are outside the memory git history, so their
`entities:` tags are redirected in place right after the commit
(`redirect_entry_refs`). Tombstones naming the absorbed key are copied to the
canonical (the originals stay, for an unmerge); flagged pairs move to it
(`rekey_ref_in_stores`). It then refreshes
the alias index and the vector index (drop the absorbed row, re-upsert the
canonical with the merged body). The operation is idempotent — an
already-archived absorbed page is a no-op. `unmerge` restores the archived page
but not the redirected references; `git revert` of the absorb commit restores
everything.

#### Pair resolutions

"Merge or keep separate" does not fit most colliding pairs: often they are
related (an edition and the game it belongs to), or one of them carries an
alias that belongs to the other, or a key that says too little — and a plain
tombstone leaves the shared alias in place, so lookups stay ambiguous and the
next page with that alias re-raises the collision. `durin/memory/pair_resolution.py`
models what to do instead. A `Resolution` has a `kind`:

- `merge` — fold the pair into `survivor`; `renames` may give the survivor a
  clearer key;
- `disambiguate` — keep both, settle `alias_moves` (each contested alias kept
  on one ref, on `both` — a legitimate homonym — or on `none` — junk such as
  OCR noise) and optionally give either page a clearer key or name;
- `relate` — `disambiguate` plus a typed `relation` from one page to the other;
- `keep` — change nothing.

`resolution_from_judge` maps a judge answer to one (`same` → merge, `related`
→ relate, `different` → disambiguate when the proposal changes something, else
keep; `unclear` only with an explicit proposal, never auto-applied);
`validate_resolution` is the single gate (refs must be the pair's, slugs
filesystem-safe and not the other page's, relation types normalized like every
other relation label, aliases neither page carries dropped); `apply_resolution`
writes the alias moves and relation in one commit, then each rename. Every new
key is checked before anything is written, so a taken key rejects the whole
resolution instead of half-applying it. A resolution applied by the user
tombstones the pair (under its final keys) unless it merged it; the dream's own
resolutions leave no tombstone.

**Renames** (`durin/memory/entity_rename.py`, also `durin memory rename`)
change an entity's key in one commit: the page moves, the old slug and old name
become aliases (unless the same resolution just moved them to the other
page), and `collect_ref_rewrites` — the same helper the merge uses — redirects
relations (including their `(to, type)` provenance keys) and archive pointers
in the commit; entry entity tags follow right after. The new key must be free: not a live page,
not a ref the user deleted, and not an archived page — unless that archived
page was merged (possibly through a chain of older merges) into the entity
being renamed, in which case it is the entity's own former key: the archived
copy moves aside to `<slug>_archived.md` and the key is reclaimed.

**Re-review** (`durin/memory/pair_rereview.py`, `durin memory rereview`)
applies the resolution-aware judge to the two backlogs that predate it: pairs
waiting in the Inbox, and pairs the user kept separate (tombstones). Each pair
goes to the Tier 2 sub-agent; confident merges and resolutions are applied
like the nightly pass does, stale pairs (a page since merged, renamed or
deleted) leave the Inbox, the rest is re-flagged with the new proposal
(`source="rereview"`). For kept-separate pairs the judge is told the user
already ruled out a merge and may not answer `same`; its proposals go to the
Inbox for the user to accept unless `--apply-separated`, and the tombstone
stays. `--dry-run` judges and reports without writing anything.

### Pass 4b — relations: keep the graph's edge vocabulary tidy

`run_consolidate_relations_pass` (`durin/memory/relation_hygiene.py`) canonicalises
entity-relation type labels so the same edge written different ways (`occurs-in`
vs `occurs_in`) collapses to one and graph edges line up. New writes are already
normalised at the choke point (`field_patch.normalize_relation_type` — every
producer, dream and agent tool, flows through it); this pass fixes relations that
predate that, re-keys their `(to, type)` provenance, and drops the duplicate an
edge-rename exposes. **Deterministic and direction-preserving:** it only merges
surface-form variants — inverse pairs (`treats` / `treated_by`) are the same fact
from both ends and are kept distinct (merging them would flip facts). Runs after
refine (which merges entities and their relations). It reports the relation
vocabulary each run (`types_before` → `types_after`, pages changed, duplicates
merged) to the cron log — **supervision**: a widening gap, or many merges,
signals that relations are being created sloppily upstream and the extraction
prompts need tightening. Gated by `memory.dream.consolidate_relations_enabled`
(default on). Folding genuine same-direction *synonyms* (an LLM job) is
deliberately left out until the vocabulary is large enough to warrant it.

### Pass 5 — always_on: curate the pinned guidance

`run_always_on_pass(workspace, *, token_budget, types, llm_invoke, model)`
(`durin/memory/always_on_dream.py`) chooses which **feedback entities** —
`stance` / `practice` / `feedback` types — are injected into *every* prompt (the
pinned "Always-on guidance" block built by `principal.build_pinned_context`). It
gathers and token-counts the candidate pages, orders them, fits that order into
`token_budget` (a hard ceiling; a smaller later item may still fit, so overflow
*skips* rather than breaks), and flips the `always_on` flag on
the survivors via `principal.mark_always_on` while unmarking every other page of
those types. **Only the flag changes — no entity is ever deleted**, so a pruned
item returns automatically when the budget frees.

**Candidates.** Every page of those types is a candidate except one seeded from
an ingested document: the pin carries rules stated in conversation — written by
the user, by the live agent, or mined from a conversation by the extract pass —
not what a document says. A page counts as document-seeded when the seed pass
(Pass 2c) linked it to the document it was reading (a `derived_from` link whose
provenance `source_ref` is the reference file; a link the agent or the
derived_from pass adds is sourced from a session) **and** its body is empty or
was itself written from a reference file. The second condition keeps a rule
that a document also covers: the seed pass reuses the ref of an existing page,
but it never replaces a body, so that page keeps its conversational body and
stays a candidate. A document-seeded page that carries the flag from an earlier
run loses it.

Body provenance names one writer — the highest-ranking one — and a merge keeps
the surviving page's. So two pages that hold a conversational rule are still
read as document-seeded: a seeded page with a body that the agent later appended
a rule to, and a seeded page with a body that survived a refine merge with a
rule.

**Who owns a pin.** The flag has two possible owners, read from the
attribute's own provenance entry (`pins.pin_owner`, `durin/memory/pins.py`):
an entry authored `user` is a **person's** choice, any other — or none — is
the **pass's**. A person pins or unpins from the dashboard or by telling the
agent; both go through `pins.set_pin`, a curation write authored `user`. The
pass never touches a person's flag: a page a person pinned stays pinned and
its cost comes out of the budget before anything else, a page a person
unpinned is never a candidate, and `mark_always_on` — which writes as `dream`,
a lower rank in the writer — reports whether its write landed, so a refused
one is not counted as a change. A person's pins are not subject to the
per-rule ceiling or to the pass's fit: `set_pin` refuses a pin when the pages
people pinned would no longer fit the budget together, and if they grow past
it afterwards they all stay, the pass pins nothing of its own, the event
carries `over_budget`, and the run's summary line says so. A refused pin
returns the person's pins with what each costs (`person_pins`), so the agent
shows the person the list to choose from rather than asking blind. With `token_budget` 0 the pass pins nothing; pages a
person pinned stay.

An attribute named `always_on` that a model extracted from a conversation or
a document never reaches a page: `write_entity` drops it from every write that
is not a curation write, whichever pass proposed it.

**Order.** With a person's pins set aside, the pass fills what is left of the
budget in three groups: pages the user wrote by hand, then the pages it
already pinned, then every other candidate. A page it pinned keeps its place
against newcomers: one the dream edited last night — which makes it the most
recently updated — fills free budget and does not push a standing rule out.
Among the pages it already pinned the order is by when each was pinned, the
longest first. They can stop fitting together — a merge made one of them
larger, or the budget was lowered — and then the last one pinned is the one
that leaves. Apart from that, a page the pass pinned loses its place when it
is removed, becomes document-seeded, is dropped by the judge as a
contradiction, outgrows the per-rule ceiling, or a person unpins it.

**Merges.** When one page absorbs another (`absorption._merge_pages`, the
same code for the nightly merge and for one decided in the review queue), the
pin is decided as one fact with its provenance entry (`pins.merged_pin`)
instead of by the rule for other attributes, where the surviving page's value
wins. A person's choice on either page beats the pass's; when both are a
person's, the surviving page's stands. Between two flags the pass set, pinned
wins: the text of the pinned rule now lives in the surviving page, and an
"off" the pass wrote there only meant the budget was full that night. The
surviving page inherits the absorbed page's entry, so it keeps that rule's
place in the order above. An unmerge restores the absorbed page with the flag
and owner it had; a rename moves both with the page.

**Per-rule ceiling.** A candidate whose rendered block costs more than
`MAX_RULE_TOKENS` is never pinned by the pass, whatever the budget. The pin holds short
standing rules; a longer page is a procedure or reference material that search
reaches, and pinning one would spend the room of several rules in every
prompt. The event counts these as `oversized`.

**Ranking inside a group.** It depends on what the caller passes:

- **No `llm_invoke`** — pages the user wrote by hand (page-level author
  `user_authored`) first, then the most recently updated (`updated_at`). The
  nightly run and `durin memory dream` both call the pass this way.
- **With `llm_invoke`** — a judge receives every candidate, returns the refs in
  priority order and **drops any item contradicting a higher-priority one**. If
  the call raises or names no known ref, the order above applies.

A candidate removed while the pass runs is left out: the pass flags pages it
found on disk (`mark_always_on(..., create=False)`), so a removed page is not
re-created as an empty one that carries only the flag.

**Stability.** `mark_always_on` is a *curation write*
(`write_entity(..., curation=True)`): on an existing page it changes neither
`updated_at` nor the page-level author, so `updated_at` keeps meaning "the
content changed" and a flag flip moves neither part of the ranking key. A run
over pages whose content did not change therefore selects the same set and
flips nothing, and a run after a content change flips only what the order
above allows: a new rule into free budget, or a pinned one out for the reasons
listed. The refine pass's content fingerprint excludes the flag for the
same reason. `memory.dream.always_on` reports the flips as `changed`.

The principal's own page ("Who you're talking to") is rendered with its **body**
capped and a pointer to `memory_read_entity`; its attributes and relations lines
are not capped. The always_on pins are fitted by this pass and the Library
catalog by `memory.library`. A single ceiling over the whole pinned block does
not exist yet; `turn.memory_usage.pinned_chars` is the measurement for one.

The pinned context (`principal.build_pinned_context`) also carries a **Library
awareness catalog** — one short line per ingested reference document (its title;
the distilled outline abstract too when `memory.library.awareness_abstracts` is
on). This is the always-on Tier-2 awareness: ingested documents are kept out of
default recall, so this line-per-document index is how the agent knows a
document exists and can decide to reach it with `memory_search(scope="library")`
or a drill. It is capped by `memory.library.awareness_max_docs` (only the listed
documents are opened; the rest are counted) and truncates with a "…and N more"
note.

The block also carries a bounded **subjects map** — a `Covers: …` line naming
what the library is about, so a document stays reachable (search its subject)
even past the per-document cap. There are two sources, preferred in order:

- **Curated topic index** (`_library_topics`, from the dream's
  `_topics.json` — see Pass 2d). Clean, stable theme labels; shown *always*
  because it is clean.
- **Heuristic fallback** (`_library_subjects`) while the dream has not curated
  the index yet: the distinct display names of entities the dream distilled
  *from* a document (`derived_from` links authored by `dream`; agent-linked refs
  such as a patient that merely cited a paper are excluded, so the library isn't
  mapped under the wrong things), ranked by how many documents share each. This
  is granular, so it is shown *only* once documents fall past the cap — where
  naming the subject-space prevents dead knowledge and breadth-ranking
  self-cleans; below the cap the per-document list already covers everything.

### Pass 5b — rule proposals: shorter pinned rules, for a person

`run_rule_proposals_pass(workspace, *, llm_invoke, model, max_seconds)`
(`durin/memory/rule_proposals.py`) runs right after Pass 5 when
`memory.dream.rule_proposals_enabled` is on. Nothing in the write paths
shortens a rule: a merge appends the absorbed page's body, the agent appends
what a person adds in conversation, and a learning written over a person's
text becomes an append. Every pinned rule is paid on every turn, so the pass
asks a model for the shortest text that keeps every instruction — the
attributes that are part of the rule folded in, the history of how it came to
be left out — and records it as a **proposal**. The rule is not changed.

- **Once per version.** A rule's version is a hash of exactly what the prompt
  carries for it. Each version is sent to the model once (the store's
  `checked` map); a rule below `MIN_RULE_TOKENS` is not sent at all, and a
  call that fails leaves the version to the next run. A proposal is kept only
  when it saves at least `MIN_SAVED_TOKENS` and keeps at most `MAX_KEPT_RATIO`
  of the cost; a model that answers `KEEP`, or whose answer was cut off,
  records the version as looked at.
- **Store.** `memory/.rule_proposals.json` (`proposals`, `checked`,
  `rejected`), every read-modify-write under a cross-process lock, since the
  pass (in the dream worker, or a manual `durin memory dream`) and the
  gateway's accept / reject routes change it. A proposal whose rule changed or is
  no longer pinned is dropped at the next run.
- **A person decides.** Proposals are listed in Pending (`rule_proposal`
  source) and at `GET /api/v1/memory/rule-proposals`. Accepting
  (`accept_proposal`) refuses a proposal whose rule changed since, and
  otherwise writes as `user`: the proposed text replaces the body and every
  attribute but the pin flag is removed (`attribute_unset` patches), so the
  rule renders exactly the approved text; then Pass 5 refits the pass's own
  pins into the freed budget. Rejecting records the version, which is not
  proposed again; the rule changing is what brings a new proposal.
- **Why the accepted text is the person's.** Field precedence is
  user > dream > agent, so no later pass replaces the approved text: a dream
  `body_replace` over it becomes an append, which makes a new, longer version,
  which gets its own proposal. An approved text written as `dream` would be
  overwritten silently by the next learning.

The pass emits `memory.dream.rule_proposals` and logs one summary line.

### Writes, provenance, and git history

No pass holds a lock for its writes. Every entity write goes through
`memory_writer.write_entity` — an optimistic multi-writer path that reads the
page at `HEAD`, applies `FieldPatch`es with per-field author precedence
(`durin/memory/field_patch.py`), builds a commit via dulwich plumbing (no
working-tree mutation), and commits with a `refs.set_if_equals` CAS that retries
on contention. An in-process re-entrant lock serializes same-repo writes within
the process; the CAS handles cross-process contention.

Git history carries provenance: entity writes are committed with author
`durin-memory <memory@durin.local>`; absorb merges with author
`durin-dream <dream@durin.local>` and RFC822 trailers (`Absorbed:`, `Into:`,
`Reason:`, `Judge-Confidence:`) that `durin memory history` / `durin memory
revert` parse. Each `FieldPatch` records its `source_ref` and author in the
page's provenance map.

A per-entity relation count is checked on every write (soft 50 / hard 200) and
emits a warning telemetry event on a crossing, but this is **alert-only** — no
write is blocked and no relation is dropped.

An LLM response that cannot be parsed at all (unloadable JSON, wrong top-level
type) emits `memory.dream.parse_failure` with the stage and source, the
response's length and both of its ends — plus the provider's finish reason
and the parser's error where the caller has them, so an answer cut at the
output limit reads apart from a malformed one — and that
call yields an empty result — distinguishing "model returned garbage" from
"nothing to extract". The cursor still advances, so a persistent parse failure
surfaces in telemetry rather than blocking the pass. A response that is the
provider's own error (`finish_reason="error"`) is not a parse failure: the
extract stages raise on it and the session's cursor stays where it was. Each parse failure also
appears in the webui Dream feed as a `warning` item (one per unparseable
response, deep-linked to the entity when the source is an entity ref) — a run
full of them makes a misbehaving dream model loudly visible, which is the
intent. The skill review is the exception: it splits a refused batch and
retries it within the pass, so its refusals stay telemetry rows and the feed
shows, once per pass, only what it could not recover
(`skill.curation_unrecovered`).

A run that starts with vector memory enabled but no vector backend available
(lancedb not importable) emits `memory.dream.vector_unavailable` once from
`dream_vector_index` and surfaces the same way as a feed `warning`: semantic
dedup (refine + discovery) is degraded to alias matching for that run. A
deliberate `memory.enabled = false` stays silent — that degradation is chosen,
not accidental.

### Concurrency and the cursor

The reactive hooks each fire on a daemon thread in the gateway process; the
thread spawns the dream worker subprocess and blocks pumping its progress.
`ReactiveDreamGate` (`durin/memory/dream_passes.py`) — one shared instance per
gateway — guards them with a non-blocking `try_begin(min_seconds)` that returns
`"locked"` (a pass is already running), `"throttled"` (one ended within
`min_seconds`), or `""` (run). A skipped reactive run is harmless: the
per-session cursor means those turns are picked up by the in-flight pass, the
next hook, or the daily cron. **The daily cron is never throttled** — it does not
go through the gate. Cross-process exclusion (gateway worker vs manual CLI
dream) is the worker-held `.dream.lock`, not the gate.

The extract cursor is one of the dream system's two per-session cursors (Pass
2e keeps its own `summary_cursor` in the same sidecar). It is an
integer stored as a **top-level `extract_cursor` key** in the session's
`<stem>.meta.json` sidecar — deliberately *outside* the `derived` block, because
`SessionManager.save()` rebuilds the `derived` block and would otherwise erase
it. `get_extract_cursor` falls back to a legacy `derived.extract_cursor`
location so pre-existing sessions are not re-processed from turn 0;
`set_extract_cursor` serializes its read-modify-write under the same
cross-process lock `SessionManager` uses for that session's sidecar.

## 5. Key types & entry points

| Symbol | File | Role |
|---|---|---|
| `run_extract_pass` | `durin/memory/dream_passes.py` | Extract pass entry: iterate sessions by cursor, run Stage 1 + Stage 2, yield on `max_seconds`. |
| `run_extract_for_session` | `durin/memory/extract_runner.py` | Per-session orchestrator: read cursor, process new turns, call extract + discover + skill-signals, advance cursor. |
| `extract_entity` | `durin/memory/extract_dream.py` | Core extractor: honor delete tombstone, build prompt, parse attributes, apply `FieldPatch`es as `dream`. |
| `discover_entities` | `durin/memory/extract_dream.py` | Stage 2 mention-based discovery: write dream-authored pages for entities the agent did not upsert; deduplicates against existing same-type entities by name before creating. |
| `run_derived_from_pass` | `durin/memory/dream_passes.py` | Catch/repair pass entry: link entities to ingested source documents. |
| `link_derived_from_for_session` | `durin/memory/derived_from_dream.py` | Per-session linker: find unlinked entities + ingested references, LLM-map entity to document, apply `derived_from` patches. |
| `run_skill_extract_pass` | `durin/memory/dream_passes.py` | Agentic skill-mining pass: `AgentRunner` sub-agent authors/acquires skills via `skill_write`. |
| `run_refine_pass` | `durin/memory/dream_passes.py` | Dedup gate: short-circuits when `auto_absorb` is off, else delegates to `run_refine`; accepts `vector_index` built by `dream_vector_index`. |
| `run_refine` | `durin/memory/refine_dream.py` | Dedup engine: alias-overlap + optional embedding-near candidate recall, filters, judge, merge via absorb; tombstone bookkeeping. |
| `dream_vector_index` | `durin/memory/dream_passes.py` | Builds a `VectorIndex` (or returns `None` when unavailable) for the refine semantic recall step; called once per run by the cron and CLI callers. |
| `judge_pair` | `durin/memory/absorb_judge.py` | Tier 1 LLM identity judge: renders the whole entity page via `to_markdown()` (body-capped), returns `same` / `different` / `related` / `unclear` + confidence and an optional proposed resolution. |
| `escalate_judge` | `durin/memory/tier2_judge.py` | Tier 2 sub-agent: spins up a bounded `AgentRunner` with read-only tools (entity page, lineage, source conversations, source documents, search) to investigate a borderline pair, then forces one tool-free final-answer call when the investigation ends without the envelope; returns the same `JudgeResult` envelope. On by default (`escalate_floor` 70); `0` disables it. |
| `default_llm_invoke` / `LLMResponse` | `durin/memory/llm_invoke.py` | The one-prompt invoke every pass uses (resolves `agents.aux_models.memory`, runs the provider's retry policy). Its reply carries the answer as `text` — and as `content`, the name the provider layer's own response uses — plus token counts and `finish_reason`; `"error"` means the text is the provider's error message, not an answer. A pass that takes its own `llm_invoke` must accept this shape. |
| `add_flagged` / `read_flagged` / `remove_flagged` | `durin/memory/refine_dream.py` | Write / read / delete entries in the `memory/.flagged_pairs.json` flag store: pairs awaiting a human decision, with the judge's `proposal` and `source`. `remove_flagged` is called after the pair is resolved so it no longer appears on the Pending page. |
| `rekey_ref_in_stores` / `read_tombstones` | `durin/memory/refine_dream.py` | Move tombstones and flagged pairs to a new key after a rename or merge (dropping verdict-cache entries for the old key); list the user's kept-separate pairs. |
| `Resolution` / `validate_resolution` / `apply_resolution` / `resolution_from_judge` | `durin/memory/pair_resolution.py` | What to do with a colliding pair (merge into a survivor, disambiguate aliases, relate, keep, clearer keys); the validation gate; the writer; the mapping from a judge answer. |
| `rename_entity` / `collect_ref_rewrites` / `check_new_key` | `durin/memory/entity_rename.py` | Key change with every reference redirected in one commit; the reference rewrite shared with the merge; the key-availability check. |
| `run_rereview` | `durin/memory/pair_rereview.py` | Re-judge the Inbox and the kept-separate pairs with the investigating judge and apply / flag its resolutions. |
| `run_always_on_pass` | `durin/memory/always_on_dream.py` | Pinned-guidance curation: rank feedback entities, fit budget, flip `always_on` flags. |
| `run_rule_proposals_pass` / `accept_proposal` / `reject_proposal` | `durin/memory/rule_proposals.py` | Propose a shorter version of each pinned rule; a person accepts (the rule becomes that text, as `user`) or rejects (that version is not proposed again). |
| `ReactiveDreamGate` | `durin/memory/dream_passes.py` | In-process lock + throttle for the reactive triggers. |
| `get_extract_cursor` / `set_extract_cursor` | `durin/memory/extract_runner.py` | Read / advance the per-session cursor (top-level key, legacy fallback). |
| `EntityAbsorption.find_candidates` / `.absorb` | `durin/memory/absorption.py` | Alias-overlap candidate discovery; deterministic merge via three-file CAS commit. |
| `memory_writer.write_entity` / `write_files_cas` | `durin/memory/memory_writer.py` | Single / multi-file CAS write path with per-field author precedence. |
| `FieldPatch` | `durin/memory/field_patch.py` | Immutable patch (kind, key, value, author, source_ref, at) applied by precedence. |
| `EntityPage` | `durin/memory/entity_page.py` | Parsed entity page (frontmatter + body) with per-author provenance. |
| `resolve_aux_preset` | `durin/memory/model_resolve.py` | Resolve the dream's full (provider, model) preset across the precedence chain — model and provider always travel together. |

## 6. Configuration & surfaces

All knobs live under `memory.dream.*` in `durin/config/schema.py`
(`MemoryDreamConfig`), with the dedup knobs nested under `auto_absorb`
(`AutoAbsorbConfig`).

| Setting | Default | Effect |
|---|---|---|
| `memory.dream.enabled` | `true` | Master switch for the cron + both reactive triggers. Manual `durin memory dream` works regardless. |
| `agents.defaults.compaction_learnings_enabled` | `true` | Gates the compaction backstop that distils durable learnings at compaction time. When false, no LLM call is made and no learning entities are written during consolidation. |
| `memory.dream.cron` | `0 3 * * *` | Daily schedule for the full consolidation run. |
| `memory.dream.post_compaction` | `true` | Arm the reactive extract trigger after a session is compacted. |
| `memory.dream.on_session_close` | `true` | Arm the reactive extract trigger when a session closes. |
| `memory.dream.discover_enabled` | `true` | Enable Stage 2 mention-based entity discovery in the extract pass. |
| `memory.dream.skill_signals_enabled` | `true` | Log skill corrections/gaps from extracted turns. |
| `memory.dream.skill_gap_min_occasions` | `2` | Occasions a logged gap must be seen on before skill-extract is handed it. |
| `memory.dream.learnings_sweep_enabled` | `true` | Enable Stage 4 of the extract pass: mine each session's new turns for durable learnings and write them as `feedback`/`stance`/`practice` entities (`author="dream"`). Dedup is delegated to the refine pass. |
| `memory.dream.model_override` | `null` | DEPRECATED — prefer `agents.aux_models.memory` (model + provider). A bare name here is placed by provider auto-detection from the name. |
| `memory.dream.min_seconds_between_runs` | `300` | Throttle window for `ReactiveDreamGate`. 0 disables. The cron is never throttled. |
| `memory.dream.max_seconds_per_run` | `3600` | Hard wall-clock cap applied to each pass separately, not to the run: extract, derived_from, session summaries, the document passes, refine, relations and the skill review (curation and suggestions) each get the full budget; the pass yields (extract after the piece of the session it is reading, refine after the current chunk, the skill review after the current batch) and resumes on the next run. The skill-extract, always_on and workflow-improve passes take no budget. 0 = run to completion. |
| `memory.dream.session_summaries_enabled` | `true` | Run the session-summary pass (Pass 2e). |
| `memory.dream.session_summary_idle_hours` | `6` | Hours a conversation must have been idle before Pass 2e summarizes it. |
| `memory.dream.distill_references_enabled` | `true` | Run the outline pass (Pass 2b). |
| `memory.dream.seed_entities_from_docs_enabled` | `true` | Run the document entity-seeding pass (Pass 2c). |
| `memory.dream.curate_topics_enabled` | `true` | Run the topic-index pass (Pass 2d). |
| `memory.dream.consolidate_relations_enabled` | `true` | Run the relation-vocabulary pass (Pass 4b). |
| `memory.dream.skill_suggestions_enabled` | `true` | After the run, propose curation actions for `mode=manual` skills on the Pending page. |
| `memory.dream.max_rss_mb` | `0` | RSS cap for the worker's process tree; the supervisor's watchdog terminates the tree above it. 0 = a fraction of total RAM. |
| `memory.dream.min_available_mb` | `1024` | Skip spawning a reactive dream while available system memory is below this. 0 disables the gate. |
| `memory.dream.always_on_token_budget` | `1500` | Token ceiling for the always-on pin. 0 disables the pin. |
| `memory.dream.rule_proposals_enabled` | `true` | Run Pass 5b: propose a shorter version of each pinned rule, one model call per new version, for a person to accept or reject. |
| `memory.dream.auto_absorb.enabled` | `true` | ON by default; the refine pass auto-merges judged duplicates (recoverable via git revert + tombstone). |
| `memory.dream.auto_absorb.confidence_threshold` | `95` | LLM-judge confidence floor (0–100) for an auto-merge. |
| `memory.dream.auto_absorb.semantic_distance_threshold` | `0.30` | Embedding L2² distance below which a same-type entity is a semantic dedup candidate (refine + discovery); ≈ cosine 0.85; lower = stricter — the judge still decides the merge. |
| `memory.dream.auto_absorb.escalate_floor` | `70` | Confidence floor (0–100) from which the Tier 1 judge's borderline verdicts (`unclear`, or `same` below the merge floor) escalate to a bounded sub-agent for deeper investigation. `0` disables Tier 2 entirely. |
| `memory.dream.auto_absorb.tier2_confidence_threshold` | `60` | Merge floor for a verdict the investigating sub-agent returned; below it the pair is flagged for review. Its other proposals are applied whatever its confidence. |
| `memory.dream.auto_absorb.auto_resolve` | `true` | The dream applies confident non-merge resolutions itself; off, every proposal waits on the Pending page. |
| `memory.dream.auto_absorb.resolve_threshold` | `85` | Confidence floor (0–100) for applying a non-merge resolution the Tier 1 judge proposed; the investigating sub-agent's are applied whatever its confidence. |
| `memory.dream.auto_absorb.auto_rename` | `true` | Allow automatic resolutions and merges to change a key; off, the rest is applied and keys stay. |
| `memory.dream.auto_absorb.judge_concurrency` | `3` | Judge calls in flight at once during the refine pass; merges are still applied one at a time, in candidate order. |
| `memory.dream.auto_absorb.judge_reasoning_effort` | unset | Thinking effort of the first judge alone; unset uses the memory model's own setting. See the refine pass's judge-effort paragraph. |
| `memory.dream.auto_absorb.recheck_days` | `7` | Days before a pair without a settled verdict is judged again. `0` re-judges it every run. |
| `memory.dream.auto_absorb.semantic_name_gate` | `prioritize` | How the name signal steers embedding-near candidates: `prioritize`, `require` or `off`. |

The (provider, model) preset every pass uses is resolved by
`resolve_aux_preset(config, purpose="memory")` (`durin/memory/model_resolve.py`):
`agents.aux_models.memory` (a preset ref or inline model + provider) →
`memory.dream.model_override` (deprecated; bare name placed by provider
auto-detection) → the user's default preset. A model name no configured
provider serves falls back to the whole default preset — never a foreign name
on the default provider (see `docs/internals/providers.md`).

**Surfaces.**

- **Cron** — the daily run is registered as the system job `memory_dream`
  (`durin/cli/commands.py`). Its handler spawns the dream worker in `full` mode
  and supervises it from a dedicated thread, so the cron loop stays responsive;
  the worker runs all the passes in order, plus a workflow-improve pass and the
  index compaction, then the skill-curation step. A worker that exits because
  another dream holds the lock is logged as skipped; any other non-zero exit
  is recorded as a failed job and never crashes the cron loop.
- **Reactive hooks** — `agent.consolidator.on_post_compaction` and
  `agent.on_session_close` (wired in `durin/cli/commands.py`) call a closure
  that, past the memory gate and the shared `ReactiveDreamGate`, spawns the
  worker in `reactive` mode — the **extract pass only**.
  Separately, the consolidator itself runs a **compaction backstop**
  (`Consolidator.extract_learnings`) right after firing the hook: it calls
  the LLM over the archived span to distil durable user learnings (preferences,
  corrections, standing constraints) and writes them as
  `feedback`/`stance`/`practice` entities with `author="agent"`; a ref of any
  other type is skipped. This call shows the model no existing learning, so it
  only adds: the write is `body_if_absent`, and a ref that already holds a body
  keeps it — refining an existing learning is the nightly sweep's job, which
  shows the bodies it may replace. This
  catches learnings that the live-agent capture directive may not have persisted
  during the session. It is best-effort — a failure never breaks consolidation —
  and dedup is delegated to the dream's refine pass. The backstop is gated by
  `agents.defaults.compaction_learnings_enabled` (default true).
- **CLI** — `durin memory dream` (`durin/cli/memory_cmd.py`) runs the core
  consolidation sequence (extract → derived_from → skill-extract → refine →
  always_on) on demand and prints a one-line summary. Related recovery
  commands: `durin memory absorb-suggest`, `durin memory absorb`,
  `durin memory revert`, `durin memory history`.
- **WebUI** — the **Dream** section (`/dream` route, `DreamView` +
  `DreamDrawer` in `webui/src/components/`) shows what the dream did; what it
  leaves for a person to decide is decided on the Pending page.

  **Summary** — headed by a **Last run** card showing the most
  recent run's counts (sessions, entity updates, merges, new skills, improved
  skills — always shown, even all-zero, so an idle run is never blank; "new"
  comes from the skill-extract pass, "improved" from the curation pass), with a
  **History** feed below
  of prior runs and their activity (entity merges, entity and learning
  discoveries, skill changes). Each history card links to the affected entity or
  skill — clicking it opens an in-place peek drawer (`DreamDrawer`) that fetches
  and renders the entity page or skill detail without leaving the feed. The
  header carries a live **running** pulse while a run is in flight and a **Run
  now** button that triggers the `memory_dream` system cron job. That trigger is
  asynchronous (it returns immediately while the run takes minutes), so progress
  is driven by the live `dream_progress` websocket frames the cron handler
  emits: activity items stream into the feed as the dream produces them, and
  `run_finished` clears the indicator and reconciles against a fresh digest
  fetch. The digest is served by `GET /api/v1/memory/dream/digest`
  (`MemoryService.dream_digest`, `durin/service/memory.py`): the `last_run`
  headline and the per-run history come from the **durable run store**
  (`durin/memory/dream_runs.py` — a `record_dream_run` per run), so they survive
  the telemetry window and retention; the per-item activity feed (merges,
  discoveries, and each applied skill-curation action, naming the skill and the
  verb) is mapped from the telemetry JSONL. The run summaries come from the
  durable run store, so a busy refine pass that floods the telemetry read window
  cannot make the "Last run" card vanish.

  **The dream's decisions** — when memory pairs, skill suggestions or rule
  proposals wait, a line above the summary counts them ("3 dream decisions are
  waiting in Pending") and opens the Pending page scrolled to the memory pairs,
  else the skill suggestions, else the rule proposals. The count is read from
  `GET /api/v1/memory/flagged-pairs`, `GET /api/v1/skills/suggestions` and
  `GET /api/v1/memory/rule-proposals` when the page opens and again when a run
  finishes. Pending lists the three kinds from `GET /api/v1/pending`, each with
  its own card:

  - *Flagged memory pairs* — pairs the dream could not settle on its own
    (stored in `memory/.flagged_pairs.json`). Each card (`FlaggedPairCard`)
    shows both entity references (each opens its page), the judge's verdict,
    confidence, reasoning, who flagged it, and — when the judge proposed one —
    the resolution as a list of operations. The user can **Apply proposal**,
    **Merge into** either page (choosing the surviving key), **Keep separate**
    (tombstone), or **Edit…**: set who keeps each alias (both / one page /
    remove), a clearer key or name for either page, and a typed relation in
    either direction. Every action calls
    `POST /api/v1/memory/flagged-pairs/resolve` (`MemoryService.resolve_flagged`,
    `durin/service/memory.py`) with `action` `merge` (+ `survivor`, `renames`),
    `separate`, `disambiguate` / `relate` (+ `alias_moves`, `renames`,
    `relation`) or `accept` (the stored proposal); everything but a merge
    tombstones the pair. A stale pair (a page gone) answers 409, an invalid
    edit (a taken key, a bad slug) 422 with the reason, which the card shows.
    Each pair comes from the flag store through `flagged_pair_list`
    (`durin/service/memory.py`), which also returns both pages' names and
    aliases so the editor needs no extra round-trip.

  - *Skill suggestions* — proposed curation actions (improve / retire)
    for `mode=manual` skills, generated by the post-dream curation step when
    `memory.dream.skill_suggestions_enabled` is on. Accepting applies the change;
    rejecting writes an expiring tombstone. Fuse (merging manual skills) is out
    of scope for this path; it remains available only in the auto-curation pass.
    See the skills internals doc for the full flow and tombstone semantics.

  - *Shorter pinned rules* — proposals from Pass 5b. Each card
    (`RuleProposalCard`) shows the rule as every prompt carries it today, the
    proposed text, and the cost per message before and after. Accept
    (`POST /api/v1/memory/rule-proposals/{id}/accept`, `memory:write`) makes
    the rule exactly the proposed text and answers the refreshed pin overview;
    a proposal whose rule changed since answers 409 and is dropped. Reject
    (`…/reject`) keeps the rule and does not propose that version again.
- **Telemetry** — every pass emits best-effort `memory.dream.*` and
  `memory.absorb.*` events (defined in `durin/telemetry/schema.py`). The dream
  runs outside the agent loop, so the cron and reactive triggers bind their own
  telemetry logger for the run — without it the events are silently dropped and
  the digest stays empty. See `07_telemetry_and_observability.md`.

## 7. Curated rationale

**Why a cold path at all.** Keeping memory tidy is LLM work — extraction,
linking, judging, ranking. Charging that to every conversation turn would tax
latency and tokens for a benefit the user does not see in the moment. Batching it
asynchronously means the user pays nothing at write time, and the entity graph
still converges toward a clean state in the background.

**Why a sequence of passes instead of one.** Each pass has a distinct input shape and
distinct write target — sessions to attributes, entities to source documents,
sessions to skills, pages to merges, feedback to flags. Folding them into one
prompt would blur those concerns, make failures all-or-nothing, and make each
pass harder to gate and tune independently. As separate passes they can run at
different cadences (extract is reactive; the rest are daily) and be enabled or
disabled in isolation, and a session, document or pair that fails is skipped
without aborting its pass. An exception that escapes a pass ends the
consolidation sequence for that run — the skill review still runs, the run is
recorded, and the worker exits non-zero — and the next run resumes from the
cursors and memos.

**Why the extract pass is the only reactive one.** The signal that changes after
a session is the new conversation turns, and extract is the pass that consumes
them. Refine, skill-extract, and always_on are workspace-wide passes that gain
nothing from per-session cadence — running them on every session close would be
pure waste. derived_from is cheap but still cron-only, since a missing source
link is not time-sensitive.

**Why writes carry author precedence.** A user-asserted fact must outrank a
dream-extracted one, and an extraction must outrank a casual agent write. Encoding
that as per-field author precedence (user > dream > agent) is what makes the
extract pass safe to re-run: it can re-derive attributes from the same turns
without ever clobbering something a human set by hand. The discovered entity
*name* is the deliberate exception — it is last-writer-wins, because a guessed
display name should yield immediately to any later explicit correction.

For the broader memory design decisions — markdown as the single source of truth,
why fragments are never consolidated, why auto-absorb defaults on, and the
mechanisms durin chose not to adopt — see `design_rationale.md`.
