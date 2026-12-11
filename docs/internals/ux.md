# UX subsystem — unified I/O layer

## 1 Purpose

The UX subsystem is the unified I/O layer that sits between humans and the
agent core. It covers:

- **Three interactive surfaces** (CLI, TUI, WebUI) plus **broadcast channels**
  (Slack, Telegram, Discord, WhatsApp, and others) that all funnel input into
  the same `MessageBus` and receive output from it.
- **Config and secrets**: the split-file config layout under
  `~/.durin/config.json.d/` and the separate secret store at
  `~/.durin/secrets.json` (plaintext, mode 0600), each accessed through
  atomic primitives to prevent concurrent-process corruption.
- **Design system**: the token-driven palette that keeps CLI, TUI, and WebUI
  visually consistent.
- **Lifecycle commands**: the operator-facing tools for onboarding, configuring,
  upgrading, and uninstalling durin.

## 2 Mental model

**Three interactive surfaces + channels, one bus.** Every surface — interactive
CLI, Textual TUI, WebUI over WebSocket, and external channels like Slack or
Telegram — publishes `InboundMessage` objects into the `MessageBus` and
consumes `OutboundMessage` objects from it. `AgentLoop` and `AgentRunner`
process messages without any awareness of which surface sent them. Agent
behavior is uniform; only rendering differs.

**Config and secrets are separate concerns.** Config is a split-file layout
on disk (`~/.durin/config.json.d/*.json`), validated and loaded through
`load_config`, written through `save_config` / `mutate_config` under a
cross-process lock. Secrets live in a distinct plaintext-0600 file
(`~/.durin/secrets.json`), never in the config tree, and are resolved lazily
at the point of use via `resolve_secret`. Both stores use atomic write
primitives to prevent partial reads on concurrent access.

**Design tokens and lifecycle commands are orthogonal to the agent.** The
two-axis token system (palette × mode) governs the visual surfaces but has no
effect on agent behavior. Lifecycle commands (`durin onboard`, `durin config`,
`durin upgrade`, etc.) operate on the installation state, not on live sessions.

## 3 Diagram

```mermaid
flowchart TD
    subgraph surfaces["User-facing surfaces"]
        CLI["Interactive CLI\n(prompt_toolkit)"]
        TUI["Textual TUI\n(durin agent)"]
        WEB["WebUI\n(WebSocket channel)"]
        EXT["External channels\n(Slack / Telegram / Discord / etc.)"]
    end

    subgraph bus_core["Shared core"]
        BUS["MessageBus\n(inbound / outbound queues)"]
        LOOP["AgentLoop\n(CommandRouter + state machine)"]
        RUN["AgentRunner\n(LLM iterations + tools)"]
    end

    subgraph orthogonal["Orthogonal subsystems"]
        CFG["Config system\nload_config / mutate_config / save_config\n~/.durin/config.json.d/"]
        SEC["SecretStore\n~/.durin/secrets.json (0600)\nresolve_secret / SecretRedactor"]
        DES["Design system\ndesign/tokens.css + durin/cli/theme.py\npalette x mode (ithildin/forge/mithril)"]
        LIF["Lifecycle commands\nonboard / config / upgrade / uninstall / doctor"]
        PAI["Pairing store\n~/.durin/pairing.json\ngenerate_code / approve_code / revoke"]
    end

    CLI -->|"InboundMessage\n(_wants_stream=True)"| BUS
    TUI -->|"InboundMessage\n(_wants_stream=True)"| BUS
    WEB -->|InboundMessage| BUS
    EXT -->|InboundMessage| BUS

    BUS --> LOOP --> RUN
    RUN -->|OutboundMessage| BUS

    BUS -->|metadata flags route rendering| CLI
    BUS -->|metadata flags route rendering| TUI
    BUS -->|metadata flags route rendering| WEB
    BUS -->|fallback text| EXT

    CFG -.->|"load / mutate / save"| LOOP
    SEC -.->|"resolve_secret at use\nSecretRedactor on tool results"| RUN
    PAI -.->|"is_approved gate on inbound"| EXT
    DES -.->|"palette + mode"| CLI
    DES -.->|"palette + mode"| TUI
    DES -.->|"palette + mode"| WEB
```

## 4 How it works

### Input pipeline

User input at any surface is sanitized and published as an `InboundMessage`:

1. **Surrogate sanitization** (CLI/TUI on Windows): lone surrogate code points
   from console input are repaired or replaced by `_sanitize_surrogates` before
   anything else sees the text.
2. **Drag-and-drop pre-processing** (CLI/TUI): `durin/cli/dragdrop.py` scans
   the input for absolute file paths. Image and audio files (`.png`, `.jpg`,
   `.gif`, `.webp`, `.bmp`, `.svg`, `.mp3`, `.wav`, `.m4a`, `.flac`, `.ogg`,
   `.opus`) are copied to `<workspace>/.media/<sha>.<ext>` (idempotent by
   content hash) and surfaced via `InboundMessage.media`. Document paths (text,
   Markdown, PDF) are left in the text so the agent's `read_file` tool can
   resolve them directly. Dragged audio may be transcribed to text before the
   message is published; on success the audio path is dropped from `media`.
3. **Bus publish**: the CLI and TUI set `metadata={"_wants_stream": True}` so
   the loop wires up streaming callbacks for that turn.

### Command routing

`AgentLoop` calls `CommandRouter.is_priority` first. Priority commands (`/stop`,
`/restart`, `/status`) are dispatched outside the session lock — they can
interrupt an active turn. All other slash commands match exact or longest-prefix
tiers inside the lock; non-commands enter the agent path.

**Slash-command registry.** `BUILTIN_COMMAND_SPECS` (`durin/command/builtin.py`)
is the single source of truth for every built-in slash command: its handler,
help text, and the surfaces it is listed on. The WebUI palette, the TUI
autocomplete, `/help` output, and channel command menus (e.g. Telegram's
bot command list) all derive their listings from this registry instead of
maintaining their own copies. Each spec declares which surfaces list it
(`webui`, `tui`, `channels`); a command can be dispatchable everywhere while
being listed on only some surfaces — for example a TUI-only shortcut stays
usable if typed elsewhere, it just doesn't appear in other surfaces' menus.
Commands marked `admin` stay fully functional but are never listed on any
surface. `GET /api/v1/commands` serves the registry's `webui` listing — the
route takes no surface parameter — so the WebUI palette only shows
webui-listed commands.

**`/status` composition breakdown.** Once a turn has run, `/status` closes with
a "Last turn — composition" block that splits its prompt into two buckets:
what the conversation contributed (prior turns, the current message, and the
per-turn volatile blocks — active memory, the automatic memory prefetch, recent
history, an archived session summary) and what infrastructure contributed
(identity, bootstrap files, the SOUL, the operating rules, skills, the rich
output guide, the memory pinned and hot layers, the agent mode, tool
definitions: every part of the system prompt's stable tier). The figures come from the turn's `context.composition`
payload, rolled into the two buckets by `summarize_composition`
(`durin/agent/context.py`) — the same rollup the TUI footer reads. The automatic
prefetch gets a line of its own even though its block rides inside the current
user message on the wire: its tokens are subtracted from the message's count, so
recalled memory is never billed as something the user typed. When that turn's
build reused a frozen eager memory surface (`memory.eager_surface`, see
[memory/06_prompts_and_instructions.md](memory/06_prompts_and_instructions.md)) instead of rendering the pinned block and
hot layer live, both infrastructure rows carry a "(frozen at turn N)" suffix
naming the turn the snapshot was taken on — the CLI footer's `infra:` chip shows
the same note.

### Agent execution

`AgentRunner` iterates LLM calls and tool batches. During execution:

- **Streaming**: text delta chunks are published as `OutboundMessage` with
  `metadata["_stream_delta"] = True`; the final chunk carries `_stream_end`.
- **Tool events**: structured `tool_events` frames (start / end / result) flow
  to every subscriber; rich channels hoist certain tool payloads as first-class
  widgets.
- **Special interactive tools** (`ask_user_question`, `request_secret`,
  `exit_plan_mode`, `todo_write`) follow a payload-canonical contract: the tool
  *arguments* carry all display content; the tool *result* is model-directed
  bookkeeping. Rich channels (`RICH_PAYLOAD_CHANNELS = {"websocket", "cli"}`)
  render the structured payload directly (question panel with option chips,
  masked secret prompt, plan card, todo checklist). All other channels receive
  a serialized plain-text fallback at turn end from
  `AgentLoop._maybe_publish_interaction_fallback`. That fallback delivers each
  payload **once**, keyed on a digest of the serialized text: the question and
  secret payloads are cleared by the user's next message, but a plan payload
  deliberately outlives its turn (only `/build` closes it), so without the
  digest every later turn would re-send the whole plan. A payload the model
  *revises* produces different text and is delivered again. In the TUI the `exit_plan_mode`
  bubble additionally renders inline `Approve` and `Refine` action rows; selecting
  Approve publishes the `/build` command without requiring the user to type it.
  `exit_plan_mode` takes the plan body and its success criteria as two
  separate arguments (`plan`, `verification`, both required) and writes them
  as one markdown file under `<workspace>/.durin/plans/<session>/`, criteria
  last under a `## Verification` heading. Splitting them is what makes the
  requirement language-independent: durin never inspects the model's prose
  for a heading keyword, so a plan written in any language is accepted.
  Each proposed plan also appends a `type=plan` event to the session's
  `.meta.json`, and every exit from plan mode closes it: `/build` records
  `executing`, a replacement plan via `/plan` records `superseded`, and
  switching away with `/mode` records `cancelled` while dropping the pending
  payload and the active-plan pointer. Without that last transition a plan the
  user walked away from stayed pending forever and kept being re-delivered.
  A payload is only user-facing while the call *succeeds*: a `phase="error"`
  event is demoted to a plain trace row (webui) and loses its inline action
  rows (TUI), so a rejected call plus the model's retry never present two
  plan cards — the rejected proposal was never saved and cannot be approved.
- **Blocking ask_user**: when `agents.defaults.ask_user_blocking` is true
  (the default), `ask_user_question` awaits the user's next plain-text reply
  *inside the same turn* via the `durin/agent/pending_answers.py` future
  registry. The loop's inbound consumer resolves the future; the answer returns
  as the tool result and the model continues without a turn boundary. On answer
  timeout, media reply, absent loop consumer, or non-interactive session
  (`cron:`/`system:` prefixes), the tool degrades to yield semantics: it
  returns early and the next user message carries the answer. The same happens
  when a webui chat has had no viewer for a short grace window (the last tab
  closed and none came back), and in the legacy REPL, which cannot take a reply
  while a turn runs and so never waits. The window also starts when the
  question is asked in a chat no tab is watching: on a rich channel the tool
  pushes a `_goal_state_sync` snapshot when its wait starts (carrying
  `pending_question`) and again when it ends, and the webui channel starts the
  window when that snapshot finds nobody attached. A tab that loads inside the
  window keeps the wait. An API client following the chat over SSE counts as a
  viewer of a question, since it may answer one. A notice durin posts on the user's
  behalf (the "secret stored" note after a `request_secret` form) carries
  `INBOUND_META_NOT_AN_ANSWER` and is never taken as the answer; the waiting
  question keeps waiting. A text channel gets the question once per ask, and
  again when the same question is asked anew, carrying the turn's own
  metadata so it lands in the conversation the turn belongs to (a Slack
  thread, a Telegram topic) rather than at the surface's top level.
- **Approvals in chat**: a privileged action that needs a person waits
  in-turn for a verdict the model cannot write. While the wait lasts,
  `session.metadata["pending_approval"]` holds `{approval_id, kind, summary,
  detail}`. The asker pushes a `_goal_state_sync` snapshot whose `goal_state`
  blob carries it when the wait starts and again when it ends. The websocket
  channel replays it when a client attaches to the chat, so a refresh brings
  the card back. By surface:
  - **webui**: an approval card docked above the composer, so it stays in
    view while the thread scrolls. It shows the summary and the kind, then
    the detail: scan verdict, findings, command, every other detail key as
    a row, and the diff. Approve / Reject send an `approval_decision` socket
    frame (`request_id`, `approval_id`, `decision`) that never becomes a chat
    message. The channel refuses a frame from a socket the dashboard session
    did not open (one opened with the static token or with no token), a
    malformed id, an unknown record, and a record whose
    `requested_by_session` is not one of the chats this connection is
    attached to. Chats are keyed the way the loop keys turns,
    so in unified mode they share one key. Otherwise `approval.decide`
    hands the verdict to the waiting turn. When that turn has stopped
    waiting, it runs the recorded request on the gateway with
    `AgentLoop.approval_exec_deps` (the live `exec` tool and an MCP service
    bound to the live connections). A request those handles cannot run is
    refused (`refused`, `ok: false`) before the record moves, and nothing
    runs: an `exec_command`, which runs only inside the turn that asked (the
    record stays pending until that turn closes it), and a dependency
    install when exec is disabled. The decision runs as a background task, so the
    socket keeps serving frames. The reply is an `approval_decided` event
    (`request_id`, `approval_id`, `ok`, `status`, `message`), where `status`
    `pending` means the waiting turn took it. When the socket closes, the
    client rejects any decision still waiting on its `approval_decided`
    reply at once; the server still carries the decision out, and the next
    attach shows the result. A click the waiting turn did not take (it had
    stopped waiting) posts a system note into the chat once decided
    (`durin.agent.approval_notify`), so the agent learns the outcome instead
    of believing the request still waits.
  - **TUI**: an approval bubble with Approve / Reject rows that send `yes` /
    `no` as the user's next message, which the loop parses as the verdict
    (see **Approval bubble** under Work-visibility surfaces (TUI)).
  - **Text channels**: the serialized request is published on every ask,
    including a repeat of the same request after a timeout. It carries the
    turn's own metadata, so it lands in the conversation the turn belongs to
    (a Slack thread, a Telegram topic) rather than at the surface's top
    level. The reply is parsed by the loop.
  - **Legacy REPL**: cannot take a reply mid-turn, so it never waits; a
    skill, dependency or MCP change becomes a pending request, decided on
    the Pending page or with `durin approvals`, and an exec command that
    needs approval is refused.

  In a webui chat the wait ends like a blocking question's: once the last
  webui tab has been closed for the grace window, the request stays pending
  (an exec request is closed as `expired`) and the turn continues. For an
  approval that window starts when the last dashboard tab closes, whether or
  not an API client is following the chat over SSE or a socket opened with the
  static token or no token is attached: neither can decide an approval, so
  such a watcher does not hold the wait, and its attaching does not stop the
  window. It also starts when the
  approval is asked in a chat no webui tab is watching (the asker's snapshot
  finds no tab attached); a tab that loads inside the window keeps the wait.
  The release checks what the turn waits on when it fires, so a question that
  becomes an approval inside the window is released too.
- **Secret redaction**: `SecretRedactor` processes every tool result before it
  reaches the model or is spilled to disk. Two layers: value-based (exact stored
  secret values become `«redacted:NAME»`) and pattern-based (credential-shaped
  strings — vendor prefixes `sk-`/`ghp_`/`AKIA`, JWTs, PEM blocks,
  `KEY=value` fields — become `«redacted»`).

### Outbound routing

Metadata flags on `OutboundMessage` route behavior at each surface:

| Flag | Effect |
|---|---|
| `_stream_delta` | Append text to the active assistant bubble / stream buffer |
| `_stream_end` | Close / finalize the current streaming bubble |
| `_streamed` | End-of-turn marker; no visible side-effect |
| `_switch_chat_id` | In-place session switch; `run_interactive` / `DurinApp` updates `cli_chat_id` |
| `_pairing_code` | Channel-level pairing code delivery (external channels only) |
| `_progress` | Progress note; not rendered as a full message in WebSocket channel |
| `_turn_end` | Sent once per websocket turn on every exit; carries `outcome` (`completed`, `stopped`, `failed`), latency, goal-state and the opening message's `client_msg_id`; triggers WS `turn_end` frame |
| `render_as="text"` | Render as a plain system bubble instead of an assistant bubble |

### WebUI message rendering

**Math.** Inline `$…$` and display `$$…$$` expressions are rendered via KaTeX.
The dashboard imports KaTeX's stylesheet itself, while the markup comes from the
copy its dependents resolve (the markdown plugin, and Mermaid for formulas in
diagram labels). KaTeX renames its layout classes between releases, so
`overrides` in `webui/package.json` pins every dependent to the dashboard's own
copy; keep that entry and the direct dependency on the same range. A test renders
a formula and fails when the stylesheet has no rule for the classes it gets.
Each rendered formula exposes two per-formula actions: *Copy LaTeX* (puts the raw
LaTeX source on the clipboard) and *Copy for Word* (puts MathML on the clipboard
for paste-as-editable-equation into Word or Google Docs). The composer toolbar
contains a visual equation editor (MathLive) that lets the user build a formula
with point-and-click; confirming inserts a `$…$` delimited expression into the
draft, and a live preview updates as the user types `$…$` or `$$…$$` markers
directly in the composer.

**Attachments.** The composer accepts image, audio, and document attachments
(the accepted MIME set lives in `ThreadComposer` and mirrors the WebSocket
channel's server-side whitelist). Every attachment is saved on the gateway
under the sender's file name behind a short unique prefix
(`3f9a1c2b7d4e_informe-Q3.pdf`), so the agent can tell the user's files apart;
the name's spaces, line breaks and path characters become dashes. Images ride
inline as base64 vision content, and media keep the extension their content
type gives. Documents (PDF, Office, EPUB, …) keep the original extension so
extraction dispatches correctly, and their
text is extracted and folded into the message by `extract_documents`
(`durin/utils/document.py`) for the agent to read. The marker carries the file's
**saved on-disk path** (`[File: <name> — saved on disk at <path>]`), not just the
name, so when the user asks to *remember* an attached document the agent can
`memory_ingest("<path>")` it directly instead of asking for a path it doesn't
have. When extraction fails instead — a corrupt file, or a scanned PDF needing
more OCR than `documents.ocr.inline_max_pages` allows — the reason is folded in
the same way rather than dropped: `[File: <name> — could not be read inline:
<reason>. Saved on disk at <path>]`. For an over-budget scan the reason is
itself the instruction to ingest the document as a background job, so the agent
can act on it without asking the user for anything. A file in a format nothing
converts gets the same line, with `<ext> is not a format durin reads` as the
reason; images and audio stay in the media for the content builder.

Audio is transcribed into the input before sending (`auto`/`preview`), so only
the text is sent. With transcription `off` the recording itself is attached and
sent, for the agent loop to pass to a model that takes audio.

Before sending a message with attachments, the composer measures it against the
frame cap the bootstrap reports (`max_message_bytes`). Each attachment has its own limit, but
a message travels as one WebSocket frame, and a frame over the cap closes the
connection. A message over it is not sent: an inline error says so, and the
draft and its attachments stay.

**Rich fenced blocks.** Code blocks tagged `html`, `svg`, `mermaid`, or
`vega-lite` render inline as a `RichBlock`. Each block shows a header strip with
a code⇄preview toggle, a download button, an expand button, and a copy button. The
preview is the default view; the toggle reveals the raw source. The expand button
opens a true full-screen dialog so large diagrams or charts fill the viewport.
Inside it, Mermaid and Vega-Lite previews route into a pan/zoom inspector (drag to
pan, scroll or the +/- controls to zoom, a fit-to-screen control), while HTML and
SVG previews route into a plain sandboxed frame with its own close and download
controls. The download button saves the rendered SVG for Mermaid/Vega-Lite, or the
raw fence source for HTML/SVG. HTML and SVG previews run in a sandboxed iframe with
`allow-scripts` and a `Content-Security-Policy` that blocks all network requests,
so embedded content cannot load external resources. Mermaid diagrams and Vega-Lite
charts are rendered by bundled lazy-loaded modules so they do not add to the
initial bundle. If a diagram or chart fails to render, the block shows a brief
inline message in place of the preview; the renderer's own error graphic is
suppressed so it never leaks into the page.

**Diagram theming.** Mermaid diagrams follow durin's design tokens instead of
Mermaid's stock palette. On render the preview reads the active palette × mode
from the document root and maps the token values (`--background`, `--secondary`,
`--border`, `--muted-foreground`, …) onto Mermaid's `base`-theme variables, then
re-renders when the palette or light/dark mode changes — so a diagram always
matches the surrounding surface across every palette (ithildin/forge/mithril) and
mode. Because the colours derive solely from the token sheet, the agent emits
plain diagram source and never styles diagrams itself; the render cache is keyed
on the theme so a switch cannot serve a stale-coloured SVG. Vega-Lite charts keep
their own default theme and render on a light canvas.

The agent-side contract lives in the system prompt
(`durin/templates/agent/rich_output.md`, injected by the context builder's stable
layer): it advertises the four fence languages and the sandbox constraints, and
explicitly steers the agent away from the paths that bypass rendering — leaving
the content only as a workspace file path, and drawing diagrams as ASCII art in
plain code blocks.

`.html` message attachments render inline through the same sandboxed preview as
a fenced `html` block (the agent often delivers a full-page mockup as a file
attachment rather than a fence), with the download link preserved as a caption.
The attachment's display kind is inferred from the filename on both paths: in
the client for live frames, and in the transcript replay builder for reloads.

**Render stability.** Rich blocks must never remount while the user watches —
a remount reloads the sandboxed iframe (visible flash) and resets an open
code⇄preview toggle. Three contracts uphold this: replay-minted message ids
are deterministic (two replays of the same transcript produce identical ids,
so the post-turn canonical refetch reconciles by React key instead of
re-keying rows); a streamed reply keeps its first render identity via a
client-only `renderKey` when the consolidated final frame and the canonical
replay row later re-identify it (the final frame merges into the streamed row
rather than appending a duplicate); and the markdown renderer's
component-override map is memoized, because each entry's function identity is
the React element type for every fence — a fresh map per render would remount
every rich block in the message on any re-render.

### Work-visibility surfaces (WebUI)

Three surfaces make background work visible inside a chat without navigating
away from it.

**Goal strip.** The session's `goal_state` — the agent-maintained description of
the sustained objective it is working toward — surfaces as a compact strip docked
above the composer: the objective's short label plus an expand control that opens
the full objective in a panel. It shows only while a goal is active and draws from
the `_turn_end` frame's `goal_state` field and the dedicated `_goal_state_sync`
push. The same snapshot carries `pending_approval`. While a turn waits on the
person, the composer area shows the approval card (see **Approvals in chat**).

**Work panel.** A collapsible side panel docked to the right of the chat thread,
toggled from a button in the chat header (next to the theme toggle). A badge on
the toggle button lights up while any work is active. The panel lists in-progress
work items — workflow nodes with nested parallel branches and sub-agent steps —
and a collapsible "Finished" fold below (collapsed by default). Each item is a
`WorkItem` fetched from `GET /api/v1/tasks?session=<key>`. Sub-agent and workflow
detail is shown in the panel, not inline in the thread; the chat itself shows only
a compact **work chip** (running or done) that opens the panel when clicked.
Provider-retry status renders inside the run strip, not as a separate banner.
The panel is durable across a page reload: finished items are reconstructed from
session lineage and workflow run manifests. Live WebSocket frames win over the
poll for an item still in flight, but once the poll reports a run as decided
(done / failed / cancelled) the manifest is authoritative — a crashed or
reconciled run emits no final frame, so its last live "running" frame must not
pin the item to in-progress. A polled `stopping` status (a cancel was requested
and the run is winding down) also beats live running frames, yielding only to a
live end frame; it counts as active work, and the panel shows it as a muted
spinner with a "stopping" chip. A run that ended by cancellation gets a neutral
cancelled icon rather than success or failure marks.

**Work chip.** A compact inline indicator in the message thread shows that
background work is running or has finished. Clicking it opens the work panel.
Per-node detail and sub-agent steps are not expanded inline — they live in the
panel.

**Tool chips.** The thread's trace row also carries non-clickable chips for tool
events that have nothing to open. The automatic per-turn memory recall is one of
them, rendered from `memory_prefetch` progress events sharing one `call_id`: a
`start` frame renders a `🧠 recalling memory…` chip while the search is in
flight, and an `end` frame renders a `🧠 N memories recalled` chip, or nothing
at all when it reports zero hits — an empty recall is not worth a permanent
line in the transcript. The end event carries the recalled refs in its result.
Chip labels are localised through the `message.chips` catalog block (one entry
per chipped tool, in each locale's `common.json`), not hard-coded — only the
emoji prefix and the raw argument values (channel names, action verbs, ids)
stay unlocalized.

**Work strip.** The panel's collapsed representation: a slim status line docked
directly above the composer, rendered only while the panel is closed and there
is something to report (opening the panel replaces it, so the two never show at
once). It reads the active work in priority order — any item waiting on user
input renders a warn-tinted "needs your response" line with a Respond
affordance; otherwise running work renders a neutral line with the item's label
(a count when several run at once), and a single item winding down under a
pending cancel swaps its status word for "stopping"; and when the last active
item ends the strip flashes a finished/failed/cancelled line for a few seconds
before disappearing. The whole
strip is a single button that opens the work panel, and the wrapper is a
`role="status"` live region so state changes are announced by screen readers.
Unlike the inline work chip, it does not scroll away with the transcript.

### Work-visibility surfaces (TUI)

The TUI sidebar (toggled with **Ctrl+B**) is one panel of stacked sections:
WORK (present when it has something to show), then TODO, FILES and MCP.

**Sidebar WORK section.** When work becomes active in a turn — a running
workflow or a spawned sub-agent — the sidebar auto-opens, with the WORK
section at its top. The section renders each active workflow as a node tree, including
nested parallel branches, with per-node status (running / done / failed /
needs_input). Active sub-agents appear as peer entries alongside workflow
nodes. The section is fed from `workflow_progress` and `subagent_result`
events on the outbound bus; no polling is involved.

**Paused workflows (needs_input).** The terminal `workflow_progress` frame
carries the run-level status and, for a `needs_input` run, the questions as a
capped `detail` field. The TUI keeps a paused run in the active list — glyph
`?`, "waiting" count in the WORK header, first question line under the item —
and additionally raises a warning toast plus a system note in chat carrying the
questions. For a question pause the user answers in chat and the agent resumes
the run (`run_workflow` with `resume_run_id`); the sidebar entry is a signal,
not an input surface. An approval pause is the person's decision: the agent's
`run_workflow` refuses it, and the person resumes it from the workflow's runs
in the webui.

**Live turn diagnostics (footer).** While a turn is in flight the footer shows
a ticking elapsed clock (1s interval, only active during the turn) instead of
the previous turn's latency, and the header status dot fills in. Provider
retry/backoff status (`_retry_wait` outbound frames) renders as a footer badge
— attempt count, retry limit (`∞` for persistent mode) and seconds until the
next try, or a "giving up" marker on the final attempt. The badge clears as
soon as reasoning/content/tool events flow again or the turn ends.

**Goal banner.** A sticky strip above the chat renders the session's
active goal, drawn from the `goal_state` blob carried on turn-end frames and
on the dedicated goal-state sync push (`_goal_state_sync`). The banner is
hidden when there is no active goal.

**Approval bubble.** The `goal_state` blob also carries `pending_approval`
(`approval_id`, `kind`, `summary`, `detail`) whenever the running turn is
waiting on a risky-action approval. A `ToolCallBubble` for the synthetic
`approval` tool renders it — expanded by default, since a collapsed preview
could hide what is being approved — with inline `Approve` / `Reject` rows.
The bubble mounts directly in the chat, not inside the activity cluster, so
collapsing the cluster at turn end never hides it. Clicking a row publishes a
plain `yes` / `no` as the user's next message, through the same inbound path
a typed reply takes; the loop parses it with
`durin.workflow.approval.parse_approval_reply`, so the model never sees or
decides the verdict. A goal-state sync without `pending_approval` means the
approval was answered or timed out: the bubble's action rows are retired so a
stale click can't answer whatever the turn asks next.

### Pending page (WebUI)

A **Pending** entry heads the sidebar's section list, with a badge counting
everything that waits on the person. The count comes from
`GET /api/v1/pending`: the shell polls it on the same cadence as the other
sidebar badges, and the page reports every read it makes, so resolving an item
there updates the badge at once. While the page is open, the shell's poll
stands down and the page's own reads keep the badge current, so the list is
read once per interval, not twice.

The page (`PendingView`) lists the items grouped by source, in a fixed order:
approval requests, skill imports, automation runs, workflow runs, memory
pairs, skill suggestions, shorter pinned rules. It re-reads the list on the same cadence while open,
so an item resolved elsewhere (a chat, the CLI, a channel reply) leaves it.
Each item renders with the card its own section uses, fed the record the route
returns for it (`item.data`), and resolves through that section's routes:

- an approval request — `ApprovalCard`, whose `onDecide` calls the REST
  decision route (`POST /api/v1/approvals/{id}/decision`) instead of the
  chat's socket frame. A refusal (409) shows its reason on the card and the
  request stays; a `failed` or `stale` outcome is reported as a problem;
- a paused automation run — the automations inbox card (`InboxView`);
- a workflow run waiting for input — the resume form (`NeedsInputForm`, the
  same form a run's detail shows), plus a link to the run in Workflows;
- a flagged memory pair — `FlaggedPairCard`, with the drawer for either page;
- a skill suggestion — `SkillSuggestionCard`;
- a shorter pinned rule the dream proposed — `RuleProposalCard`: the rule as
  every prompt carries it today above the proposed text, the cost per message
  before and after, and Accept / Reject through
  `POST /api/v1/memory/rule-proposals/{id}/accept|reject`. A proposal whose
  rule changed since is refused (409) with its own message and leaves the list;
- a skill import in quarantine — `QuarantineCard`, whose review button opens
  that import's triage in Skills (a deep link, `SkillsView`'s
  `initialTriage`): approving walks the install gate (confirm, override,
  replace, dependencies), which stays with the Skills surface. Leaving a skill
  file with unsaved edits there (to another skill, a triage, or the add pane)
  asks first in an in-page dialog, never a native confirm. An import a
  pending install request names shows once, as that request's approval card;
  rejecting it discards the import, and settling the import in the triage
  closes the request.

Resolving anything shows what it came to and re-reads the list. A source the
server could not load is named above the list. The page can open scrolled to
one source's section (`focusSource`): the Dream section's line counting the
dream's decisions opens it at the memory pairs, or at the skill suggestions
when no pair waits. Those two sources are decided only here; the other domain
sections keep their own lists, and the page gathers them.

### Memory browser (WebUI)

The Entities tab offers two presentations of the same entity set — Table
and Cards. A fresh session with no stored preference lands on Table, sorted
by recent activity, so the list of what changed most recently is the first
thing a visitor sees. The preference persists; a stored value that names
neither presentation falls back to Table.

**Search filter.** The `Search memory…` box above the entity list is a
client-side, case-insensitive substring filter over entity names, aliases and
summaries — it does not rank results and does not treat a double quote as
anything but an ordinary character; the typed text reaches it unmodified,
quotes included. The retrieval contract with ranking and required terms lives
in the memory search API (`GET /api/v1/memory/search`): `q` is ranked with
required quoted phrases, and the optional `keywords` field names terms
required for a lexical match. Wiring this box to that endpoint would need no
UI change — the input already passes quotes through untouched.

**Main-pane states.** Exactly one message occupies the main pane at a
time, and the presentations only mount once the payload holds at least one
entity. That ordering is what keeps the pane from ever showing two
explanations at once: the loading and empty-workspace overlays never sit on
top of a mounted grid whose own "nothing matches your filters" text could show
through underneath. The states, in precedence order: a
load error with a retry; the loading message while nothing has been loaded
yet (a refresh over an already-loaded list keeps the list on screen and only
spins the refresh button); the teaching empty state when the payload holds
no consultable entity at all — phantoms count as entities here, session and
reference scaffolding do not — pointing at the dream pass that populates it;
and the list itself. Inside the list, a presentation with nothing to show
says why in its own words: the search matched nothing, or the type filter
hides everything — the latter is the first-run state of a workspace whose
entities are all still phantoms, since phantom is hidden by default.

**Type filter.** Phantom entities are hidden by default wherever the
visibility rows appear. The rows list only types a presentation can show —
session and reference nodes stay in the payload as edge endpoints but never
get a filter row. The type legend groups the open-vocabulary type long tail
behind a single "others" row past a fixed number of shown types, so an
idiosyncratic workspace's type list can't overflow the toolbar.

**Pinned rules.** The memory page is where a person decides which guidance
pages (`stance` / `practice` / `feedback`) go into every prompt. The entities
toolbar carries a "Pinned rules" button with the count; its popover
(`MemoryPinsOverview`, `webui/src/components/MemoryPins.tsx`) lists every
pinned page with its token cost and an owner badge — pinned by the person, or
picked automatically by the nightly pass — above the tokens used out of the
budget, and unpins a row in one click. The entity detail panel shows the same
for one page in a strip under its header (`EntityPinControl`): the status, the
cost, Pin or Unpin, and for an automatic pin "Keep pinned", which makes it the
person's. Both read and write through `GET` / `POST /api/v1/memory/pins`
(`MemoryService`), share one state (`useMemoryPins`), and say that a change
applies from the next conversation. A pin that would not fit next to the
person's other pins is refused by the API with the numbers, shown inline.
The nightly pass proposes shorter versions of the pinned rules; they are
decided on the Pending page, and the Dream page counts them among the dream's
decisions waiting there.


**Related mini-graph.** The entity detail panel's Info tab carries a
compact ego-graph — the selected entity's direct neighbors laid out on a
ring, ranked by weight and capped, sessions and phantoms excluded. A
neighbor click swaps the panel to that entity in place (the same mechanism
the Documents shelf uses to open an entity's page); an entity the capped
list payload dropped still opens, because the panel fetches its detail by
ref. A fetch failure hides the section entirely rather than surfacing an
error inside what is otherwise a successful detail view.

### Config flow

`load_config()` detects the layout (split directory or legacy monolith) and
returns a validated `Config`. On a legacy monolith it auto-migrates once:
splits per-topic files into `~/.durin/config.json.d/`, backs up the original
as `config.json.legacy`, and rewrites `config.json` as a one-line marker
`{"_layout": "split"}`. The section set is derived from the serialized config
(every non-default top-level key) so newly added sections are never silently
dropped. The settings editor's own section list is a filtered view of this,
not identical to it: `ConfigSettings.tsx` drops `loops` before rendering —
migration-only legacy input (read once by the boot migration into
`automations.*`, never written by anything current) that the editor has no
reason to offer as an editable section. `docs/guide/configuration.md` still
documents the `loops` keys as CLI-settable, which remains accurate — the
filter is a webui-only presentation choice, not a config-model change.

`save_config()` writes only non-default fields (`exclude_defaults=True`) back
to the split directory. `mutate_config()` performs an atomic
load-modify-save under `cross_process_lock` so concurrent processes serialize.

A single key is addressed by a config path — `durin config get/set/show/schema`
and the settings editor's `POST /api/v1/config` share the helpers in
`durin/cli/config_cmd.py`. Keys are separated by dots; a key written in quoted
brackets (`models["glm-5.3"]`) is literal, so a model name's dots do not split
it. `_normalize_dotted_path` walks the config's JSON schema alongside the path:
a field name is case-tolerant (`apiKey` → `api_key`) and written dotted
whether or not it came in brackets, while a key of a typed map (a model,
preset or header name) is kept as typed, and a list index
(`fallback_models.1` or `fallback_models[1]`) is written dotted. After a
write, `POST /api/v1/config` picks its follow-ups — reloading the concurrency
caps, restarting the running channel whose section changed — from the
normalized path's keys, so every spelling of a key triggers them. A write goes
through `apply_setting`: `set_at` writes into a copy of the on-disk dict —
creating a missing or null section, indexing a list only at an item it has,
and refusing a path through a plain value, which it would otherwise replace
with a section — then the result is validated and the value read back at the
same path from the validated config; when it is not there — validation
dropped a key that is not a field of its section — the write is refused with
`ConfigKeyError` (the CLI exits 1, the API answers a validation error) instead
of saving a config where the value landed nowhere or under an unrelated key.
That refusal, and `get`/`show`'s "No such key", say why when the path goes
through a field the config file never holds (`exclude=True`: the
`openai_codex` and `github_copilot` blocks, which `durin oauth login`
manages) and otherwise show the bracket form of a key with dots.
`ConfigSettings.tsx` builds its row paths the same way, bracketing any key
that contains a dot, bracket or quote. It edits a number against the JSON
schema `GET /api/v1/config` returns with the config (`json_schema`): a field
that may be null — an unset output cap or window — is editable while null,
an emptied one saves `null` (never `0`, which is what `Number("")` gives),
and a draft the field does not accept (empty where null is not allowed, not
a whole number for an integer, below its `minimum`) cannot be saved.

### Secrets flow

`SecretStore` loads and persists `~/.durin/secrets.json` (mode 0600) under
`cross_process_lock`. Config consumers hold `${secret:NAME}` references;
`resolve_secret()` turns them into plaintext at the point of use — the value
never re-enters the `Config` object, logs, or telemetry. The `ExecTool`
injects execution-scoped secrets into subprocess environments via
`collect_for(consumer)` so scripts access credentials without the agent ever
seeing the values. After any in-process write the store is reloaded and the
redactor is rebuilt so the next tool result immediately picks up the new secret.

### Pairing flow

External channels gate unrecognized DM senders. When a new sender contacts a
channel, `BaseChannel._handle_message` checks `is_approved(channel, sender_id)`.
If the sender is not in `pairing.json` and there is no `allowFrom` match, the
channel generates a time-limited pairing code (`generate_code`, 10-minute TTL)
and sends it back as a formatted message. The account owner then issues one of
these commands to approve or manage access:

| Subcommand | Effect |
|---|---|
| `/pairing list` | Show pending codes with their expiry |
| `/pairing approve <code>` | Approve the sender; adds them to `pairing.json` |
| `/pairing deny <code>` | Discard a pending code without approving |
| `/pairing revoke <user_id>` | Remove an approved sender from the current channel |
| `/pairing revoke <channel> <user_id>` | Remove an approved sender from a specific channel |

These subcommands are handled by `handle_pairing_command` in `durin/pairing/store.py`.
The store uses a module-level `threading.Lock` plus `cross_process_lock` so
operations are safe from both async channel handlers and sync CLI contexts.

## 5 Key types and entry points

| Symbol | File | Role |
|---|---|---|
| `MessageBus` | `durin/bus/queue.py` | Two `asyncio.Queue`s (inbound / outbound); pure async decoupler between surfaces and agent |
| `InboundMessage` / `OutboundMessage` | `durin/bus/events.py` | Message envelope: `channel`, `chat_id`, `content`, `media`, `metadata` (routing flags); `InboundMessage.session_key` property derives the session key |
| `AgentLoop` | `durin/agent/loop.py` | Per-turn state machine and command dispatcher; polls `bus.inbound`, routes to `CommandRouter` or agent; publishes `bus.outbound` |
| `AgentRunner` | `durin/agent/runner.py` | LLM iteration core: tool batches, streaming, redaction, context governance |
| `CommandRouter` | `durin/command/router.py` | Three-tier dispatch (priority / exact / longest-prefix); `is_priority()` gates lock-free commands |
| `BuiltinCommandSpec` / `cmd_*` | `durin/command/builtin.py` | Slash-command metadata (`BUILTIN_COMMAND_SPECS` tuple) and async handlers for `/new`, `/stop`, `/restart`, `/status`, `/usage`, `/retry`, `/model`, `/persona`, `/effort`, `/history`, `/goal`, `/help`, `/plan`, `/build`, `/mode`, `/sessions`, `/resume`, `/compact`, `/copy`, `/name`, `/hotkeys`, `/memory`, `/skills`, `/remember`, `/forget`, `/sources`, `/audit`, `/why`, `/version`, `/pairing` |
| `DurinApp` | `durin/cli/tui/app.py` | Textual TUI app; `on_mount` spawns `agent_loop.run()` and `_consume_outbound`; maps metadata flags to widget operations |
| `run_interactive` | `durin/cli/commands.py` | Interactive CLI loop: `PromptSession`, surrogate-sanitize, drag-drop pre-process, bus publish, `_consume_outbound` render |
| `Config` | `durin/config/schema.py` | Pydantic `BaseSettings` root: `agents`, `providers`, `channels`, `tools`, `memory`, `gateway`, `telemetry`, `appearance`, `model_presets`, `skills`, etc. |
| `load_config` / `save_config` / `mutate_config` | `durin/config/loader.py` | Config I/O: layout-transparent (split or legacy monolith); atomic cross-process write; auto-migration to split on first use |
| `SecretStore` | `durin/security/secrets.py` | Plaintext-0600 JSON store; `SecretEntry` fields: `value`, `service`, `account`, `description`, `scope`, `origin`, `created_at` (`name` is the map key, not a model field) |
| `resolve_secret` / `SecretRedactor` | `durin/security/secrets.py` | `resolve_secret()` dereferences `${secret:NAME}` at use; `SecretRedactor` applies value-based + pattern-based redaction on tool results |
| `handle_pairing_command` | `durin/pairing/store.py` | Pure function executing `/pairing` subcommands (list / approve / deny / revoke); `generate_code` / `approve_code` / `revoke` manage `~/.durin/pairing.json` under `threading.Lock` + `cross_process_lock` |
| `ask_user_question` / `request_secret` / `exit_plan_mode` / `todo_write` | `durin/agent/tools/ask_user.py`, `durin/agent/tools/secrets.py`, `durin/agent/tools/plan_mode.py`, `durin/agent/tools/todos.py` | Interactive tools; payload-canonical contract (arguments carry display content); rich channels render widgets, dumb channels get serialized fallback |
| `pending_answers` | `durin/agent/pending_answers.py` | Per-session registry of typed (`question` / `approval`) waits on the user; `can_block()` allows one only for an interactive session with a live consumer that can take a reply mid-turn |
| `RICH_PAYLOAD_CHANNELS` | `durin/agent/user_payloads.py` | Set of channel names that render structured tool payloads natively: `{"websocket", "cli"}` |
| `ApprovalCard` | `webui/src/components/thread/ApprovalCard.tsx` | The approval a turn waits on: summary, reviewed detail, Approve / Reject; decides only through its `onDecide` prop (the socket frame in a chat, the REST decision route on the Pending page) |
| `PendingView` | `webui/src/components/PendingView.tsx` | The Pending page: every item waiting on the person, grouped by source, each with its own section's card; reports the count for the sidebar badge |
| `AgentLoop.approval_exec_deps` | `durin/agent/loop.py` | Live handles (exec tool, MCP service on the live runtime) for an approval decided after its turn stopped waiting |
| `theme.py` / `tokens.css` | `durin/cli/theme.py` / `design/tokens.css` | Six Textual themes (ithildin/forge/mithril × light/dark) mirroring the CSS token values; a test pins the two together so they cannot drift |
| `process_dragged_paths` | `durin/cli/dragdrop.py` | Scans input for absolute file paths; copies media to `<workspace>/.media/<sha>.<ext>`; returns `(cleaned_text, media_list)` |

## 6 Configuration and surfaces

### Launch surfaces

| Surface | How to start |
|---|---|
| Textual TUI | `durin agent` — the default |
| Legacy REPL | `durin agent --legacy` — single-line input, no streaming UI |
| WebUI (gateway) | `durin gateway` — serves the WebSocket channel + SPA on `channels.websocket.host:port` |

### WebUI features

The WebUI (served by `durin gateway` on the websocket channel's host and port,
default `127.0.0.1:8765`; `gateway.public_url` overrides the URL `durin status`
prints) provides browser-based interaction over WebSocket.

**Composer toolbar.** Above the text input, two pill buttons control the model
and agent:
- **Agent pill** (left, icon + "mode · persona"): Opens a popover with two
  sections. The mode section lists the registered agent modes (the built-in build, plan, explore and read, plus any defined in config);
  selecting one publishes `/mode <name>`. The persona section lists all configured
  personas (each with name and optional description); selecting one publishes
  `/persona <name>`. Personas lazy-load on first popover open.
- **Model pill** (right, icon + model name + "effort" badge): Opens a popover
  with two sections. The model section lists configured model presets and provides
  a custom provider/model entry; selecting one publishes `/model <ref>`. The effort
  section lists reasoning levels (Default / Off / High / Max); selecting one
  publishes `/effort <level>`. The current effort level (if any) is extracted from
  the active model preset's suffix (e.g. `default:high` → `high`). `/effort`, and
  the TUI's effort picker, switch to a variant of the active preset
  (`<preset>:<level>`) that keeps every other setting of the preset.

**Sending while the agent works.** A plain message sent mid-turn is deferred
server-side: it enters the conversation when the current work finishes its
response, and the message row shows a "queued" chip until then (driven by the
`message_queued` / `queued_consumed` WebSocket acks). The composer's steer
button (compass icon, visible while streaming) sends the text flagged as a
steer instead: it injects into the running turn as mid-work guidance. Stop
remains the hard interrupt.

**Empty-state landing.** When a chat is first opened, a centered greeting is
shown above the composer. There are no suggestion chips or canned prompts.

**Edit affordance.** The last user message shows a pencil button on hover; clicking
it reloads the message's text into the composer input for revision. This is a refill
only — it does not truncate history or automatically resend.

**Lazy older history.** Opening a session loads only the newest page of its
transcript; scrolling near the top fetches the previous page and prepends it
without moving the visible content. A "Loading earlier messages…" indicator
shows while a page is in flight, and once the start of history is reached the
top of the thread renders a "Beginning of conversation" label instead.

**Deleting a chat.** The sidebar's chat menu asks for confirmation in an
in-page dialog, then calls `DELETE /api/v1/sessions/{key}`. The session's
transcript, its metadata sidecar, the rendered transcript with its search
rows, and the dashboard's own thread files are removed, so memory search does
not find a deleted chat.

### TUI features


The Textual TUI (`durin agent`, the default) provides richer interaction affordances
than the interactive CLI.

**Keybindings**

| Binding | Action |
|---|---|
| Ctrl+B | Toggle the sidebar (WORK / TODO / FILES / MCP sections) |
| Ctrl+Shift+P | Open the persona picker modal |

**Persona picker.** The Ctrl+Shift+P modal lists all configured personas, showing
each persona's name, soul, and model. The currently active persona is marked.
Selecting a persona publishes `/persona <name>` into the session.

**Steer (Ctrl+G).** Sends the current input as a steer — injected into the
running turn as mid-work guidance. A plain Enter send while the agent works is
deferred until the turn finishes its response, and a toast confirms it was
queued.

**Footer.** The footer displays the wall-clock duration of the last completed
turn and the active agent mode.

**Edit affordance.** Each user message carries a dim edit hint; clicking the
message reloads its text into the composer input for revision. This is a refill
only — it does not truncate history or automatically resend.

**Tool call bubbles.** The memory-recall bubble's header shows the hit count
once the search ends, an empty recall leaves no bubble at all, and the
enclosing activity cluster's tool count — and the cluster itself, if that
bubble was its only child — follows suit.

**Empty-thread landing.** When the thread is empty, the chat area shows only
the durin logo/banner — no suggestion chips or canned prompts. A
scroll-to-bottom control appears when the user has scrolled up from the latest
message.

**Resumed sessions.** Opening a saved session replays its most recent
messages as bubbles. When more exist, a dim note above them says how many are
hidden and points at `/history`.

### Key config keys

**Channels**

| Key | Default | Effect |
|---|---|---|
| `channels.send_progress` | `true` | Stream agent text progress to the channel |
| `channels.send_tool_hints` | `false` | Stream tool-call hint messages to the channel |
| `channels.show_reasoning` | `true` | Surface model reasoning when the channel implements it |
| `channels.send_max_retries` | `3` | Max outbound delivery attempts (initial send included) |
| `channels.transcription_provider` | `"groq"` | Unused by the gateway: channels transcribe with the top-level `transcription` settings |
| `channels.transcription_language` | `null` | Unused by the gateway: set the language under `transcription` |

**Appearance**

| Key | Default | Effect |
|---|---|---|
| `appearance.palette` | `"ithildin"` | Color palette: `ithildin` / `forge` / `mithril` |
| `appearance.mode` | `"auto"` | Light/dark mode: `auto` (detects `COLORFGBG` or browser `prefers-color-scheme`) / `light` / `dark` |

**Agent interaction**

| Key | Default | Effect |
|---|---|---|
| `agents.defaults.ask_user_blocking` | `true` | Enable in-turn blocking ask_user (awaits answer inside the same turn without a turn boundary) |
| `agents.defaults.ask_user_answer_timeout_s` | `300` | Seconds before blocking ask_user falls back to yield semantics |

**Gateway**

| Key | Default | Effect |
|---|---|---|
| `gateway.host` | `"127.0.0.1"` | Bind address of the `/health` endpoint (the WebUI binds `channels.websocket.host`) |
| `gateway.port` | `18790` | Port of the `/health` endpoint (the WebUI listens on `channels.websocket.port`) |
| `gateway.daemon` | `false` | Run gateway detached (PID file + log file) |
| `gateway.webui_enabled` | `true` | Auto-enable WebSocket channel so the embedded WebUI is served |

**Other**

| Key | Default | Effect |
|---|---|---|
| `model_presets` | `{}` | Named `ModelPresetConfig` entries; `/model <preset>` switches at runtime |
| `agents.defaults.unified_session` | `false` | Share one session across all channels |

### Filesystem paths

| Path | Contents |
|---|---|
| `~/.durin/config.json` | One-line marker `{"_layout": "split"}` after migration |
| `~/.durin/config.json.d/*.json` | Per-topic config files (one per non-default top-level section) |
| `~/.durin/config.json.legacy` | Backup of the pre-split monolith (written once, not updated) |
| `~/.durin/secrets.json` | Plaintext secret store, mode 0600 |
| `~/.durin/pairing.json` | Approved senders + pending pairing codes per channel |
| `<workspace>/.media/` | Workspace-local copies of dragged/dropped media files |

## 7 Curated rationale

**One bus for all surfaces.** Every surface routing through the same
`MessageBus` means a new channel (say, a Discord adapter) gets the full agent
behavior for free — slash-command routing, interactive tool payloads, streaming,
session management — without touching agent code. The only surface-specific work
is rendering.

**Payload-canonical interactive tools.** Encoding the display content in tool
*arguments* rather than having the model re-present it in prose creates a
reliable rendering contract. The channel sees the structured payload and renders
it as a native widget; the model never gets a chance to misstate the question or
reformat the plan. For channels that cannot render widgets, the serialized
fallback reproduces the same content from the stored session metadata rather
than re-asking the model.

**Config split-layout.** Keeping one JSON file per top-level section means a
diff to `channels.json` does not touch `providers.json`. The section set is
derived from the serialized config at write time so newly added top-level fields
are never silently dropped by a hardcoded list.

**Secrets isolated from config.** A `${secret:NAME}` reference in config is
inert on disk and inert in the `Config` object. The value only materializes at
the moment a provider or tool calls `resolve_secret()`, and it goes straight to
the consumer without touching any persisted path. This means accidentally
committing or sharing `config.json` leaks only a reference, not the credential.

**Pairing as a channel-level gate.** Unrecognized DMs never reach the agent.
`BaseChannel._handle_message` checks `is_approved` before publishing to the bus
and sends a pairing code reply instead of an error — so the channel appears
responsive to the new user and the owner can approve them at leisure.
