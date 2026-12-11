# Memory subsystem — overview

## 1. Purpose

The memory subsystem gives durin persistent, cross-session recall without requiring
an LLM in the hot-path retrieval loop. Every piece of knowledge lives in editable
markdown files under `memory/`; the vector and lexical indices that accelerate
search are derived from those files and can be fully reconstructed at any time.

Two coexisting tracks run through the same workspace:

- **Entity pages** — typed, consolidated knowledge the agent authors via
  `memory_upsert_entity` and the extract dream continuously enriches from session
  conversations. Stored at `memory/entities/<type>/<slug>.md`.
- **Raw fragments** — episodic notes, stable facts, corpus chunks, and session
  summaries. Appended and surfaced by search; never automatically folded into
  entity pages.

A cold-path Dream process (daily cron or reactive hook) runs a sequence of
consolidation passes — extract, derived_from, session summaries, document
distillation, skill-extract, refine, relation hygiene, always_on — that grow
the entity graph, link knowledge to source documents, summarize conversations
that went idle, mine reusable skills, deduplicate near-duplicate entities, and
curate guidance pins. Crucially, Dream never blocks the agent; all user turns
see the most recent completed pass.

---

## 2. Mental model

**Markdown-first durability.** All knowledge lives in `.md` files. The LanceDB
vector table and the FTS5 SQLite database are indices — derived artifacts that can
be deleted and rebuilt without losing any information. The files are the source of
truth; the indices are a speed layer on top.

**Layered search with no LLM in the hot path.** A query passes through four stages:
(1) query analysis routes to the right lexical table; (2) vector search and lexical
search each retrieve their own ranked list; (3) Reciprocal Rank Fusion merges the two
result lists; (4) entity-aware rerank boosts hits matching query entities, and an
optional cross-encoder blends its score into the order of the top candidates
without dropping any of them. Every stage is deterministic. The LLM receives the
structured, sectioned results and does the reasoning. Two callers drive that
pipeline: the model, when it calls `memory_search`, and the agent loop itself, which
runs the same search once per user turn with the message as the query and fences the
hits into that turn's copy of the message — memory reaches the turn whether or not the
model thinks to ask. Determinism is what makes an automatic search affordable per turn.
That per-turn search, together with the ones the model runs itself, is also how anything
written mid-session reaches the model: the always-on blocks in the stable prompt tier are
rendered once per session and reused verbatim until the next session boundary, so a write
does not rebuild the cached prefix (`memory.eager_surface.freeze`).

**Cold-path dream consolidation.** The extract pass reads every session with unprocessed
turns (tracked by a per-session `extract_cursor` in the session's `<key>.meta.json` sidecar) and discovers or enriches
entity pages. The refine pass finds alias-overlap pairs and, when auto-absorb is enabled,
merges duplicates. The always_on pass curates which guidance entities are pinned into every
prompt within a token budget. All dream writes go through `memory_writer.write_entity`,
which uses dulwich git plumbing and a compare-and-swap lock to prevent lost updates under
concurrent writers.

---

## 3. Architecture diagram

```mermaid
flowchart TD
    subgraph STORAGE["Storage — source of truth"]
        direction TB
        MD_ENTITIES["memory/entities/&lt;type&gt;/&lt;slug&gt;.md\nEntity pages (typed, canonical)"]
        MD_FRAGS["memory/episodic/ stable/ corpus/\npending/ session_summary/\nRaw fragments"]
        LIBRARY["memory/references/&lt;slug&gt;.md\n(+ .chunks.jsonl / .outline.json)\nIngested Library documents"]
        SESSIONS["sessions/&lt;key&gt;.jsonl\nRaw session transcripts"]
        INGESTED["ingested/&lt;id&gt;/\nVerbatim originals + markdown rendering"]
        ARCHIVE["memory/archive/&lt;class&gt;/&lt;id&gt;.md\nAbsorbed entities (recoverable)"]
    end

    subgraph INDICES["Derived indices — reconstructible"]
        direction TB
        LANCE["LanceDB — memory_entries table\nVector 384-dim E5 embeddings\n(entity, episodic, stable, corpus, session_summary,\nskill, reference chunks)"]
        FTS["FTS5 SQLite — fts.sqlite\nmemory_fts (porter unicode61)\nmemory_fts_trigram (CJK)\n+ fts_meta bookkeeping\nPer-turn session rows"]
    end

    subgraph SEARCH["Search pipeline — hot path, no LLM"]
        QANALYSIS["Query analysis\nNFC normalise · CJK detect\nentity-ref extract · auto-keywords"]
        VEC["Vector search L2\nLanceDB top-50"]
        LEX["Lexical search\nRoute: UNICODE61 / TRIGRAM / LIKE\nFTS5 top-50"]
        RRF["RRF fusion\nw_vector=1.0 · w_lexical=0.7\ngrep-verify · session prior ×0.85"]
        ERERANK["Entity-aware rerank\nBoost hits matching query entities"]
        CE["Cross-encoder rerank\nBlends into the top-50 order\n(opt-in, ~100M-param model)"]
        SECTION["Sectioning\nSKILL · CANONICAL · FRAGMENT · SESSION · INGESTED\nper-source cap for ingested documents"]
    end

    subgraph WRITE["Write pipeline — cold path"]
        AGENT_WRITE["Agent: memory_upsert_entity\nor /remember"]
        MW["memory_writer.write_entity\ndulwich CAS · FieldPatch precedence\nuser > dream > agent"]
        UPSERT["File watcher\nindexer.reindex_one_file + vector re-embed"]
    end

    subgraph DREAM["Dream — cold-path passes, cron + reactive"]
        D_EXTRACT["1. Extract\nper-session cursor · entity discovery\n(agent upserts + mention-based)"]
        D_DERIVED["2. derived_from\nlink entities to ingested docs"]
        D_SESSSUM["3. Session summary\nidle conversations to session records"]
        D_DOCS["4. Documents\ndistill outlines · seed entities · curate topics"]
        D_SKILL["5. Skill-extract\nagentic sub-agent · skill_write"]
        D_REFINE["6. Refine\nalias-overlap · absorb-judge · EntityAbsorption"]
        D_REL["7. Relations\ncanonicalise edge vocabulary"]
        D_ALWAYS["8. always_on\nrank feedback entities · token budget\npinned context every turn"]
        D_RULES["9. Rule proposals\nshorter pinned rules · a person decides"]
    end

    AGENT_WRITE --> MW
    MW --> MD_ENTITIES
    MD_ENTITIES --> UPSERT
    UPSERT --> LANCE
    UPSERT --> FTS

    MD_ENTITIES --> LANCE
    MD_FRAGS --> LANCE
    SESSIONS --> FTS
    INGESTED --> LIBRARY
    LIBRARY --> D_DOCS

    LANCE --> VEC
    FTS --> LEX

    QANALYSIS --> VEC
    QANALYSIS --> LEX
    VEC --> RRF
    LEX --> RRF
    RRF --> ERERANK
    ERERANK --> CE
    CE --> SECTION

    SESSIONS --> D_EXTRACT
    D_EXTRACT -->|"memory_writer CAS"| MD_ENTITIES
    D_EXTRACT --> D_DERIVED
    D_DERIVED --> D_SESSSUM
    D_SESSSUM --> D_DOCS
    D_DOCS --> D_SKILL
    D_SKILL --> D_REFINE
    D_REFINE -->|"absorb"| ARCHIVE
    D_REFINE --> D_REL
    D_REL --> D_ALWAYS --> D_RULES

    style STORAGE fill:#1a1a2e,color:#e0e0e0
    style INDICES fill:#162032,color:#e0e0e0
    style SEARCH fill:#16213e,color:#e0e0e0
    style WRITE fill:#0f3460,color:#e0e0e0
    style DREAM fill:#1a2a1a,color:#e0e0e0
```

---

## 4. How it works

### Storage workspace layout

Everything lives under a single workspace directory (default `<durin home>/workspace`, where the durin home is `$DURIN_HOME` or `~/.durin`):

```
<workspace>/
├── sessions/               raw session transcripts (.jsonl per session)
├── ingested/<id>/          verbatim original, its markdown rendering, ingest metadata
├── memory/
│   ├── entities/<type>/    typed entity pages (one .md per entity)
│   ├── episodic/           atomic observations
│   ├── stable/             durable notes and stable facts
│   ├── corpus/             legacy ingested chunks (read-only class; ingest writes references)
│   ├── references/         ingested Library documents (+ .chunks.jsonl / .outline.json)
│   ├── session_summary/    one .md per session (first-class indexed class)
│   ├── pending/            intake buffer — never indexed
│   └── archive/            absorbed or retired entries (not searched by default)
└── .durin/index/
    ├── lance/              LanceDB vector table (memory_entries)
    ├── fts.sqlite          FTS5 lexical index
    └── meta.json           IndexMeta (schema_version, embedding model)
```

The `pending` class is an intake buffer; the indexer and walker skip it entirely.
`archive/` is excluded from all default search paths and is only visited when
`include_archive=True` is explicitly passed.

### Indexing

The vector index (`VectorIndex`, backed by LanceDB) holds one row per memory
artifact with fields: `id`, `class_name`, `summary`, `headline`, `vector`
(384-dim or 1024-dim E5 embeddings), `valid_from`, `entities`, `path`,
`body_length`. All record types — entity pages, fragment entries, session
summaries, and skills — share this table. L2 distance is used for search;
E5 models produce normalized vectors so L2 and cosine are equivalent.

The lexical index (`FTSIndex`, backed by FTS5 in SQLite) contains two virtual
tables:
- `memory_fts` — porter + unicode61 tokenizer with diacritic removal; handles
  Latin, Cyrillic, Arabic, and other whitespace-separated scripts.
- `memory_fts_trigram` — trigram tokenizer; handles CJK and substring queries.

Session turns are indexed one row per turn (uri `sessions/<key>.md#turn-N`),
so BM25 scores are not diluted by transcript length. Sessions are never
vector-indexed; `session_summary/` entries cover the semantic layer.

`memory_fts` uses Porter stemming. The index records its schema version
(`CURRENT_SCHEMA_VERSION` in `durin/memory/index_meta.py`); a mismatch triggers an
automatic rebuild on startup.

### Search pipeline

1. **Query analysis** (`query_router.py`): NFC-normalize, count CJK characters,
   extract entity refs, detect identifier tokens (URLs, emails, UUIDs, file paths).
   Route: CJK ≥ 3 chars and all tokens ≥ 3 chars → TRIGRAM; CJK present with short
   tokens → LIKE_SUBSTRING fallback; otherwise → UNICODE61.

2. **Parallel retrieval**: vector search embeds the query with the `query: ` E5
   prefix and fetches the top-50 nearest rows by L2. Lexical search runs the routed
   FTS5 query against the appropriate table and also returns up to 50 hits.

3. **RRF fusion** (`rrf_fusion.py`): merge by reciprocal rank with weights
   `w_vector = 1.0`, `w_lexical = 0.7` (boosted to 2.5 when `keywords` are
   supplied), `w_grep = 0.3`. A session-type prior multiplies raw session turn
   scores by 0.85 so curated entries lead at comparable evidence.

4. **Entity-aware rerank** (`entity_ranker.py`): boost fused hits whose `entities`
   field overlaps with entity refs extracted from the query.

5. **Cross-encoder rerank** (opt-in, `cross_encoder.py`): a ~100M-param
   sentence-transformer model (`BAAI/bge-reranker-base` by default) rescores the
   top-50 and blends its score into their order; it drops nothing — the downstream
   sectioning, per-source cap and `limit` do the trimming. Disabled by default
   because the model download must not happen implicitly in CI environments; the
   onboarding wizard offers it as an opt-in, pre-selected off.

6. **Sectioning** (`sectioned_output.py`): group results into SKILL (matching
   procedures), CANONICAL (entity pages), FRAGMENT (episodic + stable), SESSION
   (session turns + summaries) and INGESTED (corpus and reference chunks). A
   per-source cap (default 3) prevents a single long ingested document from
   monopolizing the top-K.

### Write pipeline

Agent and user writes both go through `memory_writer.write_entity`:

1. Read the entity page at HEAD via dulwich plumbing (no working-tree checkout).
2. Apply `FieldPatch` objects in precedence order: `user` > `dream` > `agent`.
   A field authored by the user is never overwritten by a dream pass.
3. Build and commit via `refs.set_if_equals` (compare-and-swap). Retry up to 30
   times on conflict; an in-process `RLock` serializes same-repo writes to reduce
   contention.
4. Fast-forward the working tree so file-based readers (Obsidian, the webui) see
   the latest content.
5. The working-tree fast-forward is picked up by the file watcher, which
   incrementally reindexes the changed page (FTS via `reindex_one_file`,
   vector re-embed). With `memory.file_watcher.enabled = false`, a written
   page becomes searchable at the next health-check repair tick instead.

The `pending` class bypasses this path; it is a raw buffer that the indexer skips.

### Dream cold-path

The `memory_dream` cron (default `0 3 * * *`) runs a sequence of consolidation
passes; the core ones are listed below. Reactive triggers (session compaction,
session close) run only the extract pass, throttled by `ReactiveDreamGate`.

1. **Extract** (`dream_passes.run_extract_pass`): iterate sessions ordered by name.
   For each session with turns beyond the stored `extract_cursor`, render the
   user and assistant text of those turns (tool output is not read), cut it at
   message boundaries into pieces that each fit one stage prompt and, per piece, scan
   tool calls for `memory_upsert_entity` references (Stage 1), call an LLM to extract
   typed attributes, and write via `memory_writer`. Optionally (Stage 2,
   `discover_enabled`), discover entirely new entities from conversation mentions.
   Advance the cursor after each piece the model answered for; a failed model call
   leaves it before that piece.

2. **derived_from** (`dream_passes.run_derived_from_pass`): link entities to the
   ingested documents they were distilled from, for sessions where the write-time
   link is absent. Catch-and-repair pass; skips sessions with no ingested references.

3. **Skill-extract** (`dream_passes.run_skill_extract_pass`): an agentic sub-agent
   (spins `AgentRunner`) works from the logged skill gaps seen on more than one
   occasion, then calls `skill_write` to author skills. It makes no model call
   when no gap is over that bar or its whole request matches the last
   completed run's.

4. **Refine** (`dream_passes.run_refine_pass` → `refine_dream.run_refine`): find
   entity pairs sharing aliases via `AliasIndex`, skip cross-type / tombstoned /
   user-managed / quarantined pairs, judge survivors via `absorb_judge.judge_pair`
   (LLM returning same / different / related / unclear + confidence, plus a
   proposed resolution), merge on `same + confidence ≥ threshold` into the
   proposed survivor, and apply confident non-merge resolutions (alias ownership,
   the edge between related entities, clearer keys) via
   `pair_resolution.apply_resolution`. ON by default
   (`memory.dream.auto_absorb.enabled = true`); a bad merge is recoverable via
   `git revert` of the absorb commit. Manual `durin memory absorb` is always available.

5. **always_on** (`always_on_dream.run_always_on_pass`): gather stance, practice, and
   feedback entity pages (those seeded from an ingested document are not candidates),
   order them — user-written first, then the rules already pinned, then the rest, most
   recently updated first inside each group; a model judge that drops contradictions
   only when the caller supplies a model call, which the nightly run does not — skip any
   page above the per-rule ceiling, fit the order within `always_on_token_budget` tokens,
   and flip `always_on` flags. A pinned rule keeps its place: a page the dream edited
   fills free budget and never pushes a standing rule out. A person's own pins and unpins
   (dashboard, or the agent on request) are counted first and never changed by the pass,
   and a merge carries the pin to the surviving page.
   Only the flag changes; no entities are ever deleted by this pass. The principal
   resolver injects always_on entities into the pinned context on every agent turn.
   Right after it, the **rule proposals** pass (`rule_proposals.run_rule_proposals_pass`)
   asks a model once per version of each pinned rule for a shorter text that keeps every
   instruction, and lists it in Pending; the rule changes only when a person accepts.

The daily cron runs more passes than the core five above: a
**session-summary** pass after derived_from (a summary for every conversation
idle past `session_summary_idle_hours` without compacting or `/new`), three
**document passes** (distill outlines, seed entities, curate the topic map),
a **relation-hygiene** pass after refine, plus a workflow-improve pass and
skill curation. The **manual** `durin memory dream` runs only the core five.
See [05_dream_cold_path.md](05_dream_cold_path.md) for every pass in order.

---

## 5. Key types and entry points

| Symbol | File | Role |
|---|---|---|
| `EntityPage` | `durin/memory/entity_page.py` | Parsed representation of `memory/entities/<type>/<slug>.md`. Frontmatter: `type`, `name`, `aliases`, `attributes`, `relations`, `derived_from`, `author`, `created_at`, `updated_at`. Lenient on read; strict validation on `save()`. |
| `MemoryEntry` | `durin/memory/schema.py` | Pydantic model for fragment entries (`episodic`, `stable`, `corpus`, `session_summary`, plus the `pending` intake buffer). Fields: `id`, `headline`, `summary`, `source_refs`, `related`, `entities`, `author`, `valid_from`, `body`. Validates entity refs as strict `<type>:<value>`. |
| `VectorIndex` | `durin/memory/vector_index.py` | LanceDB wrapper at `<workspace>/.durin/index/lance/`. Table `memory_entries`. Incremental `upsert` and full `rebuild_from_workspace`. L2 distance search. |
| `FTSIndex` | `durin/memory/fts_index.py` | SQLite FTS5 at `<workspace>/.durin/index/fts.sqlite`. Two virtual tables (`memory_fts` porter-unicode61, `memory_fts_trigram`) plus `fts_meta` bookkeeping. |
| `FastembedProvider` | `durin/memory/embedding.py` | ONNX embedding provider. Default `intfloat/multilingual-e5-small` (384-dim, 100+ languages). Lazy load; applies `passage:` / `query:` E5 prefix automatically. |
| `AliasIndex` | `durin/memory/aliases_index.py` | In-memory map `{alias_string → [entity_ref, …]}`, one shared instance per workspace per process (`durin/memory/aliases_cache.py`). The gateway rebuilds it from `memory/entities/` and the entry classes on a background thread at startup and after each dream worker exits; readers keep the previous map until the new one swaps in, and writes made during the walk are replayed onto it. No disk persistence. `RLock` for thread-safe reads and mutations. |
| `RoutingDecision` | `durin/memory/query_router.py` | Output of `decide_lexical_route`: `normalized_query`, `route` (UNICODE61 / TRIGRAM / LIKE_SUBSTRING), `cjk_chars`, `keywords`, `auto_keywords`. Pure deterministic function. |
| `EntityAbsorption` | `durin/memory/absorption.py` | Detects merge candidates (shared aliases) and absorbs: canonical receives merged content, loser moved to `memory/archive/entities/<type>/<slug>.md` with `archived_into` frontmatter. |
| `memory_writer.write_entity` | `durin/memory/memory_writer.py` | Single entity write path: read at HEAD → apply `FieldPatch` objects by precedence → dulwich plumbing commit → CAS via `refs.set_if_equals` → retry on conflict → fast-forward working tree. |
| `IndexMeta` | `durin/memory/index_meta.py` | Frozen dataclass persisted at `<workspace>/.durin/index/meta.json`. Tracks `schema_version`, `embedding_model_id`, `last_full_rebuild`, `previous_models`. Schema mismatch triggers auto-rebuild. |
| `SectionedHit` | `durin/memory/sectioned_output.py` | Result wrapper carrying `uri`, `type`, `path`, `score`, `ts`, `snippet`, `summary`, `entities`. Grouped into SKILL / CANONICAL / FRAGMENT / SESSION / INGESTED sections by the renderer. |
| `run_extract_for_session` | `durin/memory/extract_runner.py` | Per-session extract orchestrator: loads session JSONL, reads `extract_cursor` from the session's `<key>.meta.json` sidecar, processes new turns, calls `extract_entity` + `discover_entities`, advances cursor. |
| `ReactiveDreamGate` | `durin/memory/dream_passes.py` | In-process lock + throttle for reactive extract triggers. `try_begin` is non-blocking; returns skip reason (`"locked"` / `"throttled"`) or empty string when the caller may proceed. |

For deeper coverage of individual subsystems, see the sibling docs:

- [01_data_and_entities.md](01_data_and_entities.md) — workspace layout, entity page format, fragment classes, provenance, archiving
- [02_indexing.md](02_indexing.md) — LanceDB table schema, FTS5 tables, incremental vs. full rebuild, schema version lifecycle
- [03_search_pipeline.md](03_search_pipeline.md) — query analysis, RRF weights, entity-aware rerank, cross-encoder, sectioning
- [04_agent_tools.md](04_agent_tools.md) — `memory_search`, `memory_upsert_entity`, `memory_ingest`, `memory_drill`, `memory_forget`
- [05_dream_cold_path.md](05_dream_cold_path.md) — the dream passes in depth, cursor mechanics, absorb-judge, always_on
- [06_prompts_and_instructions.md](06_prompts_and_instructions.md) — LLM-facing tool descriptions, result markers, identity context injection
- [07_telemetry_and_observability.md](07_telemetry_and_observability.md) — telemetry events, health check, webui dashboards
- [design_rationale.md](design_rationale.md) — decisions not taken and why

---

## 6. Configuration and surfaces

### Core config keys (`memory.*` in `durin/config/schema.py`)

| Key | Default | Effect |
|---|---|---|
| `memory.enabled` | `true` | Gates vector retrieval. When false, memory tools still work via grep-level recall but no embedding model is loaded. |
| `memory.owner` | `null` | Workspace owner entity ref (e.g. `person:marcelo`). Resolves the principal for pinned context; falls back to `person:anonymous`. |
| `memory.index_skills` | `true` | Includes `skills/<name>/SKILL.md` in the FTS and vector walk as the `skill` memory class. |
| `memory.embedding.model` | `intfloat/multilingual-e5-small` | E5 embedding model. Changing the model triggers a full vector rebuild on next startup. |
| `memory.embedding.provider` | `fastembed` | Embedding backend (currently only `fastembed`; future HTTP providers planned). |
| `memory.search.cross_encoder.enabled` | `false` | Enable the cross-encoder rerank step (downloads ~100 MB model on first use). |
| `memory.search.cross_encoder.model` | `BAAI/bge-reranker-base` | Sentence-transformer model for reranking. |
| `memory.search.sectioning.max_per_source` | `3` | Maximum ingested-document hits (corpus and reference chunks) per source document in the sectioned output. |
| `memory.search.warm_excerpt_chars` | `600` | Per-hit summary cut at `level=warm`, in characters, applied to every result class. |
| `memory.search.warm_max_chars` | `8000` | Per-response rendering budget at `level=warm`, in characters. Hits past it render as one-line headline pointers instead of full blocks. |
| `memory.library.awareness_max_docs` | `20` | Documents listed one per line in the always-on Library catalog; 0 keeps only the header, the count and the `Covers:` subject map. |
| `memory.library.awareness_abstracts` | `false` | Append each listed document's distilled abstract to its catalog line. |
| `memory.prefetch.enabled` | `true` | Run one warm `memory_search` with the user message before the model sees it and fence the hits into that turn's copy of the message. |
| `memory.prefetch.limit` | `3` | Hits requested from that search (warm level: headline + summary each). |
| `memory.prefetch.max_chars` | `2500` | Budget the search tool renders the recalled hits within, in characters; a hit past it becomes a pointer line instead of a full block. The loop's own cut afterwards is a safety net only. |
| `memory.prefetch.min_query_chars` | `40` | Messages shorter than this are not searched. |
| `memory.prefetch.timeout_s` | `5.0` | Seconds the search may take before the turn proceeds without it. |
| `memory.prefetch.backoff_s` | `60.0` | After a timeout or error, skip the prefetch for this many seconds; 0 disables the backoff. |
| `memory.eager_surface.freeze` | `true` | Keeps the pinned block and the hot layer byte-identical for the life of a session; a fresh render happens at session boundaries (`/new`, compaction) and after `refresh_after_min` |
| `memory.eager_surface.refresh_after_min` | `0` | Minutes after which a frozen surface is re-rendered at the next build; `0` keeps it until a session boundary |
| `memory.continuity.enabled` | `true` | Show the previous session's summary at the start of a fresh session on the listed channels. |
| `memory.continuity.channels` | `["websocket", "cli"]` | Channels whose sessions belong to one person; a fresh session there inherits the newest other session's summary. |
| `memory.continuity.max_chars` | `2000` | Tail of the previous summary shown, in characters. |
| `memory.continuity.max_turns` | `3` | Turns of the fresh session that carry the previous summary before it drops out. |
| `memory.artifact_recall.enabled` | `true` | Lead `read_file` results with memory notes about the file, and a reference drill with the entities distilled from it. |
| `memory.artifact_recall.max_notes` | `3` | Notes added to one `read_file` result. |
| `memory.file_watcher.enabled` | `true` | Reactive re-indexing when `.md` files under `memory/` are modified outside the agent (vim, git merge). |
| `memory.health_check.enabled` | `true` | Periodic consistency probe between the markdown source and the derived indices. |
| `memory.health_check.interval_seconds` | `900` | How often the health check probe runs. |
| `memory.dream.enabled` | `true` | Master switch for cron and reactive dream triggers. Manual `durin memory dream` always works. |
| `memory.dream.cron` | `0 3 * * *` | Schedule for the daily dream consolidation run. |
| `memory.dream.post_compaction` | `true` | Run extract pass after a session is compacted. |
| `memory.dream.on_session_close` | `true` | Run extract pass when a session closes. |
| `memory.dream.session_summaries_enabled` | `true` | Nightly pass that summarizes conversations that went idle without compacting or `/new`, so every conversation leaves a searchable record. |
| `memory.dream.session_summary_idle_hours` | `6` | Hours a conversation must have been idle before the nightly pass summarizes it; a live session is left to the compactor. |
| `memory.dream.discover_enabled` | `true` | Enable Stage 2 mention-based entity discovery in the extract pass. |
| `memory.dream.skill_signals_enabled` | `true` | Detect skill corrections and gaps in session turns during extract (feeds daily curation). |
| `memory.dream.skill_gap_min_occasions` | `2` | Occasions a logged skill gap must be seen on before skill-extract may author from it. |
| `memory.dream.min_seconds_between_runs` | `300` | Throttle window for reactive triggers; 0 disables. |
| `memory.dream.max_seconds_per_run` | `3600` | Wall-clock cap in seconds for each of the extract, refine and skill-review passes; a pass yields at the cap and resumes on the next run; 0 = unbounded. |
| `memory.dream.always_on_token_budget` | `1500` | Token ceiling for always-on pinned guidance; 0 disables the pin. |
| `memory.dream.rule_proposals_enabled` | `true` | Propose a shorter version of each pinned rule nightly, for a person to accept or reject in Pending. |
| `memory.dream.auto_absorb.enabled` | `true` | ON by default; the refine pass auto-merges judged duplicates (recoverable via git revert + tombstone). Use `durin memory absorb-suggest` and `durin memory absorb` for manual control. |
| `memory.dream.auto_absorb.confidence_threshold` | `95` | LLM judge confidence floor (0–100) for auto-merge. |
| `memory.dream.auto_absorb.semantic_distance_threshold` | `0.30` | L2² distance below which an embedding-near entity becomes a dedup candidate (refine + discovery); the judge decides the merge, so a looser value trades judge calls for better duplicate recall. |

### Principal resolution

The principal is resolved from `memory.owner`; when it is unset the workspace
resolves to `person:anonymous`.

### CLI surfaces

```
durin memory dream                  run the dream consolidation manually
durin memory reindex                rebuild all indices from markdown
durin memory absorb-suggest         show alias-overlap candidates for manual review
durin memory absorb <canonical> <absorbed>   manually merge two entity pages (the first survives)
durin memory rename <ref> <slug>    give an entity a clearer key; redirects every reference
durin memory rereview               re-judge Inbox pairs and kept-separate pairs with resolutions
durin memory history <entity-ref>   show git history for an entity page
durin memory revert <sha>           revert an entity write via git revert
durin memory stats                  aggregate memory telemetry and on-disk entry counts
durin memory expand <entity-ref>    drill down: sources, related entities, archived absorptions
durin memory forget <uri>           archive one entry and drop its index rows
```

### Agent tools

The agent accesses memory through a small set of write and retrieval tools
plus a few read-only inspection tools (see [04_agent_tools.md](04_agent_tools.md) for signatures):

- `memory_search` — query the search pipeline
- `memory_upsert_entity` — create or update an entity page
- `memory_ingest` — ingest a document (kept whole as a reference)
- `memory_drill` — fetch the full body of a specific memory entry
- `memory_forget` — archive an entry and drop its index rows
- `memory_read_entity` / `memory_entity_lineage` / `memory_source_session` —
  inspect an entity's full page, git history, and source conversation turns

Raw fragments come from `/remember` and from the session summaries the
compactor, `/new` and the nightly idle pass write, not from the agent.

---

## 7. Curated rationale

**Markdown as source of truth.** Indices are fast, but markdown files are durable. A
corrupted LanceDB table is rebuilt with `durin memory reindex`. A file edited with vim
is picked up by the file watcher. This also makes the memory store portable — it is just
a directory of text files that any tool can read.

**No LLM in hot-path search.** Retrieval latency must be predictable regardless of
external API availability or cost. The cross-encoder reranker (a local ONNX model) is the
closest thing to inference in the search pipeline, and even it is optional. LLMs appear
only in the cold path (dream consolidation, ingestion) where latency is not per-user-turn.

**No temporal decay.** No score decays with age. Every hit carries a
`valid_from` field; the agent reasons about which information is current given
the question's intent. Pre-filtering by age without knowing the question's
temporal context gives incorrect results on factual, atemporal queries. The one
recency signal is the entity-aware rerank: entries tagged with an entity the
query names rank newest-first in that entity's match list.

**A sequence of passes, not one monolithic consolidation.** Each dream pass has a bounded,
independent scope. Extract is idempotent (per-session cursors). Derived_from is a
catch-and-repair pass that runs after extract. Skill-extract runs as an agentic sub-agent
(spins its own runner), and refine escalates unsettled pairs to a bounded investigating
sub-agent. Refine merges by default, only on a judge verdict above the confidence
threshold, and a merge is recoverable from git. Always_on only flips flags.
This separation means a failure in one pass does not abort the others, and each pass can
be triggered independently or inspected in isolation.

**Per-field authorship precedence.** Each attribute records who set it (`user`,
`dream` or `agent`). A patch replaces a value only when its author ranks at least as
high (`user` > `dream` > `agent`; at equal rank the newer wins), so a dream pass does not
overwrite a value whose provenance names the user. A field with no recorded provenance is replaced.
This prevents dream consolidation from silently overriding corrections the user made
by hand.
