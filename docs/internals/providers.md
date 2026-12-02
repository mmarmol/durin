# Provider routing and capabilities

## 1. Purpose

The provider subsystem routes LLM requests to the right backend, resolves credentials
and API endpoints from config, and answers capability questions about models before
any request is sent.

Three responsibilities:

- **Routing.** Given a model name and optional provider hint, pick the correct backend
  implementation (Anthropic, OpenAI-compatible, Bedrock, Azure, OAuth-based, local).
- **Credential and endpoint resolution.** Pull `api_key`, `api_base`, and optional
  `extra_headers`/`extra_body` from the user's provider config, falling back to
  provider defaults or environment variables.
- **Capability metadata.** Determine what modalities and features a model supports
  so that bridge tools (vision, audio, memory dream) know whether to activate and
  which auxiliary model to use.

---

## 2. Mental model

**Provider detection is deterministic and ordered.** A single registry (`PROVIDERS`)
lists every supported provider as a `ProviderSpec`. Matching walks the list exactly
once: an explicit model prefix wins first (`anthropic/claude-opus-4-5` → `anthropic`),
then keyword match (`deepseek` in the model name → `deepseek`), then local-provider
detect-by-base-keyword, then any gateway or provider with a configured API key, in
registry order. First match wins. OAuth providers (GitHub Copilot, OpenAI Codex) are
never picked by that last-resort walk; the provider setting, a model prefix or a
keyword selects them.

**Capability resolution uses four tiers with a provenance field.** `get_model_capabilities`
tries: (1) a user-declared `model_capabilities` override, (2) the vendored consensus
snapshot merged from three public sources, (3) a heuristic by model-name prefix,
(4) a pessimistic default that assumes no vision, no audio, no PDF. The returned
`ModelCapabilities` dataclass always carries a `source` field (`"override"`,
`"snapshot"`, `"heuristic"`, or `"default"`). The `source` field is informational —
it is not inspected by bridge tools for activation decisions.

**Bridge tools gate on aux provider config, not capability source.** `InterpretImageTool`
and `InterpretAudioTool` register themselves only when `ctx.aux_providers["vision"]`
or `ctx.aux_providers["audio"]` is set (respectively). If the aux model is not
configured, the tool is absent from the LLM's tool list entirely. The capability
`source` field plays no role in bridge-tool activation.

**Auxiliary models resolve independently per purpose.** The `agents.aux_models.vision`,
`agents.aux_models.audio`, and `agents.aux_models.memory` config fields each accept
either a named preset reference or an inline `model + provider` pair. `resolve_aux_preset`
returns a `ModelPresetConfig`, degrading to the default preset when no purpose-specific
override is set. `automations` (and legacy `loops`) return `None` when no override
resolves, so those calls ride the agent's live model.

**A model name only means something under its provider.** Every specific-model knob
(`skills.security.llm_judge`, `memory.dream.model_override` — deprecated in favor of
`aux_models.memory` — and inline aux entries with `provider: "auto"`) is *placed* by
`Config.match_provider_by_name`: explicit prefix, then registry keywords, over
CONFIGURED providers only — deliberately without `_match_provider`'s any-key-bearing
last resort. A name no configured provider recognizably serves falls back to the WHOLE
default preset (specific-or-default) with a loud log; pairing a foreign name with the
default provider is never correct.
Provider and model always travel together: consumers build their provider from the
same resolved preset (`make_provider(cfg, preset=...)`), and a failed purpose invoke
emits `aux.invoke_failure` naming the pair, because most aux consumers are
failure-open and would otherwise degrade invisibly. `durin doctor`'s "specific models"
check reports any configured knob that no longer resolves.

Cron per-job models are picker refs (`"provider model"` pairs or preset names)
resolved through the loop's override path and are pair-safe by construction. A
workflow node's bare `model` runs on the node runner's provider — for a
cross-provider node, use a `persona` (soul + model pair) instead.

---

## 3. Diagram

```mermaid
flowchart TD
    A["agents.defaults.model + provider\nor model_preset name"] --> B["config.resolve_preset()"]

    B --> C["Config._match_provider()"]
    B --> D["get_model_capabilities()"]
    B --> E["resolve_aux_preset()"]

    subgraph MATCH["Provider matching (ordered walk of PROVIDERS)"]
        C --> M1["1 Explicit model prefix\n e.g. 'anthropic/...'"]
        M1 --> M2["2 Keyword match\n e.g. 'deepseek' in model name"]
        M2 --> M3["3 Local provider\n detect_by_base_keyword"]
        M3 --> M4["4 Any key-bearing gateway/provider\n in registry order"]
    end

    subgraph CAPS["Capability tiers"]
        D --> T1["1 model_capabilities override"]
        T1 --> T2["2 Vendored snapshot\n model_capabilities.json"]
        T2 --> T3["3 Heuristic prefix match"]
        T3 --> T4["4 Pessimistic default\n source='default'"]
    end

    subgraph AUX["Aux model resolution"]
        E --> AX1["aux_models.vision / audio / memory\n preset ref or inline model+provider"]
        AX1 --> AX2["memory.dream.model_override fallback"]
        AX2 --> AX3["Default preset fallback\n never returns None"]
    end

    MATCH --> F["ProviderConfig\n api_key, api_base, extra_headers"]
    F --> G["factory._make_provider_core()\n resolve_secret() at instantiation"]

    G --> H{"fallback_models\nconfigured?"}
    H -- "yes" --> I["FallbackProvider wraps primary\n circuit-breaker + ordered chain"]
    H -- "no" --> J["LLMProvider"]
    I --> J

    CAPS --> K{"aux_providers[vision/audio]\nconfigured?"}
    K -- "yes" --> L["Bridge tool activates\n uses AUX model"]
    K -- "no" --> M["Bridge tool absent\n from tool list"]

    J --> N["provider.chat_stream_with_retry()\n transient retry + telemetry"]
```

**PROVIDERS registry order** (first match wins on keyword walk):

| Tier | Entries |
|---|---|
| Direct / custom | `custom`, `azure_openai`, `bedrock` |
| Gateways | `openrouter`, `huggingface`, `aihubmix`, `siliconflow`, `volcengine`, `volcengine_coding_plan`, `byteplus`, `byteplus_coding_plan` |
| Standard | `anthropic`, `openai`, `openai_codex` (OAuth), `github_copilot` (OAuth), `deepseek`, `gemini`, `zhipu`, `zai_coding_plan`, `dashscope`, `moonshot`, `minimax`, `minimax_anthropic`, `mistral`, `stepfun`, `xiaomi_mimo`, `longcat` |
| Local | `vllm`, `ollama`, `lm_studio`, `atomic_chat`, `ovms` |
| Auxiliary | `nvidia`, `groq`, `qianfan` |

Gateways sit early in the registry so that the last-resort walk, which takes the
first provider with an API key, reaches a configured gateway before the standard
providers. Their keywords are their own names (`openrouter`, `aihubmix`, …), so the
keyword walk picks one only when the model name spells it out. `detect_by_key_prefix`
is registry metadata that matching does not read.

---

## 4. How it works

### 4.1 Preset resolution

Every turn starts with `config.resolve_preset(name)` (`durin/config/schema.py`). If
`agents.defaults.model_preset` is set, that named entry in `model_presets` is returned
with its limits resolved (below). Otherwise `resolve_default_preset()` constructs an
implicit preset from `agents.defaults` fields, layering in any per-model parameter
overrides declared under the active provider's `models` dict. The result is a
`ModelPresetConfig` — a bundle of `model`, `provider`, `max_tokens`,
`context_window_tokens`, `temperature`, `reasoning_effort`, `request_timeout_s`,
`top_p`, `top_k`, `repeat_penalty`, `preemptive_compact_ratio`, and
`preemptive_compact_max_tokens`.

**Model limits.** `context_window_tokens` and `max_tokens` are optional on a
`ModelPresetConfig` (and on an `InlineFallbackConfig`); `None` means "the model's
own". `Config.resolve_preset_limits(preset)` fills them the same way for every kind
of preset, through `Config._model_limits`: a value the preset sets wins, then the
`ModelEntry` under `providers.<provider>.models.<model>`, then the model's real
limits (`Config._real_limits`: a `model_capabilities` override of
`max_input_tokens` / `max_output_tokens`, keyed `provider/model` before the bare
name, else the catalog via `catalog_model_limits`,
`durin/providers/provider_catalog.py`), then `agents.defaults`.
The catalog lookup never makes a request: a local provider's live `/v1/models`
list carries model ids only, so its limits come from the static index (vendored
floor plus the refresh cache) whether its server answers or not, and resolving a
preset or fallback on a local provider — which the gateway does at the start of
every message — never waits on that server.
`openai_codex` is not in the catalog, so each codex slug inherits the matching
`openai` entry's caps. The entry, the catalog row and the cap are read under
`Config.routed_provider(provider, model)`: the registry name the factory builds
the client for (§4.2) — `"auto"` resolved from the model name and the configured
providers, an alias spelling (`zai-coding-plan`, `zaiCodingPlan`) normalized —
so the limits are those of the provider the requests actually go to, for the
default preset and every other. Only a model no configured provider serves has
neither an entry nor a catalog row and takes `agents.defaults`.
`resolve_preset_limits` returns a copy (or the preset itself when nothing changed)
and never modifies the stored preset, so a resolved value is never saved back to
the config file.

A `ModelEntry` exists only because someone set it: loading a config never
creates or fills one. Every run on the model reads its entry before the
catalog, so a value copied into it from elsewhere would stop being scoped to
where it was set — a named preset's `temperature` would become the default
model's, and a window left in `agents.defaults` would stick to whichever model
is the default and then to the next one — and would override any later edit
of that source for the model. A preset's values stay on the preset, and
`agents.defaults` is read only where the chain falls back to it — so its
window or output cap does nothing for a catalog model, and the doctor's
"model limits" check warns when one is set (other than the schema default)
that the default model does not run with (`_unused_default_caps`,
`durin/cli/doctor.py`).

Resolution happens where a preset becomes a run, so the in-memory presets keep
"unset" and pick up a later change to the provider's `models` entry:
`resolve_preset(name)`, the factory's `_resolve_model_preset` (every `make_provider`,
`provider_signature` and `build_provider_snapshot` call, including a preset object
handed in by the loop's snapshot loader), `preset_context_window`, each fallback
preset, the placed model of `resolve_aux_preset` (judge, dream, automations —
never the default model's limits), and `build_static_preset_snapshot` for a loop
wired without a loader. `adhoc_preset_config` — a `/model provider model` pick, a
cron or workflow model ref, an inline `aux_models.subagents` pair — builds its
preset with the limits unset, so a pick the loop caches in its presets resolves
them again on every snapshot and follows a later edit of the model's entry. A
workflow node that names a plain model (neither a preset nor a pair) runs on the
default provider with the model's own output cap; it shares the default client
only when that cap and its entry's params equal the default client's generation
(`AgentNodeRunner._model_entry_override`, `durin/workflow/node_runner.py`).

A configured value above the model's real limit is capped to it by
`_capped_limit` (`durin/config/schema.py`): a window above the real one lets the
runner's input budget admit prompts the provider rejects, and an output cap above
the model's maximum is rejected outright. The real limit is the
`model_capabilities` override when one is declared — the user's word on a model
the catalog has stale or wrong — else the catalog row. A catalog output limit is
bounded twice more, since a row can carry a figure no request may ask for (an
aggregator lists 943,717 output tokens for glm-5.3, documented at 131,072): by the
model's documented cap in the capability snapshot (`model_capabilities.json`, keyed
by the bare model name) and by the model's window. Whatever the source, a resolved
`max_tokens` is never above the resolved window (`_output_within_window`). The first time each
distinct `(provider, model, field, configured, real)` is capped, the process logs
one warning naming them; later resolutions stay silent. A value below the real
limit is kept (a deliberate cost cap). Nothing is capped for a model with neither
an override nor a catalog row. `Config.model_real_limits(provider, model)` is the
same reference for `durin doctor`.

### 4.2 Provider matching

`Config._match_provider(model, preset)` in `durin/config/schema.py` walks `PROVIDERS`
in order:

1. If `preset.provider != "auto"`, look up that spec by name directly and return its
   `ProviderConfig`.
2. Otherwise extract the slash-prefix from the model name (e.g. `anthropic` from
   `anthropic/claude-opus-4-5`) and check whether it equals any `spec.name`; if it
   does and the spec has a key or is oauth/local/direct, return that spec.
3. Walk `PROVIDERS` testing each spec's `keywords` tuple against the model name
   (substring match, case- and hyphen-insensitive). Return the first match that has an
   API key (or is oauth/local/direct).
4. Fall back to local providers: prefer one whose `detect_by_base_keyword` matches the
   configured `api_base`, then any local provider with a configured base.
5. Final fallback: walk registry in order and return the first provider that has an API
   key, skipping OAuth specs.

The matched `ProviderConfig` carries the raw `api_key` string (may be a
`${secret:NAME}` reference), `api_base`, `extra_headers`, `extra_body`, and a per-model
`models` dict.

### 4.3 Provider instantiation

`factory._make_provider_core` (`durin/providers/factory.py`) selects the backend
implementation from `spec.backend`:

- `"anthropic"` → `AnthropicProvider` (uses Anthropic SDK)
- `"azure_openai"` → `AzureOpenAIProvider`
- `"openai_codex"` → `OpenAICodexProvider` (OAuth token flow, no API key)
- `"github_copilot"` → `GitHubCopilotProvider` (OAuth token flow)
- `"bedrock"` → `BedrockProvider` (AWS boto3 Converse API)
- `"openai_compat"` (default) → `OpenAICompatProvider`

Before instantiation, `resolve_secret()` expands any `${secret:NAME}` reference in
`api_key` and `extra_headers`/`extra_body`. The plaintext key reaches only the provider
instance and the wire — it never re-enters the `Config` object.

After construction, `provider.generation` is set from the preset's generation settings
(`temperature`, `max_tokens`, `reasoning_effort`). The `reasoning_effort` value is
translated into provider-specific extra_body fields (e.g. `{"thinking": {"type":
"enabled"}}` for providers with `thinking_style="thinking_type"`) only at request time.
`none` is never sent as an effort: on a provider that declares a thinking style it
becomes that provider's switch set to off; on one that declares none the request
carries no reasoning parameter at all and the provider's own default applies, which
for a model that thinks by default means it keeps thinking.

### 4.4 Fallback chain

If `agents.defaults.fallback_models` is non-empty, `make_provider` wraps the primary
in `FallbackProvider` (`durin/providers/fallback_provider.py`). On each request,
`FallbackProvider` calls the primary; if the response has `finish_reason="error"` and
the error is classified as transient (rate limit, timeout, server error, quota — not
auth or content filter errors), it tries each fallback preset in order. Failover is
skipped when the caller consumes content deltas and some were already delivered; a
call without a delta consumer has nothing to duplicate, so a mid-stream failure still
fails over. A circuit breaker trips the primary
after three consecutive failures and gates it for 60 seconds before retrying.

Each fallback preset carries its own model's limits (§4.1), and the run's window is
the smallest of the primary's and every fallback's known window
(`preset_context_window`), so the prompt fits whichever model serves it. A window is
known when it is set on the fallback, on its model's entry or in the catalog; one
that would only be `agents.defaults`' guess (a local or custom model nothing
describes) does not lower the run's window, since that guess would cut a known
1M window to 65,536 on no evidence — declare such a fallback's window if it is
smaller. `preset_window_cap` returns the window with the fallback that sets it
(`CappingFallback`), which `durin status` and `durin doctor` name. A failover request sends the fallback's model,
temperature and reasoning effort, and as `max_tokens` the fallback's own output cap or
the request's, whichever is smaller: the runner sized the request's cap to the room its
prompt leaves in that shared window, and a fallback with a larger output limit must not
undo it. Only a cap the caller named counts as the request's: the retry wrappers fill
an unnamed `max_tokens` in from the primary's generation before the request reaches
the failover, so `FallbackProvider` overrides `chat_with_retry` /
`chat_stream_with_retry` to note whether the caller named one (`_CALLER_MAX_TOKENS`),
and a request that named none gets the fallback's own cap, not the primary's default.
The call's `provider.call` row names the fallback's provider, model and the cap it was
sent when a fallback produced the response (`FallbackProvider.emit_call_telemetry`).

### 4.5 One transport: every completion streams

`chat_with_retry` (the request entry point every caller uses, directly or via
`chat_stream_with_retry`) rides the streaming transport internally even when the
caller consumes no deltas. The reason is connection survival, not UX: with a
non-streaming request no bytes flow while a long generation runs, and endpoints
kill such silent connections mid-response — out-of-loop callers (dream passes,
curation judge, consolidation) exhausted their retries this way on every long
generation. Streaming keeps bytes flowing, so the retry policy only has to guard
the stream open, and the provider-level idle timeout (`DURIN_STREAM_IDLE_TIMEOUT_S`)
covers stalls mid-stream. Providers without native streaming inherit the base
`chat_stream` fallback, which delegates to `chat()` and delivers the full content
as a single delta — behaviorally identical for those backends.

Providers whose `chat_stream` runs that idle watchdog declare it with the
`supports_native_streaming` class flag (Anthropic, OpenAI-compat and its
subclasses, Bedrock; `FallbackProvider` reports its primary's flag). The agent
runner reads the flag to decide liveness semantics per request: on a
natively-streaming provider a hung request is detected by stream *silence*, so
the runner relaxes the wall clock to a generous 30-minute backstop and an
actively-generating call may run as long as it needs. The backstop is kept
rather than dropped because the watchdog counts chunks, not payload — a gateway
that emits heartbeat chunks can keep resetting it while the backend is wedged,
and unattended runs (workflows, dream, cron) need a hard upper bound. On
providers without the watchdog the runner keeps the tighter finite default. An
explicit `DURIN_LLM_TIMEOUT_S` overrides the flag-based default everywhere; `0`
disables the cap.

An endpoint that holds a tool call's arguments until the call is complete
defeats the watchdog for a reason the watchdog cannot tell from a hang: the
model streams its reasoning, then goes silent for as long as it takes to write
the arguments, and a long one — a whole document passed to a write tool —
outlasts the idle limit on every attempt. The Z.ai Coding Plan endpoint
behaves this way unless the request carries `tool_stream: true`. A spec lists
the fields that turn argument streaming on in `stream_tool_args_body`;
`chat_stream` sends them on a streamed request that offers tools, under the
request's own `extra_body`, so a provider's configured `extra_body` still
overrides them. Non-streamed requests and requests without tools are left as
they are.

The idle watchdog itself has one exception: local endpoints (`is_local` specs,
loopback/LAN addresses) disable it by default, because local backends emit
nothing for minutes while evaluating a large prompt — stall detection would kill
healthy requests. A genuinely hung local server is still bounded by the HTTP
client timeout. An explicit `DURIN_STREAM_IDLE_TIMEOUT_S` re-enables it.

### 4.6 Capability lookup

`get_model_capabilities(model, provider, overrides)` (`durin/providers/capabilities.py`)
implements a four-tier fallthrough:

1. **Override**: if `overrides` contains a key matching the model name (bare or
   `provider/model`), that dict is layered on top of whatever the lower tiers return,
   and `source` is forced to `"override"`.
2. **Snapshot**: `_load_capabilities_snapshot()` reads `durin/providers/data/model_capabilities.json`
   once and caches it. The file is a consensus merge of LiteLLM, OpenRouter, and
   models.dev entries. Lookup normalizes the model name to a bare lowercase key
   (`_canonical_lookup_key`), stripping provider prefixes and Bedrock dot-prefixes. A
   snapshot hit sets `source="snapshot"`.
3. **Heuristic**: `_HEURISTIC_RULES` is a tuple of `(prefix, flags)` pairs covering
   well-known model families (claude-3, gpt-4o, gemini, etc.). First prefix match wins,
   `source="heuristic"`.
4. **Default**: all capability flags `False`, `source="default"`.

The `source` field is informational; bridge tools do not inspect it for activation.
`InterpretImageTool` and `InterpretAudioTool` gate purely on whether
`ctx.aux_providers["vision"]` or `ctx.aux_providers["audio"]` is configured — if
the aux model entry is absent, the tool is not registered in the tool list at all.

### 4.7 Per-provider model catalog

The picker and the Providers settings list read a per-provider catalog
(`provider_models`, `durin/providers/provider_catalog.py`) that is distinct from the
capability snapshot: it answers "which models can this provider serve", with the same
capability fields attached per entry. Sources, in overlay order:

1. **Vendored floor**: `durin/providers/data/provider_models.json`, regenerated by
   `scripts/refresh_model_capabilities.py` from models.dev's per-provider index.
2. **Daily user cache**: `catalog_refresh` re-fetches models.dev in the background and
   writes `provider_models_cache.json` under the data dir; a provider present in the
   cache replaces its floor entry wholesale. The scheduler derives its due time from
   the cache file's mtime (missing/overdue → immediate background fetch), so the
   daily cadence survives process restarts.
3. **Live listings** where the provider itself is authoritative: local providers
   (ollama, LM Studio, …) query their `/v1/models` at read time and fall back to the
   floor; `openai_codex` maps live codex slugs onto `openai` catalog caps.

**NVIDIA** gets live treatment at *build* time in both generation paths: its
`/v1/models` is public (no key), and models.dev drifts badly for this provider — stale
entries and re-spelled version separators (`3_1`/`v03` for NVIDIA's `3.1`/`v0.3`)
that the API 404s on. So the model ids come from NVIDIA's endpoint (ground truth) and
models.dev contributes only the capability metadata the endpoint doesn't expose,
matched separator-insensitively (`apply_nvidia_live_ids`,
`durin/providers/models_dev.py`). If the endpoint is unreachable, the dev script keeps
the models.dev list with a warning, while the daily refresh omits `nvidia` from the
cache so the overlay falls through to the (already ground-truthed) vendored floor
rather than resurrecting the drifted list.

The vendored floor is also refreshed weekly by the `model-catalog` workflow, which
runs the script with `--strict` (any source failing aborts before writing, so an
unattended run can never commit a partial merge or drifted ids) and lands the result
as an auto-PR for human review — never a direct push.

### 4.8 Auxiliary model resolution

`resolve_aux_preset(config, purpose="memory"|"judge")` (`durin/memory/model_resolve.py`)
resolves the model used by out-of-loop LLM calls (dream passes, skill security judge).
For purpose `"memory"`:

1. If `agents.aux_models.memory` is set — try the `preset` reference first, then the
   inline `model` field.
2. If `memory.dream.model_override` is set — place that model name on the configured
   provider its name identifies; when none does, the default preset is used.
3. Otherwise — return the default preset unchanged.

It returns a `ModelPresetConfig` for every purpose except `automations` (and legacy
`loops`), which returns `None` when no override resolves, so the call rides the agent's
live model. Dream passes, the skill judge and automations build their provider from
this preset using the same factory path as the primary model. The vision and audio
bridges do not go through `resolve_aux_preset`: `build_aux_providers`
(`durin/agent/aux_bridges.py`) builds one provider per configured `aux_models` entry
with `make_provider`, and an unset entry builds none.

### 4.9 Per-turn provider snapshot

`build_provider_snapshot` (`durin/providers/factory.py`) wraps the full chain
(resolved preset + provider instance + fallback chain) into a `ProviderSnapshot`. The
snapshot carries a `signature` tuple computed from every config field that can affect
the provider (model, api_key, api_base, extra_headers, fallback presets, generation
settings). When a `/model` switch or config reload changes the signature, the agent
loop builds a fresh snapshot rather than reusing the stale one. This isolates each
turn from mid-session provider changes on other sessions.

### 4.10 Request hardening and reactive recovery

The OpenAI-compatible request is sent in the **OpenAI-standard shape by default**,
and only degraded for the specific endpoints that prove they need it — rather than
carrying per-model allowlists that rot as providers ship new models. These behaviors
implement this:

- **Assistant content rides alongside `tool_calls`.** `_sanitize_messages` keeps the
  model's own narration on tool-call turns. Blanking it hides what the model already
  said, and models that narrate every step (GLM in particular) then repeat the same
  acknowledgment on each tool step.
- **Surrogate scrub.** Lone UTF-16 surrogate code points emitted by byte-level
  reasoning models (GLM, Kimi, MiMo) are replaced with U+FFFD before the body is
  UTF-8 encoded; otherwise one bad code point raises `UnicodeEncodeError` and sinks
  the whole call.
- **DeepSeek reasoning pad is a single space.** When thinking mode requires a
  `reasoning_content` on replayed tool-call turns, the backfill is `" "`, not `""` —
  DeepSeek V4 Pro rejects the empty string ("must be passed back to the API"). A
  legacy `""` is upgraded on the way out.
- **Overload backoff.** `_is_overloaded_response` (Z.AI Coding Plan GLM returns
  HTTP 429 code `1305`, "service temporarily overloaded") switches the retry loop
  from the fast default schedule to a wider one (`_OVERLOAD_BACKOFF_DELAYS`) so it
  stops hammering a still-hot endpoint.
- **An account or plan state is not retried.** `_is_account_state_response`
  recognises the business codes Z.AI sends for a state no retry can change
  (`_ACCOUNT_STATE_ERROR_CODES`): the 5-hour, weekly or monthly usage window is
  used up (the error states when it reopens, hours later), the plan has expired,
  the plan does not include the requested model, or the API key belongs to another
  package. They arrive as HTTP 429, like a request rate limit.
  `_is_transient_response` checks this ahead of every other retry signal — the
  status code, an `x-should-retry` header, the text markers — and the retry loop
  returns before the second attempts it makes on other non-transient errors (the
  request without its images, or the recovered request described below), so exactly
  one request is sent and the caller gets the provider's message intact, with no
  backoff. A request rate limit and a fair-usage frequency limit
  keep the normal retry schedule. Failover to a fallback model (§4.4) still applies.
- **Retries are telemetry rows.** Each backoff the retry loop is about to sleep emits
  one `provider.rate_limit` event (attempt, delay, provider, model, purpose, status
  code, error kind and code), and each give-up emits one
  `provider.rate_limit_exhausted`, to the same sink as the call's `provider.call`
  row (`LLMProvider._telemetry_sink`: the bound session logger, else the
  `set_telemetry()` logger). The names predate the broader scope: the events cover
  every transient failure the loop retries, not only rate limits. An account-state
  error, a non-transient error and the one-shot recovery attempts emit neither.
  Failover happens inside a single attempt, so a fallback's answer is one attempt of
  the primary's loop and the rows name the primary's provider and model.

The self-healing net is `_recover_request_for_error(kw, response)`. On a
*non-transient* error the retry loop calls it once; a provider overrides it to strip
the piece the endpoint just rejected and return a mutated request the loop retries a
single time. The OpenAI-compat provider recovers these shapes: a `reasoning_content`
the endpoint's message schema does not have (send the history without it, and leave
it off that model's later requests — an error saying the field is missing, required
or empty keeps it), content sent alongside `tool_calls` (blank
it — the backstop for the default above), an unsupported `temperature` or
token-limit param (drop it via the `_OMIT` sentinel that `_build_kwargs` honors),
and a tool result missing the `name` an endpoint requires (added back from the
call it answers — see 4.11). A new model whose endpoint quietly drops support for a param
is absorbed here without a code edit; the base-class default is no recovery.

### 4.11 The model's reasoning in later requests

The runner stores a response's reasoning on its assistant message
(`reasoning_content`, and Anthropic `thinking_blocks`), and every later request
carries it back: within the turn, and from earlier turns until compaction
summarizes them. This is the common practice among agent harnesses. Within a
turn every provider asks for it, and Anthropic, DeepSeek with tools and Gemini
reject a request without it. Across turns each provider decides server-side,
with its own switch and default, what to keep.

Provider rules the serialization honors:

- **Anthropic API version.** Requests to Anthropic's own API (no `api_base`,
  or a host on `anthropic.com`) use the SDK's API version, 2026-10-21, which
  rejects `temperature`, `top_p` and `top_k` on every model and takes the key
  as a bearer token; no sampling param is sent. Any other base URL (MiniMax,
  a proxy) is an Anthropic-compatible third party built against 2023-06-01:
  the client pins that version, moves the key back to `X-Api-Key`, and sends
  `temperature` in the request body, so those endpoints see the same requests
  as before.
- **Anthropic.** Every `thinking` and `redacted_thinking` block goes back
  unchanged and in its original order. A redacted block is opaque — its
  `data` is replayed as received and never shown as reasoning text.
- **Current Claude models** (anything after Opus 4.6; `_is_current_claude`,
  which matches the closed set of older names — Vertex-style `@date` ids and
  dotted versions read as Anthropic's own form — so a new model needs no code
  change):
  - no `temperature` is sent to any endpoint, since any non-default value
    is rejected;
  - an effort level becomes adaptive thinking plus `output_config.effort`,
    because the `budget_tokens` mode is rejected;
  - effort `none` sends `thinking: {"type": "disabled"}`, since some of these
    models think when the field is omitted;
  - a forced tool is sent as requested.
  - When thinking is configured and the request goes to Anthropic's own API,
    it also sets `thinking.block_binding.prefix_mismatch_behavior:
    "drop_block"` (beta `thinking-binding-controls-2026-08-01`). On models
    that bind thinking to everything before it, an earlier tool result the
    runner trimmed then drops the later thinking instead of failing the
    request. A proxy or gateway in front of the API may drop the beta header
    and then reject the field, so another base URL does not get it.
- **Recovery.** `AnthropicProvider._recover_request_for_error` retries once,
  and remembers what a model or endpoint refused so later requests do not
  fail the same way:
  - the binding field on an endpoint without it is left out from then on;
  - a forced tool on a model that refuses one becomes `auto` for that model;
  - a disabled thinking on a model that always thinks is left out for that
    model;
  - a thinking block the API no longer accepts (a signature, or content that
    changed before it) drops every thinking block from the history. Adaptive
    thinking accepts a turn without one; budget thinking requires the last
    assistant turn to start with one, so on those models the retry also runs
    without thinking;
  - a `temperature` a third-party endpoint rejects is omitted.
- **DeepSeek.** Its API thinks by default and rejects a tool request whose
  earlier assistant turns lack `reasoning_content`, so a turn stored without
  reasoning gets the single-space pad above. The pad follows DeepSeek's API —
  the `deepseek` provider, or a base URL on `api.deepseek.com` — rather than
  the model name, so a new DeepSeek model is covered without a code change.
  Without an explicit effort it skips `deepseek-chat`, the legacy non-thinking
  alias; `none` or `minimal` skips it on every model. Other hosts serving
  DeepSeek weights keep their own contract.
- **Providers that take no reasoning back.** `ProviderSpec.echo_reasoning`
  is false for Mistral, whose assistant message schema forbids extra fields,
  and for Groq, whose non-reasoning models reject any reasoning field — and a
  turn from another provider carries one (an empty `reasoning_content` after
  Anthropic thinking). Their requests leave `reasoning_content` out. A custom
  endpoint that rejects it is covered by the recovery in 4.10.
- **Tool results carry no `name`.** The Chat Completions tool message is
  `role`, `tool_call_id` and `content`; strict endpoints (Groq documents a 400)
  reject a `name` there, so it is dropped on the way out. The runner keeps it
  in the stored history. An endpoint that needs it — a proxy that translates
  to Gemini's native API rejects an empty `function_response.name` — gets each
  result's name back from the call it answers, on the retry and on that
  model's later requests.

---

## 5. Key types and entry points

| Symbol | File | Role |
|---|---|---|
| `ProviderSpec` | `durin/providers/registry.py` | Frozen metadata for one provider: `name`, `keywords`, `env_key`, `backend`, gateway/local/oauth/direct flags, `strip_model_prefix`, `thinking_style`, `echo_reasoning`, `supports_prompt_caching` |
| `PROVIDERS` | `durin/providers/registry.py` | Ordered tuple of all `ProviderSpec` entries; order controls match priority |
| `LLMProvider` | `durin/providers/base.py` | Abstract base: `chat()`, `chat_stream()`, `chat_stream_with_retry()`, retry logic, message sanitization, `generation` settings |
| `LLMResponse` | `durin/providers/base.py` | Response dataclass: `content`, `tool_calls`, `finish_reason`, `usage`, structured error fields (`error_kind`, `error_status_code`, `error_should_retry`) |
| `GenerationSettings` | `durin/providers/base.py` | Frozen defaults: `temperature`, `max_tokens`, `reasoning_effort`; set on provider after construction |
| `AnthropicProvider` | `durin/providers/anthropic_provider.py` | Anthropic SDK backend; handles prompt caching, extended thinking, streaming |
| `OpenAICompatProvider` | `durin/providers/openai_compat_provider.py` | OpenAI-compatible backend; covers most providers including Bedrock gateway, gateways, local |
| `BedrockProvider` | `durin/providers/bedrock_provider.py` | AWS Bedrock Converse API via boto3 |
| `AzureOpenAIProvider` | `durin/providers/azure_openai_provider.py` | Azure OpenAI direct API |
| `GitHubCopilotProvider` | `durin/providers/github_copilot_provider.py` | OAuth token flow for GitHub Copilot |
| `OpenAICodexProvider` | `durin/providers/openai_codex_provider.py` | OAuth token flow for OpenAI Codex |
| `FallbackProvider` | `durin/providers/fallback_provider.py` | Wraps primary + fallback presets; circuit breaker + ordered failover |
| `ModelCapabilities` | `durin/providers/capabilities.py` | Frozen capability snapshot: vision, audio, pdf, video, function calling, reasoning, prompt caching, `source` provenance field |
| `get_model_capabilities` | `durin/providers/capabilities.py` | Four-tier capability lookup entry point |
| `model_capabilities.json` | `durin/providers/data/model_capabilities.json` | Vendored consensus snapshot (LiteLLM + OpenRouter + models.dev); keyed by bare lowercased model name |
| `ProviderSnapshot` | `durin/providers/factory.py` | Immutable result: `provider`, `model`, `context_window_tokens`, `signature`, `preemptive_compact_ratio`, `preemptive_compact_max_tokens` (`None` = the preset sets none, and the `agents.defaults` value applies), `compaction_defaults` (the `agents.defaults` ratio and cap it was built with; the signature covers all four, so an edit re-applies the snapshot), `selection` (on a snapshot of what the config selects: that preset's name and its settings as configured, before its window and output limit are resolved against the model catalog, which a running loop compares to notice a new choice, so a catalog refresh is none; `None` on a snapshot of a preset asked for by name) |
| `build_provider_snapshot` | `durin/providers/factory.py` | Primary factory: resolve preset → match provider → instantiate backend → wrap in FallbackProvider |
| `make_provider` | `durin/providers/factory.py` | Resolve the preset, build the backend (`_build_provider`) and wrap it in `FallbackProvider` when `fallback_models` is set; used by the aux bridges and the dream and judge invokes |
| `ProviderConfig` | `durin/config/schema.py` | Per-provider user config: `api_key`, `api_base`, `extra_headers`, `extra_body`, `models` dict |
| `ProvidersConfig` | `durin/config/schema.py` | Container with one `ProviderConfig` field per provider name |
| `ModelPresetConfig` | `durin/config/schema.py` | Named preset: `model`, `provider`, `max_tokens`, `context_window_tokens` (both `None` = the model's own limits), `temperature`, `reasoning_effort`, `request_timeout_s`, `top_p`, `top_k`, `repeat_penalty`, `preemptive_compact_ratio`, `preemptive_compact_max_tokens` |
| `AuxModelConfig` | `durin/config/schema.py` | Aux bridge config: `preset` (named preset ref) or inline `model` + `provider` |
| `AuxModelsConfig` | `durin/config/schema.py` | Container: `vision`, `audio`, `memory`, `subagents`, `automations`, and legacy `loops` (each an optional `AuxModelConfig`) |
| `Config._match_provider` | `durin/config/schema.py` | Ordered provider walk returning `(ProviderConfig, spec_name)` |
| `Config.resolve_preset` | `durin/config/schema.py` | Return `ModelPresetConfig` from named preset (limits resolved) or implicit default |
| `Config.resolve_preset_limits` | `durin/config/schema.py` | Fill a preset's unset window / output cap from its model (entry → catalog → `agents.defaults`) and cap configured values at the catalog's |
| `resolve_aux_preset` | `durin/memory/model_resolve.py` | Resolve purpose-specific preset for out-of-loop calls; returns `None` only for an unset `automations` (or legacy `loops`) override |

---

## 6. Configuration and surfaces

### Config keys

**Primary model and provider**

| Key | Default | Description |
|---|---|---|
| `agents.defaults.model` | `anthropic/claude-opus-4-5` | Active model ID |
| `agents.defaults.provider` | `auto` | `auto` (detect by model name) or an explicit provider name |
| `agents.defaults.model_preset` | `null` | When set, overrides `model`/`provider`/generation fields with the named preset |
| `agents.defaults.max_tokens` | `8192` | Output cap for a model with no entry or catalog value (last step of the limits chain, for every preset) |
| `agents.defaults.context_window_tokens` | `65536` | Context window for a model with no entry or catalog value (last step of the limits chain, for every preset) |
| `agents.defaults.temperature` | `0.4` | Sampling temperature |
| `agents.defaults.reasoning_effort` | `null` | Thinking effort: `low`/`medium`/`high`/`adaptive`/`none` |
| `agents.defaults.fallback_models` | `[]` | Ordered list of preset names or inline `{model, provider}` configs |
| `agents.defaults.parallel_tool_calls` | `{}` | Per-model-substring gate for the OpenAI `parallel_tool_calls` flag |

**Named presets**

```yaml
model_presets:
  fast:
    model: deepseek/deepseek-chat
    provider: deepseek
    max_tokens: 4096              # optional: unset takes the model's own
    context_window_tokens: 65536  # optional: unset takes the model's own
    temperature: 0.1
    reasoning_effort: null
    preemptive_compact_ratio: 0.5
    preemptive_compact_max_tokens: null  # optional: unset takes agents.defaults', 0 = no cap
```

**Provider credentials**

```yaml
providers:
  anthropic:
    api_key: "${secret:ANTHROPIC_API_KEY}"   # or literal
    api_base: null                            # uses Anthropic default
    extra_headers: {}
    extra_body: {}
    models:
      claude-opus-4-5:
        max_tokens: 16384
  openrouter:
    api_key: "sk-or-..."
    api_base: "https://openrouter.ai/api/v1"
```

Per-model entries (`ModelEntry`) hold `max_tokens`, `context_window_tokens`,
`temperature`, `reasoning_effort`, `request_timeout_s`, and the sampling params
`top_p` / `top_k` / `repeat_penalty` — each `null` inherits the catalog value,
then `agents.defaults`. The entry's `max_tokens` / `context_window_tokens` serve
every preset on that model that leaves its own unset, and a value above the
catalog's is capped to it (see §4.1). `request_timeout_s` sets the HTTP client timeout of an OpenAI-compatible provider
for that model (default `DURIN_OPENAI_COMPAT_TIMEOUT_S`, 120s; the other backends ignore it); raise it for slow
local models (a large-context ollama/LM Studio model can take minutes to first
token). `top_p` is a standard param; `top_k` and `repeat_penalty` are non-standard
and ride in the request `extra_body` (ollama / LM Studio read them there), under
any provider-level `extra_body`. The Settings webui edits these under each provider
(except `request_timeout_s`, which is config-file only).

**Capability overrides**

```yaml
model_capabilities:
  my-local-llama:
    supports_vision: false
    supports_function_calling: true
    max_input_tokens: 128000
    max_output_tokens: 4096
```

Overrides are keyed by bare model name or `provider/model` form. Provider-qualified
keys win over bare names.

The Settings webui exposes the vision/audio/reasoning flags per model as a tri-state
selector (inherit / yes / no) that writes `provider/model`-keyed entries here via the
provider-model upsert API; "inherit" clears the override so the model falls back to
the snapshot/heuristic. Flags not surfaced in the editor (token bounds, function
calling, …) stay editable in YAML and are preserved across webui edits.

**Auxiliary models**

```yaml
agents:
  aux_models:
    vision:
      preset: fast          # reference a named preset
    audio:
      model: whisper-large  # inline model
      provider: groq
    memory:
      preset: fast
```

| Key | Default | Description |
|---|---|---|
| `agents.aux_models.vision` | `null` | Vision bridge model; disables interpret_image tool when unset |
| `agents.aux_models.audio` | `null` | Audio bridge model; disables interpret_audio tool when unset |
| `agents.aux_models.memory` | `null` | Dream pass model; falls back to `memory.dream.model_override` then default preset |
| `agents.aux_models.subagents` | `null` | Model for spawned subagents; unset = the subagent inherits the parent session's model |
| `agents.aux_models.automations` | `null` | Model for automations' semantic trigger-filter calls; unset = the agent's live model |
| `agents.aux_models.loops` | `null` | Legacy: read only to fill an unset `aux_models.automations`; set `automations` instead |
| `memory.dream.model_override` | `null` | Per-dream model name override (fallback when `aux_models.memory` not set) |

### Provider-selection surfaces

- **TUI / CLI `/model` command**: `/model <preset>` or `/model <provider> <model>`
  switches the running loop's active preset in memory; the config file is not
  written. The loop applies the new `ProviderSnapshot` to later turns.
- **Settings webui**: provider-first model picker writes the chosen `(provider, model)`
  pair to `agents.defaults`; the provider must be a configured registry provider, so
  the picker never writes `"auto"`.
- **`durin status`**: shows each configured provider, its credential status, and the
  active model with the context window the chat runs with — the active preset's
  model's (§4.1), capped by the fallback models' windows, the value the agent loop's
  provider snapshot uses (`preset_context_window`), not `agents.defaults`.
- **Settings model rows**: the default and aux model editors show the window a run on
  that provider and model gets, from `GET /api/v1/model/capabilities`'
  `context_window_tokens` (the same `preset_context_window`); `max_input_tokens` there
  is the model's own limit. The pickers and the Providers catalog list each model's
  own limit to choose from.
- **`durin doctor`**: checks that at least one provider is usable (an API key, an
  OAuth token, or a local `api_base`), that the active preset resolves to a model,
  that every specific-model knob resolves to a configured provider, and every
  configured window and output cap against the model's real limits (§4.1). `--ping`
  requests the active provider's `api_base`; `--ping-model` makes a real call to the
  default model.
- **API `POST /api/v1/config`**: sets one dotted config key; a preset switch takes
  effect on the next turn.

### OAuth credential surfaces

Two shapes of provider OAuth live behind `/api/v1/oauth/*` (`OAuthService`,
`durin/service/oauth.py`) and `durin oauth login <provider>`:

- **Token-based** (`openai_codex`, `github_copilot`): the flow yields an OAuth
  token that the provider backend refreshes; no `api_key` exists. Codex offers
  loopback PKCE and a device-code fallback for remote/headless gateways.
- **Key-acquiring** (`openrouter`): OpenRouter's PKCE exchange returns a plain
  user-controlled API key (`durin/providers/openrouter_oauth.py`), stored like
  a manual paste — secret store + `${secret:}` reference in
  `providers.openrouter.api_key` — so the spec stays a normal api-key provider.
  OpenRouter has no device-code flow, but unlike Codex its `callback_url` is
  caller-chosen, so the connect flow resolves a redirect base the same way MCP
  OAuth does (config `gateway.public_url`, else the webui's own origin): with
  a base it routes through the gateway's own OAuth callback route for a
  one-click remote connect; without one, the loopback path stays local-only
  and remote gateways paste the key manually.

Loopback eligibility (`is_local`) is derived **server-side** from the transport
peer by the ASGI glue for any request model declaring the field — a client
cannot claim locality, it only follows from actually connecting via loopback.

---

## 7. Curated rationale

**Why ordered registry instead of a capability negotiation protocol?**
Provider APIs are not stable enough for a handshake-based dispatch. An ordered static
list with deterministic rules is reproducible, debuggable, and works offline. Operators
who need a specific routing can always pin `provider: "openrouter"` and bypass keyword
detection entirely.

**Why four capability tiers and a `source` field?**
Capability data degrades gracefully without crashing. A model the snapshot doesn't know
about still gets a `heuristic` or `default` result rather than an error. The `source`
field is useful for diagnostics and tooling — it tells observers whether a capability
answer came from a confirmed snapshot entry, a name-prefix heuristic, or a pessimistic
fallback. Bridge tool activation is governed separately: `interpret_image` and
`interpret_audio` register only when the user explicitly configures an aux provider for
that purpose, so the conservative choice — no aux config, no bridge — is enforced at
the config layer, not at runtime capability inspection.

**Why does prompt-caching support live on the provider spec, not on `ModelCapabilities`?**
Prompt caching requires the provider to proxy the `cache_control` field on content
blocks. A model that supports caching natively may be served through a gateway that
strips the field. Gating on the provider spec (not the model's inherent capability)
prevents sending cache markers to gateways that reject them.

**Why does `resolve_aux_preset` fall back to the default preset?**
Bridge tools and dream passes are invoked from contexts that already own a running
provider. Forcing a fallback to the default preset means they always have a valid,
callable model — the user's own model, with the user's own credentials. Returning
`None` would push the "what model do we use?" decision to every call site, multiplying
the failure modes. The one exception is `automations` (and legacy `loops`): with no
override, `None` tells the caller to run on the agent's live model, which a runtime
model switch keeps current where the default preset would not.
