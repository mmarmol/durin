---
title: "Memory: Agent Tools"
---

# Memory: Agent Tools

## Purpose

This document specifies the tool API surface that the agent LLM sees for memory
operations. The write and retrieval tools are live: `memory_search`,
`memory_upsert_entity`, `memory_ingest`, `memory_drill`, and `memory_forget`.
The **read-only inspection tools** — `memory_read_entity`,
`memory_entity_lineage`, and `memory_source_session` — are registered in the
same auto-discovery path and available to the main agent as well as to the
Dream Tier 2 sub-agent. One more inspection tool, `memory_source_document`, is
registered only for the Tier 2 sub-agent (see below).

These are the **only** memory-related tools the agent can invoke. Everything
beyond this boundary — index internals, RRF coefficients, cross-encoder weights,
LanceDB schema — is invisible to the LLM.

`memory_search` is not only invoked by the model: the agent loop runs the same
tool once per user turn with the message itself as the query and fences the hits
into the wire copy of that message, so a turn reaches memory whether or not the
model thinks to ask (the prefetch — see `06_prompts_and_instructions.md` §5.7).
The tool below is unchanged by this and remains the surface for follow-ups,
for a rephrasing the message alone would not produce, and for the compound
questions that need two or three queries.

---

## Mental model

**Read tool + write tools + delete tool + inspection tools.** `memory_search` is
the primary read surface. The two write tools split by target:
`memory_upsert_entity` for facts about a *thing* (a person, company, product,
topic, place), `memory_ingest` for whole documents. `memory_drill` fetches a
full body by URI when the search result was truncated. `memory_forget` archives
an entry **or an ingested document** (a `reference:<slug>`) and drops its index
rows — the only correct in-band deletion path. The
three inspection tools (`memory_read_entity`, `memory_entity_lineage`,
`memory_source_session`) are general read-only capabilities for examining entity
pages and their provenance; they never modify state.

**Routing is internal.** The agent passes a plain `query` string to
`memory_search`; the tool routes internally through vector + lexical search,
RRF fusion, entity-aware rerank, and optional cross-encoder rerank (see
`03_search_pipeline.md`). The agent never chooses a search strategy.

**Write path is immediate.** Both write tools are synchronous: `memory_upsert_entity`
calls `write_entity` with a CAS commit before returning; `memory_ingest` stores
the verbatim file, writes a reference entry, and indexes it in the same call.
The agent does not need to wait for a Dream pass to make its writes searchable.

---

## Diagram

```mermaid
flowchart TD
    LLM([Agent LLM])

    LLM -->|memory_search| MS[MemorySearchTool\ndurin/agent/tools/memory_search.py]
    LLM -->|memory_upsert_entity| MUE[MemoryUpsertEntityTool\ndurin/agent/tools/memory_upsert_entity.py]
    LLM -->|memory_ingest| MI[MemoryIngestTool\ndurin/agent/tools/memory_ingest.py]
    LLM -->|memory_drill| MD[MemoryDrillTool\ndurin/agent/tools/memory_drill.py]
    LLM -->|memory_forget| MF[MemoryForgetTool\ndurin/agent/tools/memory_forget.py]
    LLM -->|memory_read_entity| MRE[MemoryReadEntityTool\ndurin/agent/tools/memory_lineage_tools.py]
    LLM -->|memory_entity_lineage| MEL[MemoryEntityLineageTool\ndurin/agent/tools/memory_lineage_tools.py]
    LLM -->|memory_source_session| MSS[MemorySourceSessionTool\ndurin/agent/tools/memory_lineage_tools.py]

    MS -->|run_search_pipeline| SP[Search pipeline\nvector + lexical + RRF\n+ entity-aware + cross-encoder]
    SP -->|SectionedHit list| SR[render_sectioned\nsectioned_output.py]
    SR -->|sectioned_rendered string| LLM

    MUE -->|FieldPatches + CAS| WE[write_entity\nmemory_writer.py]
    WE -->|git commit| ENT["memory/entities/\n<type>/<slug>.md"]

    MI -->|ingest_artifact| IA["ingested/<id>/source.*\n+ meta.json"]
    MI -->|ingest_reference\n+ FTS + vector chunks| REF["memory/references/<slug>.md\n+ VectorIndex chunks"]

    MD -->|drill helper| DR[durin/memory/drill.py]
    DR -->|file read| BODY[full markdown body]

    MF -->|forget_entry| FE[durin/memory/forget.py]
    MF -->|reference:slug\nforget_reference| FE
    FE -->|move + index drop| ARC["memory/archive/<class-or-references>/<id>.md"]

    MRE -->|EntityPage.to_markdown| ENT
    MEL -->|dulwich git walker| ENT
    MSS -->|load_session + provenance refs| SESS["sessions/*.jsonl"]
```

---

## How it works

### Tool registration

`ToolLoader` (`durin/agent/tools/loader.py`) scans the `durin.agent.tools`
package at startup. For each discovered `Tool` subclass it first checks that
the registry's scope is in the tool's `_scopes`, then calls
`tool_cls.enabled(ctx)` before calling `create(ctx)`. No memory tool overrides
`enabled`, so scope alone decides the surface: `memory_forget` loads for the
main agent only, `memory_source_document` for no auto-discovered surface (the
Dream Tier 2 judge builds it itself), and the others for the main agent and
for subagent / workflow-node registries.

### `memory_search`

**File:** `durin/agent/tools/memory_search.py`

The tool accepts `query` (required) plus optional `scope`, `level`, `keywords`,
`limit`, and `kinds`. It delegates the full pipeline to
`run_search_pipeline` (`durin/memory/search_pipeline.py`), which handles query
routing, vector + lexical retrieval over the same query, RRF fusion,
entity-aware rerank, and optional cross-encoder rerank.

The result is rendered by `render_sectioned` (`durin/memory/sectioned_output.py`)
into the `sectioned_rendered` string the LLM consumes. Raw result dicts are
omitted from the agent-path response (`include_raw_results=False` in `create()`)
to avoid doubling the token cost.

`scope='archive'` takes a separate code path: an on-demand substring walk of
`memory/archive/` with no vector or FTS involvement — a recovery surface only.

A context-dedup step (`durin/memory/context_dedup.py`) collapses hits whose
content is already present in the turn's prompt — contained in a hot-layer
block, one of the always-on guidance pages the pinned block renders whole, or a
hit the turn's automatic prefetch already fenced into the user message — into
pointer lines, preventing redundant injection. The principal's own page is
rendered with its body capped, so its hits are judged by containment and
normally pass. This is enabled on the agent path, disabled for subagents (which
have neither block in their prompt).

What "the turn's prompt" means is the frozen eager surface when the session has
one (see §5.5 in `06_prompts_and_instructions.md`): the agent loop binds that
snapshot for the turn in a ContextVar, and the dedup judges containment against
its hot-layer text and its pinned refs instead of reading the workspace. Reading
disk would collapse a page written after the freeze — present in the live hot
layer, absent from the text the model was actually shown — into a pointer to
content it never received. The ContextVar is task-scoped and released when the
turn ends, so concurrent sessions never see each other's surface; unbound (a
session that renders live, an ad-hoc caller) the dedup reads the workspace as
before.

A warm rendering is bounded per hit and per response. Each hit's summary is cut
to `memory.search.warm_excerpt_chars` characters (default 600); for a
canonical entity page that bound covers the name line, attributes line and
body TOGETHER — the name line always renders whole, attributes are cut first
(at a whole-attribute boundary) and the body gets whatever budget is left,
which for a page with many attributes can be nothing. The
completeness qualifier on its marker (`preview N/M` vs `complete`) reports how
much of the full content that is. A second budget,
`memory.search.warm_max_chars` characters (default 8000), governs which blocks
render in full: once a hit's full block would cross it, that hit and every hit
after it — in this section and any section still to come, a one-way ratchet
rather than a per-hit re-check — render as a one-line headline pointer instead
(`- <headline> (<uri>; drill for the body)`), grouped under their own section
like a full block would be. The one exception is the very first block of the
whole rendering (the highest-ranked hit overall): it always renders whole even
when it alone exceeds the budget, so a rendering never comes back with zero
content — the ratchet only starts from the second block on. Section headers
and pointer lines sit outside this budget — they always print — so it bounds
the full blocks, not a hard ceiling on the total rendered size. `level=cold`
means full bodies for every class. Exception: raw session turns keep their
indexed excerpt at either level; their backing file (`sessions/<key>.md`) is a
transcript, not the frontmatter+body shape the disk read expects, so
`_enrich_body` cannot fill `body` and the warm summary is kept instead of
falling through to the short snippet.

Callers that construct `MemorySearchTool` directly, without an `app_config`
(the webui / `graph_api.search_memory_api`, `tier2_judge`), still get the
operator's configured budget: it is read via a fresh `load_config()` call
rather than the constructor's `app_config`, falling back to the schema
defaults on any load failure.

**Parameters:**

| Param | Default | Description |
|---|---|---|
| `query` | required | What to look for, in the caller's own words — a phrase, a question or a name. Double-quoted text inside `query` is a required phrase (must appear adjacent, in order); words outside quotes are ranked by bm25, not required. |
| `scope` | `all` | `all` = dreamed + undreamed, **excluding ingested documents**; `dreamed` = the distilled memory (entries, entity pages, skills); `undreamed` = raw session turns and their session summaries; `library` = ingested reference documents (the Library — kept out of default recall); `archive` = on-demand recovery walk. Together with `kinds`, builds the `ScopePredicate` (`durin/memory/scope.py`) the tool passes to `run_search_pipeline` — the population is filtered inside the vector and FTS indexes, before their top-k cut, not by the tool afterward. |
| `level` | `warm` | `warm` = headline + a bounded summary excerpt (for an entity page: name whole, attributes and body sharing the same bound, attributes cut first); `cold` = full body (high token cost). Exception: raw session turns keep their indexed excerpt at either level; their backing file is a transcript. |
| `keywords` | — | Terms that must appear for a lexical match (e.g. a name or an identifier); every token is required (AND) inside that leg, and a quoted group inside `keywords` is one required phrase. A result found only by meaning (the vector leg) can still appear without them. |
| `limit` | 10 | Final result count. Clamped to [1, 50] defensively even with schema bounds declared. |
| `kinds` | `all` | `all` = everything; `skill` = skill procedures only; `fact` = everything except skills. Folded into the same `ScopePredicate` as `scope`, so the indexes apply it before the top-k cut rather than the tool dropping hits afterward. |

**Return shape** (agent path, `include_raw_results=False`):

```json
{
  "total": 5,
  "strategy": "hybrid",
  "ranking": "entity_aware",
  "sectioned_rendered": "## Canonical\n\n<section intro>\n\n=== CANONICAL: memory/entity_page/person:example (canonical entity page, complete) ===\n..."
}
```

`strategy` is derived from what the pipeline actually used (`hybrid` / `vector`
/ `lexical` / `grep`, or `archive` for `scope="archive"`). `ranking` is
`entity_aware` when the query contained recognisable entity references,
`default` otherwise. `already_in_context` lists the uris the in-context dedup
collapsed; those hits print as pointer lines in a trailing section of
`sectioned_rendered`. `recovered_from` and `recovery_duration_ms` appear only
when the pipeline recovered from a source failure; they are absent on clean
runs. Invalid input returns `{"error": …}` (empty `query`, or an unknown
`scope` / `level` / `kinds` value). `kinds` is ignored under
`scope="library"`, `"undreamed"` and `"archive"`.

**Following a `SESSION` hit.** A `SESSION` block names a summary *file stem*,
not a session key — the stem is the key with every character other than
letters, digits, `_` and `-` replaced by `_`, so `websocket_<id>` is the session `websocket:<id>`. The follow-up is
`session_search(session_key=…)` (`durin/agent/tools/session_search.py`), which
searches another conversation's own transcript read-only; it is not a memory
tool, so it does not appear in this document's tool list. A stem ending in
`_closed_<timestamp>` is a closed conversation's summary rather than a live
session, and is read through `memory_search` / `memory_drill` instead.

### `memory_upsert_entity`

**File:** `durin/agent/tools/memory_upsert_entity.py`

The primary write tool. The agent provides `ref` (`<type>:<slug>`), optional
`name`, `aliases`, `relations`, `derived_from`, and `body` prose. The tool
assembles `FieldPatch` objects for each field, clears any prior delete tombstone
for the ref, then calls `write_entity` under `author_scope("agent_created")`.

`write_entity` reads the current page at HEAD, applies patches with author
precedence (`user > dream > agent`), and commits via dulwich plumbing with a
CAS (`refs.set_if_equals`), retrying up to 30 times on contention.

Body is appended by default (`body_mode="append"`). A `body_mode="replace"`
takes effect only when the agent wins the body's author precedence; over a body
owned by a higher-ranked author it is applied as an append by the write path.

The call commits the page; it does not index it. The file watcher picks the
write up and refreshes the page's lexical and vector rows
(see [02_indexing.md](02_indexing.md)).

The agent deliberately has no `attributes` parameter — the Dream extract pass
reads the prose `body` and writes typed attributes. This keeps the write
interface simple and lets the LLM focus on facts rather than schema.

**Pinning on request.** `pinned` (optional boolean) records a person's wish to
have a `feedback` / `stance` / `practice` page in every prompt (`true`) or out
of it (`false`); omitted, the tool touches no pin. The choice is a person's,
so it is taken only in a conversation with one: the tool reads the session the
runtime bound to the turn and applies it only for a chat-bearing session kind
(`approval.is_interactive`) — a scheduled job, a workflow, a sub-agent or the
nightly pass gets `{"applied": false}` with the reason, and the page itself is
still written. An accepted choice goes through `pins.set_pin` with the turn as
its source and is owned by the person from then on (see the always_on pass in
[05_dream_cold_path.md](05_dream_cold_path.md)). The result says when it does
not fit the budget or the type cannot be pinned, and that a pin takes effect
from the next conversation, because the pinned block is rendered once per
session. A pin refused for the budget carries `pinned_by_person` — every rule
the person pinned, with its `ref`, `name` and `tokens` — and the reason tells
the agent to show that list and ask which one to take out: the person can only
choose from rules they are shown.

**Return:**

```json
{"ref": "company:mxhero", "committed": true}
```

With `pinned`:

```json
{"ref": "feedback:reply-language", "committed": true,
 "pin": {"applied": true, "pinned": true, "note": "takes effect from the next conversation",
         "tokens_used": 412, "budget": 1500}}
```

Refused for the budget:

```json
{"ref": "feedback:no-stack-details", "committed": true,
 "pin": {"applied": false,
         "reason": "it costs 133 tokens and the pages already pinned by a person take 1410 of the 1500 budget; show the user the pinned rules below, with what each costs, and ask which one to take out",
         "pinned_by_person": [{"ref": "feedback:reply-language", "name": "Reply language", "tokens": 236}]}}
```

`committed` is true when a commit was written and false when the call changed
nothing on an existing page. A write that cannot land returns
`{"error": "upsert failed: …"}`; a malformed `ref` returns its own error.
`retries` is recorded in telemetry (`memory.upsert_entity`) but not returned
to the agent.

### `memory_ingest`

**File:** `durin/agent/tools/memory_ingest.py`

Ingests a local document into memory as a reference. Supported document formats
(PDF, Office, EPUB, HTML, CSV, JSON, XML, ipynb) are converted to markdown at
ingest via `durin/memory/doc_convert.py`; markdown and plain text are stored
as-is. The storage model has three steps, all in a single call:

1. The verbatim original is copied to `ingested/<id>/source.<ext>` + `meta.json`
   (always; grep-able via `scope="library"`). For a converted document the
   markdown rendering is also written alongside as `ingested/<id>/source.md`.
2. The document (its markdown rendering) is written to
   `memory/references/<slug>.md` and FTS-indexed as one lexical unit via
   `reindex_one_file`.
3. The document is split into structure-aware chunks (heading-scoped, ~384
   tokens each — headroom under the E5 embedder's `max_seq` for the prepended
   breadcrumb) and each chunk is vector-indexed keyed `<ref>#<idx>` via
   `upsert_reference_chunk`, with its `Chapter › Section` breadcrumb prepended
   to the embedded passage.

Steps 2 and 3 are best-effort: a failure does not roll back the verbatim copy.
When the vector layer is off (`memory.enabled = false` or the embedding extra
is missing), steps 1 and 2 still run and the reference is FTS-indexed; only the
per-chunk vector indexing of step 3 is skipped.

**Scanned PDFs.** `convert_file_to_markdown` measures a PDF's per-page text
coverage (`durin/memory/pdf_coverage.py`) and classifies it as ordinary,
partially scanned, or fully scanned. The measurement is two-stage, so an
ordinary PDF does not pay for text it never reads: `page_char_counts`
(pypdfium2) counts non-whitespace glyphs per page — orders of magnitude
cheaper, and deliberately an under-estimate of the `len(text.strip())` the
threshold is calibrated against, so it can only err towards calling a page
empty. Counting glyphs rather than string length is what makes the two
comparable at all: the extractors disagree on line separators (`\r\n` vs
`\n`), which is enough to lift a sparsely stamped scanned page over the
threshold and lose both its note and its transcription.

That probe runs **first**, before markitdown, and what it finds decides what
else runs at all. A PDF it flags no page on is the majority case and stops
there, paying for nothing but the conversion. On any other PDF the accurate
`page_texts` (pdfplumber) re-classifies the document, and its verdict — never
the probe's — is what decides which pages are empty; the probe can miss one, on
a font pypdfium2 decodes and pdfplumber does not. That accurate text is also
what labels the gaps in the coverage note and what transcribed pages are merged
into. The one case that skips it is the over-budget decision below, which
returns no text at all.

Local OCR (`documents.ocr.enabled`) transcribes the empty pages inline, as part
of this same call, as long as there are at or under
`documents.ocr.inline_max_pages` (default 5) of them. The gateway is
long-lived, so it never loads the OCR engine itself: `transcribe_pages_detached`
(`durin/memory/ocr.py`) hands the page numbers to a short-lived subprocess
(`durin/memory/ocr_subproc.py`, run as `python -m durin.memory.ocr_subproc`,
argv `<pdf_path> <dpi> <page> [<page>...] [--lang <code>]`),
which renders and transcribes them and returns one JSON object over stdout —
per page, the text plus the engine's recognition-score aggregates and, when a
page comes back empty, a detection-only box count that tells blank paper
apart from print the engine cannot read. The parent rebuilds each page as a
`TranscribedPage` and logs a one-line score summary; the scores are for
diagnosis only, never an accept/reject gate, because the measured score bands
for wrong-but-plausible output overlap those of legitimate noisy scans.

The optional trailing `--lang` carries `documents.ocr.language` — a
recognition language beyond the engine's built-in pack. The parent resolves
it from config (the child stays config-free; everything it needs arrives on
argv) and appends it only when set. The engine then swaps just its
recognition model, keyed on the language in its per-process cache, and
resolves models under `<durin home>/models/ocr` — the same
`<durin home>/models/` convention the stt and tts engines cache under,
chosen over rapidocr's own site-packages default because a reinstall or
redeploy would delete models cached there. Whatever that root is missing is
downloaded from modelscope.cn on first use, inside the child, ahead of its
first page — so when the parent sees the language's recognition model absent
from the root, it extends the subprocess timeout by a named constant and
logs the one-time download (source and size); selecting the language in
config is the consent, the same pattern as the extras auto-install. The
engine's memory is released when that subprocess exits rather than
accumulating in the gateway across conversions. Only one of those children
runs at a time across the whole process: an engine costs roughly 1.4 GB
resident and most of the machine's cores for as long as it runs, so several
conversions arriving together — a message with several scanned attachments,
or two chats converting at once — would otherwise start that many engines
side by side. Callers wait for the slot rather than being refused, and it is
enforced here because the background lane's own cap (`MAX_CONCURRENT_OCR_JOBS`)
lives in the job registry and never sees this path. The background-job worker
(below) transcribes with the same engine in-process instead, because its own
process is already short-lived.

If every transcribed page still comes back blank — nothing OCR could read
either — `convert_file_to_markdown` raises `DocConvertError` rather than
returning a document with an empty body, and the message says which kind of
blank it was: pages whose det pass found no text regions at all are reported
as genuinely blank, while pages the detector saw print on that recognition
could not read are reported as unreadable. The unreadable variant blames
whatever actually read the pages. With no recognition language selected it
names a script outside the engine's built-in models as the usual cause (they
read Chinese, Japanese and Latin-script languages; Cyrillic or Greek instead
come back as confident-looking garbage, which no message can catch); with
`documents.ocr.language` set it names the selected language instead — its
model reading nothing means a different script, or pages that are genuinely
unreadable. The background worker's no-text failure message makes the same
split. `ingest_artifact`
converts either into `IngestError` the same way it does every other
conversion failure, so the tool reports it and writes no reference.

Over that budget the document is never converted or fully extracted — both
outputs would be thrown away unread — so the decision to go over is taken
before either runs. A document whose flagged pages could exceed the budget has
one batch of them, one more than the budget allows, confirmed accurately
(`page_texts_subset`); if they all confirm, that settles it, because confirmed
pages are a subset of the truly empty ones and a subset over the budget puts
the whole set over it. If they do not, the branch gives up on the shortcut and
falls through to the full accurate pass described above, which answers exactly
— a second confirmation batch would cost about a fifth of that pass (opening a
PDF is O(total pages) whatever gets read afterwards), so walking a long
document in batches is the slower way to a worse answer.
`NeedsOcrJobError` then carries the confirmed floor as `pages` (the worker widens it
to the exhaustive set itself — see [jobs](../jobs.md)) and the probe's flagged
count as `estimated_pages`, which is what sizes the job for the reader.

Catching that exception is where the deferral actually happens:
`ingest_artifact` copies the original immediately and enqueues a
[background job](../jobs.md) to transcribe it page by page instead,
returning that job's `job_id` alongside an empty `content`.

In that case the tool writes **no** reference: `content` is an empty
placeholder, and storing it would put an empty document in the Library and
hand the agent a ref that resolves to nothing. What it returns instead is
`job_id`, `pages_pending` (the estimate — the exact count is the worker's to
settle) and a `note` saying the document is not readable or searchable yet —
steps 2 and 3 above have not happened, and the response does not pretend
otherwise.

They happen when the transcription lands. The worker assembles
`ingested/<id>/source.md` and then calls `index_ingested_entry`
(`durin/memory/ingestion.py`), which reads the entry's markdown and its
`meta.json` (for the original filename the Library entry is titled after) and
runs the same store-and-index step an inline ingest runs —
`durin.memory.reference.store_and_index_reference`, shared by both callers so
a deferred document cannot end up indexed differently from an inline one. The
document becomes searchable at that point, not before; if that step fails the
[job](../jobs.md) is recorded as `failed` rather than `done`.

To read a document's text **without** persisting it to the Library, the agent
uses the separate `convert_to_markdown` tool
(`durin/agent/tools/convert_to_markdown.py`) instead — a transient conversion
with no storage or indexing.

The `id` is a `sha256` of `filename + content` (raw original bytes for a
converted document), truncated to 12 chars, computed before any conversion
runs — renaming the file before re-ingest produces a new id and a new entry.
That ordering is what makes re-ingesting the same file genuinely idempotent:
`ingest_artifact` (`durin/memory/ingestion.py`) checks the entry's own state
under that id before doing any work, rather than redoing the work and only
then discovering nothing needed to change. A finished entry with a real
transcription (`source.md` on disk, and `meta.json`'s `derived.ocr_stub`
false) short-circuits to a true no-op, returning that content with
`job_id: null` and never touching `meta.json`.

`source.md` alone does not prove an entry is finished and final, though.
`convert_file_to_markdown` can return a coverage-note STUB instead of a real
transcription — OCR was off, or the engine was missing or failed
(`ConvertedDoc.ocr_stub`) — and `ingest_artifact` persists that flag into
`meta.json`'s `derived.ocr_stub` right alongside it. A re-ingest reads the
flag before trusting the sidecar: while OCR still cannot do better, the stub
is returned as-is (honest — it is still the current answer, not a stale one);
once OCR is enabled and the engine is available, the next re-ingest
re-converts instead, and the upgrade is written back to `source.md` and the
flag on disk, not just returned for that one call. A `meta.json` that
predates the flag — no `ocr_stub` key at all, which is everything flag-less
versions wrote — is not read as "real": the sidecar is classified once
against the two frozen note heads those versions prepended to every stub
(`is_pre_flag_stub_note` in `durin/memory/pdf_coverage.py`, a deliberately
closed corpus that never follows the live note's wording), and the verdict
is written back into `meta.json` with nothing else in it changed, so the
sniff never re-runs. The same re-check applies to a half state — `source.md`
present but `meta.json` missing, which the two writes being individually
atomic rather than one transaction makes possible on a crash between them —
treated as no finished entry at all.

A document whose OCR job is still `queued`/`running` — tracked by an
`ocr_job.json` marker in the entry directory — returns that SAME job instead
of starting a second one. A marker naming a `failed`/`cancelled` job, or one
no longer in the registry, is a legitimate retry: conversion runs again and a
fresh job is spawned, overwriting the marker. One failure shape never takes
that retry route: a job that failed at the Library-index step had already
written its `source.md` (the worker writes the sidecar before indexing), so
its re-ingest matches the finished case first — a no-op returning the text,
the marker never consulted — and the tool layer's reference write (run
whenever no job is pending) heals the missed indexing.

`id` and `reference` are emitted first in the response so they stay in view
when a large document's result is over the run's per-result cap: the runner
saves the whole result and the model sees a preview of its head.

**Return:**

```json
{
  "id": "a3f9c0112b44",
  "reference": "reference:my-doc-slug",
  "saved_to": "/abs/path/.durin/ingested/a3f9c0112b44/source.md",
  "meta_path": "/abs/path/.durin/ingested/a3f9c0112b44/meta.json",
  "size_bytes": 14200,
  "content": "…full text of ingested file…"
}
```

`reference` is present only when the reference write succeeded. `content` is
the full file text, returned so the agent can read it in the same turn without a
follow-up `memory_drill`.

A document waiting on a background transcription returns the same keys minus
`reference`, with `content` empty, plus `job_id`, `pages_pending` and the
`note` described above.

**Scope is deliberately local files only.** URL fetch and inline content are not
supported. Web content should go through `web_fetch` first; facts about a
specific thing should go through `memory_upsert_entity`.

### `memory_drill`

**File:** `durin/agent/tools/memory_drill.py`

Reads the full content of one or more memory items by URI. Accepts either `uri`
(single string) or `uris` (list, max 10 — `MAX_BATCH_URIS`). The two are
mutually exclusive.

The batch form runs drills concurrently via `asyncio.gather` +
`asyncio.to_thread`. Individual failures in a batch return an `error` field on
the failing record without aborting the rest. A drill result larger than the
run's per-result cap is saved whole by the runner, rendered so it can be read
in line pages. The model gets a preview and the `read_file` call for the rest.

**When to call:** when a `memory_search` result block is marked `(preview N/M)`
— N chars shown, M chars exist (a `(complete)` block returns the same text and
wastes a round-trip) — **or** to pull a document a `Sources:` line / a
`derived_from` pointer names (`reference:<slug>`) — **or** for a hit the
per-response render budget collapsed to a one-line headline pointer
(`- <headline> (<uri>; drill for the body)`).

**URI shapes accepted** (routed by `durin/memory/drill.py`):

| URI form | What it addresses |
|---|---|
| `memory/<class>/<id>` | Memory entries (episodic, stable, corpus, reference). `.md` appended automatically. |
| `memory/entity_page/<type>:<slug>` | Entity page URI shape that `memory_search` emits. Translated to `memory/entities/<type>/<slug>.md`. |
| `memory/entities/<type>/<slug>.md` | Direct on-disk entity page path. |
| `reference:<slug>` (optionally `#<heading>` or `#<chunk index>`) | An ingested document — the `derived_from` / `Sources:` form and the `memory/reference/<slug>` form that `scope="library"` emits both resolve to `memory/references/<slug>.md`. A numeric anchor, the form a library search hit carries, returns that chunk from the document's `.chunks.jsonl` index. An index the document lacks falls back to a heading of that name, then fails naming the valid range. |
| `memory/archive/<class>/<id>.md` | Archived content from `scope='archive'` searches. |
| `sessions/<key>.md` (optionally `#turn-N`) | Session transcript, optionally a specific turn. |
| `ingested/<id>/source.md` (optionally `#anchor`) | Verbatim ingested document, optionally a markdown section. |
| `skills/<slug>/SKILL.md` | Skill file. |
| Any other path — workspace-relative, absolute or `~`-prefixed | Read as-is. |

**Artifact-keyed recall:** drilling a reference document opens with the entities
that were distilled from it, when any exist — a leading
`Entities distilled from this document: <ref>, <ref>, …` line
(`durin/memory/artifact_recall.py::entities_derived_from`), followed by a blank
line and the unchanged document. The candidate pages come from the lexical
index — an entity row carries its `derived_from` refs, so the header is a phrase
query rather than a walk that parses every entity page — and each candidate is
then parsed so its `derived_from` list has the final say. An entity written
since the last index update is missing from the header until it is indexed; a
workspace with no index falls back to the walk. It applies to every
uri shape in the reference row of the table above, with or without a section
anchor, in the single-`uri` form and inside a `uris` batch alike; the shapes are
normalised to one ref by `durin/memory/drill.py::reference_ref_for_uri`. The companion half
of artifact-keyed recall sits on `read_file`, not `memory_drill`: a text read
opens with the memory entries that mention the file — see the `read_file` row in
[tools.md](../tools.md). Both blocks lead their result rather than trailing it
because `read_file` counts its block against its page, and an over-cap result
reaches the model as a preview of its head (the whole result is saved), so a
trailing block would be the part the model does not see. `memory.artifact_recall`
(`enabled`, `max_notes`) gates the `read_file` half; the drill header is added
regardless of that setting and lists a bounded number of entity refs. The webui's reference detail
(`graph_api._entities_derived_from`) shares the same candidate helper.

**Return (single):**

```json
{"uri": "memory/entity_page/person:marcelo", "content": "---\ntype: person\n…"}
```

**Return (batch):**

```json
{
  "results": [
    {"uri": "…", "content": "…"},
    {"uri": "…", "error": "not found"}
  ]
}
```

### `memory_forget`

**File:** `durin/agent/tools/memory_forget.py`

Archives a memory entry and drops its FTS + vector index rows, making it stop
appearing in `memory_search`. This is the only correct in-band deletion path;
direct `rm` or `mv` under `memory/` would leave orphaned index rows.

The tool delegates to `forget_entry` (`durin/memory/forget.py`), which:
- Moves the file to `memory/archive/<class>/<id>.md`.
- Drops the FTS rows for the URI.
- Drops the vector index rows via `vector_index.delete_ids` — model-free, so
  forgetting never loads the embedding model.

Refusing entity pages (`memory/entities/…`) is intentional: entities have their
own lifecycle (absorb, revert) managed through `memory_upsert_entity` and the
Dream refine pass.

The archive is reversible: an archived entry can be recovered by moving it back
under `memory/<class>/`; the file watcher (or `durin memory reindex`) restores
its lexical and vector rows.

A `reference:<slug>` uri forgets an ingested document instead
(`forget_reference`): the reference file and its chunk sidecar move under
`memory/archive/references/`, a tombstone in `memory/.deleted.json` stops the
dream from re-distilling it, and the document's FTS row and per-chunk vector
rows are dropped. An unknown document returns
`{"error": "document not found: <uri>"}`. The verbatim copy under
`ingested/<id>/` is left in place.

**Parameters:** `uri` (required: a `memory/<class>/<id>` entry of a forgettable
class — episodic, stable, corpus, session summary — or a `reference:<slug>`)
+ optional `reason` (recorded in archive frontmatter, defaults to
`"agent_forget"`).

**Return:**

```json
{"uri": "memory/episodic/abc123", "archived_to": "memory/archive/episodic/abc123.md", "status": "forgotten"}
```

### `memory_read_entity`

**File:** `durin/agent/tools/memory_lineage_tools.py`

Reads the **full page** of a single entity — frontmatter, attributes, relations,
provenance map, and body — serialized via `EntityPage.to_markdown()`. This is a
deeper view than a `memory_search` result: search results can be truncated and
do not include raw provenance. Use `memory_read_entity` when you need the
complete current state of a known entity.

This tool is registered in the auto-discovery path and is available to the main
agent as well as to internal sub-agents (e.g. the Dream Tier 2 judge).

**Parameters:** `ref` (required) — entity ref in `<type>:<slug>` form (e.g. `person:marcelo`).

**Return:**

```json
{"ref": "place:torrent", "markdown": "---\ntype: place\nname: Torrent\n…"}
```

Returns `{"error": "no entity <ref>"}` when the ref does not exist.

### `memory_entity_lineage`

**File:** `durin/agent/tools/memory_lineage_tools.py`

Returns the **git commit history** of an entity page — up to 20 commits, each
with short SHA, ISO timestamp, author identity, and the full commit message
(including RFC822 trailers from absorb merges: `Absorbed:`, `Into:`, `Reason:`,
`Judge-Confidence:`). This lets the agent answer questions like: is this a newly
minted entity or a long-standing one? Has it ever been merged from another page?
Who last modified it and why?

**Parameters:** `ref` (required) — entity ref in `<type>:<slug>` form.

**Return:**

```json
{
  "ref": "place:torrent",
  "commits": [
    {"sha": "a3f9c0112b", "when": "<ISO-8601 commit time>",
     "author": "durin-dream <dream@durin.local>",
     "message": "absorb place:torrent-valencia into place:torrent\n\nAbsorbed: place:torrent-valencia\n…"}
  ]
}
```

Returns `{"ref": …, "commits": []}` when no commit touches the page (the ref
is not validated, so an unknown ref answers the same way), and
`{"error": "lineage unavailable: …", "commits": []}` when the memory
repository cannot be opened or walked.

### `memory_source_session`

**File:** `durin/agent/tools/memory_lineage_tools.py`

Reads the **conversation turns** an entity was distilled from: every
`[[sessions/<key>.md#turn-N]]` ref found in the page's `derived_from` list or in
its per-attribute provenance `source_ref` (relation and body provenance are not
read). Reference documents are not returned — drill the `reference:<slug>`
instead. This is the primary surface for understanding *why* the
entity holds a particular fact — tracing it back to the exact conversation that
produced it.

**Parameters:** `ref` (required) — entity ref in `<type>:<slug>` form.

**Return:**

```json
{
  "ref": "place:torrent",
  "sources": [
    {"ref": "[[sessions/abc123.md#turn-5]]", "turn": 5,
     "content": "Torrent is the city in Valencia where Marcelo grew up…"}
  ]
}
```

Returns an empty `sources` list when no provenance source refs are recorded or
the referenced session files are no longer present, and
`{"error": "no entity <ref>", "sources": []}` when the page does not exist.

### `memory_source_document`

**File:** `durin/agent/tools/memory_lineage_tools.py`

Reads the **reference documents** an entity was extracted from: the
`reference:<slug>` entries in its `derived_from` and every
`[[references/<slug>.md]]` source ref on the page. The pages the document
passes seed from the Library are often a sentence long; the document holds the
facts that tell two such pages apart. For each document the result carries an
excerpt around the places the document names the entity (its name, an alias,
or its slug read as words), in document order, or the document's opening when
it names the entity nowhere.

Registered only by the Dream Tier 2 judge (`tier2_judge._build_tools`). Its
`dream` scope keeps it off the auto-discovered agent surfaces, where
`memory_drill` already reads a whole document by its `reference:` URI.

**Parameters:** `ref` (required) — entity ref in `<type>:<slug>` form.

**Return:**

```json
{
  "ref": "artifact:order-error-schema",
  "documents": [
    {"doc": "reference:order-service-log-codes", "title": "Order service log codes",
     "chars": 12480, "matched": ["OrderError Structure"],
     "excerpt": "…### OrderError Structure\nThe error payload embeds the original order event…"}
  ]
}
```

The result is bounded: a few thousand characters per document, and a total
that stays under the Tier 2 judge's per-result ceiling however many documents
a page cites (`documents_not_shown` counts the ones a call leaves out). It is
read-only and confined to the Library: a citation that resolves outside
`memory/references/` — a `..` climb, an absolute path, a symlink out — is
refused with an `error` entry, as is a document that no longer exists, and the
page's other documents are still read. A page that cites no document returns
an empty `documents` list; a missing page returns `{"error": "no entity <ref>"}`.

---

## Key types and entry points

| Symbol | File | Role |
|---|---|---|
| `MemorySearchTool` | `durin/agent/tools/memory_search.py` | `memory_search` tool. Delegates to `run_search_pipeline`; builds cross-encoder lazily from config; renders output via `render_sectioned`. |
| `MemoryUpsertEntityTool` | `durin/agent/tools/memory_upsert_entity.py` | `memory_upsert_entity` tool. Assembles `FieldPatch` list, calls `write_entity` under `author_scope("agent_created")`. |
| `MemoryIngestTool` | `durin/agent/tools/memory_ingest.py` | `memory_ingest` tool. Three-step store: verbatim copy + reference write + FTS/vector index. |
| `MemoryDrillTool` | `durin/agent/tools/memory_drill.py` | `memory_drill` tool. Single or batch URI read, delegating to `drill()`. `MAX_BATCH_URIS = 10`. |
| `MemoryForgetTool` | `durin/agent/tools/memory_forget.py` | `memory_forget` tool. Delegates to `forget_entry`; drops FTS + vector rows without loading the embedding model. |
| `MemoryReadEntityTool` | `durin/agent/tools/memory_lineage_tools.py` | `memory_read_entity` tool. Returns `EntityPage.to_markdown()` for a single ref — complete page, no truncation. |
| `MemoryEntityLineageTool` | `durin/agent/tools/memory_lineage_tools.py` | `memory_entity_lineage` tool. Walks the dulwich git log for an entity page; returns up to 20 commits with SHA, timestamp, author, message. |
| `MemorySourceSessionTool` | `durin/agent/tools/memory_lineage_tools.py` | `memory_source_session` tool. Collects session-turn refs from an entity page's `derived_from` list and per-attribute provenance `source_ref`, and reads the matching session turns. |
| `MemorySourceDocumentTool` | `durin/agent/tools/memory_lineage_tools.py` | `memory_source_document` tool, registered only for the Dream Tier 2 judge. Bounded excerpts, around the entity's name and aliases, of the reference documents an entity page cites; reads only files inside `memory/references/`. |
| `ToolLoader` | `durin/agent/tools/loader.py` | Discovers `Tool` subclasses, calls `enabled(ctx)` + `create(ctx)`, registers into `ToolRegistry`. |
| `run_search_pipeline` | `durin/memory/search_pipeline.py` | Full search pipeline entry point called by `memory_search`. |
| `SectionedHit` | `durin/memory/sectioned_output.py` | Frozen dataclass carrying one result row into the renderer. |
| `render_sectioned` | `durin/memory/sectioned_output.py` | Groups hits by section bucket (SKILL / CANONICAL / FRAGMENT / SESSION / INGESTED) and renders structural markers. |
| `write_entity` | `durin/memory/memory_writer.py` | CAS entity write: read@HEAD → apply FieldPatches → dulwich commit → retry on contention. |
| `forget_entry` | `durin/memory/forget.py` | Archives entry to `memory/archive/`, drops FTS + vector rows. |
| `ingest_artifact` | `durin/memory/ingestion.py` | Verbatim file copy + meta.json (step 1 of `memory_ingest`). |
| `ingest_reference` | `durin/memory/reference.py` | Writes `memory/references/<slug>.md` + chunks sidecar (step 2). |
| `FieldPatch` | `durin/memory/field_patch.py` | One structured edit: `kind`, `key` (attribute patches), `value`, `source_ref`, `at`, and `author` (filled in by the writer from the ambient author scope when the caller passes none). Applied with author precedence by `write_entity`. |

---

## Configuration and surfaces

### Config keys (from `durin/config/schema.py`)

| Key | Default | Effect |
|---|---|---|
| `memory.enabled` | `true` | Enables the vector index. When false the memory tools keep working over the lexical index and the markdown files; no embedding model is loaded and no vector rows are written. |
| `memory.embedding.model` | `intfloat/multilingual-e5-small` | Embedding model for vector retrieval. A change triggers a vector index rebuild on next startup. |
| `memory.search.cross_encoder.enabled` | `false` | Enables the cross-encoder blend, which reorders the top-50 candidates without dropping any. The reranker is a ~100 M-param sentence-transformer, not an LLM. |
| `memory.search.cross_encoder.model` | `BAAI/bge-reranker-base` | Model ID for cross-encoder reranking. Any `sentence-transformers`-compatible model works. |
| `memory.search.sectioning.max_per_source` | 3 | Per-source cap: at most this many chunks from one ingested document per search result. |
| `memory.index_skills` | `true` | Include `skills/<name>/SKILL.md` in FTS + vector index. Flipping to `false` immediately suppresses skill hits at the tool boundary. |
| `memory.dream.enabled` | `true` | Master switch for cron + reactive Dream triggers. |
| `memory.dream.cron` | `0 3 * * *` | Daily schedule for the dream consolidation run. |
| `memory.dream.post_compaction` | `true` | Reactive extract trigger after session compaction. |
| `memory.dream.on_session_close` | `true` | Reactive extract trigger on session close. |

### Webui surfaces

The web dashboard exposes three memory controls under **Settings → Memory**:

- **Cross-encoder toggle + model input** — enable/disable and set model id
  (`memory.search.cross_encoder.enabled` / `.model`). A "Test" button loads and
  scores the configured model live without restarting.
- **Dream controls** — `memory.dream.enabled`, cron schedule,
  `memory.dream.post_compaction`, `memory.dream.on_session_close`.
- **Read-only memory browser** — one page, two content-domain tabs:
  **Entities** and **Documents**. The Entities tab offers two presentations
  of the same entity set behind a toolbar switcher: a **cards** grid
  (reading-oriented: type, name, body excerpt, mention/recency/source
  counts) and a sortable **table** (audit-oriented: same fields as
  columns). Search, the type filter, and the sort control are toolbar state
  shared by both; search filters the grid live from the payload (name /
  alias / excerpt substring, no backend round-trip). Both presentations
  exclude session and reference scaffolding nodes; selecting an entity in
  either opens the same detail panel, whose Info tab carries a **Related**
  ring — the entity's 1-hop neighbourhood, served uncapped by the subgraph
  endpoint, so an entity the capped list payload dropped still resolves
  with its relations around it. To power the rows, `build_memory_graph`
  enriches each node with `summary` (plain-text body excerpt),
  `updated_at`, and `sources` (count of `derived_from` links); non-page
  nodes carry null/0 defaults. The **Documents** tab is the Library shelf:
  a searchable list of ingested reference documents, each opening to a
  reading view (the full document rendered as markdown, headed by its
  distilled abstract + outline when the dream has run), a **Fragments**
  tab previewing the structure-aware chunks as indexed for retrieval, and
  an **Entities** tab with the entities seeded from it (`derived_from`,
  clickable into the entity's detail panel).

Settings not exposed in the UI (advanced) are config-file-only.

### Operator CLI commands

These are for human operators, not agent tools.

| Command | Purpose |
|---|---|
| `durin memory reindex [--target lancedb\|fts\|all]` | Wipe `.durin/index/` and rebuild from `.md` files. |
| `durin memory dream [entity] [--dry-run]` | Manually trigger the core consolidation passes. `entity` is an optional positional arg (e.g. `person:marcelo`); per-entity filtering is not yet applied by the passes. |
| `durin memory absorb <canonical> <absorbed> [--reason/-r TEXT] [--yes/-y]` | Merge two entity pages: `canonical` survives, `absorbed` moves to archive. |
| `durin memory absorb-suggest` | List candidate pairs that share at least one alias (merge hints). |
| `durin memory rename <ref> <new-slug> [--name]` | Give an entity a clearer key: one commit moves the page, keeps the old slug and name as aliases, and redirects every relation and archive pointer to the new key; memory entries' entity tags follow right after. |
| `durin memory rereview [--no-pending] [--no-separated] [--apply-separated] [--dry-run] [--limit N]` | Re-judge the Inbox pairs and the kept-separate pairs with the investigating judge and its resolutions; confident outcomes are applied, the rest lands in the Inbox with the proposal. Kept-separate pairs are never merged. |
| `durin memory stats [--days N] [--json]` | Aggregate memory telemetry and filesystem counts. |
| `durin memory docs` | List ingested reference documents (title, source, ingest time, chunk count) — the Library catalog. |
| `durin memory forget <uri>` | Archive an entry + drop its index rows (same helper as the agent tool). |
| `durin memory history <entity>` | Git log for an entity's `.md` file. |
| `durin memory show <entity> [--rev SHA]` | Print entity page content at a given revision. |
| `durin memory diff <entity> <from>..<to>` | Unified diff of an entity page between revisions. |
| `durin memory revert <commit>` | Undo a consolidation commit. |
| `durin memory expand <entity>` | Show sources, related entities, and archived versions for an entity. |

### Read-only webui API (not agent-facing)

These HTTP surfaces are consumed by the webui for visualization. They are not
agent tools and never accept mutations.

| Endpoint | Source | Purpose |
|---|---|---|
| `get_entity_detail(uri)` | `durin/memory/graph_api.py` | Full entity page content + git history + per-field provenance events. |
| `get_edge_detail(from_uri, to_uri)` | `durin/memory/graph_api.py` | Co-mention evidence between two entities. |
| `search_memory_api(query, …)` | `durin/memory/graph_api.py` | Webui equivalent of `memory_search`: the same tool response plus the structured `results` array. |
| `list_reference_documents()` | `durin/memory/graph_api.py` | The Library shelf: ingested reference documents (title, source, ingest time, chunk count, `distilled`). |
| `get_reference_detail(slug)` | `durin/memory/graph_api.py` | One document's full raw body + distilled outline + entities seeded from it + a bounded chunk preview. |
| Entity list data | `durin/memory/graph.py::build_memory_graph` | Builds `{nodes, edges}` for the Entities table/cards. Caps at 500 nodes / 2 000 edges. |
| `build_entity_subgraph(workspace, ref, hops)` | `durin/memory/graph.py` | Ego-graph: the node plus its N-hop neighbourhood (server-clamped to 1–3), walked over the uncapped payload — backs the detail panel's Related ring via `GET /api/v1/memory/subgraph`. |
| `get_full_graph_cached(workspace)` | `durin/memory/graph.py` | The uncapped graph payload behind the ego-subgraph route, rebuilt only when a stat-walk signature over the memory tree (entity pages, entry classes, references, sessions) changes; the service runs it via `asyncio.to_thread`. |

---

## Rationale

**Single read tool, split write tools.** A single search entry point avoids
exposing routing internals to the LLM. The write split (`upsert_entity` vs
`ingest`) reflects a meaningful semantic difference: a thing with identity gets
an entity page (durable, deduped by Dream); a document gets stored whole as a
reference (coherent source material). Merging them would require the LLM to make
a storage-class decision the system should own.

**No `attributes` parameter on `memory_upsert_entity`.** Structured attributes
are extracted by the Dream pass from the prose `body`. The agent supplies
observations in natural language; the system extracts typed structure
asynchronously. This keeps the write contract simple and avoids a schema the
agent must learn.

**`memory_forget` instead of shell `rm`.** A raw deletion leaves FTS and vector
index rows pointing at a missing file. The auto-repair cannot reconstruct them
(it has no record of what was there). `memory_forget` moves the file to the
archive and then removes its index rows. The move is authoritative; a failed
index cleanup is logged and reconciled by the next reindex or health-check
repair. The archive is reversible; nothing is destroyed.

**Three read-only inspection tools, not just one.** `memory_drill` reads any
workspace URI by path; the three inspection tools (`memory_read_entity`,
`memory_entity_lineage`, `memory_source_session`) give named, semantically
distinct entry points into provenance data that would require non-obvious URI
construction and git plumbing to access via `memory_drill`. Separate tools let
the LLM (and the Dream Tier 2 sub-agent) ask a focused question ("what is this
entity's history?") without knowing the storage layout. They are general-purpose
and registered in the main auto-discovery path — not Dream-internal — so the
main agent can use them for any conversation involving entity provenance.

**`memory_source_document` stays with the Tier 2 judge.** It answers the one
question the investigating judge must ask of a thin page — what does the
document this page came from say about it? — with an excerpt centred on the
entity, bounded and confined to the Library. `memory_drill` would return a long
document from its head (the runner keeps the head of an oversized result, so the
mention can fall past the cut) and resolves any path it is given. The main agent
reads documents with `memory_drill` and `memory_search(scope="library")`, and
keeping this tool off its surface spares every turn another tool schema.

**Tool descriptions are canonical in code, not in docs.** The exact text the LLM
reads is each tool's `.description` property.
[06_prompts_and_instructions.md](06_prompts_and_instructions.md) holds a
verbatim copy, and `tests/memory/test_tool_description_sync.py` fails when the
two differ. Documentation here describes intent and parameters; it does not
copy the description text (which would create a third, unguarded copy that can
drift).
