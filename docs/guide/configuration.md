# Configuration

durin is configured through a single JSON file that lives inside the **durin home
directory**. This guide covers where that file lives, how to inspect and edit it,
and what every top-level configuration section controls.

> **This reference is schema-sourced.** The key names, defaults, and descriptions
> below come directly from `durin/config/schema.py`, where every field carries a
> description. To introspect any key (type, default, constraints, description)
> straight from the schema, run:
>
> ```
> durin config schema
> durin config schema memory.dream.enabled
> ```

---

## Where config lives

### The durin home directory

durin stores all instance state — config, memory, sessions, secrets — under a
single directory called the **durin home**. By default that is `~/.durin`. Set
the environment variable `DURIN_HOME` to any path to use a different location:

```
DURIN_HOME=/path/to/my-instance durin agent
```

Each value of `DURIN_HOME` is a fully independent instance: its own config, its
own ports, its own memory store. This makes it straightforward to run a
development instance alongside your daily-driver instance without any
interference (see `durin/config/home.py` for the resolution logic).

### The config file

The configuration lives in the durin home, split by section: on first load
durin saves each top-level section as its own file under `config.json.d/`
(`agents.json`, `channels.json`, …), keeps the original as
`config.json.legacy`, and turns `config.json` into a small marker naming that
layout. Edit it with `durin config set`, with `durin config edit` (which opens
the whole config in your editor and validates it before saving), or from the
dashboard. A hand edit belongs in the section's file under `config.json.d/`;
edits to `config.json` itself are not read.

To see the exact path for the active instance:

```
durin config path
```

### When the config does not load

A config file does not load when it cannot be parsed (a JSON syntax error, a
byte that is not UTF-8, nesting too deep to read) or when a setting in it fails
validation (`"temperature": "hot"`, a number too large to read, which reads as
infinity). The compaction cap is the exception: a value it cannot use is
dropped and the rest loads. When something does not load:

- **durin still runs**, on defaults for what failed: the section of a file it
  could not read, or the whole config when a setting fails validation.
- **durin changes nothing on disk.** Every save is refused until the config
  loads again: `durin config set`, `durin config edit`, the dashboard's
  settings, the API, `durin onboard`, `durin upgrade` and `durin secret
  migrate` say so and name each file with its error; background saves (the
  example personas seeded at startup, an OAuth login completing) log the same
  as an error. Your hand-edited file stays exactly as you left it.
- **It tells you where.** `durin doctor` fails its `config valid` check,
  `durin status` says the config did not load, and the gateway's startup log
  has one error line, each naming the files and their errors.

To fix it, edit the files named (any JSON linter points at a syntax error), or
replace them with a backup: `config.json.legacy`, or a timestamped
`config.json.d.bak.*` that `durin onboard` leaves before it rewrites the
config. `durin config edit` cannot open a config that does not load, since
saving its merged view would drop the broken file's settings. Run `durin
doctor` again to confirm, then restart the gateway so it reads the fixed
config.

### Environment variable overrides

Because the root config class is a pydantic `BaseSettings` with the prefix
`DURIN_` and nested delimiter `__`, any config key can be overridden by an
environment variable. Example:

```
DURIN_GATEWAY__PORT=19000 durin gateway
```

Nested keys use double-underscores: `DURIN_AGENTS__DEFAULTS__MODEL=...`.
Environment variables always win over the file value.

---

## Inspecting and editing config

All config commands read (and write) through the schema, so defaults are
always applied and invalid edits are rejected before anything is written to
disk.

| Command | What it does |
|---|---|
| `durin config path` | Print the absolute path to `config.json` |
| `durin config show` | Show the full config (secrets masked) |
| `durin config show providers.anthropic` | Show one section |
| `durin config show --raw` | Show config with secrets unmasked |
| `durin config get agents.defaults.model` | Print one effective value (defaults applied) |
| `durin config schema memory.owner` | Describe one key from the schema: type, default, constraints, description |
| `durin config set channels.websocket.port 19000` | Set one value (validated before write) |
| `durin config edit` | Open config in `$EDITOR`; restore on validation failure |
| `durin config import ~/.durin_backup` | Import a config and migrate plaintext secrets |

**Casing.** `snake_case` is the canonical form everywhere — the on-disk config,
the HTTP/WS API, and the webui all use `snake_case` (matching the Python field
names). Input is case-tolerant: `set`/`get` and the loader accept both
`snake_case` and `camelCase`, so a legacy camelCase config still loads and is
rewritten to `snake_case` on the next save. Output is always `snake_case`.
Case tolerance applies to field names only: a key you choose — a model name
under `providers.<provider>.models`, a preset name, a header name — is kept
exactly as typed.

**Keys that contain dots.** A path is split on dots, so a key with a dot in
it — most model names: `glm-5.3`, `gpt-4.1`, `MiniMax-M2.5` — goes in
brackets, quoted with `"` or `'`:

```
durin config set 'providers.zai_coding_plan.models["glm-5.3"].context_window_tokens' null
durin config get 'providers.zai_coding_plan.models["glm-5.3"]'
durin config set "model_capabilities['zai_coding_plan/glm-5.3'].supports_vision" false
```

Quote the whole path for the shell, as above. A key without dots, field
names included, can be written either way (`models.glm-5-turbo` or
`models["glm-5-turbo"]`, `.max_tokens` or `["maxTokens"]`). `set`
refuses — and changes nothing — when the value would not land where the path
says: a misspelled field, or a dotted model name written without brackets,
which would otherwise split into unrelated keys.

**List items.** An item of a list is addressed by its index, from `0`,
dotted or in brackets — `agents.defaults.fallback_models.1.max_tokens` and
`agents.defaults.fallback_models[1].max_tokens` are the same key. `set` writes
only into an item the list already has and only into an item that is a
section (a fallback given by preset name is a plain value: edit that preset
instead); to add or remove an item, set the whole list:

```
durin config set agents.defaults.fallback_models '["judge-cold", {"model": "glm-5-turbo", "provider": "zai_coding_plan"}]'
```

---

## Configuration sections

### `agents`

Controls the agent loop: the active model, generation parameters, session
behaviour, tool iteration limits, and per-model capability overrides.

**`agents.defaults`** — default parameters applied to every new agent session:

| Key | Default | Meaning |
|---|---|---|
| `workspace` | `<durin_home>/workspace` | Working directory for file tools |
| `model` | `anthropic/claude-opus-4-5` | Active model (`provider/name` form) |
| `provider` | `auto` | Provider name or `"auto"` for auto-detection |
| `model_preset` | `null` | Named preset from `model_presets`; takes precedence over `model` + `provider` |
| `persona` | `null` | Default persona name for interactive chats; `null` = the workspace SOUL + default model |
| `max_tokens` | `8192` | Output token cap for a model whose limit nothing else declares — the last step of the [model limits](#model-limits) chain |
| `context_window_tokens` | `65536` | Context window (tokens) for a model whose window nothing else declares — the last step of the [model limits](#model-limits) chain |
| `temperature` | `0.4` | Generation temperature |
| `reasoning_effort` | `null` | `low` / `medium` / `high` / `adaptive` / `none`; `null` preserves the provider default. `none` turns thinking off where the provider has a switch for it; elsewhere it leaves the provider default |
| `max_tool_iterations` | `200` | Tool call iterations cap per turn |
| `max_concurrent_subagents` | `3` | Parallel sub-agent concurrency cap (set `1` to force serial) |
| `max_concurrent_interactive` | `4` | Interactive-lane cap: human-facing turns running at once across all sessions (env `DURIN_MAX_CONCURRENT_REQUESTS` overrides at runtime) |
| `concurrency_ceiling` | `12` | Global ceiling on total in-flight turns + subagents across all lanes; keep `>=` the interactive cap |
| `max_tool_result_chars` | unset | Largest tool result kept whole in the model's context; a larger one is saved to a file the agent reads in pages (`read_file` and `grep` size their pages under this cap). Unset, it follows the model's context window: `16000` below 100k tokens, `32000` from 100k, `64000` from 200k, never more than 30% of the input budget (the window minus what is held for the answer). A number here applies to every model |
| `provider_retry_mode` | `standard` | `standard` or `persistent` retry strategy. In either mode, an answer that reports a plan or account state no retry can change (an exhausted usage window, an expired plan, a model outside the plan) is returned after one request |
| `fallback_models` | `[]` | Ordered list of preset names or inline model specs (`{model, provider, max_tokens?, context_window_tokens?, temperature?, reasoning_effort?}`) to try on provider failure. Each fallback runs with its own model's limits (see [model limits](#model-limits)), and the run's window is the smallest of the primary's and every fallback's known window, so a failover fits the same prompt. A fallback the catalog does not know (a local or custom model) lowers it only once its window is declared (its `context_window_tokens` or its model's entry); `durin status` and `durin doctor` name the fallback that caps the window |
| `timezone` | `UTC` | IANA timezone for date-aware tools (e.g. `America/New_York`) |
| `bot_name` | `durin` | Display name shown in CLI prompts |
| `bot_icon` | `⚒️` | Icon shown next to the bot name in CLI; `""` to omit |
| `unified_session` | `false` | Share one session across all channels (single-user multi-device) |
| `ask_user_blocking` | `true` | `ask_user` tool awaits the user's next message inside the same turn |
| `ask_user_answer_timeout_s` | `300` | Timeout (seconds) before `ask_user` degrades to yield |
| `plan_stall_turns` | `8` | Turns without todo progress before a reassess reminder is injected; `0` disables |
| `disabled_skills` | `[]` | Skill names to exclude from loading |
| `max_messages` | `480` | Max messages replayed from session history; `0` uses default |
| `consolidation_ratio` | `0.5` | How far a compaction reduces the prompt, as a fraction of the compaction trigger (`0.5` = down to half the trigger) |
| `preemptive_compact_ratio` | `0.5` | Fraction of context window that triggers pre-emptive compaction. Raised to a floor on windows under 512K (a low ratio thrashes there), and never above what a run may send |
| `preemptive_compact_max_tokens` | `256000` | Absolute cap, in tokens, on where pre-emptive compaction fires: it fires at the smaller of this and the ratio's trigger. On a 1M-window model the default ratio alone would let every long turn ship up to 500K tokens. A window whose ratio trigger is already lower is unaffected. At least `64000`, since a cap under the prompt's fixed part (system prompt, tool schemas, summary) would compact on every turn; `null` or `0` removes the cap (the ratio alone). Chat compaction only: workflow nodes and subagents trim their context to their model's window instead |
| `decision_log_enabled` | `true` | Record key decisions/findings across compaction boundaries |
| `compaction_learnings_enabled` | `true` | Distil durable user learnings (preferences, corrections) at compaction time |
| `decision_log_max_entries` | `10` | Cap on decision-log entries re-injected each turn |
| `decision_log_max_chars` | `3000` | Total character cap on the decision log. Re-injected every turn, so raising it costs tokens on every request; lowering it too far starves the auto-extracted channel, since manual `note_decision` entries hold their slots first |
| `parallel_tool_calls` | `{}` | Per-model substring → bool map for the `parallel_tool_calls` request flag |
| `tool_hint_max_length` | `40` | Max characters for tool-call hints shown in the channel (e.g. `$ cd …/project`) |
| `context_block_limit` | `null` | Hard limit, in tokens, on what the chat and its subagents may send: when set it replaces the input budget their model's window gives them |

**How the compaction settings fit together.** The chat compacts, at turn
boundaries (before a turn is built, after it is saved, and when a turn
overflows), once the prompt reaches its *trigger*: the window of the model
the turn runs on times `preemptive_compact_ratio`, lowered to
`preemptive_compact_max_tokens` when that is smaller. A compaction then summarizes the oldest turns until the
prompt is down to `consolidation_ratio` times the trigger. `context_block_limit`
outranks both: when set, the trigger and the history replayed into a turn
always stay under it, whatever the ratio and the cap say. Inside one long turn
of tool calls, the run trims old tool results by its own budget instead, so
the cap bounds what each turn starts from, not what a single turn may reach.

The part of the prompt a compaction cannot summarize (the system prompt,
`AGENTS.md` included, the tool schemas, the summary so far) can nearly fill
the trigger on its own, for example a very long
`AGENTS.md` under a low cap. A compaction then frees almost nothing, so after
one that leaves less than a quarter of the usual room under the trigger, the
chat waits until the prompt has grown by the usual room before compacting
again: its prompts run past the trigger for a while instead of compacting on
every turn. The wait stops at the window's ceiling, the most a turn may start
from (the input budget less a safety margin): where the system prompt and the
tool schemas leave less than the usual room under it, as a very long
`AGENTS.md` on a small window does, the chat compacts whenever the prompt
reaches the ceiling, which can be every turn. It stops waiting once there is
room again (a shorter `AGENTS.md`), after `/new` or `/compact`, and when a
turn runs on a model with other limits.

On a small window the summary so far would take much of that room by itself.
When it does not fit beside the message and the conversation history, a
prompt carries it cut to a quarter of what the system prompt, the tool
schemas and the turn's own message leave of the input budget, its oldest
parts left out first. The message is counted as at least a fixed allowance,
so the cut stays the same from one ordinary message to the next and the
provider's prompt cache keeps working. The decision log rides in the message: when the
message would not fit with all of it, the prompt leaves out its oldest
automatic entries first (the ones durin records on its own), then the oldest
ones recorded with `note_decision`, until it does.

When the system prompt, the tool schemas and the message alone are over the
input budget, no compaction can make the turn fit: it fails at once, and the
error names the largest parts of the prompt (`AGENTS.md`, the tool
definitions, the message) so you know what to shorten.

An empty `preemptive_compact_max_tokens` in the settings editor is `null`,
and `null` means two different things: under `agents.defaults` it is no cap,
while on a preset it is the `agents.defaults` cap. To turn the cap off for
one preset, set that preset's value to `0`.

A running gateway applies an edit to `agents.defaults.preemptive_compact_ratio`
or `preemptive_compact_max_tokens` from the next turn. A preset's own ratio
and cap reach it like the preset's other settings. The preset
`agents.defaults.model_preset` selects is read from the configuration on
every turn: switching to another preset, or editing the selected one,
applies from the next turn. A preset picked with `/model` or the model picker
is held as it was loaded: an edit to it applies after a restart
(`durin gateway restart`), or sooner when a settings change reloads the
presets (saving a persona, the default model or a concurrency limit). A
change to what the configuration selects (another preset, or an edit to the
selected one) replaces such a pick from the next turn. New limits for a
model in the refreshed model catalog are not such a change.

**`agents.aux_models`** — optional auxiliary model bridges (used only when the primary model lacks the modality):

| Key | Default | Meaning |
|---|---|---|
| `aux_models.vision` | `null` | Aux model for vision inputs (`preset` or `model`+`provider`) |
| `aux_models.audio` | `null` | Aux model for audio inputs |
| `aux_models.memory` | `null` | Highest-priority model for memory dream passes; overrides `dream.model_override` and the bundled default |
| `aux_models.subagents` | `null` | Model for spawned subagents; unset = the subagent inherits the parent session's model |
| `aux_models.automations` | `null` | Model for automations' semantic trigger-filter calls; unset rides the agent's own live model instead of falling back to a separate default preset |
| `aux_models.loops` | `null` | Legacy key: populates `aux_models.automations` above when set and `automations` isn't. Set `automations` instead |

**`model_presets`** — named sets of model + generation parameters for quick switching.
Each entry under `model_presets` is a `ModelPresetConfig`:

| Key | Default | Meaning |
|---|---|---|
| `model` | (required) | Model identifier |
| `provider` | `auto` | Provider or `"auto"` |
| `max_tokens` | unset | Output token cap; unset takes the model's own (see [model limits](#model-limits)) |
| `context_window_tokens` | unset | Context window; unset takes the model's own (see [model limits](#model-limits)) |
| `temperature` | `0.1` | Temperature |
| `reasoning_effort` | `null` | Thinking effort hint |
| `request_timeout_s` | `null` | HTTP timeout in seconds for an OpenAI-compatible provider; overrides `DURIN_OPENAI_COMPAT_TIMEOUT_S` |
| `top_p` | `null` | Nucleus sampling, sent to OpenAI-compatible providers and Azure OpenAI; `null` = not sent |
| `top_k` | `null` | Top-k sampling; non-standard, sent via `extra_body` to OpenAI-compatible providers only |
| `repeat_penalty` | `null` | Repetition penalty; non-standard, sent via `extra_body` to OpenAI-compatible providers only |
| `preemptive_compact_ratio` | `null` | Per-preset compaction trigger; `null` inherits from `agents.defaults` |
| `preemptive_compact_max_tokens` | `null` | Per-preset absolute compaction cap in tokens, at least `64000`. `null` inherits the `agents.defaults` cap, and `0` means no cap for this preset (its ratio alone) |

#### Model limits

Every model run — the chat, a named preset, a `/model provider model` pick, a
workflow node, a subagent, an aux model, a fallback — uses the context window
and output cap of the model it runs on. A value set where the run is chosen (a
preset's `context_window_tokens` / `max_tokens`, an inline fallback's) wins;
whatever is left unset comes from:

1. the model's entry under `providers.<provider>.models.<model>`,
2. the model's real limits: its `max_input_tokens` / `max_output_tokens` under
   `model_capabilities` if you declared them, else the model catalog (the window
   and output limit the provider publishes),
3. `agents.defaults.context_window_tokens` / `agents.defaults.max_tokens`.

Wherever it is set, a window or output cap is at least 1: `durin config set`
and the settings editor refuse `0` (unset the value with `null` instead), and
a value below 1 already in the file is treated as unset when the config loads,
with a warning in the log.

The entry and the catalog are read under the provider the run actually goes
to: a preset (or the default model) on `"auto"` uses the provider its model
routes to, and a spelling such as `zai-coding-plan` or `zaiCodingPlan` reads
the `zai_coding_plan` entry. A preset that sets only `model` and a
`temperature` therefore runs with the model's real limits. A model with no
entry and no real limits takes `agents.defaults`: one that no configured
provider serves, or one the catalog does not list and `model_capabilities`
does not describe, as is common for a local or custom model.

A model's entry holds only what you put there: durin never copies a preset's
values or `agents.defaults` into it. A preset's `temperature` or limits apply
to runs on that preset alone, and `agents.defaults` stays the fallback of the
last step above — so a window or output cap there never reaches a model the
catalog knows. To cap such a model (for cost), set the value in its entry or
on the preset that runs it. `durin doctor` warns when `agents.defaults` holds a
window or output cap (other than the default) that the default model does not
run with, and prints the command that sets it on the model's entry instead.

A configured value **above** what the model really accepts (step 2: your
`model_capabilities` value, else the catalog's) is capped to it when the run
starts, and one warning names the provider, the model, the configured and the
real value: a window larger than the real one lets a prompt grow past what the
provider accepts, and it is rejected instead of being compacted first. A value
**below** it is kept — a smaller window or output cap is a legitimate way to
bound cost. When the catalog is stale or wrong for a model, declare its real
limits under `model_capabilities` rather than raising a window past the cap.
A catalog output limit is also held to the model's documented cap (some
aggregator rows list far more than the model can emit), and an output cap is
never larger than the window it runs in.
`durin doctor` lists every configured value that differs from the real limit
in its "model limits" check: one above warns and comes with the exact command
that unsets it, one below is listed so a forgotten cap does not go unnoticed.
To go back to the model's own limit, unset the value (a model name with dots
goes in brackets, see [keys that contain dots](#inspecting-and-editing-config)):

```
durin config set 'providers.zai_coding_plan.models["glm-5.3"].context_window_tokens' null
```

**`model_capabilities`** — user-declared capability overrides keyed by model name
(bare or `provider/model`). Provider-qualified keys win over bare names. Any field
left `null` falls through to the vendored snapshot. Useful for local fine-tunes or
when the snapshot is wrong for your deployment. `max_input_tokens` and
`max_output_tokens` set here are the model's real limits for
[model limits](#model-limits): the value an unset window or output cap takes, and
the ceiling a configured one is capped at.

---

### `personas`

Named personas — a SOUL plus an optional model — selectable for a chat or a cron
job. Each entry under `personas` is keyed by persona name and is a `PersonaConfig`:

| Key | Default | Meaning |
|---|---|---|
| `soul` | `default` | SoulStore slug for the persona's SOUL; `default` = the workspace `SOUL.md` |
| `model` | `null` | Model picker ref (a preset name or a `provider model` pair); `null` uses the global default model |
| `temperature` | `null` | Generation temperature override; `null` uses the resolved model's own temperature |
| `description` | `null` | Human-readable description shown in the persona picker |

---

### `agent_modes`

User-defined agent modes, registered into the mode registry at startup alongside
the built-ins (`build` / `plan` / `explore` / `read`, which cannot be overridden here). Each
entry under `agent_modes` is keyed by mode name and is a `ModeConfig`:

| Key | Default | Meaning |
|---|---|---|
| `description` | `""` | Human-readable description shown in the mode picker |
| `allowed` | `null` | Tool names allowed while the mode is active; `null` = full access (every tool) unless denied |
| `denied` | `[]` | Tool names denied while the mode is active; denied always wins over allowed |
| `prompt_suffix` | `""` | Text appended to the system prompt while the mode is active |
| `icon` | `null` | Optional glyph name for the UI; the picker falls back to a generic glyph when unset |

While a mode is active in a conversation, a sub-agent or a workflow node, a
script run by `execute_code` can call only the tools the mode allows: a call to
any other one fails inside the script with the same message a direct call gets,
and the tool's description lists only the allowed ones.

An `allowed` list that names an MCP tool keeps reaching it when many MCP tools
are connected and their definitions are deferred (see `tools.mcp_deferral`): the
mode then also gets `mcp_find_tools` and `mcp_invoke`, which find and call only
the MCP tools the list names. Put either one in `denied` to keep it refused.

---

### `appearance`

Visual theme shared by the TUI and the web dashboard.

| Key | Default | Meaning |
|---|---|---|
| `palette` | `ithildin` | Colour identity: `ithildin`, `forge`, or `mithril` |
| `mode` | `auto` | Light/dark mode: `auto` (detect from terminal/browser), `light`, or `dark` |

---

### `channels`

Global defaults for all chat channels. Each channel can override most of these
per-channel. Plugin and built-in channel-specific config lives as extra keys
under this section.

| Key | Default | Meaning |
|---|---|---|
| `send_progress` | `true` | Stream agent text progress to the channel |
| `send_tool_hints` | `false` | Stream tool-call hints (e.g. `read_file("…")`) |
| `show_reasoning` | `true` | Surface model reasoning when the channel implements it |
| `send_max_retries` | `3` | Maximum delivery attempts (initial send included) |
| `queue_mode` | `{}` | Per channel name: `steer` (a message sent mid-turn enters the running turn as guidance) or `followup` (it waits for the turn's answer). Unlisted channels steer, except `websocket`, `cli` and `api` |
| `transcription_provider` | `groq` | Unused: voice messages on every channel are transcribed with the top-level [`transcription`](#transcription) settings |
| `transcription_language` | `null` | Unused: set the language hint in `transcription.language` |

Transcription API keys are set in the [`transcription`](#transcription) section
below. For channel-specific setup see the [channels guide](channels.md).

---

### `transcription`

Global voice transcription settings, used for voice messages on every channel;
there is no per-channel override.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Master toggle for transcription |
| `mode` | `auto` | `auto`, `preview`, or `off` |
| `provider` | `local` | Backend: `local`, `openai`, `groq`, or `http` |
| `language` | `null` | ISO-639-1 language hint |
| `max_duration_s` | `600` | Maximum audio clip duration in seconds |
| `cache_transcripts` | `true` | Cache transcript results to avoid re-transcribing |
| `idle_unload_s` | `900` | Unload the loaded engine after this many idle seconds; `0` keeps it resident |

**`transcription.local`** — on-device ASR via sherpa-onnx:

| Key | Default | Meaning |
|---|---|---|
| `engine` | `parakeet` | Engine: `parakeet` or `sensevoice` |
| `model_dir` | `null` | Model directory; `null` = auto-download to `<durin_home>/models/stt/<engine>` |
| `num_threads` | `null` | Thread count; `null` = provider default (2) |

**`transcription.http`** — OpenAI-compatible HTTP endpoint (whisper.cpp, mlx-qwen3-asr, vLLM):

| Key | Default | Meaning |
|---|---|---|
| `base_url` | `null` | Endpoint URL |
| `api_key` | `null` | API key for the endpoint |
| `model` | `null` | Model name to request |

**`transcription.openai`** and **`transcription.groq`** — cloud provider credentials:

| Key | Default | Meaning |
|---|---|---|
| `api_key` | `null` | API key for the provider |
| `api_base` | `null` | Optional base URL override |

---

### `tts`

Text-to-speech for spoken replies in conversational voice mode. See
[docs/internals/voice.md](../internals/voice.md) for architecture.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Master toggle for text-to-speech |
| `provider` | `local` | Backend: `local` (Supertonic) or `openai` (cloud) |
| `language` | `null` | ISO-639-1 language hint; `null` = auto |
| `fallback` | `none` | `openai` to fall through to cloud when local synthesis fails |
| `idle_unload_s` | `900` | Unload the loaded engine after this many idle seconds; `0` keeps it resident |

**`tts.local`** — on-device TTS via Supertonic (ONNX, self-downloading):

| Key | Default | Meaning |
|---|---|---|
| `engine` | `supertonic` | Local engine identifier |
| `voice` | `F4` | Preset voice: `F1`–`F5` or `M1`–`M5` |
| `model_dir` | `null` | Model directory; `null` = auto-download (~260 MB) |

**`tts.openai`** — cloud TTS credentials:

| Key | Default | Meaning |
|---|---|---|
| `api_key` | `null` | API key for the provider |
| `api_base` | `null` | Optional base URL override |

Local TTS needs the `[tts]` extra (`supertonic` + `onnxruntime`); cloud needs only an API key.

---

### `voice`

Hands-free conversational voice mode — the floating orb in the dashboard that
listens, thinks, and speaks. See [docs/internals/voice.md](../internals/voice.md).

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Master toggle for conversational voice |
| `barge_in` | `true` | Allow interrupting playback by speaking over it |
| `vad_threshold` | `0.5` | Browser voice-activity-detection sensitivity (0–1) |
| `end_of_turn_silence_ms` | `700` | Silence (ms) that ends an utterance |
| `idle_timeout_s` | `300` | Auto-exit voice after silence; `0` = never |

**`voice.spoken_render`** — what the voice speaks when a reply is long (the spoken text differs from the full text shown on screen):

| Key | Default | Meaning |
|---|---|---|
| `mode` | `model_led` | `model_led` (speak the opening, rest stays on screen) or `verbatim` (read everything) |
| `long_threshold_words` | `60` | Replies at or under this many words are always read in full |
| `pointer` | "The full answer is on screen." | Sentence appended after the opening in `model_led` mode |

---

### `memory`

Controls the memory subsystem: vector retrieval, the automatic per-turn search, the
always-on Library catalog, previous-session continuity, artifact-keyed recall, dream
passes (extract/refine/skill), background file watching, and health checks. See
[docs/internals/memory/](../internals/memory/) for architecture details.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Enable vector retrieval; when false, memory tools work over markdown files only (grep-level recall) |
| `index_skills` | `true` | Make skills searchable as a `skill` memory class |
| `owner` | `null` | Workspace owner entity ref (e.g. `person:marcelo`); `null` defaults to anonymous |

**`memory.embedding`** — embedding model for the vector index:

| Key | Default | Meaning |
|---|---|---|
| `provider` | `fastembed` | Embedding adapter; currently only `fastembed` |
| `model` | `intfloat/multilingual-e5-small` | Embedding model from fastembed's catalog; multilingual, retrieval-tuned |
| `batch_size` | `32` | Texts per ONNX run inside one embed call; bounds peak activation memory |
| `isolation` | `service` | `service` routes embeds to the gateway-supervised standing embedding server — one warm model shared by every durin process, falling back to `process` when none is reachable; `process` runs them in a recyclable worker subprocess so the ONNX arena is reclaimed with the child; `inline` keeps them in the calling process |
| `worker_recycle_batches` | `64` | With `isolation: process`, recycle the worker after this many embed calls |
| `service_port` | `0` | Loopback port of the standing embedding server; `0` = OS-assigned |
| `service_max_rss_mb` | `0` | RSS cap in MB for the embedding server; the gateway restarts it above the cap. `0` = automatic (a fraction of total RAM) |
| `base_url` | `null` | HTTP provider base URL (reserved for future adapters) |
| `api_key` | `null` | HTTP provider API key (reserved for future adapters) |
| `lazy_eviction` | `false` | Reserved; the model stays resident |

**`memory.dream`** — entity-centric extract / refine / skill passes and their triggers:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Master switch; `false` disables cron + reactive triggers; manual `durin memory dream` still works |
| `cron` | `0 3 * * *` | Cron expression for the daily extract pass |
| `post_compaction` | `true` | Run a dream pass after a session is compacted |
| `on_session_close` | `true` | Run a dream pass when a session is closed with `/new` |
| `discover_enabled` | `true` | Grow the entity graph from agent-mentioned facts (mention-based entity discovery) |
| `distill_references_enabled` | `true` | Distil each ingested reference document into an outline sidecar (abstract + per-section summaries) |
| `seed_entities_from_docs_enabled` | `true` | Seed candidate entity pages from each distilled document's outline (the refine pass dedups them) |
| `curate_topics_enabled` | `true` | Curate the Library's topic index from the distilled abstracts into stable theme labels |
| `consolidate_relations_enabled` | `true` | Canonicalise entity-relation type labels to one surface form so graph edges line up |
| `skill_signals_enabled` | `true` | Extract skill corrections/gaps from session turns and feed the observation queue |
| `skill_gap_min_occasions` | `2` | How many separate occasions (different conversations or different days) a missing-skill gap must be seen on before the nightly pass writes a skill for it; `1` writes one after a single sighting |
| `learnings_sweep_enabled` | `true` | Mine each session's new turns for corrections, preferences, and project facts and write them as feedback entities |
| `skill_suggestions_enabled` | `true` | Also evaluate manual workspace skills in the daily curation and enqueue proposed edits as suggestions (never auto-applied) |
| `model_override` | `null` | Dream model (deprecated — prefer `agents.aux_models.memory`); `null` falls through to the bundled default (resolution order: `agents.aux_models.memory` → `memory.dream.model_override` → bundled default) |
| `min_seconds_between_runs` | `300` | Throttle for reactive triggers; `0` disables throttle (daily cron is never throttled) |
| `max_seconds_per_run` | `3600` | Wall-clock cap per extract, refine and skill-review pass; the pass yields and resumes on the next run; `0` = run to completion |
| `session_summaries_enabled` | `true` | Nightly pass that writes a session summary for conversations that went idle without compacting or `/new`, so every conversation leaves a searchable record |
| `session_summary_idle_hours` | `6` | Hours a conversation must have been idle before the nightly pass summarizes it; a live session is left to the compactor |
| `max_rss_mb` | `0` | RSS cap in MB for the dream worker's process tree; above it the tree is stopped and the dream retries on the next trigger. `0` = automatic (a fraction of total RAM) |
| `min_available_mb` | `1024` | Skip spawning a reactive dream while available system memory is below this many MB (the next trigger or the nightly run picks the work up); `0` disables |
| `always_on_token_budget` | `1500` | Token budget for the always-on guidance pin injected into every prompt; `0` stops durin from pinning by itself. Rules you pin yourself — from the memory page of the dashboard, or by asking the agent to always apply one — come first and are never changed by durin; it fills what is left with rules it picks, keeps those in place from one night to the next, and never pins a single page larger than a short rule. A pin or unpin takes effect in the next conversation |
| `rule_proposals_enabled` | `true` | Each night, look for a shorter wording of every pinned rule (each version of a rule is looked at once) and list it in Pending next to the rule as it is today. Nothing changes until you accept; accepting makes the rule exactly the proposed text, and rejecting keeps it and does not propose that version again |

**`memory.dream.auto_absorb`** — post-dream automatic entity deduplication (ON by default):

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | ON by default; the refine pass auto-merges judged duplicates (recoverable via git revert + tombstone) |
| `confidence_threshold` | `95` | LLM-judge confidence floor (0-100) for an auto-merge |
| `semantic_distance_threshold` | `0.30` | L2² distance below which an embedding-near entity becomes a dedup candidate (refine + discovery); the judge decides the merge, so a looser value trades judge calls for better duplicate recall |
| `escalate_floor` | `70` | Borderline pairs (Tier 1 verdict `unclear`, or `same` with confidence in `[escalate_floor, confidence_threshold)`) escalate to a bounded sub-agent that investigates with read-only tools: the entity pages, their history, the conversations and the reference documents they came from. `0` disables Tier 2 entirely. |
| `tier2_confidence_threshold` | `60` | Merge floor for a verdict the investigating sub-agent returned; below it the pair waits for you on the dashboard's Pending page instead. Its other proposals (an edge between related pages, who keeps an alias, a clearer key) are applied whatever its confidence. The cheap judge's own verdicts keep using `confidence_threshold` |
| `judge_concurrency` | `3` | Judge calls in flight at once during the refine pass (1–8); merges stay one at a time, in candidate order |
| `recheck_days` | `7` | Days before a pair without a settled verdict (an unparseable reply, an `unclear`, a `same` below the merge threshold) is judged again; `0` re-judges it every run. Provider failures are never remembered |
| `judge_reasoning_effort` | unset | Thinking effort (`low`, `medium`, `high`, `adaptive` or `none`) of the refine pass's first judge alone. Unset uses the memory model's own setting, which every other dream pass and the investigating judge keep either way. Less reasoning is faster and can change the answers depending on the model, so check it on this instance's own pairs. Changing it does not re-judge pairs that are already settled |
| `semantic_name_gate` | `prioritize` | How the name signal steers embedding-near candidates: `prioritize` judges pairs whose names share a token or contain each other first, then the rest by distance; `require` judges only those; `off` orders by distance alone. Alias pairs are always judged |
| `auto_resolve` | `true` | Let the dream apply the judges' non-merge resolutions on its own — who owns a contested alias, the typed edge between related entities, a clearer key: the first judge's from `resolve_threshold`, the investigating judge's at any confidence; `false` leaves every non-merge proposal for you on the dashboard's Pending page (merges follow their own thresholds) |
| `resolve_threshold` | `85` | Confidence floor (0-100) for applying a non-merge resolution the cheap judge proposed; below it (from `escalate_floor` up) the pair goes to the investigating sub-agent, whose own proposal is applied whatever its confidence |
| `auto_rename` | `true` | Allow automatic resolutions and merges to give an entity a clearer key (every reference is redirected); `false` applies the rest and leaves keys unchanged |

**`memory.search`** — search pipeline configuration:

| Key | Default | Meaning |
|---|---|---|
| `search.cross_encoder.enabled` | `false` | Enable cross-encoder reranker (triggers a one-time model download on first search) |
| `search.cross_encoder.model` | `BAAI/bge-reranker-base` | Reranker model; MIT, multilingual |
| `search.cross_encoder.batch_size` | `32` | Reranker batch size |
| `search.cross_encoder.top_n` | `10` | Retained for signature compatibility; the rerank reorders candidates rather than trimming them |
| `search.sectioning.max_per_source` | `3` | Max hits from the same ingested document surviving sectioning |
| `search.warm_excerpt_chars` | `600` | Warm-level per-hit summary cut, in characters; cost: a higher value shows more of each hit's content at the price of more tokens per hit |
| `search.warm_max_chars` | `8000` | Total budget for one warm rendering, in characters; past it the remaining hits collapse to a one-line headline pointer each instead of a full block; cost: a higher value lets more hits render in full at the price of a larger response |

**`memory.library`** — the always-on Library awareness catalog in the pinned block:

| Key | Default | Meaning |
|---|---|---|
| `library.awareness_max_docs` | `20` | Documents listed one per line on every turn; `0` keeps only the header, the count and the `Covers:` subject map |
| `library.awareness_abstracts` | `false` | Append each listed document's distilled abstract to its line (roughly doubles the catalog) |

**`memory.continuity`** — previous-session summary shown at the start of a fresh session on a single-user channel:

| Key | Default | Meaning |
|---|---|---|
| `continuity.enabled` | `true` | Show the previous session's summary at the start of a fresh session on the listed channels |
| `continuity.channels` | `["websocket", "cli"]` | Channels whose sessions belong to one person; a fresh session there inherits the newest other session's summary |
| `continuity.max_chars` | `2000` | Tail of the previous summary shown, in characters |
| `continuity.max_turns` | `3` | Turns of the fresh session that carry the previous summary before it drops out |

**`memory.prefetch`** — the automatic memory search that runs once per user turn, before the model sees the message. Its hits ride in that turn's copy of the message (never stored, never replayed); the `memory_search` tool stays available for follow-ups.

What it costs: one warm search on the critical path of every message of `min_query_chars` or more on interactive channels, bounded by `timeout_s` (5 s) — past that the turn proceeds without the hits — plus up to `max_chars` of uncached input per turn. Each hit carries a real summary excerpt (up to `memory.search.warm_excerpt_chars`), not just a headline, so the fenced block is fuller than a headline-only rendering would be; `max_chars` still caps the total regardless. The first search after a cold start can take longer than the steady state while the embedding model loads. It applies even with `memory.enabled: false`, where the search still works over the markdown files (grep-level recall). Turn it off with `memory.prefetch.enabled: false`.

| Key | Default | Meaning |
|---|---|---|
| `prefetch.enabled` | `true` | Run one warm `memory_search` with the user message before the model sees it and fence the hits into the message |
| `prefetch.limit` | `3` | Hits requested from the search (warm level: headline + summary each) |
| `prefetch.max_chars` | `2500` | Budget the search tool renders the recalled hits within, in characters — a hit past it becomes a pointer line instead of a full block; the loop's own cut afterwards is a safety net only |
| `prefetch.min_query_chars` | `40` | Messages shorter than this are not searched (a short follow-up names no subject, so its search mostly finds unrelated material) |
| `prefetch.timeout_s` | `5.0` | Seconds the search may take before the turn proceeds without it |
| `prefetch.backoff_s` | `60.0` | After a timeout or error, skip the prefetch for this many seconds; `0` disables the backoff |

Slash commands, workflow nodes, subagents, and every session kind the runtime treats as autonomous (cron, automation, dream, workflow, sub-agent runs) are never prefetched. A workspace whose lexical index has not been created yet is also skipped, until the first memory write or search creates it.

**`memory.eager_surface`** — freezes the pinned memory block and the hot layer for the life of a session instead of rebuilding them on every prompt build.

What it costs: one render per session instead of one per turn, and a copy of both rendered blocks rides along in every session save, in the sidecar — a few kilobytes per save. The model's eager view is the one rendered at session start; anything written since reaches it through the automatic prefetch (`memory.prefetch`) and the model's own `memory_search` calls, not through the frozen surface itself. The one exception is the pinned block's `always_on` pages: their normal contract is unconditional injection regardless of retrieval, but a page pinned `always_on` or edited after the freeze reaches the model only if a search happens to hit it, until the next session boundary or `refresh_after_min` re-renders the block. Turn it off with `memory.eager_surface.freeze: false` to go back to a fresh render every turn.

| Key | Default | Meaning |
|---|---|---|
| `eager_surface.freeze` | `true` | Keep the pinned block and the hot layer byte-identical for the life of a session; a fresh render happens at session boundaries (`/new`, compaction) and after `refresh_after_min` |
| `eager_surface.refresh_after_min` | `0` | Minutes after which a frozen surface is re-rendered at the next build; `0` keeps it until a session boundary |

How to see it: `/status` names the turn a frozen block was actually taken on — the "Memory pinned" and "Memory hot layer" rows in its composition breakdown both get a "(frozen at turn N)" suffix whenever the last turn's build reused a stored surface instead of rendering it live; the CLI footer's `infra:` chip carries the same note. A freeze is also recorded in telemetry as one `memory.eager_surface` event per fresh render, naming why it rendered (`first_build`, `new`, `compaction`, `refresh_window`, or `corrupt`).

**`memory.file_watcher`** — background filesystem watcher:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Watch `memory/*.md` for changes and re-index on write (`memory/.git` is never watched); disable to drop its background threads |

**`memory.health_check`** — periodic memory subsystem health probe:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Run periodic health probe; disable for one less background thread |
| `interval_seconds` | `900` | Probe interval in seconds (min 60, max 86400); the first probe runs a minute after the agent loop starts |

**`memory.artifact_recall`** — memory notes on file reads and reference drills:
a `read_file` text result opens with the memory entries that mention the file
(lexical lookup only, no embedding), and a `memory_drill` on a `reference:<slug>`
document opens with the entities distilled from it. Both blocks lead the result
rather than trailing it: `read_file` counts its block against the page it
returns, and a result over the agent loop's per-result character cap reaches the
model as a preview of its head (the whole result is saved to a file), so a
trailing block is the part the model would not see.

What it costs: roughly a millisecond on a text `read_file` — one lexical index
lookup, no embedding call and no LLM call — whether or not it finds anything. A
reference drill is the heavier half: it parses every entity page synchronously,
so it grows with the size of the entity graph, but a drill into a document is a
rare, deliberate action. Turn it off with `memory.artifact_recall.enabled: false`.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Lead `read_file` results with memory notes about the file, and reference drills with the entities distilled from the document |
| `max_notes` | `3` | Notes added to one `read_file` result |

---

### `documents`

How durin reads the documents it is given: extraction limits and local OCR for
scanned PDFs. One section governs the three surfaces that convert a document —
chat attachments, the `convert_to_markdown` tool, and `memory_ingest`. See
[documents.md](documents.md) for the user-facing guide to reading, remembering,
and scanned PDFs.

| Key | Default | Meaning |
|---|---|---|
| `max_file_size_mb` | `50` | Largest attachment durin will extract text from; larger files are reported as skipped rather than read |
| `max_text_chars` | `200000` | Longest extraction inlined into a turn before truncation |

**`documents.ocr`** — local OCR for PDF pages that have no text layer:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Transcribe PDF pages that have no text layer using the local OCR engine. The engine is an optional extra: the dashboard's **Settings → Documents** toggle installs the `[ocr]` extra when turning this on; setting the key any other way (e.g. `durin config set`) does not |
| `language` | `null` | Recognition language for scripts the built-in models cannot read (they cover Chinese, Japanese, English, and Latin-script languages): `arabic`, `cyrillic`, `devanagari`, `el` (Greek), `eslav` (East Slavic), `korean`, `ta` (Tamil), `te` (Telugu), or `th` (Thai). Selecting one downloads its recognition model — ~8 MB, plus ~11 MB of shared detection models the first time any language is added — once from modelscope.cn into `<durin_home>/models/ocr` on first use; document content never leaves the machine. `null` = the built-in pack |
| `inline_max_pages` | `5` | Pages needing OCR that may be transcribed inside a conversion call; a document needing more becomes a background job. `0` sends every scanned document to a job |

---

### `skills`

Governance for the skill subsystem: import policy, security, and discovery registries.
Per-agent tuning (`skills_hot_tier`, `disabled_skills`) lives under `agents.defaults`.
See [docs/internals/skills/](../internals/skills/) for architecture details.

| Key | Default | Meaning |
|---|---|---|
| `install_policy` | `approve` | Who authorizes flagged skill installs and dependency installs: `approve` (you approve each one in the chat, or later on the dashboard's Pending page or with `durin approvals`; the skills judge may clear a non-dangerous install), `auto` (pre-authorized, except a dangerous skill, an install that replaces an existing skill, or one that brings back a retired skill — those always ask you), `never` (dependency installs are only reported; skill installs behave as with `approve`) |

A skill you remove, or one the dream retires or folds into another, is recorded
as retired (`skills/.retired.jsonl`). The dream never re-creates it; the agent
brings it back only when you explicitly ask, after telling you why it was
retired and what replaces it (its `skill_write` or `skill_publish` call then
carries `override_retired`); importing it again always asks you, whatever
`install_policy` says.

**`skills.security`** — import security floor:

| Key | Default | Meaning |
|---|---|---|
| `allowlist` | (vetted vendor list) | Trusted source-ref prefixes (e.g. `github:anthropics/`); a match skips the source confirmation but never overrides the verdict/code gate |
| `github_token_secret` | `""` | Durin secret name holding a GitHub API token (raises rate limits, enables private repos) |
| `max_files` | `100` | Maximum files in a fetched skill |
| `max_total_bytes` | `3145728` | Maximum total size of a fetched skill (3 MB) |
| `max_file_bytes` | `1048576` | Maximum size of a single skill file (1 MB) |

**`skills.security.llm_judge`** — optional LLM semantic audit of imported skills:

| Key | Default | Meaning |
|---|---|---|
| `trigger` | `off` | When to auto-run: `off` (never; it never clears approvals), `uncertain` (only when gate is already unsure), or `always`; when not `off` it is also consulted for the approvals it may clear |
| `max_severity` | `caution` | Cap on how high the judge may raise the verdict: `caution` or `dangerous` |
| `model` | `""` | Aux model name; empty = default |
| `provider` | `auto` | Provider for the judge model; `auto` detects it from the model name |

**`skills.discovery`** — which registries to search:

| Key | Default | Meaning |
|---|---|---|
| `search_limit` | `10` | Max results returned per search |
| `registries` | `[skills.sh, clawhub]` | List of `SkillRegistryConfig` entries (see below) |

Each `SkillRegistryConfig`:

| Key | Default | Meaning |
|---|---|---|
| `name` | (required) | Registry display name |
| `kind` | (required) | Adapter: `skills.sh`, `clawhub`, `github`, or `well-known` |
| `enabled` | `true` | Enable or disable this registry |
| `api_key_secret` | `""` | Durin secret name for the API key (empty = anonymous) |
| `taps` | `[]` | GitHub-only: list of repos to search |

**`agents.defaults.skills_hot_tier`** — working-set skill injection:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Inject only the usage-ranked working set instead of the full catalog |
| `recent` | `15` | Number of recently-used skills included |
| `frequent` | `30` | Number of frequently-used skills included |
| `frequent_window_hours` | `168.0` | Window for frequency ranking (7 days) |
| `recent_window_hours` | `24.0` | Window for recency ranking |

---

### `providers`

API credentials and per-model parameter overrides for every LLM provider.
All fields are optional; only configure the providers you use.
See [providers.md](providers.md) for the full provider list and setup steps.

Each provider entry (`anthropic`, `openai`, `openrouter`, etc.) is a `ProviderConfig`:

| Key | Default | Meaning |
|---|---|---|
| `api_key` | `null` | API key; prefer `${secret:NAME}` references over plaintext |
| `api_base` | `null` | Custom base URL (local models, proxies, corporate endpoints) |
| `extra_headers` | `null` | Custom request headers (e.g. `APP-Code` for AiHubMix) |
| `extra_body` | `null` | Extra fields merged into every request body |
| `models` | `{}` | Per-model parameter overrides; each entry is `{max_tokens, context_window_tokens, temperature, reasoning_effort, request_timeout_s, top_p, top_k, repeat_penalty}`. An unset `max_tokens` / `context_window_tokens` takes the catalog's, and a value above the catalog's is capped to it (see [model limits](#model-limits)) |

Supported providers (all use `ProviderConfig` unless noted):

`anthropic`, `openai`, `openrouter`, `gemini`, `deepseek`, `groq`, `zhipu`,
`dashscope`, `mistral`, `moonshot`, `minimax`, `minimax_anthropic`, `stepfun`,
`huggingface`, `nvidia`, `qianfan`, `siliconflow`, `volcengine`,
`volcengine_coding_plan`, `byteplus`, `byteplus_coding_plan`, `zai_coding_plan`,
`aihubmix`, `xiaomi_mimo`, `longcat`, `vllm`, `ollama`, `lm_studio`,
`atomic_chat`, `ovms`, `custom` (any OpenAI-compatible endpoint).

`openai_codex` and `github_copilot` sign in with `durin oauth login` and are
never written to the config file.

AWS Bedrock (`bedrock`) adds:

| Key | Default | Meaning |
|---|---|---|
| `region` | `null` | AWS region; falls back to `AWS_REGION` / `AWS_DEFAULT_REGION` / profile |
| `profile` | `null` | Optional AWS shared-config profile |

Azure OpenAI (`azure_openai`) uses the same `ProviderConfig`; set `model` to the
deployment name.

---

### `catalog_refresh`

Daily model-catalog refresh (top-level config field, peer of `providers` and `tools`).
Re-fetches the per-provider model index from models.dev; NVIDIA's model ids come from
its own public `/v1/models` endpoint instead (models.dev drifts for that provider),
with models.dev filling in capability metadata.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Enable daily catalog refresh |
| `interval_hours` | `24` | Refresh interval in hours |

---

### `tools`

Configuration for built-in agent tools and MCP server connections.
See [docs/internals/tools.md](../internals/tools.md) for architecture details.

| Key | Default | Meaning |
|---|---|---|
| `restrict_to_workspace` | `false` | Restrict all tool file access to the workspace directory |
| `ssrf_whitelist` | `[]` | CIDR ranges exempt from SSRF blocking (e.g. `["100.64.0.0/10"]` for Tailscale) |

**`tools.exec`** — shell execution tool:

| Key | Default | Meaning |
|---|---|---|
| `enable` | `true` | Enable the shell exec tool |
| `timeout` | `60` | Default command timeout in seconds |
| `path_append` | `""` | Directories appended to `PATH` for executed commands |
| `sandbox` | `""` | Optional sandbox wrapper command |
| `allowed_env_keys` | `[]` | Env vars passed into the subprocess (in addition to the safe defaults) |
| `allow_patterns` | `[]` | Regex patterns (searched in the lowercased command); a match exempts the command from the deny list, and when any are set a command matching none is refused |
| `deny_patterns` | `[]` | Regex patterns added to durin's built-in deny list; a match refuses the command unless an allow pattern matches it |

When you chat with the agent and a command is refused by the deny list or
missing from `allow_patterns`, you are shown the exact command and asked to
approve it; approving runs that command once. A short list of commands never
runs, even when approved: recursively removing `/` or your home directory,
formatting or overwriting a whole disk, a fork bomb, shutdown or reboot, and
`durin approvals approve` / `reject` (so the agent cannot approve its own
requests through the shell). These filters match patterns and are
best-effort: a roundabout command can reach the same effect, a known gap
until shell commands run in a sandbox (see
[Approvals](cli.md#approvals)). In scheduled or background runs nobody is
asked and the command is refused. A command over 20,000 characters is refused
unchecked, before any pattern runs, and can never be approved — write it to a
file with `write_file` and run that file instead.

**`tools.web`** — web search and fetch tools:

| Key | Default | Meaning |
|---|---|---|
| `enable` | `true` | Enable web tools |
| `proxy` | `null` | HTTP proxy URL |
| `user_agent` | `null` | Custom User-Agent header |
| `search.provider` | `duckduckgo` | Search backend |
| `search.api_key` | `""` | Search API key (for providers that require one) |
| `search.base_url` | `""` | Custom search API base URL |
| `search.max_results` | `5` | Max search results returned |
| `search.timeout` | `30` | Search request timeout in seconds |
| `fetch.use_jina_reader` | `true` | Route fetches through Jina Reader for clean text extraction |

**`tools.my`** — self-inspection tool:

| Key | Default | Meaning |
|---|---|---|
| `enable` | `true` | Enable the `my` (self-inspection) tool |
| `allow_set` | `false` | Allow the agent to modify its own runtime state |

**`tools.post_edit_check`** — post-edit linter:

| Key | Default | Meaning |
|---|---|---|
| `enable` | `true` | Run a linter after write/edit operations |
| `timeout_s` | `10` | Linter timeout in seconds |
| `max_lines` | `20` | Max finding lines returned to the model |
| `checkers` | `{py: ruff check …, json: python3 -m json.tool …}` | Extension → command template map; `{file}` is replaced with the edited file's path |

**`tools.code_execution`** — `execute_code` sandboxed Python tool:

| Key | Default | Meaning |
|---|---|---|
| `enable` | `true` | Enable the execute_code tool |
| `timeout_s` | `300` | Script execution timeout in seconds |
| `max_tool_calls` | `50` | Max durin tool calls a script may make |
| `max_stdout_bytes` | `50000` | stdout truncation limit |
| `max_stderr_bytes` | `10000` | stderr truncation limit |

**`tools.process`** — background process registry:

| Key | Default | Meaning |
|---|---|---|
| `max_running` | `16` | Concurrent background processes cap |
| `max_output_chars` | `200000` | Rolling tail buffer per process |
| `finished_ttl_s` | `1800` | How long finished process entries are kept (30 min) |

**`tools.mcp_servers`** — MCP server connections (keyed by server name):

Each entry is an `MCPServerConfig`:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Enable/disable without removing the entry |
| `type` | `null` | Transport: `stdio`, `sse`, or `streamableHttp`; auto-detected when `null` |
| `command` | `""` | stdio: command to run (e.g. `npx`) |
| `args` | `[]` | stdio: command arguments |
| `env` | `{}` | stdio: extra environment variables |
| `url` | `""` | HTTP/SSE: endpoint URL |
| `headers` | `{}` | HTTP/SSE: custom headers |
| `tool_timeout` | `30` | Seconds before a tool call is cancelled |
| `tool_timeouts` | `{}` | Per-tool timeout overrides (raw tool name → seconds) |
| `catalog_timeout` | `1.5` | tools/list timeout at connect so a hung server can't stall startup |
| `keepalive_interval` | `180.0` | Seconds between idle keepalive heartbeats |
| `enabled_tools` | `["*"]` | Tools to register; `["*"]` = all, `[]` = none |
| `oauth` | `null` | Mark server as OAuth-requiring; `true` = DCR defaults |
| `allow_private_url` | `false` | Opt this server out of the SSRF private-IP block |
| `spawn_egress_policy` | `warn` | stdio: action on shell-interpreter+egress-tool spawn shape: `warn`, `refuse`, or `off` |
| `malware_check` | `true` | Query OSV API for MAL-* advisories before spawning stdio servers; fail-open on network error |
| `version` | `""` | Pinned package version from the registry's `server.json`; `""` = unpinned |
| `source_ref` | `""` | Registry ref the server was installed from; drives the update check |

`oauth` can be `true` (DCR defaults) or an `MCPOAuthConfig` object with `scope`,
`client_id`, `client_secret`, and `callback_port` (default `1456`) for static
client registration. See [docs/internals/mcp.md](../internals/mcp.md) for OAuth setup.
When the authorization server offers `offline_access`, sign-in requests it so
durin gets a refresh token, and the provider shows its consent screen on every
sign-in.

Each stdio server writes its stderr to its own file,
`<durin_home>/logs/mcp-stderr-<server>.log`, and every spawn starts with a
line giving the time, the server name and the gateway's PID. When a server's
process fails to start (a missing interpreter, for example), the cause is in
that file; the gateway log and the server's MCP status show only
`unhandled errors in a TaskGroup (1 sub-exception)`. A server refused before
it spawns, by `malware_check` or `spawn_egress_policy`, writes nothing there:
the refusal is in the gateway log and the server's MCP status.

MCP server sampling (server-initiated LLM calls) is governed by `sampling` under each server entry:

| Key | Default | Meaning |
|---|---|---|
| `sampling.enabled` | `false` | Allow this server to initiate LLM calls; off by default |
| `sampling.model` | `null` | Model for sampling; `null` = current default |
| `sampling.allowed_models` | `[]` | Allowlist of models the server may request |
| `sampling.max_tokens_cap` | `4096` | Hard cap on tokens per sampling request |
| `sampling.requests_per_minute` | `10` | Rate limit for sampling requests |
| `sampling.allow_tools` | `true` | Allow tool use in sampling responses |
| `sampling.max_tool_rounds` | `4` | Maximum tool-use rounds per sampling request |

**`tools.mcp_discovery`** — MCP server discovery:

| Key | Default | Meaning |
|---|---|---|
| `install_policy` | `approve` | `never` (the agent cannot add, update, install or enable a server), `approve` (you approve each change: in a chat you are asked; otherwise it waits on the dashboard's Pending page and in `durin approvals`), or `auto` |
| `quality` | `official` | Default discovery view: `official` (star/first-party gate) or `all` |
| `min_stars` | `100` | Star floor for the `official` gate |
| `search_limit` | `10` | Max results per search |
| `registries` | `[official]` | MCP registries to search, in order; each entry is `{name, kind, enabled, api_key_secret}`, with `kind` `official` or `mpak` |

**`tools.mcp_deferral`** — defer MCP tool definitions behind a discovery bridge
when the aggregate schema size is large:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Enable the deferral bridge |
| `threshold_tokens` | `20000` | Schema size threshold; above this, `mcp_find_tools` / `mcp_invoke` replace individual tool definitions. `0` or a negative value disables deferral |

After connecting its MCP servers, the gateway logs the measured size, e.g.
`MCP tool schemas: 12 definitions, ~4180 tokens; deferral inactive (threshold 20000 tokens)`.
Any positive `threshold_tokens` below that figure turns deferral on. A change
to `enabled` or `threshold_tokens` takes effect after a gateway restart
(`durin gateway restart`).

---

### `mcp_catalog_refresh`

Periodic refresh of the durin-owned MCP catalog (top-level config field, peer of `providers` and `tools`).

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Enable periodic catalog refresh |
| `url` | (release asset URL) | Catalog download URL |
| `interval_hours` | `168` | Refresh interval in hours (7 days) |

---

### `gateway`

Gateway process settings. The dashboard, the WebSocket chat and the HTTP APIs
(`/api/v1`, `/v1`) are served on the websocket channel's address,
`channels.websocket.host` / `channels.websocket.port` (default
`127.0.0.1:8765`); `gateway.host` / `gateway.port` only serve the `/health`
endpoint.

| Key | Default | Meaning |
|---|---|---|
| `host` | `127.0.0.1` | Bind address of the `/health` endpoint; local-only by default |
| `port` | `18790` | Port of the `/health` endpoint |
| `daemon` | `false` | Run detached with a PID file and log file; easier to debug when off |
| `webui_enabled` | `true` | Auto-enable the websocket channel so the embedded web dashboard is served |
| `public_url` | `null` | How this gateway is reached from the outside (e.g. `https://durin.tailXXXX.ts.net`) |
| `api_request_timeout` | `120.0` | How long, in seconds, a non-streaming request to the OpenAI-compatible `/v1` chat endpoint waits for its answer; on overrun it answers 504 and the turn still completes and is saved |
| `api_turn_timeout` | `3600.0` | Hard ceiling in seconds on one `/v1` chat turn, streaming or not; `0` disables. A stuck turn is stopped earlier by durin's own limits, so this only bounds a turn that keeps working |

Set `public_url` when the webui is reached over a tailnet, VPN, or public
HTTPS domain rather than `localhost` or a plain `host:port`. It has two
consumers: the redirect base for MCP OAuth sign-ins started from the webui
(so the provider's callback lands back on a URL it can actually reach), and
the `Dashboard` URL shown by `durin status`. Leaving it unset does not break
either consumer — MCP OAuth sign-ins fall back to the browser's own origin,
and the status dashboard URL falls back to the websocket channel's
`host:port`. CLI `durin mcp login` is unaffected either way; it always uses
its own `127.0.0.1` loopback callback.

---

### `cron`

Scheduled-work (cron) lifecycle settings.

| Key | Default | Meaning |
|---|---|---|
| `run_history_max` | `50` | Maximum run-history entries kept per job |
| `run_session_retention_hours` | `48` | How long run-session data is retained |
| `max_concurrent_jobs` | `4` | How many jobs may run at the same time; a job never overlaps its own previous run |
| `missed_oneshot_grace_s` | `3600` | A one-shot job that came due while the gateway was not running still fires, late, if it is within this many seconds of its time; past it the job is retired with a `skipped` run record instead of silently never firing |

---

### `workflow`

Workflow-engine lifecycle: node-visit caps and run-folder retention.

| Key | Default | Meaning |
|---|---|---|
| `max_node_visits` | `25` | Ceiling on how many times one node may run in a workflow run (bounds loops); a workflow's own `max_visits` cannot exceed it |
| `parallel_llm_concurrency` | `2` | Cap on simultaneous work-node branches and dynamic workers in a parallel node without its own `max_concurrency` |
| `parallel_script_concurrency` | `4` | The same cap for script branches |
| `keep_runs` | `20` | Recent run working-folders (`.workflow/<run_id>/`) kept on disk |
| `script_timeout` | `300` | Default per-node timeout (seconds) for script nodes; a node's own `timeout` overrides it |
| `script_output_max_chars` | `16000` | Cap on a script node's captured stdout (the edge text); excess is truncated |
| `script_log_max_chars` | `4000` | Cap, per stream and per pass, on the stdout/stderr a script node records in the run manifest — what the node panel shows you afterwards |

---

### `automations`

Automations subsystem lifecycle.

| Key | Default | Meaning |
|---|---|---|
| `keep_runs` | `20` | Finalized automation-run manifests kept per automation (a `paused` run is never pruned) |
| `queue_ttl_s` | `3600` | How long a queued event (channel, webhook or chain) stays fresh before the drain hook drops it unfired |

---

### `loops` (legacy)

A legacy section. `keep_runs`/`queue_ttl_s` set here populate the matching
`automations.*` key above when `automations` doesn't set it explicitly (with a
deprecation log); `check_timeout_s` has no automations equivalent and is
never migrated. Set `automations.*` directly instead.

---

### `telemetry`

Local telemetry is always written to JSONL under `~/.cache/durin/telemetry/`; an
instance selected with `DURIN_HOME` keeps its own copy at `$DURIN_HOME/telemetry/`,
so a second instance, a script or a test never writes into the live directory.
The `push` sub-section enables optional fan-out to an HTTPS endpoint.

**`telemetry.push`**:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Enable HTTPS push of telemetry events |
| `url` | `null` | Destination endpoint URL |
| `token_secret_name` | `null` | Durin secret name for the bearer token (store it with `durin secret set <NAME> --service telemetry`, never put the token in config directly) |
| `batch_size` | `10` | Events per HTTP batch |

---

### `logging`

Gateway daemon log lifecycle. Controls the `gateway.log` file sink only;
the telemetry subsystem has its own independent retention settings.

| Key | Default | Meaning |
|---|---|---|
| `max_file_mb` | `5` | File size at which `gateway.log` rotates to a new segment |
| `retention_days` | `7` | Age at which rotated gateway log segments are deleted |

---

### `install`

Persistent install-level state. Durin manages this section; you rarely need to
edit it manually.

| Key | Default | Meaning |
|---|---|---|
| `extras` | `[]` | Additive list of optional extras detected at any point; used by `durin doctor` |
| `auto_install_extras` | `true` | Auto-install a feature's pip extra when it is activated, and let `durin doctor` install a missing `[memory]` extra while vector memory is on and the config loads cleanly (it reports the install); `false` shows the manual install command instead (`pipx inject durin-agent 'durin-agent[X]'`, or `uv tool install 'durin-agent[X]'` for uv installs) |

---

## Common tasks

### Switch the default model

Set the model and provider directly on `agents.defaults`:

```
durin config set agents.defaults.model anthropic/claude-opus-4-5
durin config set agents.defaults.provider anthropic
```

Or define a named preset and activate it:

```json
{
  "model_presets": {
    "fast": {
      "model": "claude-haiku-3-5",
      "provider": "anthropic",
      "max_tokens": 4096
    }
  },
  "agents": {
    "defaults": {
      "model_preset": "fast"
    }
  }
}
```

See [providers.md](providers.md) for provider-specific setup.

### Wire a provider API key

Use the secret store rather than putting keys directly in config:

```
durin secret set ANTHROPIC_KEY --service provider:anthropic
durin config set providers.anthropic.api_key '${secret:ANTHROPIC_KEY}'
```

The value is typed at a hidden prompt, never on the command line. Re-running
`durin secret set ANTHROPIC_KEY` without `--service` later rotates the value
in place, keeping the secret's metadata and scope.

`${secret:NAME}` is the only spelling durin accepts, `NAME` uppercase, and the
reference must be the entire field value. Anything close but not exact —
`{{secret:NAME}}`, `$secret:NAME`, a lowercase name, or a reference embedded in
a longer string like `Bearer ${secret:TOKEN}` — is rejected with an error naming
the correct form. It is not silently treated as a literal, because a placeholder
handed to a provider or MCP server as if it were the credential fails much later
with an opaque authentication error.

### Connect GitHub

durin uses a single GitHub credential for everything that touches GitHub — importing
skills from repositories, MCP server discovery, and the GitHub MCP server. It is
resolved in this order, so the common case needs no setup:

1. the `gh` CLI (`gh auth token`) if you are logged in — run `gh auth login` and you
   are done;
2. a `GITHUB_TOKEN` (or `DURIN_GITHUB_TOKEN`) environment variable;
3. a token durin stores itself, connected from **Settings → General → GitHub** in the
   web dashboard via GitHub's device flow (minimal `read:user` scope by default).

The dashboard row shows where the active token comes from and its rate budget. Only a
durin-stored token has a **Disconnect** button — a `gh`/env token is managed outside
durin (`gh auth logout` to drop a gh one). With none of these, GitHub access falls back
to anonymous: a lower rate limit and public repositories only.

### Turn memory dream on or off

```
durin config set memory.dream.enabled false
```

To pause only the reactive triggers (not the daily cron):

```
durin config set memory.dream.post_compaction false
durin config set memory.dream.on_session_close false
```

### Change the dashboard and API port

The dashboard, the WebSocket and the HTTP APIs listen on the websocket
channel's port:

```
durin config set channels.websocket.port 19000
```

(`gateway.port` is only the `/health` endpoint's port.) Then restart the
gateway:

```
durin gateway restart
```

### Enable the cross-encoder reranker

The cross-encoder significantly improves memory search ranking at the cost of a
one-time model download (~100 MB) and 300-800 ms added per search:

```
durin config set memory.search.cross_encoder.enabled true
```

### Connect a chat channel

Channel-specific keys live under `channels.<channel-name>`. For example, to
configure the Telegram channel, add its token as a secret and reference it:

```
durin secret set TELEGRAM_TOKEN --service channel:telegram
durin config set channels.telegram.token '${secret:TELEGRAM_TOKEN}'
```

See [channels.md](channels.md) for the full per-channel setup guide.

### Run as a daemon

```
durin config set gateway.daemon true
durin gateway
```

The gateway now detaches, writing a PID file and log under `<durin_home>/logs/`.
