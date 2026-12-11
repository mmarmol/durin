---
title: Memory telemetry and observability
audience: humans and LLMs implementing or modifying this system
depends_on: 00_overview.md, 03_search_pipeline.md, 05_dream_cold_path.md
related: 04_agent_tools.md
---

# Memory telemetry and observability

## 1. Purpose

The memory subsystem emits structured events at every decision point that could fail, degrade, or surprise an operator. Without these events, retrieval regressions are invisible, dream consolidation cost is unmeasurable, and index staleness is only discovered by accident.

Every event is a JSON record written to a per-session `.jsonl` file under the instance telemetry directory (`~/.cache/durin/telemetry/`, or `$DURIN_HOME/telemetry/` when `DURIN_HOME` is set). A logger stops writing to its current file once that file holds its per-file event cap; later events for that file are dropped. Events emitted through an agent run's bound logger are also forwarded to an optional HTTPS push sink when configured; rows written through other loggers (the prefetch and eager-surface rows, the gateway's index and health rows, the dream's) stay local. The event schema lives in `durin/telemetry/schema.py` as a catalog of `TypedDict` classes — the single source of truth. A companion test (`tests/telemetry/test_schema_catalog.py`) enforces, in both directions, that every emit site in the source tree has a catalog entry and vice versa.

This document covers:

- The event catalog for the memory subsystem (recall, write, dream, absorb, index, health).
- Metrics derivable from events.
- Retention and optional push configuration.

## 2. Mental model

Three ideas underpin the observability design:

**Events are the only window into runtime behavior.** The memory subsystem is a background service — no TUI, no blocking calls visible to the user. An operator learns what happened by querying the telemetry log after the fact.

**Hot-path and cold-path emit separately.** Each `memory_search` call emits a top-level `memory.recall` event and one sub-event per pipeline stage (vector, lexical, RRF, rerank). The extract, derived_from, session-summary and refine dream passes emit `memory.dream.start` / `memory.dream.end` pairs; the skill-extract, always-on and rule-proposals passes emit their own named events (`memory.dream.skill_extract`, `memory.dream.always_on`, `memory.dream.rule_proposals`) with no start/end envelope. This separation lets dashboards attribute latency or failure to the specific stage that caused it.

**The catalog is authoritative; this document annotates.** `EVENTS` in `schema.py` is the exhaustive list. This document explains the fields and usage patterns that need explanation; a new event shipping without a section here is expected, not drift — consult `schema.py` for the complete set.

## 3. Diagram

```mermaid
flowchart TD
    subgraph HotPath["Hot path (memory_search)"]
        MS[memory_search call]
        MS --> RE[memory.recall]
        MS --> RV[memory.recall.vector]
        MS --> RL[memory.recall.lexical]
        MS --> RR[memory.recall.rrf]
        MS --> RG[memory.recall.grep_verify]
        MS --> RK[memory.recall.rerank]
        MS --> SF[memory.search.failure\nif any stage raises]
    end

    subgraph WritePath["Write path (agent tools)"]
        WP[memory_ingest /\nmemory_upsert_entity]
        WP --> IE[memory.ingest]
        WP --> UE[memory.upsert_entity]
        WP --> IW[memory.index.write\nper FTS row]
    end

    subgraph DreamPath["Dream cold path"]
        DS[Dream trigger\ncron / reactive / manual]
        DS --> DST["memory.dream.start\nkind=extract | derived_from | session_summary | refine"]
        DST --> PA[memory.dream.patch_applied\nper entity written]
        DST --> DC[memory.dream.discover\nper session stage-2]
        DST --> DE[memory.dream.end]
        DS --> SK[memory.dream.skill_extract\nskill-extract pass, no start/end]
        SK --> SK2[memory.dream.skill_signals]
        DS --> AO[memory.dream.always_on\nalways-on pass, no start/end]
        DS --> RP[memory.dream.rule_proposals\nrule-proposals pass, no start/end]
        DS --> TH[memory.dream.throttled\nif reactive gate skips]
        DS --> MX[memory.dream.max_seconds_reached\nif cap hit]
    end

    subgraph AbsorbPath["Refine / absorb (within dream)"]
        AB[Alias-overlap candidate]
        AB --> AS[memory.absorb.skipped\ncross_type / tombstoned / load_failed /\nuser_managed / quarantine /\ncached_verdict / cached_error / judge_error]
        AB --> AJ[memory.absorb.judged]
        AJ --> AE[memory.absorb.escalated /\nescalation_capped / escalation_failed]
        AJ --> AM[memory.absorb.auto_merged]
        AJ --> AV[memory.absorb.auto_resolved]
        AM --> AR[memory.absorb.reverted\non durin memory revert]
    end

    subgraph IndexHealth["Index health"]
        HC[Health-check tick\nevery 15 min default]
        HC --> HE[memory.health_check]
        HC --> CR[memory.health.critical\non 3-strike escalation]
        HC --> SD[memory.index.staleness_detected\nper stale row]
        SD --> IW2[memory.index.write\nrepair re-index]
        HC --> IR[memory.index.rebuild\non durin reindex]
    end

    subgraph PerTurn["Per-turn memory events"]
        PB[AgentLoop._state_build]
        PB --> PF[memory.prefetch\nhits or skipped reason]
        PB --> ES[memory.eager_surface\nreason + turn, only when frozen]
        TR[AgentLoop._state_save]
        TR --> TM[turn.memory_usage\nsearch_calls + drill_calls + prefetch_hits]
    end
```

## 4. How it works

### Infrastructure

`TelemetryLogger` (`durin/telemetry/logger.py`) is the central emit point for a session. Tools call `emit_tool_event(event_type, data)` from `durin/agent/tools/_telemetry.py`, which resolves the current logger from a `ContextVar`, auto-injects `session_key` and `iteration` from the bound context, truncates free-text fields to 200 characters via `_truncate_freetext`, and writes the JSON record. The JSONL write happens first; any push sink is secondary. A push-sink failure never breaks the JSONL write.

Storage: one `.jsonl` file per session per day under the instance telemetry directory (`~/.cache/durin/telemetry/`, or `$DURIN_HOME/telemetry/` for an instance selected with `DURIN_HOME`). Files older than 30 days are gzipped in place; archives older than 90 days are deleted. Retention runs on the health-check tick — no separate cron.

### Hot-path events (memory_search)

Each `memory_search` call emits:

- **`memory.recall`** — top-level event, once per call. Carries `query`, `scope`, `level`, `result_count`, `strategy`, `total_candidates`, and three timings: `duration_ms` (the search pipeline alone — retrieval, fusion, reranks, sectioning — timed on the worker thread from the pipeline's start to its return, so it never includes the wait for a thread), `postprocess_duration_ms` (the tool's work after the pipeline returns, timed on the same thread: converting hits, reading entity pages from disk, the per-source cap, in-context dedup, rendering, and the alias lookups for the `ranking` label), and `total_duration_ms` (the call's wall time from the start of `execute` up to this row, including the wait for a worker thread — at least the sum of the other two; a large remainder means the call queued for a thread or spent time before the search started). Both the pipeline and the post-processing run on one worker thread, off the event loop. `scope='archive'` has no pipeline: there `duration_ms` is the walk and substring match over `memory/archive/`, and `postprocess_duration_ms` its sectioning, per-source cap and rendering. Then `rendered_chars` (`len(sectioned_rendered)` — the actual size of the text the LLM received, after the warm-tier per-hit excerpt cut and per-response budget apply). `grep_scanned` / `grep_skipped` (files the grep leg read because the FTS index did not hold them or held them stale, versus files skipped as covered — the first number to read when a search is slow). `skill_result_count`, `keywords` (the caller's `keywords`, or null) and `in_context_deduped` (hits collapsed to pointer lines because the prompt already carries them — the hot layer, the pinned guidance, or this turn's prefetch block) are on every pipeline row; an archive row carries none of them nor the `grep_*` pair. `recovered_from` / `recovery_duration_ms` appear on degraded runs.
- **`memory.recall.vector`** — vector retrieval sub-path. Fields include `query`, `scope`, `embedding_model`, `hit_count`, `duration_ms` (the same span as `memory.recall`'s `duration_ms` — the whole pipeline, not the vector leg alone), `predicate` (the scope's `vector_where` clause applied as a prefilter, empty when the search carried no scope). `ranking` (`entity_aware` when the query names a known alias, else `default`) and `query_entities_count` are on every row; `reordered` and `top_1_id_before/after` are also on every row but carry constant placeholder values (`false`, empty strings). The row is emitted whenever a vector index is wired, whatever the hit count.
- **`memory.recall.lexical`** — FTS5 path. `route` is `unicode61 | trigram | like_substring`, chosen by `query_router.py`. `cjk_chars` drives the routing decision. `required` / `optional` are the term counts of the one expression `build_fts_expression` built for the search — `required` is quoted phrases plus every `keywords` token (AND), `optional` is the loose tokens (OR, bm25-ranked). Raw `query` is intentionally omitted (already in `memory.recall`) to halve per-row storage on the hot path. One row means one search: callers that run the lexical stage outside a `memory_search` pass `emit=False`, so the row count keeps equalling the number of searches and the duration series is not diluted.
- **`memory.recall.rrf`** — RRF fusion step. Per-source hit counts (`vector_count`, `lexical_count`, `grep_count`), `fused_count` after dedup, and `boosted` (true when keywords shifted the lexical weight).
- **`memory.recall.grep_verify`** — grep-verify boost step. `candidates` checked, `verified` matched and boosted.
- **`memory.recall.rerank`** — cross-encoder rerank step, when enabled. `input_count`, `output_count`, `duration_ms`, `blend_alpha`, `fallback` (true when the cross-encoder failed and RRF order was kept).
- **`memory.prefetch`** — the automatic search the agent loop runs once per user turn with the message as the query, before the model sees it (`AgentLoop._memory_prefetch`). Fields: `session_key`, `hits`, `chars` (size of the fenced block), `duration_ms`, `truncated` (present on every searched row as `True`/`False`, absent on a skip row; `True` whenever the rendered text was cut at `memory.prefetch.max_chars`). `hits` counts what the cut actually left in the message: the tool's uncut total, unless `truncated` is true, in which case it is how many hits' markers survived the cut. A cut that leaves no whole hit standing is recorded as `no_hits` (with `truncated` still `True`), not as a searched row with zero hits. `skipped` names why nothing was injected — `disabled`, `backoff`, `command_or_empty`, `short`, `non_interactive`, `no_index`, `no_tool`, `timeout`, `error`, `no_hits` — and is absent when hits landed. `backoff` is a turn skipped because an earlier `timeout` or `error` is still inside its cooldown window. A run that actually searched also emits the ordinary `memory.recall` family above, so prefetch latency and strategy are readable there. Every row in that family carries `prefetch: true` when the automatic search produced it — including a row emitted after a `memory.prefetch` timeout, from the abandoned search thread finishing on its own — so dashboards can attribute it correctly instead of mistaking it for a search the model asked for.
- **`memory.eager_surface`** — the frozen eager memory surface (pinned block + hot layer, §5.5 of `06_prompts_and_instructions.md`) was rendered live and stored, so every later build of the session reuses it verbatim (`AgentLoop._freeze_eager_surface`). One row per freeze, never per turn — a build that reused an existing snapshot emits nothing. `reason` names the boundary that forced the live render: `first_build` (the session had none yet), `new` (`/new` cleared the prior one), `compaction` (a compaction round dropped it), `refresh_window` (`memory.eager_surface.refresh_after_min` expired it), or `corrupt` (the stored value failed to parse — a hand-edited or format-drifted sidecar). `turn` is the 1-based message ordinal this freeze was taken on, counted over the session's full history — after `Session.enforce_file_cap` trims older messages it can read higher than the session's current live message count. `pinned_chars` / `hot_chars` are the rendered sizes of the two blocks stored.
- **`memory.search.failure`** — emitted when any of the three safe wrappers (`_safe_vector_search`, `_safe_lexical_search`, `_safe_grep_fallback`) catches an exception. `component` is the comma-joined list of failed sources; `recovery_succeeded` indicates whether the surviving sources still returned hits.

### Write-path events

- **`memory.ingest`** — one per `memory_ingest` call. Fields: `entry_id`, `size_bytes`, `suffix`.
- **`memory.forget`** — one per `memory_forget` call (entry or ingested document). Fields: `uri`, `class_name` (the entry class, or `reference` for an ingested document), `reason`.
- **`memory.upsert_entity`** — one per `memory_upsert_entity` tool write. Fields: `ref`, `committed`, `retries`.
- **`memory.index.write`** — one per file-level FTS upsert or delete through `reindex_one_file` / `reindex_one_skill`. `trigger` is `watcher` (file-watcher steady state), `drift_repair` (health-check repair), `forget` (the dashboard's forget), `rename` (entity rename), or `skill_store` (skill create/edit/delete). Session-turn indexing, full rebuilds and orphan prunes emit no such row. The `watcher`-triggered rows, and every `memory.index.backfill` row below, are emitted from the file watcher's own worker thread; that thread binds the gateway's session logger (`session_key: gateway`) for its lifetime, so they land in the gateway's daily telemetry file instead of being silently dropped for lack of a bound logger.
- **`memory.index.backfill`** — one per memory class and chunk where the incremental vector backfill (`backfill_missing_vectors`, run in chunks by the file watcher's worker thread once the agent loop requests it after startup) embedded at least one entry that had an FTS row but no vector row. Fields: `class`, `count` (entries embedded for that class in this chunk; sum the rows of a class for the run's total), `duration_ms` (the chunk's, which is also the longest a live write waited behind it). A class with nothing missing emits nothing.

### Dream events (cold path)

The dream runs outside the agent loop, so nothing binds the telemetry `ContextVar` for it automatically. The cron handler and each reactive trigger therefore bind their own `TelemetryLogger` (`get_session_logger("cron_dream" | "reactive_dream")`; the supervisor that launches reactive runs binds `dream_supervisor`, which receives the `memory.dream.throttled` and RSS rows) for the duration of the run — without that bind, `emit_tool_event` resolves no logger and every dream event is silently dropped (the digest then stays empty even after a real run). Each run additionally registers a `DreamProgressSink` on that logger to tee activity events to the webui live (see §6).

Four dream passes are wrapped with a `memory.dream.start` / `memory.dream.end` pair (extract, derived_from, session_summary, refine). The skill-extract and always_on passes emit their own named events directly, with no start/end envelope. The document passes (distill, seed-entities, curate-topics) and the relation-hygiene pass log to the cron log without `memory.dream.*` telemetry.

**Passes that use `dream.start` / `dream.end`:**

- **Extract** (`kind="extract"`) — `dream.end` carries `entities_consolidated`, `entities_discovered`, `skill_signals`, `entities_failed` (sessions that raised or stopped at a failed model call), `sessions`, `yielded` (true when `max_seconds_per_run` cut the pass short), and the pass's coverage: `pieces` (pieces of user and assistant text read and marked done; a stretch of tool output alone is passed over and not counted), `span_chars` (their characters) and `sent_chars` (the characters of them the stage prompts carried — lower than `span_chars` only by the tails of messages larger than a piece). Within the pass: `memory.dream.patch_applied` per entity written (Stage 1); `memory.dream.discover` per piece in which Stage 2 (mention discovery) proposed something, carrying `proposed` / `written` / `skipped`; `memory.dream.learnings` per piece in which Stage 4 (learnings sweep) proposed something, carrying `proposed` / `written` / `refs`. `entities_consolidated` counts Stage-1 attribute writes only; learnings writes are tracked separately via `memory.dream.learnings`.
- **Derived-from** (`kind="derived_from"`) — no dedicated event beyond the `dream.start/end` pair; attribute writes emit `memory.dream.patch_applied`. `dream.end` carries `links`, `sessions`, `errors`, `yielded`.
- **Session summary** (`kind="session_summary"`) — `dream.end` carries `sessions` walked, `written`, `skipped` (idle gate, too-short span, or nothing to say), `errors` and `yielded`. One bad session is logged and skipped, with no per-session sub-event.
- **Refine** (`kind="refine"`) — `dream.end` carries `merged`, `kept`, `resolved` (pairs the dream disambiguated or related on its own), `candidates`, `judged` (pairs the judge answered this run), `skipped` (pairs not judged, counted by reason), `yielded` and `stop_reason` (`max_seconds` when the budget stopped the pass, `judge_unavailable` when the judge's provider kept failing; the rest is judged on a later run) and, only when `auto_absorb.judge_reasoning_effort` is set, `judge_reasoning_effort` (the first judge's thinking effort). Per pair: `memory.absorb.skipped` with its reason, `memory.absorb.judged`, `memory.absorb.auto_merged` / `memory.absorb.auto_resolved`; once per stopped run, `memory.absorb.judge_unavailable`.

**Passes that emit a single named event (no start/end):**

- **Skill-extract** — emits `memory.dream.skill_extract` (`skills_touched`, `gaps_closed`, `gaps_waiting` — open gaps seen on too few occasions to be handed over — `gaps_given_up` — gaps closed after the pass left them unauthored three times — `gaps_covered` — gaps closed because an installed skill already covers them — optional `duration_ms`; `skipped` when the pass made no model call: `"no_gaps"` with no gap over the bar, `"unchanged"` when its request matched the last completed run's; otherwise `stop_reason`: the agent runner's stop reason (`completed`, `error` for a provider failure, `max_iterations`, among others) or `exception` when the run raised — so a failed run reads apart from one that found nothing) and `memory.dream.skill_signals` (`proposed`, `logged`, optional `skills` list).
- **Always-on** — emits `memory.dream.always_on` (`selected`, `person`, `over_budget`, `pruned`, `oversized`, `dropped`, `tokens`, `changed`, `duration_ms`). `selected` and `tokens` include the pages a person pinned, `person` is how many those are, and `over_budget` says they cost more than the budget by themselves. The agent recording a person's pin emits `memory.pin_set` (`ref`, `pinned`, `applied`, `error`). `oversized` counts the pruned pages that cost more than the per-rule ceiling. `changed` is the number of pages whose `always_on` flag the run set or cleared; it is 0 on a run over pages whose content did not change.
- **Rule proposals** — emits `memory.dream.rule_proposals` (`pinned`, `asked`, `proposed`, `dropped`, `pending`, `duration_ms`). `asked` counts the pinned rules sent to the model — only a version not looked at before and not rejected by a person, so a quiet night asks nothing; `proposed` the proposals that saved enough to keep; `dropped` the earlier proposals whose rule changed or left the pin; `pending` what waits on a person.

Additional dream events:

- **`memory.dream.run_summary`** — one rollup per run (cron and reactive), emitted after all passes complete. Carries `sessions`, `entities`, `merged`, `skills_created` (new skills authored by the skill-extract pass) and `skills_improved` (existing skills edited by the curation pass). Drives the Dream feed's per-run entry so that an empty run still shows "ran — no new changes" rather than silently updating only the last-run timestamp.
- **`memory.dream.learnings`** — the learnings sweep processed one piece of a session: `proposed` (what the model returned), `written` (what was committed), `refs` (the pages written) and `reasked` — how many existing pages a learning resolved to without the answer having seen their body. When `reasked` is above zero the piece was sent a second time with those pages shown, so it is also the count of that extra call's subjects.
- **`memory.dream.max_seconds_reached`** — a pass hit its wall-clock cap and yielded. `kind` is `extract` (`sessions_done` gives progress; the per-session cursor resumes on the next trigger), `refine` (`judged` so far and `remaining` candidates; the verdict cache resumes on the next run), or `curation` / `suggestions` (the skill review; `remaining` skills stay unstamped for the next run).
- **`memory.dream.throttled`** — a reactive trigger (`post_compaction` or `session_close`) was skipped by the in-process gate. `reason` is `locked`, `throttled`, or `low_memory` (with `available_mb`).
- **`memory.dream.parse_failure`** — a pass's LLM response was unparseable (fence-strip + repair still failed, or wrong top-level type). `stage` is `extract | discover | learnings | derived_from | curation | suggestions | absorb_judge | tier2_judge` (for `absorb_judge` — the Tier 1 duplicate judge's envelope, one event per failed attempt — and `tier2_judge` — each reply of the investigating judge it could not read, not counting the runner's out-of-iterations text — `source` is the pair `canonical|absorbed`; `curation` and `suggestions` fire for each batch of the skill-curation judge whose answer it could not use — one the model did not finish (cut at the output limit, filtered, refused), a provider error, or an answer that does not parse into the expected lists of objects — and that batch stamps nothing: it is split and retried within the pass, and what still fails re-enters next time); `source` is the entity ref or session stem; `raw_head` and `raw_tail` carry the first and last 200 chars and `raw_len` the whole length, so an answer cut mid-value reads apart from a malformed one; `finish_reason` (the provider's, `length` = cut at the output limit) is present whenever the response carries one — every stage but `tier2_judge`, whose agent run reports none — and `error` (the parser's message, first 200 chars) from the stages whose parser gives one (`curation`, `suggestions`, `absorb_judge`, `tier2_judge`). Valid-but-empty responses do not fire this. Surfaces in the webui Dream feed as a `warning` item via the shared digest mapping — except for `curation` and `suggestions`: a refused skill-review batch is split and retried within the pass, so the feed shows only what the pass could not recover, once per pass (`skill.curation_unrecovered`, see `../skills/03_telemetry_and_effectiveness.md`).
- **`memory.dream.vector_unavailable`** — the run started with `memory.enabled = true` but the vector backend was unavailable, so semantic dedup degraded to alias matching. Emitted once per run by `dream_vector_index`; silent when vector memory is deliberately disabled. Also surfaces as a Dream-feed `warning` item.
- **`aux.invoke_failure`** — a purpose-resolved LLM invoke (`purpose` is `memory` or `judge`) raised: carries `provider`, `model`, and `error_head` (first 200 chars). This is the visibility layer for failure-open consumers — the dream passes and the skill/composition judges degrade gracefully when their model is unreachable, so this event (plus `durin doctor`'s "specific models" check) is how a misconfigured pair surfaces instead of failing silently forever.

### Absorb events

These fire during the refine pass and via the manual `durin memory` commands:

- **`memory.absorb.judged`** — a candidate pair reached the LLM judge. `verdict` is `same | different | related | unclear`; `confidence` is 0–100; `name_overlap` (semantic candidates only) says whether the two names showed structural overlap, so the name signal's precision and recall can be measured against verdicts. `entity_type` supports per-class duplicate-churn analysis (e.g. feedback/stance/practice). Emitted for every pair that survived the pre-judge filters (cross-type, tombstone, quarantine, the name gate, the verdict cache).
- **`memory.absorb.judge_unavailable`** — the refine pass stopped for this run because the judge's provider failed several calls in a row (`consecutive_failures`, `error_head`, `judged` so far, `remaining`); nothing is cached against the pairs.
- **`memory.absorb.auto_merged`** — pair was auto-merged (`verdict == same` and `confidence >= threshold`). `sha` is the merge commit. `entity_type` (same field as `memory.absorb.judged`) is carried here too.
- **`memory.absorb.auto_resolved`** — the dream applied a non-merge resolution to a colliding pair on its own (the Tier 1 judge at confidence ≥ `auto_absorb.resolve_threshold`, or the investigating sub-agent at any confidence): `kind` is `disambiguate` (alias ownership) or `relate` (plus a typed edge), `renamed` lists the refs that got a clearer key, `confidence` is the deciding judge's. Also emitted by `durin memory rereview`. The Dream digest shows it as a `resolved` item.
- **`memory.absorb.skipped`** — pair was never judged (fires instead of `memory.absorb.judged`, not after it). Only a skip that is news about this run writes the event; a skip that is the pair's settled state (`cross_type`, `tombstoned`, `user_managed`, `cached_verdict`) repeats for the same pair every run, so it is only counted — the refine `memory.dream.end` carries every skip by reason in `skipped`. `reason` is one of: `cross_type`, `tombstoned`, `load_failed`, `user_managed`, `quarantine`, `cached_verdict` (a remembered verdict for this exact content and judge), `cached_error` (a remembered unparseable reply inside its recheck cooldown), `judge_error` — and, after a `same` verdict, `tombstoned` (the user kept the pair apart while the run was going) or `merge_failed` (the merge itself failed; the pass moves on).
- **`memory.absorb.person_resolved`** — a person decided a flagged pair from the Pending page or the API: `action` (`accept`, `merge`, `separate`, `disambiguate`, `relate`) next to the judge's `verdict`, `confidence`, `source` and `proposal` kind; `followed` is true when the person applied the proposal or made the same kind of change. Written to the gateway's stream. Read it before moving `tier2_confidence_threshold` or `resolve_threshold`: how often people follow each judge, and at what confidence.
- **`memory.absorb.escalated`** — a borderline pair (verdict `unclear`, `same` below the merge floor, or a proposed change below `resolve_threshold`) was investigated by the Tier 2 sub-agent judge; `verdict` and `confidence` are the sub-agent's answer. **`memory.absorb.escalation_capped`** — the pair was not investigated because the run had already spent its per-run escalation budget. **`memory.absorb.escalation_failed`** — the sub-agent raised and no verdict came back (`error` carries the head of the exception; `verdict` / `confidence` are the Tier 1 answer that stands). The pair is flagged for review and held by the verdict cache for the recheck cooldown; a rising count means the investigating judge is not finishing its work.
- **`memory.absorb.reverted`** — a prior auto-merge was undone via `durin memory revert`. This is the regret-rate signal: a high revert count indicates the confidence threshold is too low.

### Relation-cap events (alert-only)

`memory.entity_relation_cap_warned` fires when a write takes an entity's relation count past the soft cap (50). `memory.entity_relation_cap_rejected` fires at the hard cap (200). Both are alert-only — the write still proceeds, no relation is dropped. Fields on both: `entity_ref`, `current_count`, `new_count`.

### Embedding events

- **`memory.embedding.load`** — model loaded into memory, once per process lifetime. Fields: `model`, `duration_ms`. Fires only for inline (parent-process) loads; in process-isolation mode the child's model load is not individually observable from the parent.
- **`memory.embedding.embed`** — one per embedding batch. Fields: `model`, `batch_size` (number of texts in the call, not the per-run bound), `duration_ms`, `isolation` (`service` | `process` | `inline` — the provider's current mode; a call the local pool served because no embed server was discovered still reports `service`), `rss_bytes` (parent-process RSS at emit time; `null` off-Linux).

### Hot-layer failure

- **`memory.hot_layer.failure`** — the hot-layer renderer failed to assemble one context block (read error, parse error). `component` identifies which section degraded (`canonical_blocks`, `fragment_blocks`, `identity`, `headlines`, `types`, or `canonical_blocks:<file>` for per-page parse failures). The whole layer never fails hard; the degraded section renders empty.

### Health events

- **`memory.health_check`** — emitted on every health-check tick (default interval: 900 seconds). Fields: `tick_id` (UUID, for log correlation), `status` (`ok`, or `degraded` when a probe failed), `components` (per-probe map: `fts`, `lance`, `cross_encoder`), `drift_count` (staleness issues detected this tick), `duration_ms`, optional `errors` map, optional `lance_orphans_pruned` (vector rows without a file dropped this tick). The scheduler thread binds the gateway's session logger for its lifetime (like the file watcher's worker), so this row and the staleness rows below land in the gateway's daily file (`session_key: gateway`); an unbound thread would drop them silently.
- **`memory.health.critical`** — emitted once when a component crosses 3 consecutive failures. `component`, `consecutive_failures`, `last_error`, `manual_recovery_hint` (the CLI command to rebuild, e.g. `durin memory reindex --target fts`). Reset on the next successful tick.

### Per-turn rollup

- **`turn.memory_usage`** — emitted once per turn at save time (`AgentLoop._state_save`), including turns with zero tool calls. Fields: `search_calls`, `drill_calls`, `tool_calls_total`, plus `pinned_chars` / `hot_chars` — the size of the eager surface that turn's prompt actually carried, frozen or live — and `prefetch_hits`, how many hits the automatic search fenced into the message. Turns where the agent answered a query about prior information with `search_calls == 0` *and* `prefetch_hits == 0` are the silent-miss signal; the two size fields are the per-turn cost of the always-on memory surface.

### Additional catalog entries

The following events exist in the catalog without dedicated sections above — consult `schema.py` for their full field definitions:

- **`memory.fallback_tool_used`** — one row per tool call whose name is not `memory_search`, `memory_drill` or `memory_ingest`, whether or not memory is enabled and whatever path the call touches (the other memory tools count as non-memory here). `is_bench_relevant` is true for the filesystem and shell tools (`grep`, `list_dir`, `read_file`, `edit_file`, `exec`, `write_file`).
- **`memory.skill_miss`** — a `kinds="skill"` search returned zero results. `had_skill_candidate` is true when skills exist on disk but none were retrieved (a real silent-miss worth investigating).
- **`memory.index.staleness_detected`** — health-check found a row whose `fts_meta.mtime` lags behind the file's mtime, or a file with no row. `reason` is `missing_row | mtime_lag | row_for_missing_file`. `delta_seconds` is present only on `mtime_lag` and carries `current_file_mtime - indexed_mtime`. `uri` is the indexed form: `memory/<class>/<id>`, `<type>:<slug>`, `reference:<slug>`, `skill/<slug>`, or — for a session, judged per file — `sessions/<key>.md` (its orphaned turn rows keep their `#turn-N` uris).
- **`memory.index.rebuild`** — full index rebuild completed. Fields: `target` (`fts` or `vector`), `indexed`, `errors`, `duration_ms`, optional `reason`.
- **`compaction.paths_preserved`** — a consolidation span's mechanical discovered-paths trailer (see the archive prompt in `06_prompts_and_instructions.md`) was non-empty and got appended to the session-summary block. `count` is the number of paths appended.
- **`context.composition`** — one row per real prompt build, carrying the per-tier token breakdown of what is about to be sent (`memory_prefetch` sits among the volatile blocks). The build that opens a turn runs before the loop binds the per-run telemetry logger, so the row is routed to the session's logger by `session_key`; a build with neither a bound logger nor a session key emits nothing. The consolidator's token probe is excluded (`build_messages(probe=True)`) — it builds a throwaway prompt purely to measure it, and would otherwise both pollute the series and overwrite the cached payload `/status` and the CLI footer read. `eager_frozen_turn` is present when this build reused a stored eager surface instead of rendering `memory_pinned`/`memory_hot` live — the turn that snapshot was frozen on (see `memory.eager_surface` above), absent on the build that freezes one since that build still rendered from disk.
- **`tool.read_file`** — a file read. `memory_notes` counts the artifact-recall notes added to the result and is the field that measures that half of the feature: the lookup runs the lexical stage with `emit=False`, so it produces no `memory.recall.lexical` row of its own. The notes open the page and count against its budget — a read is paged under the run's per-result cap, so the page arrives whole — and `result_chars` measures the file content alone, so they never inflate it. `kind` is `line_window` for a character page of one long line, which starts at `char_offset`. The reference-drill half emits nothing — `memory_drill` has no tool event. `verbatim` marks the raw-content path scripts use to read a file unmodified — no numbered view, no memory notes, no dedup stub.

## 5. Key types and entry points

| Symbol | File | Role |
|---|---|---|
| `EVENTS` | `durin/telemetry/schema.py` | Catalog dict `{event_type: TypedDict}`. Single source of truth for every event name and field contract. |
| `TelemetryLogger` | `durin/telemetry/logger.py` | Per-session append-only logger. Writes JSONL first; fans out to extra sinks (e.g. `PushSink`) in isolation. Bound to async context via `ContextVar`. |
| `emit_tool_event` | `durin/agent/tools/_telemetry.py` | Helper called by tools. Resolves logger from context, auto-injects `session_key` and `iteration`, truncates free-text fields to 200 chars via `_truncate_freetext`, then calls `logger.log()`. |
| `PushSink` | `durin/telemetry/push.py` | Optional HTTPS fan-out sink. Buffers events and POSTs in batches. Never breaks JSONL write on failure. |
| `wire_push_sink` | `durin/telemetry/wiring.py` | Called once per agent run by `AgentLoop`, for that run's logger. Reads `telemetry.push.*` config, resolves bearer token from secret store, attaches `PushSink` to the logger. Degrades silently if misconfigured. |
| `run_retention` | `durin/telemetry/retention.py` | Applies the 30-day compression / 90-day deletion policy. Called on the health-check tick. Constants: `COMPRESSION_AGE_DAYS=30`, `DELETION_AGE_DAYS=90`. |
| `MemoryRecallEvent` | `durin/telemetry/schema.py` | TypedDict for `memory.recall`. Representative of the pattern all memory TypedDicts follow. |
| `MemoryPrefetchEvent` | `durin/telemetry/schema.py` | TypedDict for `memory.prefetch`: the per-turn automatic search's hits (post-cut, when truncated), block size, duration, `truncated`, and `skipped` reason. |
| `MemoryEagerSurfaceEvent` | `durin/telemetry/schema.py` | TypedDict for `memory.eager_surface`: `reason` the freeze happened, `turn`, `pinned_chars`, `hot_chars`. |
| `HealthCheckScheduler` | `durin/memory/health_check.py` | Daemon thread that drives `HealthChecker.run_tick()` on the configured interval, the first tick `first_tick_delay_s` after it starts (immediately by default). Built by `AgentLoop.__init__` when `memory.health_check.enabled` is true, with a first-tick delay of `_HEALTH_CHECK_FIRST_TICK_DELAY_S`, and started by `AgentLoop.run()` right after "Agent loop started", so the first full scan runs after the gateway's channels, uvicorn and the embedding warm-up have had that long to start; a loop that never runs `run()` runs no health checks. |

## 6. Configuration and surfaces

### Config keys

| Key | Default | Effect |
|---|---|---|
| `memory.health_check.enabled` | `true` | Master switch for the health-check daemon thread and its telemetry ticks. |
| `memory.health_check.interval_seconds` | `900` | Seconds between health-check ticks. Also controls the retention run cadence (piggybacked). |
| `memory.dream.max_seconds_per_run` | `3600` | Hard wall-clock cap per extract, refine and skill-review pass; triggers `memory.dream.max_seconds_reached` (and, for extract and refine, `yielded=true` on `memory.dream.end`). |
| `memory.dream.min_seconds_between_runs` | `300` | Reactive throttle window for `ReactiveDreamGate`; 0 disables throttling. |
| `memory.dream.auto_absorb.enabled` | `true` | ON by default; the refine pass auto-merges judged duplicates. When false, the pass runs but does not judge or merge — no `memory.absorb.*` events appear in the auto path. Manual `durin memory absorb` still works. |
| `memory.dream.auto_absorb.confidence_threshold` | `95` | LLM-judge confidence floor (0–100) below which a `same` verdict is not auto-merged — the pair still appears in `memory.absorb.judged`, just kept separate rather than merged. |
| `memory.dream.auto_absorb.semantic_distance_threshold` | `0.30` | Embedding L2² distance below which a same-type entity is a semantic dedup candidate (refine + discovery); ≈ cosine 0.85; lower = stricter — the judge still decides the merge. |
| `telemetry.push.enabled` | `false` | Opt-in HTTPS push sink. When false, only local JSONL is written. |
| `telemetry.push.url` | unset | Destination endpoint for the telemetry POSTs. |
| `telemetry.push.token_secret_name` | unset | Name of the bearer token in `~/.durin/secrets.json`. Token never lives in config. |
| `telemetry.push.batch_size` | `10` | Events buffered before a POST. |

### CLI surfaces

| Command | What it emits |
|---|---|
| `durin memory stats [--days N] [--json]` | Reads the instance telemetry directory's `*.jsonl` and produces recall, skill-miss, ingest and embedding counters plus on-disk entry / page counts. |
| `durin memory reindex [--target fts\|lancedb\|all]` | Triggers `memory.index.rebuild`. |
| `durin memory dream` | Runs the core consolidation passes manually; emits the `memory.dream.*` event set. |
| `durin memory absorb-suggest` | Finds alias-overlap candidates without merging; useful when `auto_absorb.enabled=false`. |
| `durin memory revert <sha>` | Reverts an auto-merge commit; emits `memory.absorb.reverted`. |

### API and webui

The webui **Dream** view surfaces dream activity two ways. `GET /api/v1/memory/dream/digest` returns the `last_run` card + per-run history from the **durable run store** (`durin/memory/dream_runs.py`, one `record_dream_run` per run) and the per-item activity feed (entities merged, entities/learnings created, each applied skill-curation action naming the skill + verb, what a skill-review pass could not recover, pairs flagged) mapped from the persisted `memory.dream.*` / `memory.absorb.*` / `skill.curation_action` / `skill.curation_unrecovered` JSONL — the after-the-fact view. Run summaries live in the durable store, not telemetry, so a busy run's per-pair events cannot flush the "last run" out of the read window. While a manually triggered run is in flight, the cron handler also tees each activity event live over the websocket as a global `dream_progress` frame (`run_started` / `activity` / `run_finished`), which drives the view's live feed and "running" indicator. Both surfaces share one mapping (`durin/memory/dream_digest.py`) so a live item and its replayed-from-digest twin render identically. Either way, the events exist because the dream binds a telemetry logger for its run (see §4).

The `durin memory stats` CLI remains the primary aggregate-metrics surface, and the optional HTTPS push sink routes events to an external collector (Grafana/Loki, Datadog, or a custom endpoint) for dashboarding.

## 7. Metrics derived from events

The following aggregations are the key operational signals. They are derived from the events by a dashboard or an ad-hoc query over the local JSONL; `durin memory stats` reports only the counters listed in the table above.

### Hot-path health

| Metric | Source | Healthy range |
|---|---|---|
| `recall_p95_ms` | `memory.recall.duration_ms` (the pipeline alone; `total_duration_ms` is what the caller waited) | < 130 ms (cross-encoder OFF), < 900 ms (ON) |
| `prefetch_p95_ms` | `memory.prefetch.duration_ms` | same range as `recall_p95_ms`, and well under `memory.prefetch.timeout_s` |
| `prefetch_timeout_rate` | `memory.prefetch` rows with `skipped == timeout` / rows | near 0; each timeout opens a backoff window whose skipped turns record `backoff` rather than `timeout`, so a small sustained rate hides a larger loss of recall |
| `recall_recovery_rate` | `memory.recall.recovered_from != null` / total | < 1% |
| `silent_miss_rate` | `turn.memory_usage` rows with `search_calls == 0` and `prefetch_hits == 0` / turns with memory-relevant queries | context-dependent; baseline with bench |
| `strategy_distribution` | `memory.recall.strategy` | mostly `hybrid`; `grep` fallback rare |

`recall_p95_ms` mixes both callers: the automatic prefetch runs the same tool and emits the same `memory.recall` row as a search the model asked for, so the recall percentiles describe every search, not only the model's (the prefetch's rows carry `prefetch: true`). `prefetch_p95_ms` is the per-turn latency the user actually waits for.

### Cold-path / dream

| Metric | Source | Healthy range |
|---|---|---|
| `dream_extract_failure_rate` | `memory.dream.end{kind=extract}.entities_failed / sessions` | < 2% |
| `dream_throttled_rate` | `memory.dream.throttled` / reactive triggers | < 30% |
| `dream_yield_rate` | `memory.dream.end.yielded == true` / extract passes | near 0 (persistent yields: raise `max_seconds_per_run`) |
| `always_on_tokens_per_pass` | `memory.dream.always_on.tokens` | < `always_on_token_budget` ceiling |

### Absorb / dedup

| Metric | Source | Healthy range |
|---|---|---|
| `absorb_merge_rate` | `auto_merged / judged` | 5–30% (depends on alias overlap density) |
| `absorb_reverts_per_week` | count of `memory.absorb.reverted` | 0–1 (higher = lower threshold needed) |

### Index health

| Metric | Source | Healthy range |
|---|---|---|
| `index_write_p95_ms` | `memory.index.write.duration_ms` | < 50 ms per row |
| `staleness_events_per_day` | count of `memory.index.staleness_detected` | < 10 (persistent > 0: watcher gap) |

### Suggested alerts

| Condition | Severity |
|---|---|
| `memory.search.failure` with `recovery_succeeded = false` | error |
| `memory.health.critical` (any component) | error |
| `absorb.reverted` > 3 in 24 h | error (judge making bad calls) |
| `recall_p95_ms` > 2× baseline for 1 hour | warn |
| `recall_recovery_rate` > 5% for 1 hour | warn |
| `memory.entity_relation_cap_rejected` (hard cap, alert-only) | warn |
| `dream_extract_failure_rate` > 5% rolling 24 h | warn |
