"""Centralised event schema for durin's telemetry channel.

Each ``TypedDict`` here is the payload contract for one event type. The
``EVENTS`` catalog at the bottom is the single source of truth — every
event emitted via ``current_telemetry().log(event_type, data)`` SHOULD
have its ``event_type`` listed in ``EVENTS`` and its data fields should
match the corresponding TypedDict.

This module is purely declarative — no runtime validation by default.
The value comes from:

- One place to look up "what fields does this event have".
- IDE / type-checker support if a caller chooses to type their dict.
- Mechanical refactors stay sound (rename a field here → grep the
  catalog → know everywhere it needs to change).
- Schema audit tools (see ``test_telemetry_schema.py``) compare emit
  sites in the source tree against this catalog, surfacing orphans
  in either direction.

**Convention for base fields** (NOT enforced, but every reviewer should
flag a deviation):

- ``session_key: str | None`` — present on every event emitted from
  inside a run loop iteration or session-scoped service. Use ``None``
  when the event isn't tied to a session.
- ``iteration: int`` — present on every event emitted from inside the
  run loop. Lets dashboards correlate events to the LLM turn they
  belong to.
- Numeric units in the field name suffix: ``*_chars``, ``*_tokens``,
  ``*_bytes``, ``*_s`` (seconds), ``*_ms`` (milliseconds).
- ``snake_case`` everywhere (no camelCase outliers).
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

# ===========================================================================
# Loop-control events
# ===========================================================================


class CircuitBreakerIdleTimeoutEvent(TypedDict):
    """Idle-timeout circuit breaker tripped after N consecutive provider
    timeouts."""
    consecutive_timeouts: int
    threshold: int
    iteration: int
    session_key: NotRequired[str | None]


class MidTurnPrecheckOverflowEvent(TypedDict):
    """Post-sanitize prompt still exceeded the input budget; turn was
    aborted BEFORE making the LLM call. ``fixed_tokens`` is what the request
    needs with all the history before the run's own request dropped (None
    when it could not be estimated): over ``budget_tokens``, no compaction
    can make the request fit."""
    iteration: int
    session_key: NotRequired[str | None]
    estimated_tokens: int
    budget_tokens: int
    fixed_tokens: NotRequired[int | None]


class MidTurnPrecheckRecoveredEvent(TypedDict):
    """Post-sanitize prompt was over budget, but emergency-trimming the
    largest tool results brought it back under the wall — the turn proceeded
    instead of aborting."""
    iteration: int
    session_key: NotRequired[str | None]
    estimated_tokens: int
    budget_tokens: int


class OverflowRetryForcedConsolidationEvent(TypedDict):
    """An iteration-0 overflow (before any tool ran) forced a fresh
    consolidation + context rebuild, then re-ran the turn once."""
    session_key: NotRequired[str | None]
    attempt: int


class TurnLatencyEvent(TypedDict):
    """Per-turn wall-clock breakdown so dashboards can split where the time
    went: the model round-trips (``llm_ms``), tool execution (``tools_ms``),
    and everything else — context build, memory, sanitize, consolidation,
    save/respond — as ``local_ms``. ``states`` carries the per-state-machine
    durations (RESTORE/COMPACT/BUILD/RUN/SAVE/RESPOND)."""
    session_key: NotRequired[str | None]
    turn_id: str
    total_ms: float
    llm_ms: float
    tools_ms: float
    local_ms: float
    states: dict[str, float]
    stop_reason: NotRequired[str]


class UnknownToolLoopGuardEvent(TypedDict):
    """Model called an unknown tool name more than ``threshold`` times
    within one turn."""
    tool_name: str
    attempts: int
    threshold: int
    iteration: int
    session_key: NotRequired[str | None]


class PostCompactionLoopTrippedEvent(TypedDict):
    """Same ``(tool_name, args_hash, result_hash)`` triple repeated
    ``window_size`` times after a successful compaction."""
    tool_name: str
    repeat_count: int
    iteration: int
    session_key: NotRequired[str | None]


class TurnBudgetEnforcedEvent(TypedDict):
    """Aggregate tool-result size exceeded the per-turn budget; the
    largest results were spilled to disk."""
    session_key: NotRequired[str | None]
    budget_chars: int
    before_chars: int
    after_chars: int
    spilled_count: int
    tool_count: int


class ToolsParallelismEvent(TypedDict):
    """Per-turn shape of tool-call parallelism. Counts all three forms:
    harness batching (``max_batch_size`` > 1), intra-tool list fan-out
    (``fanout_calls``/``fanout_items``), and background launches
    (``background_launches``, e.g. spawn). ``parallelized`` is true if any
    occurred."""
    session_key: NotRequired[str | None]
    tool_calls: int
    batches: int
    max_batch_size: int
    concurrency_safe_calls: int
    fanout_calls: int
    fanout_items: int
    background_launches: int
    parallelized: bool
    concurrent_tools_enabled: bool


# ===========================================================================
# Compaction events
# ===========================================================================


class SubagentRunEvent(TypedDict):
    """One finished subagent run, written to the telemetry of the session
    that spawned it (the child task inherits the parent's binding), so it
    sits next to the child's own ``provider.call`` rows, which carry no
    subagent identity of their own. ``prompt_tokens`` / ``completion_tokens``
    are summed over the child's iterations. ``model`` and
    ``context_window_tokens`` are what the child actually ran under — the aux
    subagent model's when one is configured, the parent's otherwise — so a
    child that ended in ``stop_reason="error"`` on a context-length refusal
    can be told from one that overran its own budget. ``stop_reason`` is the
    runner's, or ``error`` when the run raised, or ``cancelled`` when the
    task was stopped."""
    session_key: str | None
    task_id: str
    label: str
    model: str
    stop_reason: str
    error: str | None
    iterations: int
    prompt_tokens: int
    completion_tokens: int
    duration_ms: float
    context_window_tokens: int | None


# Which bound set a compaction trigger, the smallest of: the window times the
# configured ratio (``ratio``, or ``floor`` when the small-window floor raised
# that ratio), the absolute cap (``cap``), the ceiling that keeps the resulting
# prompt inside the runner's budget for the window (``ceiling``), and the one a
# context_block_limit sets, which is then the runner's whole budget
# (``block_limit``).
CompactionTriggerBound = Literal["ratio", "floor", "cap", "ceiling", "block_limit"]


class CompactionPreemptiveTriggerEvent(TypedDict):
    """Consolidation fired BEFORE the input budget ceiling because the
    pre-emptive trigger kicked in. ``ratio`` is the effective ratio (after
    the small-window floor); ``cap_tokens`` is the absolute cap in force,
    ``None`` when there is none; ``trigger_bound`` names the bound that set
    ``trigger_tokens``."""
    session_key: str
    estimated_tokens: int
    trigger_tokens: int
    budget_tokens: int
    context_window_tokens: int
    ratio: float
    trigger_bound: CompactionTriggerBound
    cap_tokens: int | None


class SessionArchivedEvent(TypedDict):
    """The session file cap trimmed the live prefix and the trimmed messages
    were appended to the session's archive segments instead of being
    destroyed. ``pruned_segments`` counts oldest segments deleted to hold the
    per-session disk cap."""
    session_key: str
    messages: int
    bytes_written: int
    segment: str
    total_bytes: int
    pruned_segments: int


class CompactionDeferredEvent(TypedDict):
    """A rough estimate over the trigger did not lead to a consolidation this
    turn.

    ``reason`` is ``post_compaction`` (a compaction just shortened the
    conversation and no fresh provider count exists yet), ``provider_fit``
    (the last real prompt came in under the trigger and the estimate has only
    drifted modestly since), or ``fixed_prompt`` (the session's last
    compaction could not get the prompt under the trigger, and it has not
    grown by a compaction's runway since). ``trigger_bound`` and
    ``cap_tokens`` as on ``compaction.preemptive_trigger``."""
    session_key: str
    reason: str
    estimated_tokens: int
    trigger_tokens: int
    trigger_bound: CompactionTriggerBound
    cap_tokens: int | None


class CompactionCompletedEvent(TypedDict):
    """One ``maybe_consolidate_by_tokens`` call that advanced the cursor.

    ``exit_reason`` says why the round loop stopped: ``target_reached``,
    ``no_boundary`` (ran out of user-turn boundaries to cut on),
    ``max_rounds``, ``summary_failed``, ``empty_chunk`` or
    ``estimate_unavailable``. A round whose span the nightly session-summary
    pass already covered makes no LLM call and does not end the loop.
    ``estimated_after`` is the prompt measured after the last round.
    ``trigger_bound`` and ``cap_tokens`` as on
    ``compaction.preemptive_trigger``."""
    session_key: str
    rounds: int
    exit_reason: str
    messages_consolidated: int
    estimated_before: int
    estimated_after: int
    trigger_tokens: int
    trigger_bound: CompactionTriggerBound
    cap_tokens: int | None
    target_tokens: int
    context_window_tokens: int


class CompactionGraceExtendedEvent(TypedDict):
    """LLM wall-clock timeout would have fired during active compaction;
    deadline extended by one grace window."""
    base_timeout_s: float
    grace_s: float
    session_key: NotRequired[str | None]


class CompactionLockTimeoutEvent(TypedDict):
    """Per-session compaction lock acquisition timed out — a prior
    compaction is still holding it."""
    session_key: str
    timeout_s: float


class CompactionPathsPreservedEvent(TypedDict):
    """Discovered filesystem paths mechanically appended to a consolidation
    span summary."""
    count: int


# ===========================================================================
# Provider / tool-arg processing
# ===========================================================================


class ProviderParallelToolCallsInjectedEvent(TypedDict):
    """Per-model ``parallel_tool_calls`` override fired.
    Emitted at most once per (model, value, needle) per process."""
    model: str
    value: bool
    match_needle: str


class ToolCallArgumentRepairEvent(TypedDict):
    """Tool-call argument JSON needed pre-processing before
    ``json_repair.loads`` (HTML entities, leading/trailing garbage)."""
    repairs: list[str]
    original_len: int
    cleaned_len: int
    parsed_ok: bool


class ProviderRateLimitEvent(TypedDict):
    """The retry loop in ``LLMProvider._run_with_retry`` is about to back off
    and try again after a transient failure. Despite the name it covers every
    transient failure the loop retries — rate limits, overload, transport
    errors, 5xx — not only HTTP 429; ``status_code``, ``error_kind`` and
    ``error_code`` say which. One row per retry attempt, emitted before the
    sleep; ``delay_s`` is the wait about to be slept. The sink is the
    ContextVar-bound session logger, falling back to the logger attached via
    ``set_telemetry()`` — the same as ``provider.call``. ``provider``,
    ``model`` and ``purpose`` are as on ``provider.call``. A second attempt
    that changes the request instead of waiting (images stripped, a recovered
    request shape) is not a retry in this sense and emits nothing."""
    attempt: int
    delay_s: float
    status_code: NotRequired[int | None]
    persistent: bool
    error: str
    provider: str
    model: str
    purpose: str
    error_kind: NotRequired[str | None]
    error_code: NotRequired[str | None]


class ProviderRateLimitExhaustedEvent(TypedDict):
    """The retry loop gave up on a transient failure: the standard schedule
    ran out, or a persistent retry saw the same error too many times in a
    row. One row per give-up, with the same sink and identity fields as
    ``provider.rate_limit``; ``attempts`` is the number of requests made and
    ``error`` the final response's text, truncated and lower-cased."""
    attempts: int
    error: str
    provider: str
    model: str
    purpose: str
    status_code: NotRequired[int | None]
    error_kind: NotRequired[str | None]
    error_code: NotRequired[str | None]


class ProviderCallEvent(TypedDict):
    """One LLM round-trip, emitted from the provider layer for every call
    that goes through the retry wrappers (and for workflow nodes' direct
    ``chat()`` calls). This is the universal per-call token/latency record:
    ``cache.usage`` only covers the channel agent loop, while this event also
    makes workflow nodes, aux bridges (vision/audio), memory/dream and judge
    traffic visible — "who spent the tokens?" is answerable from telemetry
    alone. ``duration_ms`` is wall clock for the whole call, retries
    included. The sink is the ContextVar-bound session logger, falling back
    to the logger attached via ``set_telemetry()``. ``purpose`` is what the
    call was for — ``chat``, ``cron``, ``automation``, ``compaction``,
    ``subagent``, ``dream``, ``judge``, ``workflow``, ``vision``, ``audio``,
    ``memory_health``, ``memory_index``, ``gateway`` — as bound by the
    subsystem that made it, or ``unknown`` when none named itself.

    ``max_tokens`` is the output cap the request asked for: the agent
    runner's dynamic value (the model's cap clamped to the room the prompt
    leaves in the window), a caller's explicit value, or the provider's own
    default. A call made by an agent run — or by a workflow node for its
    verdict / delivery — also records the run's ``context_window_tokens``
    and ``input_budget_tokens`` (the window minus the capped output
    reservation and safety buffer, or ``context_block_limit`` when set);
    calls outside a run (memory, judge, compaction, the aux bridges) carry
    neither.

    ``output_chars`` and ``reasoning_chars`` are the sizes, in characters of
    text (not tokens), of the visible answer and of the reasoning text the
    response carried; tool-call arguments count in neither. They are always
    present: 0 means the response had no answer text (a tool-call-only reply)
    or no reasoning text. A provider that does not return its reasoning shows
    0 even if the model reasoned. Reasoning exposed under two response fields
    is counted once. Only lengths are recorded, never the text."""
    provider: str
    model: str
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    duration_ms: float
    finish_reason: str
    purpose: str
    output_chars: int
    reasoning_chars: int
    max_tokens: NotRequired[int]
    context_window_tokens: NotRequired[int]
    input_budget_tokens: NotRequired[int]


# ===========================================================================
# Cache / context engineering
# ===========================================================================


class CacheUsageEvent(TypedDict):
    """Provider-side prompt-cache usage for one LLM call. Emitted every
    iteration so dashboards can show cache-hit ratio over time."""
    iteration: int
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    cache_ratio_pct: float


class HistoryMediaPrunedEvent(TypedDict):
    """History image/audio prune removed at least one media block from
    a completed turn older than the preservation window."""
    image_blocks_removed: int
    audio_blocks_removed: int
    preserve_turns: int
    iteration: int
    session_key: NotRequired[str | None]


class ToolResultsPrunedEvent(TypedDict):
    """Old tool results were replaced by pointers to their saved files in one
    batch: the prompt about to be sent was over the pruning threshold of the
    input budget and the batch freed enough of it. Between batches the
    replaced results stay replaced, so each event marks one prompt rewrite."""
    iteration: int
    session_key: NotRequired[str | None]
    estimated_tokens: int
    budget_tokens: int
    pruned_count: int
    protected_count: int
    freed_tokens: int


class ContextCompositionEvent(TypedDict):
    """Per-turn breakdown of the prompt we send to the LLM.

    Emitted from ``ContextBuilder.build_messages`` *before* the call,
    so we can correlate with the post-call ``cache.usage`` event and
    answer questions like "of the cached tokens, which tier is doing
    the caching?" or "how much of our context is memory vs history
    today?".

    One row per real prompt build. The build that opens a turn runs
    before the loop binds the per-run telemetry logger, so the row is
    routed to the session's logger by ``session_key``; a build with
    neither a bound logger nor a session key emits nothing. The
    consolidator's token probe builds a throwaway prompt and is
    excluded (``probe=True``), so the series describes turns only.

    All counts are tiktoken-estimated (cl100k_base) over the rendered
    text — they're indicative, not byte-exact for every provider's
    tokenizer.
    """
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]
    # Three-tier system prompt (cache-friendly layout).
    stable_tokens: int
    stable_breakdown: dict[str, int]      # identity / bootstrap / skills_active /
                                          # skills_catalog / memory_hot
    context_tokens: int
    volatile_tokens: int
    volatile_breakdown: dict[str, int]    # memory_long_term / memory_prefetch /
                                          # recent_history / session_summary
    # Messages portion.
    history_msg_tokens: int               # prior turns we pass back
    current_msg_tokens: int               # current user message + runtime ctx,
                                          # minus the prefetch block billed
                                          # under memory_prefetch above
    # Tool definitions JSON.
    tools_tokens: int
    # Sum of all the above (what we expect provider's prompt_tokens to
    # approximate, modulo tokenizer differences).
    estimated_total: int
    # The turn the frozen eager surface (memory_pinned + memory_hot, both
    # inside stable_breakdown above) was taken on, present only when this
    # build reused a stored snapshot instead of rendering the two blocks
    # live. Absent on the build that freezes one — that build still rendered
    # from disk. The 1-based ordinal is counted over the session's full
    # message history, so after `Session.enforce_file_cap` trims older
    # messages it can read higher than the session's current live count.
    eager_frozen_turn: NotRequired[int]


class TurnMemoryUsageEvent(TypedDict):
    """Per-turn rollup of memory-recall tool activity, emitted once per
    turn at save time (``AgentLoop._state_save``).

    Gives turn-level denominators for silent-miss and prefetch
    substitution analysis without reconstructing turn boundaries from
    the raw event stream: a turn that answered without consulting
    memory shows ``search_calls == 0``. Emitted on every turn,
    including turns with zero tool calls — those rows ARE the signal.
    """

    search_calls: int          # memory_search invocations this turn
    drill_calls: int           # memory_drill invocations this turn
    tool_calls_total: int      # all tool calls this turn (denominator)
    pinned_chars: NotRequired[int]   # rendered size of the pinned memory block
    hot_chars: NotRequired[int]      # rendered size of the hot layer
    prefetch_hits: NotRequired[int]  # hits the automatic per-turn search fenced in
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


# ===========================================================================
# Agent mode
# ===========================================================================


class AgentModeTurnStartEvent(TypedDict):
    """Snapshot of which agent mode was active at the start of one
    runner turn (so behavior + outcome can be correlated with mode)."""
    mode: str


class AgentModeSwitchEvent(TypedDict):
    """User switched modes via /plan, /build, /explore, or the
    enter_plan_mode tool."""
    from_: str
    to: str
    trigger: str
    reason: NotRequired[str | None]


class AgentModeToolDeniedEvent(TypedDict):
    """Tool call was blocked because the active mode's allow-list
    excluded it (cached LLM-side tool definition referenced a tool no
    longer available, or ``mcp_invoke`` was asked to run it)."""
    tool: str
    mode: str


class PlanModePresentedEvent(TypedDict):
    """``exit_plan_mode`` tool finished writing the plan markdown; the
    runtime now expects the model to present the plan to the user."""
    plan_chars: int
    verification_chars: int
    from_mode: str
    plan_path: str


# ===========================================================================
# Tool-level instrumentation
# ===========================================================================


class ToolReadFileEvent(TypedDict):
    """Agent read a file.

    ``result_chars`` measures the returned file content only.
    ``memory_notes`` counts the artifact-recall notes that open the page (0
    when none matched or the feature is off) — the field that measures
    artifact recall, since the lookup itself emits no search event.
    ``verbatim`` marks the raw-content path used by scripts; no numbered
    view, no notes. ``kind == "line_window"`` is a character page of one
    long line, starting at ``char_offset``.
    """

    path: str
    offset: NotRequired[int]
    limit: NotRequired[int]
    kind: str
    dedup: bool
    total_lines: NotRequired[int]
    returned_lines: NotRequired[int]
    result_chars: NotRequired[int]
    memory_notes: NotRequired[int]
    truncated: NotRequired[bool]
    verbatim: NotRequired[bool]
    char_offset: NotRequired[int]


class ToolEditFileEvent(TypedDict):
    path: str
    match_strategy: str
    matches: int
    outcome: str
    old_text_chars: int
    new_text_chars: int
    applied: NotRequired[bool]
    replace_all: NotRequired[bool]


class ToolGrepEvent(TypedDict):
    engine: NotRequired[str]  # "rg" (ripgrep pre-filter) | "python" (walk)
    pattern_len: int
    fixed_strings: bool
    case_insensitive: bool
    output_mode: str
    limit: int
    offset: int
    glob_filter: NotRequired[str | None]
    type_filter: NotRequired[str | None]
    displayed: int
    total_before_pagination: int
    result_chars: int
    truncated: bool
    size_truncated: NotRequired[int]
    skipped_binary: NotRequired[int]
    skipped_large: NotRequired[int]


class ToolExecSpillEvent(TypedDict):
    """``exec`` tool output exceeded inline cap and was persisted to
    disk; the inline result is a reference."""
    spilled: bool
    original_chars: int
    rendered_chars: int
    spill_path: NotRequired[str | None]
    spill_error: NotRequired[str | None]


class ExecuteCodeEvent(TypedDict):
    """One execute_code run (programmatic tool calling sandbox).

    ``tool_calls`` is the per-tool call histogram — the primary signal for
    how the sandbox is actually used (real batch vs trivial 0-1 call script).
    """
    status: str  # success | error | timeout
    tool_calls_made: int
    tool_calls: NotRequired[dict[str, int]]
    code_chars: NotRequired[int]
    duration_ms: float
    stdout_chars: int
    exit_code: NotRequired[int | None]


class PostEditCheckEvent(TypedDict):
    """A post-edit linter ran after write_file/edit_file (see
    ``durin/agent/tools/post_edit_check.py``)."""
    path: str
    checker: str
    exit_code: int | None
    issue_lines: int
    duration_ms: float
    skipped_reason: NotRequired[str]


class ProcessSpawnEvent(TypedDict):
    """A background process was started via ``exec(background=true)``."""
    proc_id: str
    pid: int | None
    command_chars: int


class ProcessExitEvent(TypedDict):
    """A tracked background process exited (reader observed EOF)."""
    proc_id: str
    pid: int | None
    exit_code: int | None
    runtime_s: float
    output_chars: int


class ProcessKillEvent(TypedDict):
    """The ``process`` tool (or agent shutdown) killed a background
    process group."""
    proc_id: str
    pid: int | None
    force: bool


class ToolRepoOverviewEvent(TypedDict):
    path: str
    depth: int
    ecosystems: list[str]
    package_manager: NotRequired[str | None]
    dependency_files_count: int
    entrypoints_count: int
    structure_lines: int
    truncated: bool
    result_chars: int


class ToolListDirEvent(TypedDict):
    """``list_dir`` directory enumeration. ``displayed`` is what the
    model saw, ``total_before_cap`` includes the entries skipped by the
    ``max_entries`` cap (so dashboards can spot models that habitually
    list giant directories)."""
    path: str
    recursive: bool
    max_entries: int
    offset: NotRequired[int]
    displayed: int
    total_before_cap: int
    truncated: bool


class ToolWebSearchEvent(TypedDict):
    """``web_search`` dispatch — captures which provider actually served
    the call (brave / duckduckgo / tavily / etc.) and result size, so
    we can spot a provider silently degrading."""
    provider: str
    query_chars: int
    requested_count: int
    result_chars: int
    error: bool


class ToolWebFetchEvent(TypedDict):
    """``web_fetch`` content extraction. ``extractor`` is the layer
    that ultimately produced the result (``jina`` / ``readability`` /
    ``image_passthrough`` / ``validation`` / ``redirect_check``)."""
    extractor: str
    extract_mode: str
    result_chars: int
    error: bool
    is_image: bool


class ToolConvertToMarkdownEvent(TypedDict):
    """``convert_to_markdown`` document conversion — source format and
    output size, so we can see which formats get read and how large the
    returned markdown is (the runner spills oversized results)."""
    format: str
    size_chars: int
    outline_entries: int


class ToolTodoWriteEvent(TypedDict):
    """``todo_write`` list-replace operation. Counts let us see whether
    the model is actually advancing through todos vs. accumulating
    pending work — and whether the "at most one in_progress" coercion
    fired."""
    total: int
    pending: int
    in_progress: int
    completed: int
    coerced_multiple_in_progress: bool


class ToolNoteDecisionEvent(TypedDict):
    """A decision/finding was recorded via the note_decision tool (concern B)."""

    total: int


class DecisionLogCappedEvent(TypedDict):
    """Oldest decision-log entries dropped to keep the task-state anchor within caps."""

    dropped: int
    source: str  # "tool" | "auto"


class DecisionLogExtractedEvent(TypedDict):
    """Decisions auto-extracted from a compacted span into the task-state anchor (concern B)."""

    count: int
    session_key: str


class AskUserQuestionAskedEvent(TypedDict):
    """``ask_user_question`` tool surfaced a structured prompt to the
    user; the turn is paused awaiting their selection."""
    question_id: str
    question_chars: int
    option_count: int


class AskUserAnswerReceivedEvent(TypedDict):
    """Blocking ask_user (V2): the user's answer arrived in-turn and the
    tool resumed the same turn with it."""
    question_id: str
    wait_ms: int


class AskUserAnswerTimeoutEvent(TypedDict):
    """Blocking ask_user (V2): no answer within the window — the tool
    degraded to V1 yield semantics."""
    question_id: str
    timeout_s: int


class AskVisionStartEvent(TypedDict):
    """``interpret_image`` bridge tool dispatched a request to the
    vision aux-model."""
    aux_model: str
    image_bytes: int
    mime: str
    question_chars: int


class AskVisionErrorEvent(TypedDict):
    exception: str


class AskVisionEndEvent(TypedDict):
    response_chars: int
    had_content: bool


class AskAudioStartEvent(TypedDict):
    """``interpret_audio`` bridge tool dispatched a request to the
    audio aux-model."""
    aux_model: str
    audio_bytes: int
    format: str
    question_chars: int


class AskAudioErrorEvent(TypedDict):
    exception: str


class AskAudioEndEvent(TypedDict):
    response_chars: int
    had_content: bool


class SleepStartEvent(TypedDict):
    """``sleep`` tool entered a bounded wait. The tool yields the
    coroutine so other work can proceed while it sleeps."""
    requested_s: float
    actual_s: float
    clamped: bool
    reason: NotRequired[str | None]


class SleepCancelledEvent(TypedDict):
    elapsed_s: float
    reason: NotRequired[str | None]


class SleepEndEvent(TypedDict):
    elapsed_s: float
    reason: NotRequired[str | None]


# ===========================================================================
# Memory subsystem (Phase 1)
# ===========================================================================


class MemoryRecallEvent(TypedDict):
    """memory_search invocation. Logged once per call (not per result).

    Diagnostic fields (`strategy`, `duration_ms`, `total_candidates`)
    emit on every call. `keywords` carries the LLM-supplied hint string
    (None when omitted). `recovered_from` + `recovery_duration_ms` only
    emit on degraded runs — matches the tool response shape, which omits
    them on clean runs.
    """

    query: str
    scope: str
    level: str
    result_count: int
    strategy: str
    # The search pipeline alone (retrieval, fusion, reranks, sectioning),
    # timed on the worker thread; for scope='archive', the walk and match
    # over the archived files.
    duration_ms: float
    total_candidates: int
    # The tool's work after the pipeline returns: hit conversion (entity
    # pages read from disk), per-source cap, in-context dedup, rendering and
    # the alias lookups for the ranking labels.
    postprocess_duration_ms: NotRequired[float]
    # Wall time from the call's start to this row, including the wait for a
    # worker thread; at least `duration_ms + postprocess_duration_ms`.
    total_duration_ms: NotRequired[float]
    skill_result_count: NotRequired[int]
    keywords: NotRequired[str | None]
    # Hits collapsed to pointer lines because their rendered content was
    # already in the caller's hot layer. 0 when nothing deduped or when
    # dedup is off (subagent scope).
    in_context_deduped: NotRequired[int]
    recovered_from: NotRequired[list[str]]
    recovery_duration_ms: NotRequired[float]
    # The grep leg's walk: files it read (not held by the FTS index, or
    # newer on disk than indexed) and files it skipped as covered.
    grep_scanned: NotRequired[int]
    grep_skipped: NotRequired[int]
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]
    # True when the automatic per-turn memory prefetch's own search produced
    # this row, rather than a memory_search the model called itself.
    prefetch: NotRequired[bool]
    # `len(sectioned_rendered)` — the actual size of the text the LLM
    # received, after the per-hit excerpt cut and per-response budget
    # (`MemorySearchConfig.warm_excerpt_chars` / `warm_max_chars`) apply.
    rendered_chars: NotRequired[int]


class MemoryPrefetchEvent(TypedDict):
    """Outcome of the automatic memory search that runs before the model
    sees a user message. One row per user turn. ``skipped`` names why no
    block was injected (disabled / backoff / command_or_empty / short /
    non_interactive / no_index / no_tool / timeout / error / no_hits);
    absent when hits landed. ``backoff`` is the window after a timeout or an
    error during which the search is not attempted again. ``hits`` counts
    what the model can actually see: the tool's uncut total, unless the
    rendered block was cut at ``max_chars``, in which case it is how many
    hits' markers survived the cut — a truncated block always sets
    ``truncated`` to True."""

    session_key: str
    hits: int
    chars: int
    duration_ms: int
    skipped: NotRequired[str]
    truncated: NotRequired[bool]


class MemoryEagerSurfaceEvent(TypedDict):
    """A session's frozen eager memory surface (pinned block + hot layer) was
    (re)rendered from disk and stored, so every later build of the session
    can reuse it verbatim instead of re-reading the workspace (see
    ``AgentLoop._freeze_eager_surface``). One row per freeze, never per turn
    — a turn that reused an existing snapshot emits nothing here.

    ``reason`` names the boundary that made this build render live instead
    of reusing a stored snapshot: ``first_build`` (the session had none yet),
    ``new`` (``/new`` cleared the prior one), ``compaction`` (a compaction
    round dropped it), ``refresh_window`` (``memory.eager_surface.
    refresh_after_min`` expired it), or ``corrupt`` (the stored value failed
    to parse). ``turn`` is the 1-based message ordinal
    this freeze was taken on, counted over the session's full history."""

    reason: Literal["first_build", "new", "compaction", "refresh_window", "corrupt"]
    turn: int
    pinned_chars: int
    hot_chars: int
    session_key: str


class MemoryIngestEvent(TypedDict):
    """memory_ingest invocation that copied an external artifact into ingested/."""

    entry_id: str
    size_bytes: int
    suffix: str
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryForgetEvent(TypedDict):
    """memory_forget invocation that archived an entry + dropped its index rows."""

    uri: str
    class_name: str
    reason: str
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryEmbeddingLoadEvent(TypedDict):
    """Embedding model loaded into memory. Logged once per process lifetime."""

    model: str
    duration_ms: float
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryEmbeddingEmbedEvent(TypedDict):
    """Embedding call. One event per batch (not per text)."""

    model: str
    batch_size: int
    duration_ms: float
    isolation: str
    rss_bytes: int | None
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryRecallVectorEvent(TypedDict):
    """Vector retrieval path inside memory_search. Logged once per call.

    Separate from ``memory.recall`` (the generic grep-or-vector summary
    event) so dashboards can split latency / hit count by strategy.

    Entity-aware ranking telemetry piggy-backs on this event instead of
    duplicating into ``memory.recall.entity_aware`` so consumers can
    correlate distance-based vs entity-boosted retrieval on a single record.
    """

    query: str
    scope: str
    embedding_model: str
    hit_count: int
    duration_ms: float
    # The prefilter applied to the vector table, empty when none.
    predicate: str
    # Entity-aware ranking fields. NotRequired so the schema accepts older
    # events that pre-date the entity-aware wiring.
    ranking: NotRequired[str]                 # "default" | "entity_aware"
    query_entities_count: NotRequired[int]
    reordered: NotRequired[bool]              # True if top-1 changed pre/post rerank
    top_1_id_before: NotRequired[str]
    top_1_id_after: NotRequired[str]
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]
    # True when the automatic per-turn memory prefetch's own search produced
    # this row, rather than a memory_search the model called itself.
    prefetch: NotRequired[bool]


class MemoryDreamStartEvent(TypedDict):
    """A dream pass began. Emitted by the new extract / refine passes
    (``dream_passes.py``). ``kind`` is ``"extract"`` or ``"refine"``."""

    kind: str
    session_key: NotRequired[str | None]


class MemoryDreamEndEvent(TypedDict):
    """A dream pass completed.

    ``kind`` names the pass — today ``"extract"``, ``"refine"``,
    ``"derived_from"`` and ``"session_summary"``; ``duration_ms`` is always
    present, the rest are per-pass. The extract pass sets
    ``entities_consolidated`` / ``entities_discovered`` / ``skill_signals`` /
    ``entities_failed`` / ``sessions`` / ``yielded`` (``yielded=True`` when the
    ``max_seconds_per_run`` cap was hit and the cursor will resume next time)
    and its coverage: ``pieces`` / ``span_chars`` / ``sent_chars`` — the
    pieces of user and assistant text the session cursors moved past, their characters,
    and how many of those characters the stage prompts carried;
    the refine pass sets ``merged`` / ``kept`` / ``candidates`` (and
    ``judge_reasoning_effort`` when the first judge has its own setting); the
    derived_from and session-summary passes set ``sessions`` / ``yielded`` /
    ``errors``, the derived_from pass adds ``links`` and the session-summary
    pass adds ``written`` / ``skipped``.
    """

    kind: str
    judged: NotRequired[int]  # refine: pairs the judge answered this run
    stop_reason: NotRequired[str | None]  # refine: "max_seconds" | "judge_unavailable" when yielded
    skipped: NotRequired[dict[str, int]]  # refine: pairs not judged this run, counted by reason
    judge_reasoning_effort: NotRequired[str]  # refine: the first judge's thinking effort, present only when auto_absorb.judge_reasoning_effort is set
    duration_ms: int
    entities_consolidated: NotRequired[int]
    entities_discovered: NotRequired[int]  # extract: pages the discovery stage wrote for entities the agent never upserted
    skill_signals: NotRequired[int]  # extract: skill corrections/gaps logged as observations in hindsight
    entities_failed: NotRequired[int]  # extract: sessions that raised or stopped at a failed model call
    sessions: NotRequired[int]
    yielded: NotRequired[bool]
    pieces: NotRequired[int]  # extract: pieces of user/assistant text read and marked done
    span_chars: NotRequired[int]  # extract: characters in those pieces
    sent_chars: NotRequired[int]  # extract: characters of them the stage prompts carried
    merged: NotRequired[int]
    kept: NotRequired[int]
    candidates: NotRequired[int]
    links: NotRequired[int]  # derived_from: entities linked to the document they were distilled from
    errors: NotRequired[int]  # derived_from / session_summary: sessions the pass skipped after an exception
    written: NotRequired[int]
    skipped: NotRequired[int]


class MemoryAbsorbJudgedEvent(TypedDict):
    """LLM-judge ran on an alias-overlap candidate pair.

    Emitted for every candidate that survived the cross-type filter
    and the run-scoped quarantine — i.e. every pair that actually reached
    the LLM. Use for tuning ``confidence_threshold`` against the
    empirical distribution of confidences.
    """

    canonical: str  # ref of the page picked as canonical (slug winner)
    absorbed: str   # ref of the page that would be absorbed
    verdict: str    # "same" | "different" | "related" | "unclear"
    confidence: int  # 0-100
    # Semantic candidates only: whether the two names show structural overlap
    # (a shared token, or one compact name inside the other); None for
    # alias-overlap pairs. Lets the name signal be measured against verdicts.
    name_overlap: NotRequired[bool | None]
    duration_ms: float
    entity_type: NotRequired[str]  # both pages share the type (cross-type pairs are filtered)
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryAbsorbAutoMergedEvent(TypedDict):
    """Auto-absorb actually ran a merge.

    Emitted after :meth:`EntityAbsorption.absorb` succeeds via the
    auto-trigger path. ``sha`` points to the merge commit (empty
    when the absorb was a no-op because the absorbed page was already
    archived — rare, only happens under racy concurrent triggers).
    """

    canonical: str
    absorbed: str
    confidence: int
    sha: str  # empty when absorb returned None (idempotent no-op)
    entity_type: NotRequired[str]  # both pages share the type (cross-type pairs are filtered)
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryAbsorbAutoResolvedEvent(TypedDict):
    """The dream applied a judge's non-merge resolution to a colliding pair
    on its own — the judge was at least ``resolve_threshold`` confident.

    Emitted by the refine pass and by ``durin memory rereview`` after the
    resolution was written. ``canonical`` / ``absorbed`` are the pair as
    judged (before any rename); ``renamed`` lists the refs that got a
    clearer key.
    """

    canonical: str
    absorbed: str
    kind: str  # "disambiguate" (alias ownership) | "relate" (plus a typed edge)
    confidence: int  # the deciding judge's, 0-100
    renamed: list[str]


class MemoryAbsorbJudgeUnavailableEvent(TypedDict):
    """The refine pass stopped for this run because the judge's provider
    failed several calls in a row (a dead key, an outage, a rate-limit
    storm) — a property of the moment, so nothing is cached and the
    remaining candidates wait for the next run."""

    consecutive_failures: int
    error_head: str
    judged: int
    remaining: int


class MemoryAbsorbSkippedEvent(TypedDict):
    """Auto-absorb considered a candidate but did not merge.

    Written for a skip that is news about this run: ``load_failed``,
    ``quarantine``, ``judge_error``, ``cached_error``, ``merge_failed`` and a
    pair tombstoned while the run was going. A skip that is the pair's settled
    state — ``cross_type``, ``tombstoned``, ``user_managed``,
    ``cached_verdict`` — repeats for the same pair every run, so it writes no
    event: the refine ``memory.dream.end`` counts every skip by reason in
    ``skipped``.

    Reasons:

    - ``"cross_type"``: candidate refs span different entity types
      (e.g. person:marcelo vs project:marcelo) — filtered before judge.
    - ``"tombstoned"``: the user previously rejected this pair
      (recorded in ``.refine_tombstones.json``).
    - ``"load_failed"``: one or both entity pages could not be loaded from disk.
    - ``"user_managed"``: either page is ``author == "user_authored"``.
    - ``"quarantine"``: at least one page was created at/after the run start
      (the run never merges its own fresh output).
    - ``"judge_error"``: the judge raised ``JudgeError`` (unparseable verdict
      after all retries) and the pair was skipped for this run.
    - ``"cached_error"``: the pair's judge reply could not be parsed on an
      earlier run and its recheck cooldown (``auto_absorb.recheck_days``)
      has not expired.
    - ``"cached_verdict"``: an earlier run judged this exact pair "different"
      and neither page's judgment-bearing content (nor the judge template or
      model) has changed since — the verdict cache answers instead of the LLM.

    Declined verdicts ("different" / "related" / "unclear" / below-threshold
    "same") are not skips — they show up in ``memory.absorb.judged`` instead.
    """

    canonical: str
    absorbed: str
    confidence: NotRequired[int]  # never emitted today — skips fire before a usable verdict
    reason: str
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryAbsorbRevertedEvent(TypedDict):
    """A previously auto-absorbed merge was reverted.

    Emitted from ``durin memory revert`` when the target commit's
    trailers include ``Reason: auto``. This is the "regret rate"
    signal — high revert rate suggests the threshold is too low or
    the judge is too permissive for this workspace's content.
    """

    canonical: str
    absorbed: str
    original_sha: str  # the auto-merge commit being undone


class MemoryAbsorbEscalatedEvent(TypedDict):
    """A borderline pair was handed to the Tier-2 sub-agent judge.

    Emitted after the bounded sub-agent returns a verdict, before the
    merge/keep decision. Use to track escalation rate and Tier-2 outcomes.
    """

    canonical: str
    absorbed: str
    verdict: str   # "same" | "different" | "related" | "unclear"
    confidence: int  # 0-100


class MemoryAbsorbEscalationFailedEvent(TypedDict):
    """The Tier-2 sub-agent judge raised for a borderline pair — no verdict
    came back (the usual cause: the envelope was missing after the agent's
    iteration budget). The pair keeps its Tier-1 verdict, is flagged for
    review and is held by the verdict cache for the recheck cooldown.
    Use to measure how often escalation produces nothing.
    """

    canonical: str
    absorbed: str
    verdict: str   # the Tier-1 verdict kept: "unclear", a borderline "same", or an unsure proposal's verdict
    confidence: int  # the Tier-1 confidence, 0-100
    error: str  # head of the exception message


class MemoryAbsorbPersonResolvedEvent(TypedDict):
    """A person decided a flagged memory pair (the Pending page or the API),
    recorded next to what the judge proposed and how sure it was. Use to see
    how often people follow each judge's proposals, and at what confidence,
    before moving the dream's confidence floors."""

    ref_a: str
    ref_b: str
    action: str  # "accept" | "merge" | "separate" | "disambiguate" | "relate"
    verdict: str | None  # the judge's verdict on the flagged pair
    confidence: int | None  # the judge's confidence, 0-100
    source: str | None  # "tier1" | "tier2" | "rereview"
    proposal: str | None  # the proposal's kind, None when the judge proposed nothing
    followed: bool  # applied the proposal, or made the same kind of change
    session_key: NotRequired[str | None]
    iteration: NotRequired[int]


class MemoryAbsorbEscalationCappedEvent(TypedDict):
    """A borderline pair was NOT escalated because the run hit its per-run
    Tier-2 ceiling. The pair keeps the cheap verdict. Use to detect a run
    that needs a higher ceiling or fewer borderline pairs."""

    canonical: str
    absorbed: str


class MemoryDreamPatchAppliedEvent(TypedDict):
    """The extract dream applied attributes to one entity (one emit per entity).

    Reuses the legacy event name so existing dashboards keep counting
    consolidations. ``source_ref`` is the session-turn marker the attributes
    were extracted from.
    """

    entity_ref: str
    ops_applied: int  # number of attributes applied
    trigger: str  # "extract"
    committed: bool
    source_ref: str


class MemoryDreamDiscoverEvent(TypedDict):
    """The extract dream's mention-discovery stage processed one session.

    It found durable facts about entities the agent did NOT upsert and
    wrote them as dream-authored pages. ``proposed`` is what the LLM
    returned; ``written`` is what was committed (new/updated entities);
    ``skipped`` were dropped as already-handled or tombstoned. Lets
    dashboards measure discovery precision over time.
    """

    proposed: int
    written: int
    skipped: int
    refs: list[str]  # the entity refs written


class MemoryDreamLearningsEvent(TypedDict):
    """The extract dream's learnings-sweep stage processed one session.

    It found durable preferences and corrections in conversation turns and
    wrote them as feedback/stance/practice entities. ``proposed`` is what the
    LLM returned (before type-guard filtering); ``written`` is what was
    committed. Lets dashboards measure learnings precision over time.

    ``reasked`` is how many existing pages a learning resolved to without the
    answer having been shown their body. Above zero, the span was asked a
    second time with those pages shown, so it also counts the extra calls.
    """

    proposed: int
    written: int
    refs: list[str]  # the entity refs written
    reasked: NotRequired[int]


class MemoryDreamRunSummaryEvent(TypedDict):
    """A whole dream run finished — one summary entry per run.

    Emitted by the cron dream handler after all passes complete so the Dream
    feed always shows that a run happened and what it did, even when nothing
    changed: an empty run still leaves a "ran — no new changes" entry instead of
    silently updating only the last-run timestamp. Counts are the headline pass
    stats; per-item detail comes from the individual memory.dream.* events.
    """

    sessions: int          # new sessions the extract pass processed
    entities: int          # entity attribute updates written this run
    merged: int            # entities auto-merged by the refine pass
    skills_created: int    # NEW skills authored by the skill-extract pass
    skills_improved: int   # existing skills edited by the curation pass


class MemoryEntityRelationCapWarnedEvent(TypedDict):
    """An entity write took its relation count across the soft cap (50). The
    write proceeded (alert-only); this event lets dashboards spot mega-hub
    formation before sub-paging becomes necessary.
    """

    entity_ref: str
    current_count: int  # relations before this write
    new_count: int  # relations after this write
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryEntityRelationCapRejectedEvent(TypedDict):
    """An entity write crossed the hard relation cap (200). This is
    ALERT-ONLY — the write is NOT blocked and no relation is dropped;
    the event is the operator signal that an entity has grown a
    pathological number of relations.
    """

    entity_ref: str
    current_count: int  # relations before this write
    new_count: int  # relations after this write
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryIndexWriteEvent(TypedDict):
    """One upsert into the FTS5 lexical index.

    Fires per file written, so dashboards can detect bursty writes
    (e.g., during a drift-repair sweep or many skill edits) vs
    steady-state agent activity. ``index`` is either ``"fts"``
    (lexical) or ``"lancedb"`` (vector); only ``"fts"`` is emitted
    today since `reindex_one_file` only writes the FTS row.

    ``trigger`` + ``duration_ms`` enable dashboards to measure
    index write latency and split watcher steady state from
    `forget` / `drift_repair` / `skill_store` bursts.
    """

    uri: str
    index: str  # "fts" | "lancedb"
    op: str  # "upsert" | "delete"
    trigger: str  # "watcher" | "drift_repair" | "forget" | "skill_store"
    duration_ms: float
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryIndexRebuildEvent(TypedDict):
    """A full index rebuild completed.

    Emitted by ``durin reindex``. ``target`` is ``"fts"``,
    ``"lancedb"``, or ``"all"``. ``indexed`` + ``errors`` mirror
    :class:`durin.memory.indexer.IndexStats`.
    """

    target: str
    indexed: int
    errors: int
    duration_ms: float
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryIndexStalenessDetectedEvent(TypedDict):
    """The on-disk index disagrees with the markdown source.

    Emitted by the health-check cron when it spots a uri whose
    ``fts_meta.mtime`` lags behind the file's mtime, or a file under
    ``memory/`` that has no row in the index. ``reason`` captures the
    detection signal so dashboards can split "missing row" vs "stale
    mtime" trends.

    ``delta_seconds`` carries the staleness magnitude
    (``current_file_mtime - indexed_mtime``) but only on
    ``reason='mtime_lag'`` — the other two reasons have no
    indexed_mtime to compare against. Dashboards graph p50/p95 of
    ``delta_seconds`` to detect watcher gap regressions. Note that
    recovery latency (write_time - detect_time) and staleness magnitude
    are different metrics.
    """

    uri: str
    reason: str  # "missing_row" | "mtime_lag" | "row_for_missing_file"
    delta_seconds: NotRequired[float]
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


MemoryIndexBackfillEvent = TypedDict(
    "MemoryIndexBackfillEvent",
    {
        # ``class`` is a reserved word, hence the functional TypedDict
        # syntax instead of the usual class-based one.
        "class": str,
        "count": int,
        "duration_ms": float,
        "iteration": NotRequired[int],
        "session_key": NotRequired[str | None],
    },
)
"""One class's slice of an incremental vector backfill.

Emitted by :func:`durin.memory.indexer.backfill_missing_vectors` — run
from the file watcher's worker thread on start — for every memory
class where it embedded at least one entry that had an FTS row but no
vector row yet (a gap left by upgrades or by writes that happened
before an embedding model was configured). ``count`` is the number of
entries embedded for ``class`` in this run.
"""


class MemoryRecallLexicalEvent(TypedDict):
    """One FTS5 lexical search ran.

    ``route`` is the value of
    :class:`durin.memory.query_router.LexicalRoute`
    (``unicode61`` | ``trigram`` | ``like_substring``). Dashboards
    use ``route`` distribution + ``hit_count`` to spot when CJK
    queries are falling into the LIKE fallback instead of trigram.
    """

    route: str
    query_chars: int
    cjk_chars: int
    hit_count: int
    # Count of required terms (quoted phrases + every `keywords` token) —
    # the AND-joined part of the expression build_fts_expression built.
    required: int
    # Count of loose, OR-joined terms — the bm25-ranked part of the
    # expression.
    optional: int
    duration_ms: float
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]
    # True when the automatic per-turn memory prefetch's own search produced
    # this row, rather than a memory_search the model called itself.
    prefetch: NotRequired[bool]


class MemoryRecallRRFEvent(TypedDict):
    """Cross-source RRF fusion completed.

    Logs the per-source contribution so dashboards can see whether the
    vector / lexical / grep paths each surfaced anything. ``boosted``
    is True when the caller passed ``keywords`` and the lexical weight
    was bumped to 2.5.
    """

    vector_count: int
    lexical_count: int
    grep_count: int
    fused_count: int
    boosted: bool
    duration_ms: float
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]
    # True when the automatic per-turn memory prefetch's own search produced
    # this row, rather than a memory_search the model called itself.
    prefetch: NotRequired[bool]


class MemoryRecallGrepVerifyEvent(TypedDict):
    """Grep-verify boost step completed.

    Emitted when the pipeline literally re-verified vector-sourced
    hits that the lexical top-50 missed. ``candidates`` is how many
    hits were checked; ``verified`` how many literally matched and
    received the lexical-grade contribution.
    """

    candidates: int
    verified: int
    duration_ms: float
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]
    # True when the automatic per-turn memory prefetch's own search produced
    # this row, rather than a memory_search the model called itself.
    prefetch: NotRequired[bool]


class MemoryRecallRerankEvent(TypedDict):
    """Cross-encoder rerank step completed.

    Emitted whenever the opt-in reranker ran. ``output_count``
    reflects the candidates carried forward (the reordered top-50).
    ``blend_alpha`` is the CE weight in the RRF/CE blend (0.0 when the
    CE fell through); ``fallback`` is True when the CE failed to score
    and the RRF order was kept verbatim.
    """

    input_count: int
    output_count: int
    duration_ms: float
    blend_alpha: NotRequired[float]
    fallback: NotRequired[bool]
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]
    # True when the automatic per-turn memory prefetch's own search produced
    # this row, rather than a memory_search the model called itself.
    prefetch: NotRequired[bool]


class MemoryRecallFailureEvent(TypedDict):
    """A search-path component failed and the pipeline recovered or degraded.

    Emitted once per `run_search_pipeline` invocation where at least
    one of the safe wrappers (`_safe_vector_search`,
    `_safe_lexical_search`, `_safe_grep_fallback`) caught an
    exception. ``component`` carries the comma-separated list of
    affected sources; ``degraded_to`` describes which sources still
    produced hits.

    ``recovery_succeeded`` is True iff the pipeline returned a
    non-empty result set despite the failure — i.e. the surviving
    sources covered the loss. False means everything failed AND no
    hits surfaced (rare; usually one source's failure is masked by
    the others).
    """

    component: str  # comma-joined affected sources
    recovery_attempted: bool
    recovery_succeeded: bool
    recovery_duration_ms: float
    degraded_to: str  # one of: vector_only | lexical_only | grep_only | none | full
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemorySkillMissEvent(TypedDict):
    """A `kinds="skill"` memory_search returned zero results.

    The skill-retrieval analogue of ``memory.search.failure``: emitted
    once per skill-targeted query that surfaced nothing. ``had_skill_candidate``
    is True when the workspace DOES contain skills on disk — i.e. a real
    silent-miss worth investigating (skills exist but none were retrieved),
    versus an expected empty (no skills authored yet).
    """

    query: str
    result_count: int
    had_skill_candidate: bool
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryHealthCheckEvent(TypedDict):
    """One health-check tick completed.

    ``status`` is the aggregate label (``ok`` / ``degraded`` /
    ``critical``); ``components`` carries per-probe status
    (``fts`` / ``lance`` / future additions).

    ``tick_id`` (per-tick UUID hex) and ``duration_ms`` (wall-clock of
    the tick) are required fields enabling log correlation and latency
    tracking.
    """

    tick_id: str
    status: str
    components: dict[str, str]
    drift_count: int
    duration_ms: float
    errors: NotRequired[dict[str, str]]
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryHealthCriticalEvent(TypedDict):
    """A component crossed the consecutive-failure threshold.

    Emitted once per component per failure burst. Reset on the next
    successful tick.

    ``manual_recovery_hint`` carries the CLI command an operator runs
    to rebuild the failed component (informational; nothing executes
    it automatically).
    """

    component: str
    consecutive_failures: int
    last_error: str
    manual_recovery_hint: str
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryFallbackToolUsedEvent(TypedDict):
    """Agent invoked a non-memory tool (grep / list_dir / read_file /
    etc.) while a memory-enabled workspace was active.

    The agent's fallback is rational — try the curated tool, fall back
    to raw search — but a high rate masks a memory_search recall gap.
    This event lets dashboards quantify the fallback rate longitudinally
    without re-instrumenting per-tool.

    ``is_bench_relevant`` is True when the tool is one of the
    filesystem-scanning fallbacks (grep / list_dir / read_file /
    edit_file / exec / write_file). Other non-memory tools (web_*,
    message, etc.) emit too but with the flag False so analysis
    can filter.
    """

    tool_name: str
    is_bench_relevant: bool
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryHotLayerFailureEvent(TypedDict):
    """Hot-layer assembly failed for one component.

    The hot layer renders five sections (identity / canonical / fragments /
    headlines / types). If any section's disk read or parse raises,
    the renderer logs this event and degrades that section to empty so
    the agent prompt still builds. The whole layer never fails hard.

    ``component`` identifies which section degraded. For per-page parse
    failures (one malformed entity page in an otherwise-healthy walk),
    the value includes the filename suffix (e.g.
    ``"canonical_blocks:broken.md"``) so dashboards can tell systemic
    failures apart from one-off bad files.
    """

    component: str  # "canonical_blocks" | "fragment_blocks" | "identity" |
                    # "headlines" | "types" | "canonical_blocks:<file>"
    error: str
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryDreamSkillExtractEvent(TypedDict):
    """One skill-extract pass of the dream: what it wrote, or why it did not run.

    ``skipped`` marks a pass that made no model call: ``"no_gaps"`` when no
    open gap was seen often enough to author from, ``"unchanged"`` when its
    whole request (messages, tool schemas, model) matched the last completed
    run's. On a pass that did run, ``stop_reason`` is the agent runner's stop
    reason (``"completed"`` for an answer, ``"error"`` for a provider failure,
    ``"max_iterations"`` for a budget stop, among the runner's others), or
    ``"exception"`` when the run raised — so a failed night reads apart from
    one that found nothing."""

    skills_touched: int
    gaps_closed: NotRequired[int]
    # Open gaps not handed to the pass: seen on too few occasions so far.
    gaps_waiting: NotRequired[int]
    # Gaps closed because the pass was handed them repeatedly and authored none.
    gaps_given_up: NotRequired[int]
    # Gaps closed because the pass found an installed skill already covers them.
    gaps_covered: NotRequired[int]
    duration_ms: NotRequired[int]
    stop_reason: NotRequired[str]
    skipped: NotRequired[str]  # "no_gaps" | "unchanged"


class MemoryDreamSkillSignalsEvent(TypedDict):
    """The extract dream's skill-signal stage (stage 3) logged correction/gap
    observations from a session's turns in hindsight. ``proposed`` is what the
    LLM returned; ``logged`` is what was written to the observation queue;
    ``gaps_matched`` is how many proposed gaps were recognised as a flagged
    gap under another name and logged under that gap's name. Lets dashboards
    measure skill-signal precision over time."""

    proposed: int
    logged: int
    gaps_matched: NotRequired[int]
    skills: NotRequired[list[str]]


class MemoryDreamMaxSecondsReachedEvent(TypedDict):
    """A pass hit ``memory.dream.max_seconds_per_run`` and yielded. The
    extract pass resumes by per-session cursor; the refine pass by its
    verdict cache (``judged`` so far, ``remaining`` candidates); the skill
    review passes leave the ``remaining`` skills unstamped for the next run."""

    kind: str  # "extract" | "refine" | "curation" | "suggestions"
    max_seconds: int
    elapsed_ms: int
    sessions_done: NotRequired[int]
    judged: NotRequired[int]
    remaining: NotRequired[int]


class MemoryDreamThrottledEvent(TypedDict):
    """A reactive dream trigger (post_compaction / session_close) was skipped
    by the in-process gate — ``reason`` is ``"locked"`` (a pass was already
    running) or ``"throttled"`` (one ran within min_seconds_between_runs)."""

    trigger: str
    reason: str
    # Present when reason == "low_memory": the reactive memory gate skipped
    # the spawn because system available memory was under the configured floor.
    available_mb: NotRequired[float]


class MemoryDreamRssEvent(TypedDict):
    """Per-pass memory waypoint emitted by the dream worker: its own resident
    set and its children's (embedding pool workers) after a heavy pass."""

    phase: str
    rss_mb: float
    children_mb: float


class MemoryDreamRssKillEvent(TypedDict):
    """The supervisor's RSS watchdog terminated a dream worker tree that
    crossed the configured cap — the run retries on a later trigger."""

    trigger: str
    mode: str
    rss_mb: float
    cap_mb: float


class MemoryEmbeddingPoolFallbackEvent(TypedDict):
    """The embedding worker pool broke and the provider degraded to inline
    embedding for the life of the process — arena containment is lost."""

    model: str


class MemoryEmbeddingServiceFallbackEvent(TypedDict):
    """The standing embedding server was discovered but unreachable; the
    provider degraded to its own worker pool for the life of the process —
    the shared-model saving is lost until restart."""

    model: str


class MemoryIndexCompactedEvent(TypedDict):
    """Nightly LanceDB table maintenance ran. ``mode`` is ``optimized`` (the
    normal path) or ``rebuilt`` (the fragment rewrite corrupted the vector
    read path and the table was re-created from its current rows); when
    ``compacted`` is false, ``reason`` says why. ``attempts`` counts the
    rewrite attempts (a live writer's commit during the rewrite is retried
    after the table goes quiet) and ``quiet_wait_ms`` the time spent waiting
    for it to go quiet."""

    compacted: bool
    mode: NotRequired[str]
    versions_before: NotRequired[int]
    versions_after: NotRequired[int]
    reason: NotRequired[str]
    duration_ms: NotRequired[int]
    attempts: NotRequired[int]
    quiet_wait_ms: NotRequired[int]


class GatewayMemoryEvent(TypedDict):
    """Periodic footprint snapshot of the gateway process (boot + every few
    minutes): resident set, children total, threads, gc generation sizes,
    the glibc allocator's live-vs-retained split, and host total/available
    memory for headroom context."""

    rss_mb: float
    children_mb: float
    threads: int
    gc_counts: list[int]
    # glibc allocator view (0.0 = not glibc/unknown): rss far above
    # malloc_in_use_mb means the allocator retains freed pages — allocator
    # retention, not object growth. malloc_system_mb and malloc_free_mb keep
    # counting pages a trim returned; malloc_resident_mb is the part of
    # malloc_system_mb in RAM, so malloc_resident_mb - malloc_in_use_mb is
    # the freed memory still resident (0.0 = residency unreadable).
    malloc_system_mb: float
    malloc_in_use_mb: float
    malloc_free_mb: float
    malloc_resident_mb: float
    # Resident memory outside glibc malloc (rss minus malloc_resident_mb;
    # 0.0 = unknown): CPython object arenas, native libraries' own mappings,
    # thread stacks, code. Growth here is out of the janitor's reach.
    non_malloc_mb: float
    total_mb: float
    available_mb: float


class GatewayMemoryTrimEvent(TypedDict):
    """The malloc janitor called malloc_trim(0): the freed memory glibc
    arenas keep resident grew, since the last trim, to its share of the live
    heap, or a trim was requested right after a voice engine unload
    (``forced``). ``retained_mb`` is the arenas' freed total as mallinfo2
    books it (pages already returned included), ``grown_mb`` the resident
    freed memory that piled up since the last trim. The rss before/after pair
    is the observed effect; ``released`` is glibc's own flag, which stays
    true even when the pages it touched were already returned."""

    rss_before_mb: float
    rss_after_mb: float
    retained_mb: float
    grown_mb: float
    forced: bool
    released: bool


class MemoryDreamRuleProposalsEvent(TypedDict):
    """The nightly pass looked for shorter versions of the pinned rules.

    ``asked`` is how many rules were sent to the model (only a rule whose
    current version had not been looked at, nor rejected by a person);
    ``proposed`` how many of those got a proposal that saves enough;
    ``dropped`` how many earlier proposals were dropped because their rule
    changed or is no longer pinned; ``pending`` how many wait on a person.
    """

    pinned: int
    asked: int
    proposed: int
    dropped: int
    pending: int
    duration_ms: int


class MemoryDreamAlwaysOnEvent(TypedDict):
    """The always_on distillation pass curated the pinned guidance set.

    ``selected`` items are kept always_on (fit the token budget); ``pruned``
    were ranked but not pinned, ``oversized`` of them because one page costs
    more than the per-rule ceiling; ``dropped`` were removed by the
    contradiction judge; ``tokens`` is the budget consumed by the selected set; ``changed``
    is the number of pages whose flag the run set or cleared — zero when
    no page's content changed since the run before. ``selected`` and
    ``tokens`` include the pages a person pinned, which the pass counts first
    and never sets or clears; ``person`` is how many those are.
    """

    selected: int
    person: NotRequired[int]        # of ``selected``, pinned by a person
    over_budget: NotRequired[bool]  # the pages people pinned exceed the budget
    pruned: int
    oversized: int
    dropped: int
    tokens: int
    changed: int
    duration_ms: int


class MemoryDreamFlaggedEvent(TypedDict):
    """A pair was flagged for the user to decide: the Tier-2 agent investigated
    it without settling it; a borderline pair was capped before Tier-2 ran (see
    ``memory.absorb.escalation_capped``) or its Tier-2 judge failed, and kept
    the cheap Tier-1 verdict; a confident proposal the dream may not apply on
    its own; a resolution whose apply failed; or ``durin memory rereview``'s
    proposal.  ``canonical`` and ``absorbed`` are the two refs the judge
    examined; the pair is stored in ``.flagged_pairs.json`` for future review.
    Fires inside ``add_flagged`` so it is always consistent with the on-disk
    record."""

    canonical: str
    absorbed: str


class MemoryDreamParseFailureEvent(TypedDict):
    """A dream-pass LLM response could not be parsed at all.

    Distinct from a valid-but-empty response: this fires only when the
    output is unloadable JSON or the wrong top-level type after fence
    stripping and repair. Without it, "model returned garbage" is
    indistinguishable from "nothing to extract" — the pass silently
    yields nothing and the per-session cursor still advances.
    """

    stage: str  # "extract" | "discover" | "learnings" | "derived_from" | "curation" | "suggestions" | "absorb_judge" | "tier2_judge"
    source: NotRequired[str | None]  # entity ref, session stem, or a judged pair "a|b"
    raw_head: str  # first 200 chars of the raw response
    raw_tail: NotRequired[str]  # last 200 chars: a cut answer stops mid-value
    raw_len: NotRequired[int]  # length of the raw response in chars
    finish_reason: NotRequired[str]  # the provider's, when the caller has it ("length" = cut at the output limit)
    error: NotRequired[str]  # the parser's error, first 200 chars, when the caller has one
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class AuxInvokeFailureEvent(TypedDict):
    """A purpose-resolved auxiliary LLM invoke raised.

    The aux consumers (dream passes, skill security judge, composition gate)
    are failure-open by design — a broken judge or dream model degrades
    gracefully per call. This event is what keeps that degradation visible:
    it names the (provider, model) pair that failed so a misconfigured
    specific-model knob surfaces instead of failing silently forever
    (pairs with `durin doctor`'s "specific models" check).
    """

    purpose: str  # "memory" | "judge"
    provider: NotRequired[str | None]
    model: NotRequired[str | None]
    error_head: str  # first 200 chars of the raised error


class MemoryDreamVectorUnavailableEvent(TypedDict):
    """A dream run started with vector memory enabled but no vector backend.

    Emitted once per run by ``dream_vector_index`` when lancedb is not
    importable while ``memory.enabled`` is true: semantic dedup (refine +
    discovery) degrades to alias matching for that run. Without this event,
    "no duplicates found" and "no vectors to find them with" are
    indistinguishable. A deliberate ``memory.enabled = false`` stays silent.
    """

    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class MemoryPinSetEvent(TypedDict):
    """The agent recorded a person's wish to pin or unpin a guidance page
    (``memory_upsert_entity`` with ``pinned``). ``applied`` is false when the
    choice was refused; ``error`` then says why (``over_budget``,
    ``not_eligible``, ``not_found``)."""

    ref: str
    pinned: bool
    applied: bool
    error: NotRequired[str | None]


class MemoryUpsertEntityEvent(TypedDict):
    """memory_upsert_entity tool write (entity page authored/extended)."""

    ref: str
    committed: bool
    retries: int


# ===========================================================================
# Skill loop (use / observe / curate / suggest)
# ===========================================================================


class SkillUsedEvent(TypedDict):
    """The agent touched a skill during a turn (view/read/edit/run).

    Emitted once per entry in ``extract_skill_calls`` output, right after
    ``_state_save`` records it into ``session.metadata["skill_calls"]``.
    """

    skill: str
    op: str  # "view" | "read" | "edit" | "run"
    turn: int
    ok: NotRequired[bool]  # run only: the script's exit code was 0
    iteration: NotRequired[int]
    session_key: NotRequired[str | None]


class SkillObservationLoggedEvent(TypedDict):
    """A live skill observation was appended, bumped an existing OPEN record
    (dedup), reopened an APPLIED one whose issue came back, or was noted on
    a turned-down gap that stays closed. ``count`` is the record's count
    after this call."""

    skill: str
    kind: str
    dedup_bumped: bool
    count: int
    reopened: NotRequired[bool]
    closed: NotRequired[bool]


class SkillAuthoredEvent(TypedDict):
    """A skill was activated into the registry (quick write, draft publish, or backstop adoption)."""

    name: str
    actor: str  # "agent" | "user" | "curation" | "import"
    session: NotRequired[str | None]
    model: NotRequired[str | None]
    ramp: str  # "write" | "publish" | "backstop"
    composition: str  # "compliant" | "overridden"
    scan_verdict: NotRequired[str | None]  # "safe" for the write/publish ramps (every new skill is scanned); the backstop ramp reports the swept skill's "caution" / "dangerous"
    files_count: int


class SkillCurationActionEvent(TypedDict):
    """One curation action was applied (or attempted) during a curation run."""

    action: str  # "evolve" | "restructure" | "fuse" | "retire" | "principle" | "retire_principle" | "backfill"
    skill: NotRequired[str]
    applied: bool


class SkillCurationRunEvent(TypedDict):
    """One curation pass completed — summary counts.

    ``deferred > 0`` means the day's delta exceeded ``budget``; the rest
    carries over to a later run (visible throttle signal).
    """

    reviewed: int
    applied: int
    deferred: int
    backfilled: NotRequired[int]
    failed: NotRequired[int]  # selected skills no usable judge answer covered; left unstamped
    stalled: NotRequired[int]  # delta skills set aside after repeated failed reviews


class SkillCurationStalledEvent(TypedDict):
    """A skill's own review failed ``_STALL_REVIEWS`` passes in a row (its
    answer cut at the output limit, or unreadable, even judged alone), so the
    pass sets it aside instead of re-paying the call: until its body or the
    curation rules change, or the stall window passes."""

    stage: str  # "curation" | "suggestions"
    skill: str
    failures: int  # consecutive failed reviews of this body under these rules


class SkillCurationUnrecoveredEvent(TypedDict):
    """What a skill-review pass could not recover, once per pass and only
    when there is any: skills whose own review failed, skills set aside, or
    the skills left when the pass ended early. A refused batch that its split
    retries recovered is not counted. The Dream feed shows it as one line."""

    stage: str  # "curation" | "suggestions"
    failed: int  # skills whose review got no usable answer even judged alone
    stalled: int  # delta skills set aside after repeated failed reviews
    ended_early: NotRequired[str]  # "model_failing" | "time_cap", when skills were left
    carried_over: NotRequired[int]  # skills the pass did not reach, when it ended early


class SkillSuggestionResolvedEvent(TypedDict):
    """A manual-skill curation suggestion was accepted or rejected by the user."""

    skill: str
    action: str
    resolution: str  # "accepted" | "rejected"


class SkillObservationResolvedEvent(TypedDict):
    """An OPEN skill observation was resolved by hand (webui/API path)."""

    skill: str
    kind: str
    disposition: str  # "applied" | "declined"


class SkillObservationStalledEvent(TypedDict):
    """Curation stopped trying an OPEN skill observation: repeated attempts
    landed nothing, so it waits for a person (or a new report of the issue)."""

    skill: str
    kind: str
    attempts: int  # failed attempts on the record when it stalled


class WorkflowRunFoundDeadEvent(TypedDict):
    """A run recorded as running whose process was gone was converted to the
    record a resume enters."""

    workflow: str
    run_id: str
    status: str  # "crashed" | "cancelled"
    step: str | None  # the step it was in
    scripts_recorded: int | None  # script records it left beside its record; None when they could not be counted


class WorkflowRunResumedEvent(TypedDict):
    """A resume claimed a stopped run."""

    workflow: str
    run_id: str
    kind: str | None  # "paused" | "failed" | "dead"
    surface: str  # "service" | "agent"


class WorkflowResumeRefusedEvent(TypedDict):
    """A resume of a stopped run was refused."""

    workflow: str
    run_id: str
    surface: str  # "service" | "agent"
    reason: str  # owner_alive | script_alive | folder_pruned | step_gone | superseded | automation | mcp_tools | child_running | lost_race | other


class WorkflowWritebackRestoredEvent(TypedDict):
    """A write-back a dead process left cut was put back before the run's
    walk (or a parallel step) used the working folder."""

    workflow: str
    run_id: str
    step: str | None


class WorkflowImproveRecommendedEvent(TypedDict):
    """The improve pass queued a proposal (prompt / command / script_file) as
    a recommendation — either a MANUAL-mode workflow, or an AUTO-mode one where
    ``manual_only`` forced the review (a routing/gate edit is never auto-applied)."""

    workflow: str
    kind: str  # "prompt" | "command" | "script_file"
    target_id: NotRequired[str]   # prompt/command proposals (node id)
    script: NotRequired[str]      # script_file proposals (filename)
    rec_id: str
    reason: NotRequired[str]
    runs: int  # terminal runs whose diagnostic motivated the proposal
    manual_only: NotRequired[bool]


class WorkflowImproveAppliedEvent(TypedDict):
    """The improve pass APPLIED a proposal (prompt / command / script_file) to
    an AUTO-mode workflow.

    The edit is versioned (actor=dream) and held pending validation: the
    workflow's next terminal runs decide whether it sticks or auto-reverts.
    """

    workflow: str
    kind: str  # "prompt" | "command" | "script_file"
    target_id: NotRequired[str]   # prompt/command proposals (node id)
    script: NotRequired[str]      # script_file proposals (filename)
    rec_id: str
    reason: NotRequired[str]
    runs: int


class WorkflowImproveRevertedEvent(TypedDict):
    """An auto-applied edit worsened its target's diagnostic and was reverted.

    Without this event an auto-revert is invisible — the definition or script
    file silently returns to its previous state and only git shows why.
    """

    workflow: str
    kind: str  # "prompt" | "command" | "script_file"
    target_id: NotRequired[str]   # prompt/command proposals (node id)
    script: NotRequired[str]      # script_file proposals (filename)
    rec_id: str
    baseline_rate: float
    new_rate: float


class WorkflowImproveStructuralEvent(TypedDict):
    """The model proposed an edit OUTSIDE the editable scope — a field/target
    the classifier does not recognize, a script edit with no recurring
    failure evidence, or an in-scope script edit that failed the deterministic
    pre-apply gate (syntax / security scan / smoke run).

    Never applied in any mode — it lands annotated in the recommendations
    queue for the user to treat deliberately. This event is the visibility
    that a structural idea exists and awaits review.
    """

    workflow: str
    rec_id: str
    why_rejected: str
    runs: int
    kind: NotRequired[str | None]  # "prompt" | "command" | "script_file" | None (unrecognized shape)


class AutomationsFiredEvent(TypedDict):
    """An automation was fired (triggered to run)."""

    automation: str
    source: str
    skipped: bool


class AutomationsRunFinishedEvent(TypedDict):
    """An automation run completed."""

    automation: str
    run_id: str
    status: str
    final_route_label: str | None


class AutomationsEscalatedEvent(TypedDict):
    """An automation was escalated due to consecutive failures."""

    automation: str
    run_id: str
    consecutive_unachieved: int


class AutomationsDeliveredEvent(TypedDict):
    """An automation run outcome was delivered."""

    automation: str
    run_id: str
    channel: str
    result: str


class AutomationsEventMatchedEvent(TypedDict):
    """An inbound channel message was routed by the trigger matcher.

    ``action`` is one of: woke (claim-wake resumed a paused run), fired (a
    trigger matched and a new run was started; stamped when the run starts,
    not when it ends), failed (a trigger matched but the fire raised before
    the run started), queued (a trigger matched but the automation
    was busy and the event was queued), passed_busy (a trigger matched, the
    automation was busy, and no queue was wired so the message fell through
    as a normal turn instead), drained (a run finished and the automation's
    queue had a fresh event, which was fired next).
    """

    automation: str
    source_channel: str
    action: str


class DocumentsOcrJobEvent(TypedDict):
    """One OCR worker run ended, one way or another.

    ``pages`` is the job's full page count and ``pages_resumed`` how many were
    already transcribed when this worker started, so a dashboard can tell a
    fresh run from one that picked up after a crash. ``duration_s`` covers
    only this worker's share of the work, not the job's wall-clock life.

    Usually one event per job, carrying its outcome. A worker that loses its
    job after its per-page loop (a late cancel, a takeover) still emits,
    reporting the row state it observed rather than an outcome it did not
    write; a worker that stands down mid-loop to a live successor emits
    nothing, because the successor's own event reports the job.
    """

    job_id: str
    pages: int
    pages_resumed: int
    duration_s: float
    status: str  # done | failed | cancelled from the run that owned the
    # outcome; a run that lost its job reports what it observed instead:
    # "gone" for a vanished row, or the row's status as something else
    # left it ("running", "queued", or a terminal status someone else wrote)


# ===========================================================================
# Catalog — single source of truth
# ===========================================================================


EVENTS: dict[str, type] = {
    # Loop control
    "circuit_breaker.idle_timeout": CircuitBreakerIdleTimeoutEvent,
    "mid_turn_precheck.overflow": MidTurnPrecheckOverflowEvent,
    "mid_turn_precheck.recovered": MidTurnPrecheckRecoveredEvent,
    "overflow_retry.forced_consolidation": OverflowRetryForcedConsolidationEvent,
    "turn.latency": TurnLatencyEvent,
    "unknown_tool.loop_guard": UnknownToolLoopGuardEvent,
    "post_compaction_loop.tripped": PostCompactionLoopTrippedEvent,
    "turn_budget.enforced": TurnBudgetEnforcedEvent,
    "tools.parallelism": ToolsParallelismEvent,
    "subagent.run": SubagentRunEvent,
    # Compaction
    "compaction.preemptive_trigger": CompactionPreemptiveTriggerEvent,
    "compaction.deferred": CompactionDeferredEvent,
    "session.archived": SessionArchivedEvent,
    "compaction.completed": CompactionCompletedEvent,
    "compaction.grace_extended": CompactionGraceExtendedEvent,
    "compaction.lock_timeout": CompactionLockTimeoutEvent,
    "compaction.paths_preserved": CompactionPathsPreservedEvent,
    # Provider / tool-arg processing
    "provider.parallel_tool_calls_injected": ProviderParallelToolCallsInjectedEvent,
    "tool_call.argument_repair": ToolCallArgumentRepairEvent,
    "provider.rate_limit": ProviderRateLimitEvent,
    "provider.rate_limit_exhausted": ProviderRateLimitExhaustedEvent,
    "provider.call": ProviderCallEvent,
    # Cache / context engineering
    "cache.usage": CacheUsageEvent,
    "context.composition": ContextCompositionEvent,
    "turn.memory_usage": TurnMemoryUsageEvent,
    "history_media.pruned": HistoryMediaPrunedEvent,
    "tool_results.pruned": ToolResultsPrunedEvent,
    # Agent mode
    "agent_mode.turn_start": AgentModeTurnStartEvent,
    "agent_mode.switch": AgentModeSwitchEvent,
    "agent_mode.tool_denied": AgentModeToolDeniedEvent,
    "plan_mode.presented": PlanModePresentedEvent,
    # Tool-level instrumentation
    "tool.read_file": ToolReadFileEvent,
    "tool.edit_file": ToolEditFileEvent,
    "tool.grep": ToolGrepEvent,
    "tool.exec.spill": ToolExecSpillEvent,
    "tool.post_edit_check": PostEditCheckEvent,
    "tool.execute_code": ExecuteCodeEvent,
    "tool.repo_overview": ToolRepoOverviewEvent,
    "tool.list_dir": ToolListDirEvent,
    "tool.web_search": ToolWebSearchEvent,
    "tool.web_fetch": ToolWebFetchEvent,
    "tool.convert_to_markdown": ToolConvertToMarkdownEvent,
    "tool.todo_write": ToolTodoWriteEvent,
    "tool.note_decision": ToolNoteDecisionEvent,
    "decision_log.capped": DecisionLogCappedEvent,
    "decision_log.extracted": DecisionLogExtractedEvent,
    "ask_user.question_asked": AskUserQuestionAskedEvent,
    "ask_user.answer_received": AskUserAnswerReceivedEvent,
    "ask_user.answer_timeout": AskUserAnswerTimeoutEvent,
    "ask_vision.start": AskVisionStartEvent,
    "ask_vision.error": AskVisionErrorEvent,
    "ask_vision.end": AskVisionEndEvent,
    "ask_audio.start": AskAudioStartEvent,
    "ask_audio.error": AskAudioErrorEvent,
    "ask_audio.end": AskAudioEndEvent,
    "sleep.start": SleepStartEvent,
    "sleep.cancelled": SleepCancelledEvent,
    "sleep.end": SleepEndEvent,
    # Background processes (exec background=true / process tool)
    "process.spawn": ProcessSpawnEvent,
    "process.exit": ProcessExitEvent,
    "process.kill": ProcessKillEvent,
    # Memory subsystem (Phase 1)
    "memory.recall": MemoryRecallEvent,
    "memory.prefetch": MemoryPrefetchEvent,
    "memory.eager_surface": MemoryEagerSurfaceEvent,
    "memory.ingest": MemoryIngestEvent,
    "memory.forget": MemoryForgetEvent,
    "memory.upsert_entity": MemoryUpsertEntityEvent,
    "memory.pin_set": MemoryPinSetEvent,
    "memory.entity_relation_cap_warned": MemoryEntityRelationCapWarnedEvent,
    "memory.entity_relation_cap_rejected": MemoryEntityRelationCapRejectedEvent,
    # Memory subsystem (Phase 2 — embedding)
    "memory.embedding.load": MemoryEmbeddingLoadEvent,
    "memory.embedding.embed": MemoryEmbeddingEmbedEvent,
    "memory.recall.vector": MemoryRecallVectorEvent,
    "memory.dream.start": MemoryDreamStartEvent,
    "memory.dream.end": MemoryDreamEndEvent,
    "memory.dream.patch_applied": MemoryDreamPatchAppliedEvent,
    "memory.dream.discover": MemoryDreamDiscoverEvent,
    "memory.dream.learnings": MemoryDreamLearningsEvent,
    "memory.dream.run_summary": MemoryDreamRunSummaryEvent,
    "memory.dream.skill_extract": MemoryDreamSkillExtractEvent,
    "memory.dream.skill_signals": MemoryDreamSkillSignalsEvent,
    "memory.dream.max_seconds_reached": MemoryDreamMaxSecondsReachedEvent,
    "memory.dream.throttled": MemoryDreamThrottledEvent,
    "memory.dream.rss": MemoryDreamRssEvent,
    "memory.dream.rss_kill": MemoryDreamRssKillEvent,
    "memory.embedding.pool_fallback": MemoryEmbeddingPoolFallbackEvent,
    "memory.embedding.service_fallback": MemoryEmbeddingServiceFallbackEvent,
    "memory.index.compacted": MemoryIndexCompactedEvent,
    "gateway.memory": GatewayMemoryEvent,
    "gateway.memory.trimmed": GatewayMemoryTrimEvent,
    "memory.dream.always_on": MemoryDreamAlwaysOnEvent,
    "memory.dream.rule_proposals": MemoryDreamRuleProposalsEvent,
    "memory.dream.flagged": MemoryDreamFlaggedEvent,
    "memory.dream.parse_failure": MemoryDreamParseFailureEvent,
    "aux.invoke_failure": AuxInvokeFailureEvent,
    "memory.dream.vector_unavailable": MemoryDreamVectorUnavailableEvent,
    "memory.absorb.judged": MemoryAbsorbJudgedEvent,
    "memory.absorb.auto_merged": MemoryAbsorbAutoMergedEvent,
    "memory.absorb.auto_resolved": MemoryAbsorbAutoResolvedEvent,
    "memory.absorb.skipped": MemoryAbsorbSkippedEvent,
    "memory.absorb.judge_unavailable": MemoryAbsorbJudgeUnavailableEvent,
    "memory.absorb.reverted": MemoryAbsorbRevertedEvent,
    "memory.absorb.escalated": MemoryAbsorbEscalatedEvent,
    "memory.absorb.escalation_capped": MemoryAbsorbEscalationCappedEvent,
    "memory.absorb.escalation_failed": MemoryAbsorbEscalationFailedEvent,
    "memory.absorb.person_resolved": MemoryAbsorbPersonResolvedEvent,
    "memory.hot_layer.failure": MemoryHotLayerFailureEvent,
    "memory.index.write": MemoryIndexWriteEvent,
    "memory.index.rebuild": MemoryIndexRebuildEvent,
    "memory.index.staleness_detected": MemoryIndexStalenessDetectedEvent,
    "memory.index.backfill": MemoryIndexBackfillEvent,
    "memory.recall.lexical": MemoryRecallLexicalEvent,
    "memory.recall.rrf": MemoryRecallRRFEvent,
    "memory.recall.grep_verify": MemoryRecallGrepVerifyEvent,
    "memory.recall.rerank": MemoryRecallRerankEvent,
    "memory.search.failure": MemoryRecallFailureEvent,
    "memory.skill_miss": MemorySkillMissEvent,
    "memory.health_check": MemoryHealthCheckEvent,
    "memory.health.critical": MemoryHealthCriticalEvent,
    "memory.fallback_tool_used": MemoryFallbackToolUsedEvent,
    # Skill loop (use / observe / curate / suggest)
    "skill.authored": SkillAuthoredEvent,
    "skill.used": SkillUsedEvent,
    "skill.observation_logged": SkillObservationLoggedEvent,
    "skill.curation_action": SkillCurationActionEvent,
    "workflow.run_found_dead": WorkflowRunFoundDeadEvent,
    "workflow.run_resumed": WorkflowRunResumedEvent,
    "workflow.resume_refused": WorkflowResumeRefusedEvent,
    "workflow.writeback_restored": WorkflowWritebackRestoredEvent,
    "workflow.improve.recommended": WorkflowImproveRecommendedEvent,
    "workflow.improve.applied": WorkflowImproveAppliedEvent,
    "workflow.improve.reverted": WorkflowImproveRevertedEvent,
    "workflow.improve.structural": WorkflowImproveStructuralEvent,
    # Automations subsystem
    "automations.fired": AutomationsFiredEvent,
    "automations.run_finished": AutomationsRunFinishedEvent,
    "automations.escalated": AutomationsEscalatedEvent,
    "automations.delivered": AutomationsDeliveredEvent,
    "automations.event_matched": AutomationsEventMatchedEvent,
    "skill.curation_run": SkillCurationRunEvent,
    "skill.curation_stalled": SkillCurationStalledEvent,
    "skill.curation_unrecovered": SkillCurationUnrecoveredEvent,
    "skill.suggestion_resolved": SkillSuggestionResolvedEvent,
    "skill.observation_resolved": SkillObservationResolvedEvent,
    "skill.observation_stalled": SkillObservationStalledEvent,
    # Documents / OCR jobs
    "documents.ocr.job": DocumentsOcrJobEvent,
}


__all__ = [
    "EVENTS",
    # Loop control
    "CircuitBreakerIdleTimeoutEvent",
    "MidTurnPrecheckOverflowEvent",
    "MidTurnPrecheckRecoveredEvent",
    "OverflowRetryForcedConsolidationEvent",
    "TurnLatencyEvent",
    "UnknownToolLoopGuardEvent",
    "PostCompactionLoopTrippedEvent",
    "TurnBudgetEnforcedEvent",
    # Compaction
    "CompactionPreemptiveTriggerEvent",
    "CompactionGraceExtendedEvent",
    "CompactionLockTimeoutEvent",
    "CompactionPathsPreservedEvent",
    # Provider / tool-arg processing
    "ProviderParallelToolCallsInjectedEvent",
    "ToolCallArgumentRepairEvent",
    "ProviderRateLimitEvent",
    "ProviderRateLimitExhaustedEvent",
    # Cache / context engineering
    "CacheUsageEvent",
    "HistoryMediaPrunedEvent",
    # Agent mode
    "AgentModeTurnStartEvent",
    "AgentModeSwitchEvent",
    "AgentModeToolDeniedEvent",
    "PlanModePresentedEvent",
    # Tool-level
    "ToolReadFileEvent",
    "ToolEditFileEvent",
    "ToolGrepEvent",
    "ToolExecSpillEvent",
    "PostEditCheckEvent",
    "ExecuteCodeEvent",
    "ProcessSpawnEvent",
    "ProcessExitEvent",
    "ProcessKillEvent",
    "ToolRepoOverviewEvent",
    "ToolListDirEvent",
    "ToolWebSearchEvent",
    "ToolWebFetchEvent",
    "ToolTodoWriteEvent",
    "ToolNoteDecisionEvent",
    "DecisionLogCappedEvent",
    "DecisionLogExtractedEvent",
    "AskUserQuestionAskedEvent",
    "AskVisionStartEvent",
    "AskVisionErrorEvent",
    "AskVisionEndEvent",
    "AskAudioStartEvent",
    "AskAudioErrorEvent",
    "AskAudioEndEvent",
    "SleepStartEvent",
    "SleepCancelledEvent",
    "SleepEndEvent",
    # Memory subsystem
    "MemoryRecallEvent",
    "MemoryPrefetchEvent",
    "MemoryIngestEvent",
    "MemoryEmbeddingLoadEvent",
    "MemoryEmbeddingEmbedEvent",
    "MemoryRecallVectorEvent",
    "MemoryDreamPatchAppliedEvent",
    "MemoryDreamDiscoverEvent",
    "MemoryDreamLearningsEvent",
    "MemoryDreamFlaggedEvent",
    "MemoryEntityRelationCapWarnedEvent",
    "MemoryEntityRelationCapRejectedEvent",
    "MemoryHealthCheckEvent",
    "MemoryFallbackToolUsedEvent",
    "MemoryHealthCriticalEvent",
    "MemoryHotLayerFailureEvent",
    "MemoryRecallLexicalEvent",
    "MemoryRecallRRFEvent",
    "MemoryRecallRerankEvent",
    "MemoryRecallFailureEvent",
    "MemorySkillMissEvent",
    "MemoryIndexWriteEvent",
    "MemoryIndexRebuildEvent",
    "MemoryIndexStalenessDetectedEvent",
    "MemoryIndexBackfillEvent",
    # Skill loop
    "SkillAuthoredEvent",
    "SkillUsedEvent",
    "SkillObservationLoggedEvent",
    "SkillCurationActionEvent",
    "SkillCurationRunEvent",
    "SkillCurationStalledEvent",
    "SkillCurationUnrecoveredEvent",
    "SkillSuggestionResolvedEvent",
    "SkillObservationResolvedEvent",
    "SkillObservationStalledEvent",
]
