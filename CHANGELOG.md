# Changelog

User-facing changes per release, newest first. Each release also ships these
notes as a [GitHub Release](https://github.com/mmarmol/durin/releases).
Entries are curated at release time from the merged pull requests since the
previous tag — highlights first, then changes grouped by area.

## 0.15.6 — 2026-12-11

### Highlights

- **A conversation about a rule no longer makes the rule longer.** Every
  rule that goes into every prompt is paid on every message. The nightly pass
  used to copy what a conversation said about a rule — the ticket it came
  from, the date, the client, the reasoning — onto the rule itself, and all of
  it was printed into every prompt: one rule went from 133 to 578 tokens in a
  night, and pinning it was then refused for the budget. Now the history of an
  occasion stays on the page about the event or the ticket, and a rule that
  already states itself gets nothing added. (#774)
- **The dream proposes a shorter wording of each pinned rule, and you
  decide.** Rules only ever grew: a merge, the agent, or a learning appends to
  them. Each night durin asks the memory model, once per version of each
  pinned rule, for the shortest text that keeps every instruction, and lists
  it on the **Pending** page next to the rule as it is today, with what each
  costs per message. Accept, and the rule becomes exactly that text — yours,
  so no later night rewrites it; the room it frees goes to other rules.
  Reject, and that version is not proposed again. Turn it off with
  `memory.dream.rule_proposals_enabled`. (#774)
- **A refused pin shows you what to choose from.** When a rule you ask the
  agent to pin does not fit next to the ones you pinned, the agent now shows
  you your pinned rules with what each costs and asks which one to take out,
  instead of asking you to remove "something". (#774)

### Changes

- **Memory:** on a case-insensitive disk (macOS), the nightly pass could match
  an entity under a name that differed only in case from its page, and the
  whole conversation's extraction then failed on every run. It now matches the
  exact page. The dream's summary line says when the rules you pinned exceed
  the budget by themselves. (#774)
- **Dependencies:** filelock 4.3.0, lxml-html-clean 0.4.7. (#770, #771)

## 0.15.5 — 2026-12-02

### Highlights

- **Long tool calls on the Z.ai Coding Plan no longer fail as stalled.** The
  endpoint streams the model's reasoning but holds a tool call's arguments
  until the call is complete, sending nothing meanwhile. When the model wrote
  a long argument — a whole diagnosis passed to a tool — the silence outlasted
  durin's 90-second stall watchdog, so the call failed on every retry and a
  workflow aborted at the same step each time it was resumed. durin now asks
  the endpoint to stream the arguments as they are written (`tool_stream`),
  on every streamed request that offers tools. Measured on the live endpoint,
  a 37,893-character argument then arrives in pieces never more than half a
  second apart. Requests without tools or without streaming are unchanged,
  and a provider `extra_body` you configure still overrides the default.
  (#768)

## 0.15.4 — 2026-12-01

### Highlights

- **You decide which rules go into every prompt.** The always-on guidance was
  chosen only by the nightly pass. The memory page now has a "Pinned rules"
  overview — every pinned rule, what it costs, who pinned it, and the tokens
  used out of the budget — and each guidance page has its own Pin / Unpin
  control. You can also ask the agent to always apply a rule, or to stop:
  it records the pin as yours. What you pin is counted first and the nightly
  pass never changes it; a rule you unpin is not pinned again by the pass. A
  pin that would not fit next to your other pins is refused with the numbers
  instead of something being dropped. A change takes effect in the next
  conversation. (#766)
- **A merge no longer takes a rule out of every prompt.** When the nightly
  merge folded a pinned rule into a page that was not pinned, the rule's text
  left the always-on guidance: the surviving page kept its own "off". The
  pin now travels with the rule to the surviving page, for the nightly merge
  and for one you decide in the review queue. 0.15.2 said a pinned rule left
  only when removed, contradicted or grown too large; a merge was a fourth
  way, and this closes it. (#766)

### Changes

#### Memory

- When the rules the nightly pass pinned stop fitting the budget together —
  a merge made one larger, or the budget was lowered — the one pinned most
  recently is the one that leaves. (#766)
- The agent pins or unpins only in a conversation with a person. A scheduled
  job, a workflow, a sub-agent or the nightly pass asking for a pin is
  refused; the page itself is still written. (#766)
- A value named `always_on` that a model extracted from a conversation or a
  document is never written to a page. (#766)
- `memory.dream.always_on` reports `person` (rules pinned by a person, which
  `selected` and `tokens` now include) and `over_budget`; the agent
  recording a pin emits `memory.pin_set`. (#766)
- With `always_on_token_budget` set to `0` the nightly pass pins nothing;
  rules you pinned yourself stay. (#766)

#### API

- `GET /api/v1/memory/pins` and `POST /api/v1/memory/pins`; the entity detail
  carries the page's `pin` state. (#766)

## 0.15.3 — 2026-12-01

### Highlights

- **A procedure that comes back under another name counts as seen again.**
  The nightly pass writes a skill for an uncovered procedure once it was seen
  on two separate occasions, and it counted occasions by the working name
  given to each sighting. That name is written afresh from the conversation
  at hand, so the same procedure returned under a second name, every record
  stayed at one occasion, and the queue of uncovered procedures grew while
  the skill-writing step skipped night after night. Each newly flagged
  procedure is now compared by content with the ones already flagged — would
  one skill be the right home for both? — and a match is recorded as one
  more occasion of the earlier one. An unclear or failed comparison leaves
  the new record as it came. (#764)
- **The skill-writing step gets turns for the work it is handed.** It had a
  fixed budget of 8 turns, which two procedures used up before the run could
  finish: the skills landed, but the run was not recorded as settled. The
  budget now grows with the number of procedures handed over, and a long run
  is trimmed to the memory model's context window. (#764)

### Changes

#### Skills

- `memory.dream.skill_signals` reports `gaps_matched`: the proposed gaps
  recognised as an already flagged one under another name. (#764)
- The comparison covers gaps the nightly pass flags from a conversation.
  A gap the agent logs during a conversation with `skill_observe` keeps the
  name it was given. Records logged before this release are not compared
  with each other retroactively. (#764)

## 0.15.2 — 2026-12-01

### Highlights

- **A rule pinned into every prompt stays pinned.** The nightly pass that
  chooses the always-on guidance ordered every candidate by most recently
  updated and refilled the budget from the top, so any page the pass had
  edited the night before outranked the rules already there. On an instance
  with about 250 candidate rules, one long procedure page updated by a
  scheduled job took most of the budget and pushed nine behaviour rules —
  reply language, answer length, evidence — out of every prompt. The order
  is now: pages you wrote by hand, then the rules already pinned, then the
  rest. A pinned rule leaves only when it is removed, turns into a document
  stub, contradicts a higher rule or grows past the per-rule ceiling; an
  edited page fills free budget and never pushes a standing rule out. (#762)
- **One page cannot take the room of many rules.** A page that costs more
  than a third of the default always-on budget is never pinned, whatever the
  budget: it is a procedure or reference page, and search reaches it.
  `memory.dream.always_on` reports those as `oversized`. (#762)

## 0.15.1 — 2026-11-30

### Highlights

- **The nightly pass looks for a skill that already covers a procedure before
  it writes a new one.** On an instance with about 150 skills, the pass that
  detects uncovered procedures saw each skill as its name and some 26
  characters of description, and the pass that writes skills saw names alone:
  skills were written for procedures existing ones covered under another
  name. Both now search every installed skill — name, description and body —
  and are shown the nearest few with their whole descriptions. When one
  covers the procedure, the pass closes the gap against that skill and logs
  what the skill lacks as an improvement on it, instead of writing a
  duplicate. (#760)
- **Changing the memory model keeps the verdicts already given.** The nightly
  pair review remembers which pairs of pages it judged, and it used to throw
  that away when the model changed — on a large workspace, months of nightly
  passes to judge everything again. A remembered verdict now stays valid
  until one of the two pages or the judging criteria change; the model that
  gave it is recorded beside it. (#760)
- **A pair the judge decided no longer goes to a person because the
  explanation was missing.** When the investigating judge used all its tool
  rounds, its final answer was read once; an answer with the verdict and the
  resolution but no reasoning failed, and the pair landed in Pending. Every
  judge now asks again, saying what was missing, before it gives up. (#760)

### Changes

#### Skills

- The catalog the gap-detection pass reads is sized to the memory model's
  context window instead of a fixed 8,000 characters, so a model with room
  reads every description whole. On a small model the list still shrinks to
  fit, and the skills nearest to the conversation are shown in full either
  way. (#760)
- The skill-writing pass can search the installed skills itself
  (`memory_search` with `kinds="skill"`), and has `skill_gap_covered` to close
  a gap against the skill that covers it. A gap closed that way stays closed
  when the procedure comes back. `memory.dream.skill_extract` reports these
  as `gaps_covered`. (#760)

#### Memory

- The two pair judges and the skill security judge share one rule for an
  answer that cannot be read: ask again with what was wrong, a bounded number
  of times, and report each unreadable answer. The investigating judge reads
  up to three answers. (#760)
- The pair-review pass no longer writes one event for every pair it skips for
  a standing reason — a remembered verdict, different types, kept apart by
  you, or a page you own. Those were about nine in ten lines of each night's
  stream, the same pairs every night. The pass's end event now counts every
  skip by reason (`skipped`); a skip that is news about the run still writes
  its own event. (#760)

#### Models

- The bundled model list now includes `glm-5.4` on the Z.ai coding plan,
  from the weekly catalog refresh. (#752)

#### Dependencies

- croniter 7 is accepted, soupsieve moves to 4.0, markdownify moves to 0.14.1,
  and the bundled MCP catalog is refreshed. (#746, #751, #757, #759)

## 0.15.0 — 2026-11-17

### Highlights

- **A skill is written only for a procedure that came back.** The nightly
  pass used to write a skill the first time it saw a procedure done with no
  skill covering it, and most of those skills were never used again. It now
  waits until the same gap was seen on two separate occasions — two
  conversations, or two different days of one long conversation — and it no
  longer reads recent conversations to look for procedures by itself.
  `memory.dream.skill_gap_min_occasions` sets the number; `1` restores the
  old behaviour. (#754)
- **A gap the nightly pass keeps turning down is closed.** When a skill or a
  workflow already covered a procedure, the pass declined to write a skill
  for it, and was handed the same gap again every time it was seen — for
  good. After three such verdicts the gap is closed, and later sightings are
  noted on the closed record instead of reopening it. (#755)
- **The nightly passes no longer overwrite a note they were not shown.** The
  learnings sweep was shown only some of the existing guidance and could
  replace the body of a page it had never read. It now asks again, showing
  that page, before it writes; the pass that runs when a conversation is
  compacted only adds pages that have no body yet. (#753)

### Changes

#### Skills

- Repeated sightings of one gap are read as one gap, by name. Each sighting
  was stored as a separate record that read as "seen once", however often
  the procedure came back. (#754)
- The pass that detects gaps is shown every gap already flagged, one line per
  name, most recently seen first. It was shown the first twenty records, so a
  gap logged many times hid the others and a returning procedure got a new
  name. (#754, #755)
- On a night with no gap ready, the skill-writing pass makes no model call.
  When one gap is ready it gets longer ends of the conversations it was seen
  in. (#754)
- The skill-writing pass can write a skill only for a gap it was handed; any
  other name is refused. (#754)
- A skill edit made by the nightly curation is recorded as made by curation,
  not by the agent. (#753)
- "Skill loaded at turn N" now counts turns the way the stored conversation
  does, in the main loop and in the nightly pass. (#753)
- With a large catalog the gap detector sees every skill name and shortens
  the descriptions alike; it used to see about a third of the skills, and the
  rest looked like gaps. (#753)
- A skill hidden from the model no longer takes a place in the catalog shown
  to it. (#753)
- The skill-suggestion queue is written under the store lock. (#753)
- Closed gaps are not listed to the curation judge, and are not shown in the
  dashboard's observation list, which shows open records. (#755)

#### Memory

- A guidance page deleted by hand no longer comes back empty and pinned on
  the next night. (#753)

#### Workflows

- A structural proposal reworded on a later night updates the existing
  record instead of adding a new one. (#753)

#### Telemetry

- `memory.dream.skill_extract` carries `gaps_waiting` (open gaps seen too few
  times) and `gaps_given_up` (gaps closed after three verdicts), and
  `skipped: "no_gaps"` on a night with nothing ready. (#754, #755)
- `memory.dream.learnings` carries `reasked`. `skill.observation_logged`
  carries `closed: true` for a sighting noted on a closed gap. (#753, #755)

#### Upgrading

- Gaps seen once that are already in the queue wait for a second sighting;
  nothing is deleted. A gap that was already seen on two occasions is handed
  to the nightly pass as before, and is closed after three verdicts if the
  pass keeps declining it.
- A procedure done once no longer becomes a skill by itself. Asking for a
  skill in a conversation works as before.

## 0.14.2 — 2026-11-13

### Highlights

- **The embedding server ends with the gateway that started it.** A gateway
  that was killed outright — a hard kill, an out-of-memory kill, a crash —
  left its embedding server running, with the model loaded and nothing using
  it, and every such kill left one more. The gateway now names itself to the
  server it starts, and that server ends by itself within seconds of the
  gateway being gone, however it ended. (#749)

### Changes

#### Memory

- The embedding server removes the discovery record only while the record is
  still its own, so a server that ends late does not erase the record of one
  started after it. (#749)
- A server that finds its gateway gone before it is serving ends at once and
  publishes nothing. (#749)
- `durin memory embed-server` takes `--parent-pid`, which the gateway passes.
  A server started by hand without it runs until stopped. (#749)
- The watch relies on the operating system giving a process a new parent when
  the old one ends, which Linux and macOS do. (#749)

#### Upgrading

- An embedding server left behind by a gateway killed on an earlier version
  watches nothing and is not ended by the upgrade. This lists the servers with
  their parent process; one whose parent is not a running gateway can be
  ended:

  ```bash
  ps -eo pid,ppid,args | grep "memory embed-server"
  ```

## 0.14.1 — 2026-11-13

### Highlights

- **A gate that was stopped does not answer "no".** When the stop signal
  reached a gate's script together with the gateway — what a service manager
  that signals every process of the service does on a restart — the gate
  answered `FAIL`, the run went down that route and ended `completed` on the
  wrong path. A script ended by `SIGTERM`, `SIGINT`, `SIGHUP`, `SIGQUIT` or
  `SIGKILL` is now a failed step: the run stops at the gate and can be retried
  there. Any other ending with a non-zero status is still `FAIL`, a check that
  crashes by itself included. (#747)
- **`durin gateway stop` gives the gateway time to stop.** It killed the
  gateway after five seconds, about what a gateway with chat channels needs,
  so with a run in flight the gateway was killed before it ended its scripts.
  It now waits ninety seconds, says it is stopping the gateway, and returns as
  soon as the process is gone. (#747)

### Changes

#### Workflows

- A script that a signal ended says which signal ("script was ended by signal
  15 (SIGTERM)") instead of a negative exit code, in a failed step and in a
  gate's feedback. (#747)

#### Gateway and command line

- A gateway whose shutdown fails, and a REPL or terminal UI that ends on an
  error, exit even with a workflow run still in flight. They waited for that
  run, which could no longer reach anything. The error is logged or printed
  first. (#747)
- An exit keeps the code of what caused it: 130 for an interrupt, the code of
  an explicit exit, 1 for an error. (#747)
- A gateway that crashed while serving, or that could not start because its
  port was taken, exits 1. Both exited 0. A service manager that restarts on
  failure now restarts a crashed gateway. (#747)

#### Automations

- A run cut by a restart whose automation was deleted meanwhile is ended as
  interrupted. It stayed running for good, and an automation created later
  under the same name could not start. (#747)

#### Upgrading

- Under a service manager that signals every process of the service, a restart
  with a gate's script in flight now leaves that run stopped at the gate,
  retryable, instead of completed on the wrong route. Signalling only the
  gateway's main process (with systemd, `KillMode=mixed`) lets the gateway end
  its scripts itself, and the run is then resumable where it was cut.

## 0.14.0 — 2026-11-12

A workflow run outlives the process that was running it.

### Highlights

- **A run cut by a crash, a stop or a restart can be resumed at the step it
  was in.** A run whose process ended was marked `crashed` and had to be
  started again from its first step. The record now keeps the step the run is
  in and what that step received. Resume it through the agent (`run_workflow`
  with `resume_run_id`), from the dashboard ("Resume at the interrupted step")
  or through the API. Steps that finished do not run again. The step the run
  was in runs again from its start, a parallel step with all its branches, so
  a step that acts outside durin should be safe to repeat. (#741)
- **Stopping or restarting durin ends the scripts its runs were running.**
  A stop of the gateway could leave a run's script running after the process
  had gone. On `durin gateway stop`, on quitting the terminal UI or the REPL
  and on `/restart`, the process now ends every script it started as its last
  act, and those runs can be resumed.
  A script ended this way is not recorded as a failed step or a gate's `FAIL`.
  Nothing else in durin ever ends a process: a script that survives a hard
  kill is left alone, and a resume of its run waits for it and names its
  process id. (#741, #743, #744)
- **Resuming the same run more than once stays correct.** A step that failed
  on its last allowed pass could not be retried; after two resumes a loop
  restarted an earlier step as its first pass; a resumed shared-context step
  got an empty conversation; and two resumes of one run could both start.
  Attempts and passes are now counted over the whole run, the shared
  conversation is restored, and every resume, on every surface, claims the
  run first. (#740)
- **A `choose` or `union` step never leaves the folder half-written.** A
  process that died while the branches' result was being written left the
  run's folder partly changed. The result is now checked whole before anything
  is written, and a write that was cut is undone before anything uses the
  folder again. (#742)
- **A resumed run tells the conversation that launched it.** A run started
  from a chat and resumed from the dashboard, the API or another conversation
  reports its result to that chat. When a chat launches a workflow again after
  a run of it was cut, the reply says so once, with the run's id; the agent
  tells you and does not resume it on its own. (#742, #743)

### Changes

#### Workflows

- A resume is refused, with the reason, when the step cannot be entered again:
  the run was recorded before runs kept their step, the step is gone from the
  workflow, the working folder was pruned, a later run with the same `work_key`
  has used the folder, a script of the cut run may still be running, a
  sub-workflow run of it has not ended, or someone else is acting on the run.
  (#741, #743)
- A run that someone had asked to stop before its process ended is recorded
  `cancelled` and is not resumable. (#741)
- A crashed run that an automation started is not resumed by hand. (#741)
- A sub-workflow's own run can no longer be resumed directly. Resume the run
  that called it; the refusal names it. (#740)
- A step that failed on its last allowed pass can be retried: a failed attempt
  does not use up a pass. (#740)
- The dashboard's Runs pane and the editor's test panel offer **Retry the
  failed step** on an aborted run, and show a step's pass number instead of
  its attempt number. `POST /api/v1/workflows/{name}/run` returns
  `failed_node`. (#740)
- A resumed run that completes lists the files of every walk, not only the
  last one. (#740)
- A workflow cannot be renamed while one of its runs is in flight. (#741)
- A `choose` or `union` result that edits or deletes a symbolic link, writes
  under a linked folder, or touches a special file or a path on another volume
  is refused with the path and the reason. It used to be applied. (#742)
- The files a `choose` or `union` result writes are replaced, not rewritten in
  place: a hard link to such a file is broken and extended attributes are not
  carried. (#742)
- The private copies of `choose` and `union` branches live beside the run's
  folder instead of the system's temporary directory. (#742)
- Quitting the terminal UI or the REPL with a run in flight exits at once,
  leaves the run resumable and says so on the terminal. (#741)
- Every run found dead, every resume and every refused resume writes one log
  line and one telemetry event (`workflow.run_found_dead`,
  `workflow.run_resumed`, `workflow.resume_refused`,
  `workflow.writeback_restored`). (#743, #744)
- The workflows skill's instructions on running and resuming are a sixth of
  their size, so a turn that loads the skill costs less. (#743)
- The guides state a limit that already existed: a step's `mcps` are available
  only in a run the agent starts from a chat. (#740)

#### Upgrading

- A run in flight when you upgrade cannot be resumed afterwards: it was
  recorded before runs kept their step. Let runs finish before upgrading.
- `durin gateway stop` kills the gateway after five seconds. A stop that takes
  longer leaves the scripts running, and the resume waits for them.
- A service manager should send its stop signal to the gateway's main process
  only (with systemd, `KillMode=mixed`). One that signals every process of the
  service ends a script before the gateway does, and that script's end counts
  as its step's outcome: a failed step, or a gate's `FAIL`. This is how earlier
  versions behave too.

#### Dashboard

- KaTeX 0.19 renders formulas, as the dashboard's single copy. (#739)

#### Dependencies and data

- pypdf 7. (#738)

## 0.13.1 — 2026-11-11

### Highlights

- **A run that stopped on a failed parallel branch resumes at the parallel
  step.** When a branch of a `choose` or `union` step failed, the run recorded
  the branch as the failed node. Resuming it ran that one branch alone, with no
  input, never merged the branches, skipped what followed, and reported the
  run `completed` with the branch's output. The failed node is now the parallel
  step: a resume re-runs all of its branches with the input the step had and
  continues the workflow. A run recorded by an earlier version that names a
  branch is refused with an explanation instead of resumed. (#736)
- **A run's record says who produced each parallel branch and what each branch
  script ran.** A node that ran as a parallel branch, a fan-out worker or a
  detached step left a thinner row than the same node on the main path. An
  agent row now records its model, provider and definition hash; a script row
  its command, output and error stream, on success and on failure. (#735)

### Changes

#### Workflows

- A resumed fan-out or runtime-selected parallel step reads its list or branch
  ids from the node that produced them, even when that node ran before the
  resume point. It used to fall back to the previous step's output. (#736)
- A failed sub-workflow step is retried with the input it had received, not
  with the run's original task. (#736)
- A run that is resumed, stops again and is resumed once more keeps the inputs
  its first attempt stored. (#736)
- A stored list that reached the storage cap stops the step with a message
  naming the cap, instead of being parsed as a shorter list. (#736)
- When a `choose` or `union` branch fails, every branch that ran leaves its row,
  and the parallel step gets a failed row naming the branch. A summary of such
  a run counts two failed rows. (#735, #736)
- `choose` and `union` branches record how long they took, so a workflow's
  typical duration now includes that time. They also report a session that
  could not be saved. (#735)
- A script branch whose output was cut is marked as cut. A fan-out reading its
  list from it reports the output cap instead of "not a JSON array". (#735)

#### Dependencies and data

- pillow 13. (#734)
- Refreshed model catalog and MCP server catalog. (#724, #725)

## 0.13.0 — 2026-11-10

A review of every subsystem against two running instances, and what it turned up.

### Highlights

- **A tool reached indirectly obeys the active mode like a direct call.** A mode
  that refused a tool could still run it through a deferred MCP tool, through a
  script run by `execute_code`, or inside a workflow node, because only the
  outer call was checked. Every one of those paths now gets the same decision,
  the same argument validation and the same refusal as a direct call. (#731,
  #732)
- **An API token cannot create or remove something more powerful than itself.**
  A token with `system:write` could issue an `admin` token, issue one that
  outlived it, and revoke any other token. Issuing is now limited to the
  scopes and the remaining lifetime of the issuing token, and revoking to
  tokens whose scopes the caller holds. (#731, #732)
- **The nightly dream reads the whole conversation.** The extract pass sent the
  first part of each unread stretch and marked all of it as read, so long
  conversations were mostly never seen. It now reads the whole stretch in
  pieces, and a provider failure leaves the rest for the next night. It reads
  what you and the assistant said, not tool output. (#728)
- **The embedding model lives in the instance home.** It was kept in the
  system's temporary directory, where the system deletes it; vector search
  then fell back to keyword search until the next download. It is now stored
  under `models/embed` in the durin home. **The first start after upgrading
  downloads it once (roughly half a gigabyte).** (#727)
- **Less work repeated every night.** The skill-extract pass skips when nothing
  it reads has changed, the pinned rules stop changing from one night to the
  next, and a provider answer that no retry can fix (plan or account limits)
  is no longer retried. (#727, #731)

### Security

- With many MCP tools connected, `mcp_invoke` and `mcp_find_tools` apply the
  active mode to the tool they reach: a refused tool is not listed and cannot
  be run. An allowlist mode that names an MCP tool still reaches it when tool
  definitions are deferred. (#731, #732)
- A script run by `execute_code` can call only the tools the active mode
  allows; a refused call fails inside the script and counts against its call
  cap. (#732)
- A workflow node's run is gated by the node's mode, including the calls a
  script makes inside it. A refusal inside a node names the tools the step has
  and does not ask for a person. (#732)
- A refusal by the active mode now starts with `Error:`. (#731)
- `POST /api/v1/auth/tokens` refuses scopes the issuing token does not hold,
  and a lifetime beyond the issuing token's own (it is refused, not
  shortened). A dashboard session can therefore issue API tokens only within
  its own remaining lifetime; `durin auth token issue` on the machine is
  unchanged. (#731, #732)
- `DELETE /api/v1/auth/tokens` requires the caller to hold every scope of the
  token it revokes. (#732)
- An empty or unknown scope list, and a lifetime that is not a finite number of
  seconds greater than zero, are rejected as invalid input by the API and the
  CLI. (#731, #732)

### Memory

- The extract pass advances per piece, so an interrupted night resumes where
  it stopped; its end event reports pieces read and characters sent. (#728)
- Marking a page as a pinned rule no longer counts as an edit, and pages seeded
  from documents are not candidates, so the pinned set is stable. (#727)
- `durin doctor` reports whether the embedding model's files are on disk and
  does not download them. (#727)
- New setting `memory.dream.auto_absorb.judge_reasoning_effort`: the reasoning
  effort of the dedup pass's first judge alone, in the dashboard next to the
  other dedup settings. Unset, it uses the memory model's own. Less reasoning
  is faster and changes the answers on some models, so check it on your own
  pairs before lowering it. Changing it does not re-judge settled pairs. (#730)
- The skill-extract event tells a skipped run from one that found nothing, and
  is recorded when the run fails. (#731)

### Workflows

- **A routing node with no `mode` runs in `read` instead of `explore`.** The
  `explore` framing could stop a gate from giving its verdict. A node that sets
  `mode` is unaffected. (#731)
- A script node's list for a fan-out must be a JSON array within the output
  cap; a cut-off list is refused instead of becoming bogus workers. (#727)
- The run summary given to the agent leads with counts, the failed nodes and
  the result, and fits its size limit without cutting the result off. (#727)

### Tools

- A tool's description is sent once per request instead of twice, which
  removes several thousand tokens from every model call. (#727)
- `web_search` reports a query with no hits as an answer rather than an error,
  retries a transport failure once, and in the list form reports a failed
  query on its own item. (#731)
- The guard against repeating the same lookup counts `urls=[…]` and
  `queries=[…]` as well as the single forms. (#731)
- Two subagents started in different minutes share their prompt prefix, so the
  second one is served from the provider's cache. (#731)

### Providers

- `reasoning_effort: none` turns thinking off on the Z.ai Coding Plan. (#729)

### Telemetry

- Every `provider.call` row carries `output_chars` and `reasoning_chars`: the
  size of the visible answer and of the reasoning text. (#730)
- Provider retries (`provider.rate_limit`, `provider.rate_limit_exhausted`) are
  recorded wherever the call itself is — chat, workflow nodes, the dream — with
  provider, model, purpose and error class. (#731)

### Docs

- Every subsystem's documentation was checked against the code. (#726)

## 0.12.2 — 2026-11-04

### Highlights

- **Stopping the gateway no longer hangs on a workflow still running.** A stop
  or service restart during a run used to hang until the supervisor killed the
  process, 90 seconds under systemd's default, with the run retrying
  "connection error" the whole time. The gateway now exits as soon as
  everything is saved and logs which runs it left. Those runs recover as after
  any crash: the next start marks them `crashed`, and an automation that
  started one tells whoever is waiting. (#722)

## 0.12.1 — 2026-11-04

### Highlights

- **The automatic memory search before each message stops repeating what the
  turn already has, and stops searching on short follow-ups.** A replay of real
  chat messages showed that many of the three results injected per turn were
  the conversation's own summary, already in context, and that short messages
  ("yes, add it as a note") name no subject, so their search mostly found
  unrelated material. (#720)

### Memory

- The per-turn prefetch leaves out the session's own summary, and the next
  result moves up into its place. Summaries of other sessions still come
  through, including closed records of an earlier conversation in the same
  chat. (#720)
- `memory.prefetch.min_query_chars` now defaults to `40` (was `20`). On the
  replay this kept 92% of the relevant results and dropped 24% of the
  irrelevant ones. A value set explicitly in your config is kept. (#720)

## 0.12.0 — 2026-11-03

### Highlights

- **MCP runs on the MCP SDK 2.x.** On the 2.x SDK several protocol fields
  silently stopped being read. Those reads are fixed:
  - an MCP tool error showed as a success;
  - structured output and image blobs were dropped;
  - read-only tools never ran in parallel;
  - in sampling, the server's model choice, token budget and system prompt
    were ignored, and the tool-round cap never counted;
  - `tools/list_changed` stopped re-listing tools.

  HTTP servers still go through durin's SSRF guard, now built on the httpx2
  client the SDK requires. A rejected credential still fails fast and asks for
  `durin mcp login`, although the SDK no longer reports its status. When the
  authorization server offers `offline_access`, OAuth sign-ins request it, so
  the provider shows its consent screen on each sign-in. (#710, #712)
- **The Anthropic provider runs on the anthropic SDK 2.x.**
  - Requests to Anthropic's own API use API version 2026-10-21. That version
    takes no `temperature`, so Claude 4.6 and older without thinking now
    sample at the API default instead of the configured temperature. Newer
    models already received none.
  - Anthropic-compatible endpoints set through `api_base` (MiniMax, proxies)
    get the same requests as before: API version 2023-06-01, the key in
    `X-Api-Key`, and the temperature. (#714)
- **The nightly dream stops repeating settled work.**
  - Resolving a pair as related no longer reopens every other cached verdict
    of the same page. On one install that caused 79% of a night's re-judged
    pairs.
  - Linking entities to their source documents no longer re-asks the same
    question every night for a session the model found no link in.
  - Merge candidates pair only entities that have a page, instead of
    skipping about a hundred unmergeable pairs every night. (#716, #717)

### Changes

**Channels**
- Slack remembers across restarts which threads it follows and which
  threads' history already reached their session. After a deploy, a reply
  without a mention in a followed thread is answered again, and a thread's
  history is no longer prepended a second time. (#718)

**Sessions**
- Compaction goes on after a span the nightly session summary already
  covered, and reports the prompt size it actually reached. Before, it could
  stop while still over its target. (#718)

**Dependencies**
- mcp 2.3 and httpx2 (`[mcp]`), anthropic 2.4, sherpa-onnx 2.0 (`[stt]`),
  fastembed 0.9 (`[memory]`), sentence-transformers 6.2 (`[cross-encoder]`),
  filelock 4.2, setuptools 84.2, and dulwich 1.2.20 in the lock file. Embeddings,
  reranker scores and transcriptions were compared against the previous
  versions and are unchanged. (#708, #710, #714)
- watchdog stays below 7.0. On Linux, 7.0 reads every watch through one
  shared reader, and a subfolder moved out of a watch stops the memory
  watcher until a restart. (#711)
- Model and MCP catalogs refreshed. (#686, #687)

## 0.11.6 — 2026-11-02

### Highlights

- **A message written in Slack while durin works now reaches the running
  turn.** On one install, "can you stop the search?" waited six minutes
  behind a 25-minute turn, which then answered "it is stopped".
  - On chat channels that have no steer gesture (Slack, Telegram, Discord,
    WhatsApp, email), a message sent mid-turn now steers the turn: it goes
    into the turn as framed guidance before the next model call. This is the
    default queue mode in openclaw too.
  - The webui and the TUI/CLI, which have an explicit steer gesture, still
    queue such messages, and so does the API.
  - `channels.queue_mode` sets the mode per channel.
  - A queued message read after the work has ended now says so to the
    model. The steer and queued notes are kept out of the saved history.
    (#704)
- **The `message` tool no longer reports success for a channel that does not
  exist.** A Slack channel id passed as `channel` was queued, reported as
  sent, and then dropped by the gateway, so evidence files never reached the
  thread. The tool now returns an error that names the channels the gateway
  runs. (#704)
- **The dream keeps tier-2 verdicts whose reasoning comes before the
  envelope.** Seven of the thirteen verdicts one install discarded in a month
  had argued the case in prose and then answered without a REASONING block.
  That prose now counts as the reasoning. A verdict with no reasoning at all
  is still not applied, and the retry now names the missing block. (#704)

### Changes

**Sessions**
- Each message is timestamped when it enters the turn instead of when the
  turn is saved, so a long turn's steps keep their real times. (#704)
- Session keys with a `.` or `@` (Slack threads, email) now have one
  `.meta.json` sidecar instead of two. The store merges the old halves the
  first time it opens. (#704)
- Deleting a session also removes its rendered transcript and that
  transcript's search rows, so a deleted session no longer turns up in
  search. (#706)

**Tools**
- `grep` uses 20 lines of context when a call asks for more, instead of
  rejecting the call. (#704)
- An argument that is too long or has too many items gets an error that says
  what was sent and by how much it is over, e.g.
  `text must be at most 400 chars (got 523; shorten by 123)`. (#705)

**Tests**
- The `uninstall` test no longer fails on macOS when the console wraps its
  message at a long temporary path. (#704)

**Dependencies**
- mcp 1.30.0, litellm 1.100.4, aiohttp 3.14.4, pypdf 6.21.4, certifi
  2026.10.18, multidict 6.9.1, fsspec 2026.6.0, dulwich 1.2.9, brotli and
  brotlicffi 1.2.1. (#690–#703)

## 0.11.5 — 2026-10-01

### Highlights

- **Every run gets the window and output cap of the model it runs on.** On
  one install, a workflow judge on the named preset `judge-cold` ran with
  the schema defaults, a 65,536-token window and an 8,192-token output cap,
  while its model, glm-5.3, accepts 1,000,000 and 131,072. It pruned its
  history twice and its answer was cut at 8,192 tokens.
  - A limit a preset leaves unset now comes from the model's
    `providers.<p>.models` entry, then the model's real limits
    (`model_capabilities`, else the catalog), then `agents.defaults`. The
    chat, `/model` and cron picks, workflow nodes, subagents, aux and judge
    models and fallbacks all resolve this way.
  - A configured value above what the model accepts is capped to it at run
    time.
  - `durin status` shows the window the chat really runs with, the new
    "model limits" check of `durin doctor` compares every configured window
    and output cap with the model's real limits, and `provider.call`
    telemetry records the output cap each request asked for. (#674)
- **Chat compaction fires by 256,000 tokens on very large windows.** With
  its model's real window, a glm-5.3 chat has 1,000,000 tokens, and at the
  default ratio of 0.5 it would compact only past 500,000: every long turn
  could start from half a million tokens. The chat now compacts at the
  smaller of the ratio's trigger and an absolute cap,
  `agents.defaults.preemptive_compact_max_tokens`: 256,000 by default, at
  least 64,000, `null` or `0` to turn it off, and settable per preset.
  Compaction also stays under `context_block_limit` and under the window of
  the model a turn runs on, and a session at its window's limit no longer
  fails every turn after an overflow. (#676)
- **Turns rescued by an overflow retry keep their replies.** When a turn's
  first call overflowed, durin compacted and retried, but the retry carried
  the user's message twice and the turn was saved from one message too far
  on: the reply was delivered and not saved, the session ended on the
  user's message, and every later turn lost its reply the same way. In one
  replay a 30-turn session kept 6 of its 30 replies. The retry now carries
  the message once, a turn is saved from right after the prompt it was
  given, and a turn that still fails keeps its overflow notice. (#676)
- **durin never writes over a config it cannot load.** One invalid value
  in a hand-edited file, such as `"temperature": "hot"`, made the config
  fall back to the defaults, and the gateway's startup then saved them:
  `agents.json` was overwritten, `providers.json` and `tools.json`
  deleted. While the config on disk does not load cleanly, every writer
  now refuses and leaves the files as they are: `durin config` and the
  settings editor name each file and its error, and the API answers 409.
  A file that cannot be parsed (an integer too long to read, nesting too
  deep, bad UTF-8) no longer crashes the load, and `durin doctor`,
  `durin status` and the gateway's startup log say it runs on the
  defaults until the files are fixed. (#676)
- **Session summaries no longer skip turns.** The nightly pass that
  summarizes idle sessions kept a session's last 48,000 characters and
  marked the whole session summarized, so the turns before them were never
  summarized, by it or by compaction. After `/new` or a session-file trim,
  its cursor, a position in the message list, also made messages nobody
  summarized count as covered. The pass now summarizes its whole span in
  pieces sized by the memory model, its cursor names the message it ended
  on, and `/compact` and the `/new` record leave out what it covered, so no
  message is summarized twice. (#676)
- **A routing node's verdict ends its turn, and a PASS reads as PASS.** On
  the same install, the judge never called its `route` tool, so its verdict
  depended on the forced call durin makes after the turn, and the text
  fallback behind that call would have routed its PASS as a FAIL: it read
  the first line, while the node was told to put the verdict on the last.
  A routing node is now told to finish its answer and call `route` in the
  same reply. A valid call made with the answer ends its turn, and the text
  sent with it is the node's output: for a FAIL, the feedback the next step
  works from. The text fallback passes a binary gate only when every line
  that states a verdict says PASS. (#675)
- **Relative paths in a workflow node resolve in its working folder.** The
  node's prompt called that folder its working directory, but its file
  tools resolved relative paths against the workspace root. On one run,
  eleven relative reads failed across four nodes, and one failure pointed
  the model at a stray `slack-context.json` that another ticket's run had
  left at the root. The file tools and the other tools that take a path
  now resolve a relative one in the working folder, and `execute_code`
  runs there. (#675)
- **Model names with dots work in config paths.**
  `durin config set providers.zai_coding_plan.models.glm-5.3.context_window_tokens null`
  split `glm-5.3` on its dot, saved an empty `glm-5` entry and printed
  "updated". A key with dots now goes in brackets, as in
  `providers.zai_coding_plan.models["glm-5.3"].context_window_tokens`, and
  `set` refuses, saving nothing, a path whose value would not land where
  it says. The settings editor sends the bracket form. (#674)

### Upgrade notes

- **`agents.defaults` limits no longer reach a model something
  describes.** A `context_window_tokens` or `max_tokens` under
  `agents.defaults` now serves only a model with no `providers.<p>.models`
  entry, no catalog row and no `model_capabilities` limits.
  - With `agents.defaults.provider` on `"auto"`, the default, earlier
    releases read neither the default model's entry nor the catalog, so
    the chat ran with those values: 65,536 and 8,192 unless you changed
    them. It now runs with the model's own limits, from its entry or else
    its real limits: 200,000 and 64,000 for claude-opus-4-5, 1,000,000 and
    131,072 for glm-5.3. Its prompts can grow far larger, and cost more,
    before compaction starts: at 150,000 tokens on claude-opus-4-5 and, with
    the new cap, at 256,000 on glm-5.3. The entry's `temperature` and other
    settings now apply to it too.
  - With a named provider, earlier releases copied a value you set there
    into the default model's entry, when it had none, as the config loaded.
  - To cap a catalog model, for cost, set the cap on the model's entry or
    on the preset that runs it. `durin doctor` warns about an
    `agents.defaults` cap, other than the default, that the default model
    does not run with, and prints the command that moves it, such as
    `durin config set 'providers.zai_coding_plan.models["glm-5.3"].context_window_tokens' 128000`,
    and the one that drops it. (#674)
- **Entries earlier releases saved stay as they are.** Those releases also
  filled in a missing `providers.<p>.models` entry as the config loaded,
  from `agents.defaults` for the default model and from each named preset
  for its model, when they named a provider, and the next save wrote it to
  the file. Such an entry still applies. Its window and output cap apply to
  every run on that model that sets none of its own; a value above the
  model's real limit is capped at run time, with a warning in the log. Its
  `temperature` and `reasoning_effort` apply to the runs that read the
  entry, such as the default model's, ahead of `agents.defaults`, so a
  later edit of `agents.defaults` does not reach that model. The "model
  limits" check of `durin doctor` lists each window and output cap that
  differs from the model's real limit; for the rest, read
  `durin config show providers` and unset what you did not choose with
  `null`. (#674)
- **Named presets without limits run with the model's own.** A named
  preset that sets no window or output cap now runs with its model's real
  limits: on glm-5.3, 1,000,000 and 131,072 instead of 65,536 and 8,192.
  Its prompts can grow far larger, and cost more, before pruning and
  compaction start; to keep a lower limit, set one on the preset. Earlier
  releases dropped a preset limit equal to the old default (8,192 or
  65,536) when they saved the config, so set such a cap again if you rely
  on it. A model set by name for memory, the dream, the skill judge or
  automations likewise runs with its own limits, not the default model's.
  (#674)
- **Limits below 1 read as unset.** A `max_tokens` or
  `context_window_tokens` below 1 in the config file is dropped with a
  warning in the log and reads as unset. `durin config set` and the API
  refuse 0; unset a limit with `null`. (#674)
- **Keys with dots go in brackets.** In `durin config` and
  `POST /api/v1/config` paths, a key that contains dots, such as the model
  name `glm-5.3`, goes in brackets, quoted or not: `models["glm-5.3"]`,
  `models['glm-5.3']` or `models[glm-5.3]`. The unbracketed form used to
  write somewhere else and report success; it is now refused and changes
  nothing. (#674)
- **Workflow nodes write relative paths into the run's working folder.**
  - A node's relative writes and edits now resolve in its working folder
    instead of the workspace root. Working folders are pruned: a run's once
    `workflow.keep_runs` newer runs of any workflow have started, a
    `work_key` folder after 30 days without use. A prompt that writes a
    file meant to outlive the run should give it an absolute path. A path
    under one of durin's own folders, such as `memory/`, still resolves
    from the workspace root.
  - A read falls back to the workspace root only for a path into a folder
    there, such as a repository checked out at the root, and never for a
    file lying at the root itself. Edits and writes never fall back: a
    prompt that edits a repository kept at the root, or reads a file at the
    root, needs absolute paths.
  - `execute_code` in a node now runs in the working folder; `exec` still
    starts at the workspace root. (#675)
- **A binary gate's text fallback reads every verdict line.** When neither
  the node's `route` call nor the forced one gives a label, a text with
  both a PASS line and a FAIL line now reads as FAIL. (#675)
- **Chats on large windows compact sooner.** On a model whose window is
  above about 341K tokens, the chat now compacts by 256,000 tokens, where
  the ratio alone let it reach 0.5 of the window (0.75 below 512K). A
  preset opts out only with its own `preemptive_compact_max_tokens`: `0`
  for no cap, while `null` inherits the 256,000. To keep ratio-only
  compaction everywhere, set `agents.defaults.preemptive_compact_max_tokens`
  to `null`. In the config file, a cap under 64,000 is raised to 64,000 as
  it loads, a number written as a string is read as that number, and a
  value that is no finite number is dropped, each with a warning in the
  log; `durin config set` and the settings editor refuse a value under
  64,000. (#676)
- **Editing the selected preset applies on the next turn.** A running
  gateway reads the preset `agents.defaults.model_preset` selects on every
  turn, so switching to another preset, or editing the selected one,
  applies from the next turn; a switch to a preset on the same model used
  to wait for a restart. A preset picked with `/model` or the model picker
  is replaced from the next turn when the configuration's selection
  changes, an edit of the selected preset's own settings included; new
  limits from the refreshed model catalog are not such a change. (#676)
- **`durin uninstall` removes everything in the durin home.** Besides the
  config, the workspace and the caches, it now removes the split config
  (`config.json.d/`), the credentials (`secrets.json`, `api_tokens.json`,
  `oauth/`), the config backups and every other entry in the durin home.
  `--keep-config` keeps the config with its backups and credentials, and
  `--keep-cache` also keeps `~/.durin/models/`. It removes nothing, and
  says why, when the durin home is your home folder, `/`, a folder above
  your home, or a folder without durin's markers (`config.json.d/`). With
  `DURIN_HOME` set it never touches `~/.cache/durin`, which belongs to the
  default install. (#676)

### Model limits

- **One resolution for every run.** The chat, a named preset, a
  `/model provider model` or cron pick, a workflow node, a subagent, an aux
  or judge model and a fallback all resolve their window and output cap
  the same way: a value set on the preset (or inline fallback) wins, and an
  unset one comes from the model's `providers.<p>.models` entry, then its
  real limits, then `agents.defaults`. `max_tokens` and
  `context_window_tokens` on a preset are optional. Limits are resolved
  where a preset becomes a run and never written back, so an unset limit
  stays unset on disk and follows later edits of the model's entry, even
  for a `/model` pick the loop has cached. (#674)
- **A model's real limits** are its `model_capabilities`
  `max_input_tokens` / `max_output_tokens` when you declared them (a
  `provider/model` key before the bare name), else its catalog row. A
  catalog output limit is also held to the model's documented cap
  (OpenRouter lists 943,717 output tokens for glm-5.3, documented at
  131,072) and to the model's window, and a resolved `max_tokens` is never
  above the resolved window. (#674)
- **Above is capped, below is kept.** A configured value above the real
  limit is capped to it at run time, with one warning per process for each
  distinct value. A value below it is kept: a smaller window or output cap
  is a legitimate cost cap. (#674)
- **Limits are read under the provider the requests go to.** `"auto"` is
  resolved from the model name, and alias spellings (`zai-coding-plan`) are
  normalized, before the entry and the catalog are read; both used to find
  neither an entry nor a catalog row, so a default model on `"auto"` ran
  with the `agents.defaults` values and ignored its entry, sampling
  settings included. `/model` and cron picks of a model the catalog does
  not know used a hard-coded 65,536 / 8,192; they now take
  `model_capabilities`, then `agents.defaults`. (#674)
- **Fallbacks size themselves.** An inline fallback resolves its own
  model's limits instead of taking the primary's. The run's window is
  still the smallest of the primary's and every fallback's, but only a
  known window lowers it: a fallback nothing describes, such as a local
  model, does not cut a 1,000,000-token chat to 65,536. A failover sends
  the fallback's own output cap, or the caller's when the caller asked for
  less; it used to send the fallback's cap whatever the caller asked for.
  (#674)
- **Local providers are never asked for limits.** The window and output
  limit of a model on ollama, vLLM, LM Studio or another local provider
  come from the static catalog index (the vendored rows plus the refresh
  cache), never from its server, whose live model list has ids only. The
  gateway resolves every preset and fallback at the start of each message,
  and that lookup never waits on a server that does not answer. (#674)
- **Loading a config writes nothing into model entries.** An entry holds
  only what someone set, so a preset's `temperature` or limits apply to
  that preset's runs alone. (#674)
- **`durin status` shows the window the chat runs with,** capped by the
  fallbacks, and names the fallback that caps it (`window_capped_by` in
  `--json`). It used to print `agents.defaults.context_window_tokens`:
  65,536 for a glm-5.3 chat that ran with 1,000,000. (#674)
- **`durin doctor` checks model limits.** Its new "model limits" check
  compares every configured window and output cap (model entries, named
  presets, inline fallbacks) with the model's real limits.
  - A value above warns, and the fix prints the
    `durin config set <path> null` that unsets it. A value below is listed
    without a warning.
  - An `agents.defaults` cap other than the schema default that the default
    model does not run with also warns; the fix prints the command that
    sets it on the model's entry and the one that drops it.
  - It names the fallback that caps the chat window and any fallback whose
    window is unknown. (#674)

### Compaction

- **An absolute cap.** The chat compacts at the smallest of the window of
  the model the turn runs on times `preemptive_compact_ratio` (raised to
  0.75 on windows under 512K, as before), `preemptive_compact_max_tokens`,
  and the most the turn may send. The cap is 256,000 by default and at
  least 64,000, since a cap under the prompt's fixed part (system prompt
  with `AGENTS.md`, tool schemas, summary) would compact on every turn;
  `null` or `0` under
  `agents.defaults` turns it off. A preset's own
  `preemptive_compact_max_tokens` overrides it: `null` inherits the default
  and `0` means no cap for that preset. The cap bounds what each turn
  starts from, not what one long turn of tool calls may reach, and applies
  to chat compaction only: workflow nodes and subagents trim their context
  to their model's window. (#676)
- **`context_block_limit` holds for compaction and replay.** When set, it
  is the whole input budget of the chat's runs and its subagents', but
  compaction and the history replayed into a turn ignored it: with a limit
  of 100,000 on a 1M-window model, a session grew past the limit and every
  later turn stopped before its first call. The trigger, the summarizing
  call's input and the replay now stay under it. (#676)
- **A turn on another model compacts by that model's limits.** A cron
  job's model, a persona's model and a preset passed to a direct call run
  on their own window, but compaction and history replay were sized by the
  chat's model: with a 1M-window chat model and a turn on a 45,000-token
  one, every turn failed once the session outgrew the smaller window. They
  now use the turn's model's window and output cap and its preset's ratio
  and cap, and `/status` and the CLI footer measure a persona's session
  against its model's trigger. (#676)
- **An overflow no longer locks a session.** When a turn overflowed its
  input budget, the retry's compaction could be skipped because the
  provider's last count had fit, so the retry overflowed too, and so did
  every later turn: on a 40,000-token window, a session stopped answering
  from its seventh turn. A compaction forced by an overflow now skips the
  checks meant for a rough estimate: the overflow is the runner's own
  measurement, newer than the provider's count. (#676)
- **A compaction that cannot make room is not repeated every turn.** When
  the part of the prompt compaction may not summarize (the system prompt
  with `AGENTS.md`, the tool schemas, the summary) fills the trigger or
  nearly does, every compaction freed almost nothing and the next turn
  compacted again: a 40,000-token `AGENTS.md` with a ratio of 0.05 on a 1M
  window compacted on 7 of 8 turns, and a 64,000-token window with a long
  `AGENTS.md` on 12 of 14. After a compaction that leaves less than a
  quarter of the usual room under the trigger, the session waits until the
  prompt has grown by the usual room, never past its ceiling, so its
  prompts run past the trigger for a while. It stops waiting once there is
  room again, after `/new` or `/compact`, and when a turn runs on a model
  with other limits. (#676)
- **Small windows keep answering.** On a small window, a long session's
  summary and decision log could leave no room for the turn's message, and
  every later turn failed after compactions that could not help. When the
  summary does not fit beside the message and the history, a prompt now
  carries it cut to a quarter of what the system prompt, the tool schemas
  and the message leave of the input budget, its oldest parts first and
  the paths of evicted blocks last. The message counts as at least a fixed
  allowance, so the cut stays the same from one ordinary message to the
  next and the provider's prompt cache keeps working. The decision log
  leaves out its oldest automatic entries first, then the oldest
  `note_decision` ones, when the message would not fit with all of it;
  both stay whole on disk. A turn whose system prompt, tool schemas and
  message alone are over the budget fails at once, naming the largest
  parts (`AGENTS.md`, the tool definitions, the message). (#676)
- **Long spans are summarized whole.** A span larger than the summarizing
  model's input budget (a compaction round, the decision-log and learnings
  extraction, `/compact`, the summary `/new` records, the nightly pass) is
  cut at message boundaries into pieces that fit, each summarized in its
  own call; its tail used to be cut off. Only a single message larger than
  the budget is still truncated. Summaries leave out the notices of failed
  turns and keep the user's messages. (#676)
- **A preset without its own ratio uses the default again.** Switching
  from a preset with its own `preemptive_compact_ratio` to one without kept
  the first preset's ratio. (#676)
- **Compaction settings apply without a restart.** A running gateway
  applies an edit of `agents.defaults.preemptive_compact_ratio` or
  `preemptive_compact_max_tokens`, and of the selected preset's own, from
  the next turn. (#676)

### Configuration

- **Brackets for keys with dots.** `durin config set`, `get`, `show` and
  `schema`, and the API's `POST /api/v1/config`, accept a key with dots in
  brackets: `providers.zai_coding_plan.models["glm-5.3"].context_window_tokens`.
  Map keys (model, preset and header names) are kept as typed; field names
  stay case-tolerant, in brackets or not. The commands' help shows the
  bracket form. (#674)
- **`set` checks where the value landed.** It reads the value back from
  the validated config, and when it did not land where the path says (a
  misspelled field, a dotted name without brackets), it refuses and saves
  nothing: the CLI exits 1 and the API answers with a validation error.
  The refusal names a block the config file never keeps (`openai_codex` and
  `github_copilot`, which `durin oauth login` manages), or else shows the
  bracket form, as `get` and `show` now do for a key they cannot find.
  (#674)
- **List items.** `set` writes into an item the list already has
  (`agents.defaults.fallback_models.1.max_tokens`, or `[1]`), and refuses
  any other index and a path through a plain value. (#674)
- **Limits are at least 1** on presets, model entries, inline fallbacks and
  `agents.defaults`. `durin config set` and the API drop a stored value
  below 1 the same way before they edit the file. (#674)
- **Bracketed spellings trigger the API's follow-ups.**
  `POST /api/v1/config` decides whether to reload the concurrency caps or
  restart a channel from the path's keys, so a bracketed spelling of such
  a key triggers them too. (#674)

### Workflows

- **A valid `route` call ends the node's turn.**
  - The routing instruction is built from the node's own labels; a `cases`
    node used to be told to end with PASS/FAIL, like a binary gate. It
    tells the node to finish its answer, put the verdict alone on the
    text's last line and call `route` in that same reply. A binary gate is
    also told that for a FAIL its text is what the next step works from.
  - Once that round of tool calls finishes, no request follows. The node's
    output is the text sent with the call (a FAIL's feedback, the questions
    of a `__needs_input__` route), else the latest text of the turn, else
    the call's `reason`. A call with none of these does not end the turn:
    its reply asks the model to write its assessment, and the recorded
    verdict stands. An invalid label keeps the turn going.
  - A turn that ends without a valid call still gets one forced `route`
    call. (#675)
- **The text fallback reads verdict lines.** Used only when neither call
  gave a label, it passes a binary gate only when every line that states a
  verdict says PASS. A verdict line is the uppercase word, optionally after
  markdown and a `Verdict:` / `Overall:` style label: FAIL (or FAILED)
  followed by anything, or PASS alone, set off by punctuation or emphasis,
  or "PASS with ... caveats". Code blocks, list items, quotes and table
  rows are not read, so a checklist's `- PASS: tone`, or test output in a
  code block, decides nothing; test output pasted as plain text
  (`--- FAIL: TestFoo`) still counts. With no verdict line, the first line
  is read as before, so prompts that put the verdict first still route.
  (#675)
- **A terminal gate keeps what it wrote.** When a gate ends the run, only a
  line that is nothing but the verdict is removed from the run's output
  (the last non-empty line, else the first), and only when it agrees with
  the verdict the engine routed on. Checklist bullets, quoted code and a
  closing verdict that contradicts the `route` call stay. (#675)
- **Forced calls are sent like the loop's next request.** The forced
  `route`, re-entry assessment and `deliver` calls keep what the work loop
  pruned, byte for byte, fit under the run's input budget, and ask for the
  model's output cap clamped to the room the prompt leaves in the window.
  On one run, the forced `route` call carried 57,507 prompt tokens against
  the node's input budget of 56,320 and asked for the model's full output
  cap. A node's re-entry and synthesis runs continue the loop's pruning,
  so their first request shares its cached prefix instead of paying for a
  new cache write. (#675)
- **Paths in a node.**
  - `read_file`, `write_file`, `edit_file`, `list_dir`, `grep` and the
    other file tools, `repo_overview`, `interpret_image`,
    `interpret_audio`, `convert_to_markdown` and `memory_ingest` resolve a
    relative path in the node's working folder. A path under a durin folder
    (`workflows/`, `memory/`, `skills/`, …) still resolves from the
    workspace root, and an absolute path is used as given.
  - A read the working folder cannot serve falls back to the workspace root
    when the path leads into a folder there. It never does for a file at
    the root itself, so a stray file another run left there is not read in
    place of this run's, nor for a write or a `..` path.
  - `deliver_file` resolves a path the same way, so it names the file
    `write_file` wrote, and refuses one in a durin folder as outside the
    working folder.
  - The node's prompt names the workspace root and says how relative paths
    resolve; a node with `exec` is also told that shell commands start at
    the root. (#675)
- **Schema rejections quote the start of the value.** A rejection from
  `deliver`, `deliver_file` or the forced delivery keeps the failing
  field's path and the reason, and quotes a failing string by its first 200
  characters followed by the count of characters left out; any other long
  value is cut to about the same length. A drafted note whose body lacked a
  required `?` used to come back from `deliver_file` as an 8,053-character
  reply that repeated the note. (#675)
- **A node runs with its own model's limits.** A node on a preset that sets
  no window or output cap gets its model's own, where it used to get
  65,536 / 8,192. A node that names a plain model asks for that model's own
  output cap, not the default client's, which a model that accepts less
  would reject. It shares the default client only when its generation
  settings match, and when its own client cannot be built it runs on the
  default client instead of falling back to the default model. (#674)
- **The built-in `workflows` skill follows.** It describes the `route` call
  and where a node's paths resolve, and its pattern example no longer tells
  a gate to put PASS on its first line. (#675)

### Web dashboard

- **The model editors show the window a run gets.** The default model's
  and the aux models' capability lines show the window runs on that model
  get, a lower per-model setting included, instead of the model's own
  limit. `GET /api/v1/model/capabilities` returns it as
  `context_window_tokens`, next to `max_input_tokens`, the model's own; the
  OpenAPI contract is regenerated. (#674)
- **"All settings" edits numbers by the config schema.**
  - An unset window or output cap can be edited, with a translated "unset"
    placeholder.
  - Clearing a field that may be unset saves `null`; it used to save 0,
    since `Number("")` is 0.
  - A value the field does not accept cannot be saved: empty where `null`
    is not allowed, not a whole number for an integer, or below the
    minimum.
  - The editor reads the schema from `json_schema`, the key the server
    sends, and brackets a key with dots in the paths it sends. (#674)

### Telemetry

- **`provider.call` records the limits.** Each row carries `max_tokens`,
  the output cap the request asked for. A call an agent run makes also
  carries the run's `context_window_tokens` and `input_budget_tokens`, and
  so do a workflow node's verdict, delivery and re-entry calls; a model
  that a tool calls during the run is not tagged with the run's limits.
  When a fallback answered, the row names the fallback's provider and
  model and the cap it was sent. (#674)
- **Compaction events name the bound that set their trigger.**
  `compaction.preemptive_trigger`, `compaction.deferred` and
  `compaction.completed` carry `trigger_bound` (`ratio`, `floor`, `cap`,
  `ceiling` or `block_limit`) and `cap_tokens`, the cap in force (`null`
  when none), read together with the trigger. `compaction.deferred` has a
  new reason, `fixed_prompt`, for a session waiting after a compaction that
  could not get under its trigger. (#676)

### Fixes

- **Model and preset names keep their case in config paths.**
  `durin config` turned every key of a path to snake_case, so a model named
  `MiniMax-M2` was written as `mini_max-_m2`. (#674)
- **A chat reads a folder at the workspace root by its relative path.** In
  a chat, a relative path resolves in the session's work area; a read of a
  path the area lacks, into a folder at the workspace root (a repository
  kept there), now reads the root's. A file at the root itself and a write
  never fall back. (#675)
- **`grep` prints paths that read back.** Each path it prints leads
  `read_file` to the file it found; in a chat, a workspace file outside a
  managed area was printed with a path that resolved inside the session's
  work area. `repo_overview` names its folder the same way. (#675)
- **The TUI and the SDK cap the window by the fallbacks.**
  `AgentLoop.from_config` now sizes the chat's window by the fallbacks'
  windows as the gateway does; it used the model's own. (#674)
- **An effort variant keeps every setting of its preset.** `/effort` and
  the TUI's effort picker dropped the preset's `request_timeout_s`,
  `top_p`, `top_k` and `repeat_penalty`. (#676)
- **A run's history trim leaves room for the rest of the request.** The
  runner's last-resort trim of old history counted only the system prompt
  next to it, so a prompt over its budget stayed over it once the tool
  schemas were added: with compaction unable to shrink a session, an
  82,586-token prompt against a 60,000-token budget failed. The trim now
  counts everything the request sends, the line between messages
  included, and drops only history before the run's own request. The
  precheck and the output cap also count the task-state block a request
  appends, once; a request on a 60,000-token window asked for 62,214. A
  reply to a trimmed request, or from the finalization retry, is no longer
  the baseline of the next estimate, which then came in low and sent the
  full history. (#676)
- **A message queued behind a failed first call is saved.** When a turn's
  first model call failed while a message waited in its queue, the message
  reached the model merged into the prompt's last entry but never reached
  the session. It is now saved as its own message, after the failed call's
  placeholder. (#676)
- **A subagent or workflow result is saved once.** A result that the
  prompt merged into the session's last message was not saved at all, and
  a subagent result also saved an assistant entry holding only runtime
  metadata. (#676)
- **A result on a persona's session runs as the persona.** A subagent or
  workflow result landing on a persona's session, or on a cron run with
  its own model or persona, ran on the default model and SOUL, and its
  compaction check measured that model's prompt; it now runs on the
  model and SOUL the session's own turns use. (#676)
- **The webui shows the persona a thread's turns use.** It ignored
  channel and per-chat personas and a cron run's persona. (#676)
- **`/status` counts the whole system prompt.** Its prompt composition
  left out the SOUL and the rest of the stable part of the system prompt.
  (#676)
- **`durin doctor` says when it installs.** Its embedding-model check
  reached a catalog read that installed the `[memory]` extra (about
  400 MB) silently, while the row still read "not installed". When vector
  memory is on and the extra is missing, doctor now installs it as its own
  step, as `install.auto_install_extras` allows, and the row says what
  happened: installed (restart the gateway), the failure with the manual
  command, or, with the setting off, not installed with the fix. It
  installs nothing while the config does not load, since the defaults it
  then runs on could turn installs on against your setting. The onboarding
  wizard's probe no longer installs anything; turning a feature on still
  installs its extra, as before. Doctor's cache-size hint names the cache
  folders instead of suggesting an uninstall, and checking the gateway
  daemon's status creates no folders. (#676, #677)
- **Workflow run records are written whole.** Run manifests, the improve
  pass's cursor, the pending-validation record and a run folder's
  provenance were rewritten in place, so a reader could catch a
  half-written file: the next writer then dropped the fields it carries
  forward, and pruning could briefly miss a live run. They are replaced
  atomically now. (#677)
- **Docs.** The configuration guide has a "Model limits" section, covers
  keys with dots and list items, says how the compaction settings fit
  together and what happens when the config does not load; the install
  guide describes what uninstall removes and keeps; the providers and
  workflows guides follow. (#674, #675, #676)

### Performance

- **Skill frontmatter is parsed once until the file changes.** Every
  system-prompt build re-parsed every skill's frontmatter. A process-wide
  cache keyed by each file's modification time and size now serves it;
  durin's own skill writes refresh their entry, and a file changed less
  than 2 seconds before it was read is parsed again until it ages, so a
  same-size edit from another process is still seen. (#677)

### Development

- **The test suite runs in four processes.** CI runs `pytest -n 4` on its
  one runner (pytest-xdist joins `[dev]`) and installs `[memory]`; a CI
  run takes about 4 minutes instead of 18–21. No test reaches the network,
  runs the extras installer or loads a real embedding model: guards fail
  the test that tries, naming it. Each test gets its own `HOME` and an
  empty secret store. `pytest -m real_model` runs the opt-in tests that
  embed with the real model. (#678)
- **An invariant harness guards the turn pipeline.** Seeded multi-turn
  runs on the real loop check, after every turn, that each delivered reply
  is saved once, no user message is lost from or summarized twice into the
  summaries, no request exceeds its budget, the prompt prefix stays stable
  and compaction stays sane; `DURIN_INVARIANT_SEEDS=500` runs the extended
  set. The Discord tests each hold the bot-token lock in a folder of their
  own, so concurrent runs no longer fail each other. (#676)

### Dependencies

- litellm 1.89.7, pypdf 6.19.0, sentence-transformers 5.6.0, PyJWT 2.15.0
  and urllib3 2.8.0 in the lockfile. (#679, #680, #681, #682, #683)
- pytest-xdist in the `[dev]` extra. (#678)

## 0.11.4 — 2026-09-30

### Highlights

- **Restarts are quicker, and a stop ends cleanly.**
  - At boot the gateway loads only the channels you enabled, and MCP servers
    connect at the same time, so startup waits for the slowest server instead
    of each one in turn. The first memory health scan waits a minute, out of
    the way of channel startup, and `gateway.log` says how long each startup
    phase took.
  - At a stop, channels stop together, and Slack waits at most 1 second for
    its Socket Mode close, which used to hold the stop for about 5 seconds.
    Open event streams and waiting `/v1/chat/completions` requests are ended
    instead of cut off. In a local test, a stop with one of them open went
    from 3.1-3.6 seconds, with tracebacks in the log, to 0.3-0.4 seconds with
    none. (#668, #671)
- **The dream acts on what its investigating judge proposes.** On one
  install, 28 "related" proposals from that judge, at 55-82% confidence,
  waited on the Pending page in September and were then applied by hand,
  unchanged. What it proposes short of a merge (a relation between the pages,
  who keeps an alias, a clearer key) is now applied at any confidence, and its
  merges apply from 60% instead of 80%. `durin memory revert` undoes any of
  them. (#660)
- **The gateway keeps answering while heavy work runs.**
  - Reading the memory folder, as git, the dream or a health scan do, no
    longer floods the file watcher. On one install, a script running git
    against `memory/` took the gateway from 0.7 GB to 5.4 GB of memory. Reads
    no longer reach the watcher at all.
  - Searches no longer wait for the alias index to be rebuilt after a dream.
    They keep the previous index until the new one is ready. Five searches at
    once used to wait 8-11 seconds each.
  - A voice note is decoded off the event loop; a 2-minute note used to stall
    every conversation for 2.4 seconds. Nightly dreams and workflow runs get
    threads of their own instead of holding the shared pool that every short
    blocking step uses. (#662, #664, #670)
- **The dream's skill review makes progress however many skills changed.**
  After 0.11.2 changed the curation rules, one install had 113 skills to
  review again, and the same 50 came back each dream: they were judged in one
  call whose answer came back unusable. Skills are now reviewed in small
  batches, each saved on its own, and a failing batch is split and retried. A
  dream still reviews at most 50 skills and carries the rest over to the
  next. When the model itself keeps failing, the pass stops after a few
  calls. (#663)
- **Workflow nodes hand over the file they drafted.** A node with an output
  schema can deliver a JSON file from its working folder with `deliver_file`,
  instead of retyping the whole payload. A rejection names the failing field,
  so the node fixes the file in place and calls again. On one install,
  retyping a 21 KB diagnosis took about 20,000 completion tokens and 3
  minutes. (#666)

### Upgrade notes

- **Seven channels are removed:** Microsoft Teams, Matrix, Feishu, DingTalk,
  QQ, WeCom and WeChat (Weixin). A config section still enabled for one of
  them is not started, and the gateway logs a warning naming it
  (`channels.feishu is enabled, but durin has no channel named 'feishu' …`).
  Remove the section to clear the warning. The same warning covers an enabled
  plugin channel whose package is not installed. A disabled section for one
  of them gets no warning and is never pruned from `config.json`; remove it
  by hand. `durin channels login weixin` is gone with the channel. (#661)
- **The removed channels' files stay on disk.** Nothing deletes what they
  stored under `~/.durin/`: `weixin/` (WeChat's login state), `matrix-store/`,
  `dedup/feishu.json` and `dedup/matrix.json`, and the `media/` folders named
  after them. Teams kept its conversations in the workspace, under
  `state/msteams_conversations*`. Delete them, and any secrets you stored for
  these channels (`durin secret list`, `durin secret rm`), when you no longer
  need them. (#661)
- **The `matrix` extra is gone, and so is `lark-oapi`.** Drop `matrix` from
  your install command. Feishu's SDK, `lark-oapi`, was a base dependency that
  every install downloaded; durin no longer depends on it. (#661)
- **Each MCP server has its own stderr file.** A stdio server writes to
  `~/.durin/logs/mcp-stderr-<server>.log`, and each spawn starts with a line
  giving the time, the server name and the gateway's PID. When a server's
  process fails to start, the cause is there. A server refused before it
  spawns, by the malware check or `spawn_egress_policy`, has its reason in the
  gateway log instead. The shared `mcp-stderr.log` is no longer written; an
  old one is left in place for you to delete. (#668)
- **The investigating judge merges from 60.** The default of
  `memory.dream.auto_absorb.tier2_confidence_threshold` is now 60 (was 80); a
  value you set yourself is kept. Its other proposals apply whatever their
  confidence while `auto_resolve` is on; set `auto_resolve` to `false` to
  decide those yourself. `auto_resolve` does not hold back merges: raise
  `tier2_confidence_threshold` to send more of them to the Pending page.
  (#660)
- **Telemetry files follow each event's day.** A process that runs past
  midnight writes each day's events to that day's file
  (`<session>_<date>.jsonl`), not to the file of the day it started, so old
  days now age out under retention. The 10,000-event cap per file starts
  again each day: a gateway that hit it no longer stays silent every day
  after. (#667)
- **Most workflow runs execute 8 at a time.** API launches and resumes,
  background `run_workflow` calls, a chat's included, and automations fired
  by anything but their schedule share that bound. Further runs wait and
  start in launch order as others finish, and the gateway log notes each
  wait. A new run has no record until it starts, so while it waits neither
  the `tasks` tool nor the workflow's runs show it; that log line is its
  only trace. A run a chat is waiting on and a scheduled automation always
  start at once. (#670)
- **A stop ends open streams and `/v1` requests.** An event stream
  (`GET /api/v1/sessions/{key}/events`, or a streaming send) ends when the
  gateway stops or restarts; reattach and catch up from the history. A
  `/v1/chat/completions` request running or queued at a stop answers `409
  turn_stopped`, or its stream ends with that error frame. A non-streaming
  one used to get a 500. (#671)

### Memory and the dream

- **Only real changes reach the file watcher.**
  - It is told of files created, edited, moved or deleted, and of folders
    created, moved or deleted, never of reads. It never watches
    `memory/.git`, `archive/` or `pending/`.
  - A burst of writes to one file is one re-index. A backlog past 10,000
    files becomes one rescan of what the index is behind on.
  - A folder deleted and created again, or moved, stays watched, and a moved
    folder's old paths leave the index. (#662)
- **The embedding model stays in the embed server.** With `isolation:
  service`, the gateway no longer loads fastembed or onnxruntime for the
  watcher, memory search or anything else (about 70 MB of peak memory). The
  watcher's vector backfill starts once the agent loop is serving, and it
  waits up to 2 minutes for the embed server instead of starting a local
  worker with a second copy of the model. With no server by then (a TUI-only
  setup, or a server that never came up), it embeds with a local copy.
  (#662)
- **The alias index rebuilds in the background.** The gateway builds it on a
  thread of its own at startup and after each dream, and swaps it in when it
  is ready. Entity writes made meanwhile are kept. (#664)
- **Search work leaves the event loop.** After the search pipeline,
  `memory_search` reads pages, applies its caps and renders its answer in the
  same worker thread, so other conversations no longer wait on it. On 0.11.2
  that step once took 14 seconds on the event loop. (#664)
- **An investigated pair with nothing to change is settled.** A "different"
  or "related" from the investigating judge that proposes no change settles
  the pair instead of sending it to you. (#660)

### Skills

- **The skill review runs in batches.** The daily curation and the
  manual-skill suggestions judge at most 8 skills, and 12,000 characters of
  skill text, per call. Each batch's result is applied and recorded on its
  own. (#663)
- **Only a finished answer is applied.** An answer cut at the output limit,
  filtered or refused is not parsed, so a half-written edit never reaches a
  skill. A refused batch is split in halves, down to one skill. After 3
  single-skill failures in a row the pass ends, and the skills it did not
  reach wait for the next pass without penalty. (#663)
- **A skill that keeps failing is set aside.** After 3 passes in a row in
  which its own review failed, it is not reviewed until its text or the
  curation rules change, or 7 days pass. These failures are kept in
  `skills/.curation_failures.json`. (#663)
- **The time cap covers the skill review.** `memory.dream.max_seconds_per_run`
  now also bounds the curation and suggestion passes. (#663)
- **The Dream feed shows what was not recovered.** A refused review call no
  longer shows as "Dream output unparseable during curation". A pass that
  left skills unreviewed shows one warning line instead. (#663)

### Workflows

- **`deliver_file`.** A node with the file tools (`tools: "default"`), a
  working folder and an output schema can deliver a JSON object from a file
  in its working folder. It gets the same schema check as `deliver`, and the
  last valid delivery from either tool wins. Paths outside the working folder
  are refused. The built-in `workflows` skill tells authors to end a
  draft-first prompt with it. (#666)
- **The node is told who writes the output file.** Both delivery replies say
  that the engine writes the node's `output_file` when the step ends, so the
  node does not write it by hand. (#666)
- **A check's "no" that goes forward is not framed as a failed review.**
  - A FAIL that sends the work back to be redone still reaches that step as
    "Reviewer feedback". A FAIL that goes forward to a normal next step
    reaches it as neutral context, and a script check's note reads
    `[exit code N]` instead of `[script gate failed: exit code N]`.
  - A check whose FAIL step leads straight back to it (check, create, check
    again) still reads as a loop-back, so the creating step gets "Reviewer
    feedback" and `[script gate failed: exit code N]` even on its first run.
    Declare such a check as a `cases` route instead.
  - Workflow self-improvement proposes turning a check with a normal "no"
    into a `cases` route, for you to apply, and the `workflows` skill teaches
    the same rule. (#665)
- **The typical run time respects routes.** The "prior runs" estimate is left
  out for a workflow whose recent runs took different routes. A resumed run
  counts toward the routes but not the time, since only its last leg was
  timed. (#666)
- **A resume that cannot start leaves the run paused.** A resume rejected
  before it starts, or cancelled while it waits for a thread, puts the paused
  run back as it was, so you can answer it again. A cancel that lands
  meanwhile wins. For a run an automation started, the automation still ends
  its own run as failed, so the pause is no longer tied to it. A resume
  through the `run_workflow` tool claims nothing, so while it waits for a
  thread a cancel or a second resume can race it. (#670)

### Gateway

- **Startup.** Only enabled channels are imported, and a disabled plugin is
  not loaded; the rest load when the dashboard first lists channels, off the
  event loop. The Telegram SDK is still imported at every boot, by the
  Telegram routes the gateway always mounts. An enabled channel that fails
  to import is logged with its reason. Each startup phase logs
  `Startup: <phase> took Xs`, and the first memory health check runs 60
  seconds after the agent loop starts. (#671)
- **Stop.**
  - The gateway stops taking messages first. Messages that arrive during the
    stop are kept and answered after the restart, in order per conversation.
  - Channels stop at the same time, each within 15 seconds, and Slack waits at
    most 1 second for its Socket Mode close.
  - The web server finishes its own exit before the rest is cancelled,
    instead of being cut off mid-exit with tracebacks in the log. (#671)
- **The memory janitor trims by what is really in RAM.** On Linux, it trims
  once freed memory still in RAM has grown by half the live heap since the
  last trim, never for less than 64 MB. It used to wait for 512 MB freed:
  one gateway held 223-262 MB freed for about 27 hours without a trim. A voice
  engine that unloads is followed by an immediate trim. A trim logs at INFO
  only when it returned at least 64 MB. (#670)
- **Long jobs get their own threads.** Dream supervision and every workflow
  run no longer hold a thread of the shared pool that file reads, locks and
  other short blocking steps use. (#670)

### MCP

- **Servers connect at the same time,** each within its own 30 seconds. Their
  tools are registered in config order, so tool listings stay the same from
  one boot to the next. (#668)
- **A server that exits at spawn fails fast.** It is retried and reported as
  a failed connect, instead of timing out after 30 seconds. The gateway log
  and its MCP status still show only
  `unhandled errors in a TaskGroup (1 sub-exception)`; the cause is in the
  server's stderr file. (#668)
- **The malware check runs off the event loop.** A slow `api.osv.dev` no
  longer freezes other servers' connects or the agent loop. (#668)
- **The schema size is logged.** After each connect pass the gateway logs one
  line with the number of MCP tool definitions, their estimated tokens (the
  figure `tools.mcp_deferral.threshold_tokens` is compared with) and whether
  deferral is active. A change to `tools.mcp_deferral.enabled` or
  `threshold_tokens` takes effect after a gateway restart. (#668)
- **`mcp_manage` and `mcp_search` are never deferred.** They were counted as
  MCP tools, so turning deferral on would have hidden them behind
  `mcp_find_tools`. (#668)

### Telemetry

- **Automation matches are stamped when the run starts.**
  `automations.event_matched` with action `fired` is written as the run
  starts, not when it ends. A fire that raises before the run starts records
  the new action `failed`. (#667)
- **Search timings.** `memory.recall` gains `postprocess_duration_ms` and
  `total_duration_ms`; `duration_ms` is still the pipeline alone. An archive
  search reports all three, where its `duration_ms` used to be 0. (#664)
- **Dream parse failures carry more.** `memory.dream.parse_failure` gains
  `raw_len`, `raw_tail`, and, when known, `finish_reason` and the parser's
  `error`. `skill.curation_run` gains `failed` and `stalled`. A skill set
  aside emits `skill.curation_stalled`, and a pass that left something
  unrecovered emits `skill.curation_unrecovered`. The skill passes report
  their time cap as `memory.dream.max_seconds_reached`, with `kind`
  `curation` or `suggestions`. (#663)
- **Your decisions on flagged pairs are recorded.** Each one is a
  `memory.absorb.person_resolved` event, next to the judge's verdict,
  confidence and proposal, and whether you followed it. (#660)
- **Memory figures.** The `gateway.memory` event and
  `GET /api/v1/diagnostics/memory` gain `malloc_resident_mb` and
  `non_malloc_mb`. `gateway.memory.trimmed` gains `grown_mb` and `forced`.
  (#670)

### Fixes

- **`read_file` takes `path` and `paths` together.** They are read as one
  batch, `path` first with its own `offset`, `limit` and `pages`. An empty
  `path` next to `paths` no longer fails the call. (#667)
- **The forced delivery reads the tool that answered.** When a node's turn
  ends without a delivery and the provider answers the forced call with
  another tool, that tool's arguments are no longer checked as the payload.
  (#666)
- **Telemetry push.** Events emitted from several threads at once no longer
  send empty batches. (#664)
- **Spanish settings.** Five dream settings had their title and help
  swapped, and one showed its help as its title. Each text is back in its
  place. (#660)

### Dependencies

- PyJWT 2.14.0 in the lockfile. (#669)
- watchdog 4.0.2 or later. (#662)

## 0.11.3 — 2026-09-29

### Highlights

- **A new session starts in seconds, not half a minute.** A session's first
  prompt used to parse every memory page several times, and the whole
  gateway stalled while it did. On a workspace with a couple of thousand
  pages that took about 30 seconds per new session. Now a page is parsed
  again only when it changes, with a faster YAML parser, and that step takes
  well under a second. Scheduled runs rebuild the memory surface every time,
  and they stop paying about 15 seconds per build. (#657)
- **The dream's decisions wait in one place.** The Dream page shows what the
  dream did. Memory pairs and skill suggestions it leaves for you are decided
  on the Pending page. When some wait, a line on the Dream page counts them
  and opens Pending at them. (#655)
- **The duplicate judge stops throwing away good answers.** Judge models
  repeat a marker with nothing after it, misspell one, or drop an `=`. Those
  answers used to cost another full judge call, and sometimes sent the pair
  to you. They are read now. (#656)

### Upgrade notes

- **The Dream page has no Inbox tab.** Flagged memory pairs and skill
  suggestions are on the Pending page, alongside everything else waiting on
  you. Quarantined skill imports were already there too. (#655)
- **Attachments keep their names.** A file sent through the dashboard or the
  chat API is saved under a short unique prefix plus its own name
  (`3f9a1c2b7d4e_report.pdf`), not a random name, so the agent can tell your
  files apart. (#656)

### Memory and the dream

- **Parsed once per change.** The pinned block and the hot layer read each
  entity page's type, `always_on` flag and update time from a per-process
  index keyed by the page's text. Only pages that changed are parsed again,
  plus the dozen the hot layer shows in full. Frontmatter is parsed with
  libyaml when PyYAML has it, and the result is the same. (#657)
- **The judge reads the marker slips models make.**
  - A marker repeated with nothing after it keeps the value its first copy
    carried.
  - A marker name one letter off (`RESONING`), cut short (`REASON`) or
    fenced with one `=` too few still counts.
  - The judge never guesses: a repeat that says something else still
    decides, and a marker translated into another language gets the retry.
  - Over the week of failed replies recorded on two installs, 28 of 34 now
    parse. (#656)
- **Investigating-judge failures leave a trace.** A reply the investigating
  judge could not read is recorded as a `memory.dream.parse_failure` (stage
  `tier2_judge`) with its first characters. Before, a pair it sent to you
  kept no record of what the model wrote. (#656)

### Fixes

- **Speech extras need no restart.** The `stt` and `tts` engines load their
  package on first use. The gateway no longer logs "restart the gateway to
  activate it" after installing one, and the dashboard's install prompt no
  longer offers a restart. (#656)
- **The cron log says how a run started.** The "executing job" line ends
  with `on schedule` or `run by hand`, so a run-now from the dashboard is no
  longer mistaken for the scheduled run. (#656)
- **Slack recovery is logged.** After Socket Mode drops, the log says when
  the session came back and how long it was down. (#656)
- **Bundled scripts stay executable.** A skill script that starts with `#!`
  is saved executable when a skill is written, edited, imported, published
  or rewritten by the dream. (#654)
- **MCP catalog.** The vendored catalog floor is refreshed. (#653)
- **Docs.** The configuration guide's dream settings point to the Pending
  page, and the chat API guide says an attachment keeps its name.

## 0.11.2 — 2026-09-29

### Highlights

- **The agent keeps its evidence on long investigations.**
  - A large tool result is saved, redacted, and comes back as a pointer the
    agent can page with `read_file` or `grep`. It is no longer cut with
    nothing to read it back from.
  - Old results leave the context only in rare batches, once the prompt
    passes 80% of the input budget. What a batch removes stays removed, so
    nothing flickers in and out and the provider's cache keeps working.
  - The per-result cap follows the model's window.
  - Workflow nodes and subagents get the same treatment. (#646, #647)
- **Skills the dream got wrong stay fixed.**
  - A skill someone removed is not re-created. The dream refuses the name,
    and in a chat the agent needs your explicit word to bring it back.
  - Curation marks a report as applied only when its fix really landed. It
    can now fix a skill's bundled scripts, and it stops retrying what it
    cannot fix.
  - Running a skill's script counts as using the skill, and a script that
    keeps failing reaches curation as feedback. (#648)
- **Each model provider gets its reasoning the way it accepts it.**
  - Earlier reasoning goes back to the providers that expect it and stays
    off the ones that reject it.
  - Current Claude models get the request shape they accept.
  - A request a provider refuses is retried once in a shape it takes, and
    that refusal is remembered for the model. (#648)
- **No attachment goes unmentioned.** A file durin cannot read is named in
  the conversation with where it was saved. Audio follows your transcription
  setting on every path, including `off`, and a message too large to send
  keeps its draft. (#650)
- **Slack text arrives as typed.** Links, emails, dates and `&lt;`/`&gt;` are
  decoded, so an id pasted in Slack reaches the agent intact. (#647)

### Upgrade notes

- **Curation reviews every auto skill once.** Its rules changed, so over the
  next nights every auto skill goes through a curation review again,
  including its bundled scripts. Expect more memory-model usage on those
  nights.
- **Skills removed before this version count as retired.** They are read
  from the skills history the first time retirements are checked. To bring
  one back:
  - in a chat, ask for it explicitly;
  - to import one, approve the request.
- **Groq and Mistral no longer receive earlier reasoning.** Groq's
  non-reasoning models and Mistral's message schema reject it.
- **Claude with effort `none` now turns thinking off.** Claude models that
  think by default used to keep thinking.
- **The dashboard refuses legacy `.doc` and `.ppt` files.** durin cannot read
  them. Save them as `.docx`, `.pptx` or PDF.
- **Workflow scripts with `env: "inherit"` no longer see stored secrets.** A
  script that read a provider key from the gateway's environment must declare
  it in the node's `secrets`, with the secret granted the `exec` scope
  (`durin secret grant NAME --to exec`).
- **Renamed exception classes.** Code that imports durin's modules directly
  may need updating: `AutomationBusy`, `AutomationNotFound`, `NeedsOcrJob`,
  `OcrUnavailable`, `ScriptCancelled`, `WorkInterrupted` and
  `WorkflowNotFound` now end in `Error`.

### Context and tools

- **Tool results arrive whole, or as a pointer that works.**
  - Results are redacted, then saved when they exceed the cap, then cut.
    Structured results are saved as pageable text.
  - In a result that mixes an image with text, a long text block is saved on
    its own, instead of being cut at 100,000 characters.
  - The saved file, the exec footer and the pruning placeholder name the
    exact `read_file` or `grep` call that reads the content back.
  - A one-line JSON result is saved indented, and it is still valid JSON.
    (#646, #647, #650)
- **Paging.**
  - `read_file` pages every read, including batches, PDF and office text,
    under the cap, and pages a single long line with `char_offset`.
  - `grep` fits its output to the cap, gives the next offset, and says so
    when an offset is past the last match.
  - An office document over its page is saved whole and continues with
    `read_file`. (#646, #647)
- **Pruning.**
  - Old `read_file`, `exec`, `grep`, `web_*` and `list_dir` results are
    replaced by their saved-file pointer in one batch, once the prompt passes
    80% of the input budget. The newest results stay whole.
  - Each batch emits one `tool_results.pruned` event.
  - A run without a known window prunes nothing. (#646)
- **The per-result cap follows the window.** `max_tool_result_chars` is unset
  by default and resolves per run to 16,000, 32,000 or 64,000 characters by
  window size. It never exceeds 30% of the input budget, and an explicit
  value still wins. (#646, #647)
- **"Unchanged since last read" only answers while that read is still in
  view.** It no longer points at content that compaction or pruning took
  away. (#647)
- **`memory_drill` accepts the `#<chunk>` uris `memory_search` returns.**
  (#646)
- **Redaction covers nested values and dict keys.** (#646, #647)

### Attachments and audio

- **A file durin cannot read is named, not dropped.** A legacy `.doc`, a
  video or an archive reaches the agent as a line naming the file, where it
  was saved, and that durin cannot read it, so durin can tell you or convert
  it. (#650)
- **A message too large to send keeps its draft.** The dashboard checks a
  message's attachments against the server's size cap before sending. Over
  it, the composer says so and keeps your text and files, instead of the
  connection dropping and the draft being lost. (#650)
- **Audio with transcription `off`.**
  - A recorded or attached clip reaches the chat model as audio when the
    model accepts audio. Otherwise the model is told where it was saved, so
    it can use `interpret_audio`.
  - The dashboard sends the recording instead of marking it as failed, and
    offers audio even without a local engine installed.
  - A message queued during a turn gets the same handling, and the history
    labels the clip as audio. (#650)
- **Audio sent through the API is transcribed.** Audio attached to a message
  becomes its text, like a voice note on any channel. (#650)
- **Uploaded audio stays audio on every platform.** Each accepted audio type
  is saved with a fixed extension (`.weba` for a browser recording), and
  durin recognizes audio by its own list of extensions. On Linux a browser
  recording used to read as an unknown file, and `.wav`, `.m4a` and `.flac`
  were saved as `.bin`. (#650)

### Skills and the dream

- **Retired skills stay retired.** Removing a skill, a curation retire, or a
  fuse records the name and what replaces it. No path brings it back without
  you:
  - the dream's authoring refuses it;
  - the agent's `skill_write` and `skill_publish` need your explicit word;
  - an import of it asks you, and says why it was retired.

  A later report of the missing procedure becomes feedback on the
  replacement. (#648)
- **Curation acts on what really happened.**
  - A report is applied only when a change landed, or when the judge quotes
    the fix from the skill.
  - An edit that went to you for approval is settled by your decision, and
    is not proposed again while it waits.
  - A report nothing can fix stops costing a review every night and waits
    for you.
  - The judge sees a skill's bundled scripts and can fix one. (#648)
- **The skill extractor sees what worked.**
  - It reads each recent session's end.
  - It receives the corrections logged in a gap's own sessions.
  - It sees the skills that already exist, so it improves one instead of
    writing a duplicate. (#648)
- **Bundled scripts must parse.** The dream's writes and a draft publish
  refuse a script or config file that does not parse. (#648)
- **A regression reopens its report.** An issue that returns after being
  applied reopens its record with the new details. (#648)
- **Concurrent writes.** Skill reports, principles and retirements are
  written under the skills store's lock, so the gateway and the dream worker
  no longer overwrite each other. (#648)

### Providers

- **Anthropic.**
  - `redacted_thinking` blocks are sent back in order.
  - Current Claude models get no `temperature` and use adaptive thinking with
    an effort level.
  - A forced tool is sent as requested and falls back to `auto` for a model
    that refuses it.
  - On Anthropic's own API, a trimmed earlier result drops later thinking
    instead of failing the request. (#648)
- **DeepSeek.** Every model on DeepSeek's API, `deepseek-flash` included,
  gets the reasoning its tool history needs. (#648)
- **OpenAI-compatible endpoints.**
  - Tool results no longer carry a `name`, which strict endpoints reject;
    one that needs it gets it back.
  - An endpoint that rejects `reasoning_content` gets the history without
    it, and that model is not sent it again. (#648)
- **Model catalog.** The vendored model list and capabilities are refreshed.
  (#649)

### Fixes

- **Install without extras.** A plain `uv tool install durin-agent` can now
  start the gateway: its HTTP server (Starlette, uvicorn) is a base
  dependency. The `api` extra remains so existing install commands keep
  working. (#650)
- **Workflow retention and loops.** `workflow.keep_runs` and the
  `workflow.max_node_visits` ceiling now hold for every run: HTTP launches,
  the editor, automations and nested sub-workflows. A nested workflow could
  loop up to 1,000 visits before. (#650)
- **`/v1` follows the model you pick.** `/v1/models` and the `model` check
  follow the model the agent runs now, including a switch from the
  dashboard. A streamed reply asks reverse proxies not to buffer it. (#650)
- **Telegram and pairing.** `allow_from` accepts usernames with or without
  their `@`, and `/pairing` recognizes an owner written either way. The
  reply to an unknown sender tells them to send the code to you, instead of
  asking them to approve it themselves. (#650)
- **Workflow scripts never inherit stored secrets.** A script node with
  `env: "inherit"` gets the gateway's environment minus any variable holding
  a stored secret, such as a provider key durin loaded for its model. A
  stored secret reaches a script only when the node declares it. (#650)
- **Install hints.** A channel whose dependency is missing names a package
  that exists: `durin-agent[discord|matrix|slack]`, `PyJWT[crypto]` for Teams,
  `wecom-aibot-sdk` for WeCom. (#650)
- **`/hotkeys`.** It lists the terminal UI's shortcuts, its input box's
  included, and the legacy prompt's. (#650)
- **MCP catalog.**
  - The weekly build waits for the official registry's slow pages and
    retries its errors.
  - It restarts the GitHub registry walk when a page cursor is rejected.
  - The runtime index keeps only a complete listing. (#648, #650)
- **Embedding service.** The embedding service no longer loads a websocket
  stack it does not use. (#648)
- **Skills history.** The skills history no longer tracks its own lock file.
  (#648)
- **Settings help.** The descriptions of the exec allow/deny patterns,
  automation run retention, OAuth providers, the workflow visit cap and the
  unused channel-level transcription keys now match what they do. (#650)
- **Docs.** The guides and internals were checked against the code: they
  describe the split config layout (`config.json.d/`), the removed `local`
  extra is gone, missing settings are documented, and the workflow guide
  covers approval gates. (#650)

## 0.11.1 — 2026-09-27

### Highlights

- **Cancel a workflow run that is waiting on you.** A run paused for your
  answer or approval can now be cancelled from the Pending page or its run
  view. It is finalized as cancelled, keeps its history, and records who
  cancelled it. Before, a run paused on a question could only be ended by
  answering it, which runs the rest of the workflow. A run started by an
  automation is stopped from the automation instead, so both stay in sync.
  (#644)
- **Better memory deduplication decisions.** The judges that decide whether
  two memory pages are the same thing, related, or unrelated now type
  relations properly: "is a kind of", "is part of" and "uses" are no longer
  confused. They follow one rule for merging versus relating, and can read
  the source document a thin page was extracted from before deciding.
  (#642, #643)

### Upgrade notes

- **The dream re-judges its cached pairs.** The judge's prompt changed, so
  over the next nights the dream re-judges pairs it had already settled,
  strongest matches first. New clear duplicates are still handled early each
  night. On a large memory this takes several weeks of nightly budget and
  the matching model usage.

### Memory

- The investigating judge can read, bounded and read-only, the reference
  document an entity page was extracted from. When the evidence stays thin,
  it answers "unclear" instead of guessing. (#642)
- Both judges share one relation guide. It prefers the relation labels your
  memory already uses, and only merges two pages when everything on both
  belongs to one thing. An established product name is not merged into one of
  its sub-services. (#642, #643)
- The cheap judge's prompt is in English. (#643)

### Workflows

- `POST /api/v1/workflows/{name}/runs/{run_id}/cancel` ends a run that waits
  for input. A cancel and a resume that arrive together can no longer both
  act on the run. (#644)

## 0.11.0 — 2026-09-26

### Highlights

- **You approve privileged actions in the chat; the model never does.**
  Installing or editing a skill, installing a skill's dependencies, adding or
  changing an MCP server, and running a shell command that matches a deny
  rule now ask you and wait. In the web dashboard a card docked above the
  composer shows exactly what would run: the command or the diff, its working
  folder, the matched rule, the scan verdict and findings. It carries Approve
  and Reject. The terminal UI shows the same request with Approve and Reject
  rows. Slack, Telegram and the other text channels post it in the
  conversation's own thread; you answer `yes` or `no`. A refresh or a second
  tab brings the card back. The model can no longer approve anything itself:
  the `confirm` and `override` arguments are gone from its tools. (#638)
- **One place for everything that waits on you.** A new Pending page, with a
  count in the sidebar, lists:
  - approval requests;
  - skills waiting in import quarantine;
  - paused automation runs;
  - workflow runs that need input;
  - memory pairs the dream flagged;
  - skill suggestions.

  Each item is shown with its own card, and you settle it right there. When
  a request is decided after its chat stopped waiting, that chat gets a note
  saying what was approved and what happened. (#639)
- **Work that runs without you never waits for you.** Workflows, cron jobs,
  automations, `/v1` API turns and any turn that received input from an API
  token file skill and MCP changes as pending requests for you to decide.
  A shell command that needs approval is refused there instead. (#638)

### Upgrade notes

- **Old pending requests are legacy.** Requests staged by an earlier version
  are listed by `durin approvals` as legacy, and can only be discarded. Ask
  the agent again to get a request you can approve.
- **Long exec commands are refused.** The exec tool refuses a command longer
  than 20,000 characters and tells the agent to write long content with
  `write_file` and run the file.
- **Approve may answer 403 once.** A dashboard tab left open across the
  upgrade may get 403 on Approve until its session token refreshes, within
  five minutes. Reload the page to clear it at once.
- **Local setups without a setup secret.** The dashboard must be reached as
  `localhost`, `127.0.0.1` or `[::1]`. Under any other name, set
  `channels.websocket.token_issue_secret`.

### Approvals

- `durin approvals list | approve <id> | reject <id> | discard <id>` decides a
  request from the command line. Approve and Reject require an interactive
  terminal, so no agent can run them. A shell command can only be approved
  in the chat that asked for it. (#638)
- The configured skills judge may approve a `confirm` skill install, or an
  edit of an `auto` skill whose scan is `caution`. It never approves a
  `dangerous` one, dependencies, MCP changes or shell commands. (#638)
- A pending request expires after 14 days, and decided requests are kept 30
  days. An hourly sweep in the gateway enforces both. (#638, #639)
- Every request records who decided it: you in the chat, you in the
  dashboard, the operator on the command line, an API token's operator, or
  the judge. (#638, #639, #640)
- The agent's file tools can no longer write approval records, the skill
  import quarantine, or durin's own configuration, secrets, API tokens and
  pairing store. (#638)
- A message from an API token never answers an approval. A turn it started
  never asks in the chat. Only a signed-in dashboard session can decide over
  HTTP (`POST /api/v1/approvals/{id}/decision`). (#638, #639)
- Rejecting a skill install discards its quarantined copy. Installing or
  discarding it from the Skills page settles the request too. (#639, #640)

### Chat and channels

- **Slack threads.** A Slack channel thread is now its own conversation, and
  a button click joins the conversation a typed reply would. Each new
  top-level mention starts a new conversation. (#638)
- **Telegram and Feishu topics.** A tap in a Telegram forum topic stays in
  that topic. Background results and decision notes reply in the Telegram or
  Feishu topic they belong to. (#638, #639, #640)
- **Questions.** A question the agent waits on is posted in the conversation's
  thread, as a new message that notifies. On Slack it used to edit the
  "working on it" line. (#638)
- **When a wait ends.** A webui chat nobody is watching stops holding its turn
  after a short grace window. A program following the chat over the API
  keeps a question waiting, but not an approval. (#638, #639)
- **Results are not answers.** A subagent, workflow or automation result that
  arrives while the agent waits on you is never taken as your answer. (#638)
- **Freeing the queue.** A turn waiting on you gives its slot back, so open
  requests never block other chats. (#638)
- **Stop.** A `/stop` that lands at the same moment as your answer still
  stops the turn. (#638)
- **Legacy REPL.** The legacy REPL no longer waits mid-turn for an answer it
  cannot receive. (#638)

### Security

- **DNS rebinding.** Without a setup secret, `/webui/bootstrap` and an
  anonymous socket answer only a loopback `Host` and `Origin`. A web page
  open in your browser can no longer use DNS rebinding to sign in to your
  local durin. (#639, #640)
- **Deciding on the socket.** The chat socket accepts an approval decision
  only from a dashboard session. (#639)
- **One chat, one context.** Several tools kept the current chat in shared
  state, so a request could be asked in the wrong chat. They now keep it per
  turn. (#638)

### Gateway

- **Shutdown and restart.** Shutdown waits a bounded time for stopped turns.
  `/restart` runs a graceful shutdown and restarts anyway if it hangs. A stop
  signal during a restart turns it into a plain stop. (#638)
- **The inbound journal.** It is kept per process, so the gateway and a
  terminal UI on the same workspace no longer replay each other's messages.
  (#639)

### Workflows and automations

- **Per-run evidence.** A run that shares a `work_key` with earlier runs keeps
  its own evidence (`params.json` and the rest) instead of overwriting
  theirs. (#639)
- **Approval pauses.** The agent's `automations` and `run_workflow` tools
  refuse to resolve an approval pause; that decision is yours. (#638)
- **Help-channel notice.** The notice an automation posts in its help channel
  is now in English, not hard-coded Spanish. (#639)

### Web dashboard

- **Languages.** French, Indonesian, Japanese, Korean, Vietnamese and both
  Chinese locales now translate every screen; some fell back to English
  before. (#640)
- **Unsaved edits.** The Skills page asks inside the page before discarding
  unsaved edits. (#639)

## 0.10.13 — 2026-09-24

### Highlights

- **Chat with durin over its own HTTP API.** Any program with a `chat:write`
  token can now hold a real conversation through `/api/v1`: send a message
  (`POST /api/v1/sessions/{key}/messages`), watch the turn live as
  server-sent events — text, reasoning and tool calls — on
  `GET /api/v1/sessions/{key}/events`, catch up after a disconnect from the
  history, and stop it (`POST /api/v1/sessions/{key}/stop`). Send with
  `Accept: text/event-stream` to get the turn's events in the same response.
  These are the dashboard's own conversations: they appear in the sidebar,
  either side can continue them, and a message that came through the API is
  labelled so in the chat. A turn started from the API never carries a
  person's authority: privileged actions (installing an MCP server,
  importing or editing a skill, installing a skill's dependencies) are
  staged for a person to approve. (#633)
- **An OpenAI-compatible `/v1` turn is no longer lost or cut short.** A
  streaming turn that was busy — a long tool, a model reasoning — used to be
  killed after 120 s, and closing the connection cancelled the turn. Now a
  started turn keeps running when the client leaves and its answer is saved
  to the conversation; streams send a keepalive every 15 s so proxies don't
  drop them; one high ceiling, `gateway.api_turn_timeout` (default 3600 s,
  `0` disables), bounds any turn; and a `/v1` turn can be stopped through
  `POST /api/v1/sessions/api:<session_id>/stop`, which answers the waiting
  request with 409 `turn_stopped`. (#629, #634)

### API

- `gateway.api_request_timeout` (default 120 s) now only bounds how long a
  non-streaming `/v1` request waits; on overrun it answers 504 and the turn
  still completes and is saved.
- A `/v1` request still queued behind another turn on the same session is
  dropped if its client leaves before the turn starts.

### Chat

- Every turn ends with an outcome — completed, stopped or failed — and a
  turn nobody is watching is still recorded in the conversation. (#632)
- `/stop` and `/status` find the running turn when `unified_session` is on,
  and Esc in the terminal UI stops it too. (#632)
- A message sent just before the browser connection closed is no longer
  lost. (#632)

### Tools

- Stopping an `exec` command — its timeout, a cancelled turn, a gateway
  shutdown — now stops everything the command started. Its child processes
  used to keep running and the stop stalled for 5 s. (#630)
- A command refused by the exec deny/allow rules now names the rule and tells
  the agent to stop and ask you, instead of coaching it to reach the same
  effect another way. (#631)

### Agent

- A turn no longer aborts with a false "prompt overflow" from its second
  model call on: the tool definitions were counted twice, about 34K tokens
  with the default tool set. (#631)

### Workflows and skills

- Script nodes receive the task exactly as passed, not the text framed for
  agent nodes — a parameter parser could read values out of the workflow's
  description. (#631)
- Skill history shows real git commit ids; the old ids were not git ids and
  could collide in a large store. (#631)

### Docs

- New guide for the native chat API; the OpenAI-compatible API guide covers
  disconnects, the turn ceiling and stopping a turn.
- The docs, `durin gateway --port` and `durin config schema` now say that the
  dashboard and the APIs listen on `channels.websocket.port` (default 8765)
  and `gateway.port` only serves `/health`; the dashboard sign-in, the scope
  list and the token commands match the code. (#635)

## 0.10.12 — 2026-09-23

### Highlights

- **The dream resolves colliding entities instead of only merging or keeping
  them apart.** Most pairs the dream flagged were neither duplicates nor
  strangers — an edition and the game it belongs to, a specific rule and the
  general one, a page carrying an alias that belongs to the other, a key that
  says too little (`topic:5e`). Keeping them separate only wrote a tombstone:
  the contested alias stayed on both pages, lookups stayed ambiguous, and the
  next page with that alias raised the same collision again. The judges now
  return a `related` verdict and propose a resolution — which page survives a
  merge (the clearer key, no longer the alphabetically-first one), a clearer
  key or name, who owns a contested alias, and the typed edge between related
  pages. The dream applies a non-merge resolution on its own when the judge
  is at least 85 confident (`resolve_threshold`); merges keep their own
  thresholds. `unclear` never changes memory on its own, and nothing
  automatic ever merges a pair you kept separate.

### Memory

- New verdict `related` and an optional resolution from both judges; an
  unreadable proposal never fails the verdict. A confident investigated
  `different` is no longer flagged for review.
- `durin memory rename <entity> <new-slug>` gives an entity a clearer key in
  one commit: the old slug and name stay as aliases, relations and archive
  pointers are redirected, and memory entries' entity tags follow.
- `durin memory rereview` re-judges the Inbox and the pairs you kept separate
  with the new judge. Kept-separate pairs are never merged, and their
  proposals go to the Inbox unless `--apply-separated`; `--dry-run` writes
  nothing.
- A merge now redirects references that pointed at the absorbed page (they
  used to dangle) and carries its keep-separate decisions over to the
  surviving page.
- Merges, renames and resolutions commit only when the pages they were
  derived from are unchanged, and recompute otherwise, so a concurrent agent
  write or hand edit is never overwritten.
- New `memory.dream.auto_absorb` keys: `auto_resolve` (default `true`),
  `resolve_threshold` (default `85`) and `auto_rename` (default `true`).

### WebUI

- The Dream Inbox offers Apply proposal, Merge into A or into B, Keep
  separate, and Edit — alias ownership, keys and names, and the relation —
  and the list reloads when keys change.

## 0.10.11 — 2026-09-22

### Highlights

- **A session the dream could not extract no longer fails every night.** On
  a production workspace two sessions had failed the extract pass on every
  nightly run since mid-September, each spending the same model calls again:
  the discovery step resolved a proposal to a ghost — a display-name ref such
  as `person:Kojiro Kubo`, carried into the alias index from a session
  summary's `entities:` list — instead of the page `person:kojiro-kubo` that
  owns the name; the write to the ghost raised, and the session's cursor
  never advanced. Discovery and the learnings sweep now resolve a proposal
  only to an entity that has a page.

### Memory

- The alias-index resolution behind discovery ignores refs without a page: a
  proposal that is the page updates it in place, and one spelled as the
  display name lands on the page.

## 0.10.10 — 2026-09-22

### Highlights

- **A restart no longer loses the conversation it interrupted.** Stopping the
  gateway with a turn in flight used to drop the message being answered and
  every follow-up typed behind it: no channel redelivers (Telegram confirms
  its offset before the handler runs, Slack acks the envelope before
  publishing, email marks the message seen inside the fetch), and the next
  contact closed the interrupted message as an error with no answer ever
  given. The gateway now journals the message in flight and the queued
  follow-ups at shutdown and replays them, in order, at the next start. The
  shutdown itself no longer hangs when a turn is in flight.
- **Scheduled runs tell the truth and fire on time.** A cron turn whose model
  call failed was recorded `ok`; a one-shot that came due while the gateway
  was down was dropped silently, though the docs claimed the opposite; a job
  created from the webui or the API could wait up to five minutes for the
  scheduler's next tick. Failed turns are recorded `error` with the reply as
  the reason; a missed one-shot within `cron.missed_oneshot_grace_s` (default
  one hour) fires late and its prompt says so, an older one is retired with a
  `skipped` record; API writes wake the scheduler at once.
- **Subagents run under a context window.** A spawned child had no input
  budget at all: no mid-turn precheck, no history snip, and an over-eager
  microcompact, so a long research child ended in the provider's
  context-length error. The child now inherits the parent's window, or its
  own aux model's, and every run writes a `subagent.run` telemetry row with
  its cost.
- **The nightly index compaction works again on a busy workspace.** The
  dream's LanceDB compaction lost every night to the live indexer's
  concurrent commits — on one production workspace, every night for five
  days, with the table back to hundreds of versions — because lance refuses
  a rewrite over a commit it did not see. Compaction now waits for the table
  to go quiet and retries the conflict.

### Gateway

- Shutdown with a turn in flight no longer hangs: the outbound dispatcher and
  the inbound consumer wait with `asyncio.timeout`, which unlike
  `asyncio.wait_for` on Python 3.11 does not swallow a cancellation that
  lands as a frame arrives, and the dispatcher stop is bounded.
- The turn in flight and its queued follow-ups survive a graceful restart
  through `sessions/.inbound_journal.jsonl`; a message older than a day at
  replay time is dropped rather than answered out of the blue.

### Cron

- Failed agent turns are recorded as `error`; each `run_history` record
  keeps the job's reply as `summary`; missed occurrences are `skipped`
  records; a late one-shot's prompt says it is late; a failed turn is one
  warning line in the gateway log instead of a traceback.
- Creating, updating, toggling or removing a job through the API wakes the
  running scheduler instead of waiting for its next tick.

### Agent

- Subagents run under the context window of the model they use — the
  parent's, or the aux subagent model's own (an inline `model`/`provider`
  pair resolves like the picker's ref, so the configured window wins over
  the schema default). The `spawn` reply describes mode inheritance instead
  of claiming subagents are always read-only.
- The archived-summary block ends with a footer naming `session_search`, so
  a value the summary dropped can be found in the archived turns. The turn
  that compacts now sees the summary it just wrote; it used to see neither
  the archived turns nor their summary.

### Memory

- The nightly LanceDB compaction waits for the table to go quiet (no new
  version for ten seconds, capped at three minutes), retries a live writer's
  commit conflict up to four times, and skips rather than fails the version
  prune if a writer commits in between.
- A session the extract or derived-from pass could not process is named in a
  warning with the error, so the CLI's "N session(s) errored" can be traced.

### Telemetry

- `provider.call` rows carry `purpose` — chat, cron, automation,
  compaction, subagent, dream, judge, workflow, vision, audio,
  memory_health, memory_index, gateway, or `unknown` — so a session's spend
  splits by caller without bracketing rows by timestamp.
- New `subagent.run` event in the spawning session's telemetry (task, label,
  model, window, stop reason, iterations, tokens, duration);
  `memory.index.compacted` carries `attempts` and `quiet_wait_ms`.

### Catalogs

- Weekly vendored refreshes of the MCP floor and the model catalog. (#612, #613)

## 0.10.9 — 2026-09-21

### Highlights

- **A duplicate pair the investigating judge cannot settle no longer comes
  back every night.** When the dream's second judge — the sub-agent that reads
  both entity pages and their lineage — spent its whole tool budget without
  producing a verdict, the pair left no trace: not flagged, not remembered,
  not logged. It was judged and investigated again on every run of every
  night; on a production workspace one pair was judged ten times in eight
  days, at roughly 90 seconds and 30–40k tokens per investigation. The
  investigating judge now always ends in an answer: when its investigation
  runs out, it spends one last call without tools, on its own notes, and reads
  the verdict from that. If even that fails, the pair is flagged for review
  with the cheap judge's verdict, remembered for the re-judge window, and
  reported.

### Memory

- New telemetry: `memory.absorb.escalation_failed` fires when the
  investigating judge returns no verdict, and `memory.dream.parse_failure`
  now also fires (stage `absorb_judge`) for every duplicate-judge reply that
  misses the verdict envelope — a night of format drift shows up in the Dream
  feed instead of only in a log file.

### Dependencies

- anyio 4.14.2, soupsieve 2.9.

## 0.10.8 — 2026-09-14

### Highlights

- **A workflow-improve proposal that is only a fragment can no longer
  replace a whole prompt.** Asked for the complete new text of a long node
  prompt, a model sometimes answers with just the bullet it wants to change;
  such a reply is now escalated to the Inbox as a structural suggestion
  instead of being queued as an applicable edit, and the pass tells the model
  explicitly that `proposed` is the full text of the field.

### Memory

- The dream's LLM reply exposes `content` as an alias of `text`, so a pass
  written against either name reads the answer; the reply contract is
  documented in the dream internals.

## 0.10.7 — 2026-09-13

### Highlights

- **Investigated duplicates now merge on their own.** The dream's second
  judge — the sub-agent that reads both entity pages and their lineage
  before answering — gets its own merge floor
  (`memory.dream.auto_absorb.tier2_confidence_threshold`, default 80). Until
  now its verdicts were held to the cheap judge's 95, so every pair it
  confirmed landed in the Inbox for a person to approve; on a real
  workspace 11 of 14 investigated pairs would have merged unattended, and
  the three genuine judgment calls still wait for you.
- **Defaults that match the measured runs.** Escalation to the second judge
  is on by default (`escalate_floor` 70) and each extract/refine pass gets an
  hour (`max_seconds_per_run` 3600) instead of ten minutes, which yielded
  after a handful of pairs.
- **Every auto-absorb knob in the webui.** Memory settings expose the
  escalation floor, the investigated-merge confidence, judge concurrency,
  the re-judge window and the name signal, in English and Spanish.

### Memory

- `tier2_confidence_threshold` applies only to verdicts the investigating
  judge returned; the cheap judge's verdicts keep using
  `confidence_threshold`. A verdict below its floor is flagged as before.

### Fixes

- **The nightly workflow-improve pass never saw the model's answer.** It read
  `content` off the dream's reply object, whose field is `text`, so every
  reply looked empty, no proposal was ever made and the same runs were
  re-sent night after night (four calls and roughly 40k output tokens on a
  workspace with the ticket pipeline). The pass now reads the reply the
  invoke actually returns and treats a provider error as "retry next pass"
  instead of parsing the error text.

## 0.10.6 — 2026-09-12

### Highlights

- **A long cron job no longer holds the scheduler.** Every due job now runs
  in its own task through a bounded pool (`cron.max_concurrent_jobs`, default
  4), so the nightly dream neither delays the other scheduled jobs nor makes
  them all fire at once when it ends. A job never overlaps itself, and
  re-arming the timer never cancels a running job.
- **The dream's duplicate walk stopped re-embedding every page.** The
  semantic candidate walk reads the stored vectors in one pass and finds
  neighbours in memory: on a 2 175-entity workspace the walk takes well under
  a second instead of 204 s of the nightly budget.

### Memory

- `VectorIndex.entity_page_vectors` / `embed_passages` back the semantic walk;
  pages are compared passage-to-passage under the same squared-L2 measure
  LanceDB reports, so the candidate population at the default threshold grows
  slightly (measured +18 % on the box).

### Cron

- New config key `cron.max_concurrent_jobs` (default 4).
- `CronService.stop()` cancels in-flight job tasks; `wait_for_jobs()` awaits them.

## 0.10.4 — 2026-09-11

### Highlights

- **The nightly dream no longer runs for a day.** The refine pass — the judge
  that decides whether two entity pages are the same thing — was the one dream
  pass without a wall-clock budget, judged candidates one provider call at a
  time, and saved its verdict cache only at the very end. On a workspace with
  thousands of entity pages the typed duplicate window of 0.10.2 handed it
  thousands of pairs a night; it ran past the next nightly trigger and every
  interruption threw the night away. It now stops at `max_seconds_per_run`
  like every other pass, judges several pairs at once while applying merges one
  at a time, saves the cache as it goes, remembers pairs without a settled
  verdict so the scan advances, stops for the night when the judge's provider
  keeps failing instead of marking pairs unanswerable, parses the judge's
  answer tolerantly, and sends embedding-near pairs whose names overlap to the
  judge first. (#601)

### Changes

**Memory**

- `run_refine` takes `max_seconds`, `judge_concurrency`, `recheck_cooldown_s`
  and `semantic_name_gate`; `run_refine_pass`, the cron orchestrator and
  `durin memory dream` wire them from `memory.dream.max_seconds_per_run` and
  the new `memory.dream.auto_absorb` keys `judge_concurrency` (3),
  `recheck_days` (7), `semantic_name_gate` (`prioritize`). The budget covers
  candidate generation; judge workers run in the pass's telemetry context;
  a chunk never holds two pairs that share a page. (#601)
- The verdict cache (`memory/.refine_verdicts.json`) is flushed every few
  pairs, on a timer and on exit; unsettled outcomes (unparseable reply,
  `unclear`, below-threshold `same`) are remembered with a recheck expiry.
  `JudgeError.kind` tells parse from provider failures; the latter are never
  cached and stop the run after a few in a row (`memory.absorb.judge_unavailable`).
  New `memory.absorb.skipped` reason `cached_error`; `memory.absorb.judged`
  carries `name_overlap`; `memory.dream.max_seconds_reached` also fires with
  `kind=refine`; the refine `memory.dream.end` carries `judged`, `yielded` and
  `stop_reason`. (#601)
- The judge parses the envelope block by block (prose between blocks,
  emphasis, a percent or fractional confidence, a missing closing marker all
  parse on the first call) and, when a reply still cannot be parsed, retries
  with the parser's complaint instead of re-sending the same prompt. (#601)
- `find_semantic_candidates` orders (or filters) embedding-near pairs by a
  structural name signal computed with `slugify_name`; the aux invoke carries
  the provider's `finish_reason`, and the aux retry mode reads
  `agents.defaults.provider_retry_mode` (it read a field that never existed
  and always fell back to `standard`). (#601)

**Operator notes**

- A changed judge model or template invalidates the verdict cache by design;
  the first runs after such a change re-judge the candidate set under the
  budget, likelier duplicates first. To drain a large backlog faster for a few
  nights, raise `memory.dream.max_seconds_per_run` or `judge_concurrency`
  temporarily, or run `durin memory dream` by hand off-peak. `durin memory
  dream` now says when the refine pass stopped at the budget.
- Never upgrade or restart an install while a dream worker is running: the
  worker's next import fails against the replaced package. Check
  `ps -C python -o cmd | grep dream-worker` first.

## 0.10.3 — 2026-09-10

### Highlights

- **Every search on a large workspace was paying for a full file walk.** The
  grep leg of memory retrieval re-read every entity page, entry, reference and
  session on every search — seconds per search on a workspace with thousands
  of entity pages, which kept the per-turn memory prefetch from ever landing
  inside its budget there. The walk now reads only what the FTS index does not
  hold or holds stale; everything indexed is the lexical leg's job. Measured on
  a 2 700-file workspace: 7 s → under 0.5 s per search. (#598)
- **The health tick was deleting what the index had just written.** Drift
  detection walked `memory/` only, so every raw session turn row — written on
  each save — looked like an orphan and was pruned within fifteen minutes, and
  reference documents were compared under a uri the indexer never writes. No
  install ever accumulated session rows, and library documents synced into the
  workspace stayed invisible to lexical search. Detection now covers references
  and sessions under their indexed uris and repairs them; a header-only session
  is left alone. On the box this backfilled 254 references and 8 235 session
  turns on the first tick. (#599)

### Changes

**Memory**

- `IndexCoverage` (`FTSIndex.indexed_paths()`) tells the grep walk which files
  the index already holds unchanged; `memory.recall` reports `grep_scanned` /
  `grep_skipped`. Ingested artifacts are always read; the CLI's literal search
  keeps the full walk. (#598)
- A memory entry only the lexical leg surfaced now carries its headline,
  summary and body length read from the entry (the full walk had been hiding
  that such hits rendered as empty blocks). (#598)
- `_uri_for` derives `reference:<slug>` for a reference document, matching the
  indexer; drift repair maps `reference:` and `sessions/` uris to their files;
  a session is stale when it has turns on disk the index lacks (mtime alone
  does not re-flag a consolidation touch); a turn row is an orphan only when
  its session file is gone. (#599)
- The health-check scheduler thread binds the gateway session logger, so
  `memory.health_check` and `memory.index.staleness_detected` rows land in the
  gateway's telemetry file instead of being dropped. (#599)

**Docs**

- The OpenAI-compatible API examples name the websocket channel's port, where
  the API is served, not `gateway.port`. (#597)

**Operator notes**

- The first health tick after the upgrade backfills references and sessions
  the index lacked; on a large workspace that tick can take minutes (the box:
  187 s for 330 files). Later ticks are sub-second. `memory.health_check.drift_count`
  in the gateway telemetry file shows it: high once, then zero.

## 0.10.2 — 2026-09-09

### Highlights

- **Search finds what you just wrote.** Memory retrieval filtered scope after a
  global top-k, so once the library filled the window the person's own memory
  never entered it; the lexical leg required every word of a question, so a
  natural sentence matched nothing; and notes written with `/remember` never
  reached the vector index. All three are fixed: scope and kind are applied
  inside both indexes before the top-k, the lexical leg ranks partial matches
  by bm25 with exactness on request, and every write under `memory/` is embedded
  as it lands. (#591, #592, #593)

- **The search contract, in one line.** Write what you are looking for; quote
  what must appear exactly. `keywords` are required terms for a lexical match
  and weigh more in the fused ranking; the webui search API accepts them too.
  (#592)

### Changes

**Memory**

- `ScopePredicate` maps a search's scope and kinds — and the dream's
  "entity pages of one type" — to a LanceDB prefilter and an FTS type set,
  applied inside the indexes; the library is `reference` plus legacy `corpus`;
  the grep leg is filtered by uri to the same scope; `memory_search` no longer
  post-filters `kinds`. (#591)
- The dream's duplicate-entity checks (extraction and refine) and the manifest
  seeding ask the index for same-type entity pages instead of scanning a crowded
  unfiltered window. (#591)
- One FTS5 expression behind every lexical route: loose tokens OR-joined and
  ranked, balanced quoted phrases and `keywords` required; the LIKE fallback
  escapes wildcards; a required term under three characters routes to the LIKE
  fallback; grep-verify verifies with the same expression in one batched query
  per route. (#592)
- The file watcher embeds memory entries and session summaries as they are
  written; an idempotent backfill on the watcher's worker thread embeds
  entries that predate it, without delaying the gateway's start. (#593) It
  runs in chunks of 50, live writes indexed between chunks, and `stop()` takes
  effect after the running chunk. (#595)
- `scope=undreamed` is the session classes on every leg and `scope=dreamed`
  excludes them — index predicates, not a type filter after the top-k;
  `undreamed` gets the vector leg (session summaries are embedded). (#595)
- `memory_store` (a tool already out of the agent's toolset) is removed; its
  provenance helper lives in `durin/memory/provenance.py`; the shell's vault
  guidance names `memory_upsert_entity` / `memory_forget`. (#593)
- Telemetry: `memory.recall.vector` carries `predicate`; `memory.recall.lexical`
  carries `required` and `optional`; new `memory.index.backfill`; the two
  `memory.store` events are gone. (#591, #592, #593)
- The vector table's schema is explicit; an older table whose `entities` column
  was inferred as empty is repaired on the first watcher start, keeping its
  vectors; the watcher's index telemetry lands in the gateway's file. (#594)
- The telemetry directory follows the instance: `$DURIN_HOME/telemetry` when
  `DURIN_HOME` is set, `~/.cache/durin/telemetry` otherwise, for every writer
  and reader. (#590)

**Operator notes**

- Existing workspaces get their missing vector rows on the first gateway start
  after the upgrade, in the background; `memory.index.backfill` rows say how many
  per class and chunk (sum a class's rows for its total; a chunk's `duration_ms`
  is the longest a live write waited behind it).

## 0.10.1 — 2026-09-09

### Highlights

- **Memory stays cached for the whole session.** The pinned memory block and
  the hot layer are now rendered once per session and reused on every later
  turn, so writing an entity mid-conversation no longer invalidates the
  provider's cached prompt prefix. A new conversation, a compaction, or the
  optional `memory.eager_surface.refresh_after_min` window renders them again;
  everything written in between reaches the model through the automatic
  per-turn search. The search tool's own dedup judges the text the model
  actually has, and `/status` says since which turn the surface is frozen.
  (#586)

- **Recall output is bounded, and summaries carry their tags.** A warm
  `memory_search` cuts every hit's summary to `memory.search.warm_excerpt_chars`
  and the whole response to `memory.search.warm_max_chars`; session summaries
  keep the entities and topics the archive prompt extracts, searchable and
  visible on the hit. The automatic per-turn recall renders inside its own
  `memory.prefetch.max_chars` the same way — whole hits plus one-line pointers,
  never a cut inside a hit. (#585, #587)

- **The recall chip shows the search while it runs.** The chat chip reads
  "recalling memory…" during the automatic search, shows the count when it
  ends, and disappears when nothing was recalled; the TUI does the same. Chip
  labels are localised in all nine languages. (#583, #584)

### Changes

**Memory**

- The automatic prefetch asks the search tool for a rendering that fits its
  budget and only marks as "already shown" the hits it rendered whole; it
  never fences a block that lost every hit, and labels the recall telemetry it
  produces (`prefetch: true`) — the rows of a search abandoned by the timeout
  included. (#584, #587)
- The `<memory-context>` fence is reserved for durin: typed markers read
  `[memory-context]` on the wire, in the current turn and in the history. (#584)
- Continuity picks the previous session by its exact channel. (#585)
- Entities derived from a reference document are looked up in the index. The
  FTS index schema changed, so the first search after the upgrade rebuilds it
  once (a full walk of the workspace); memory entries written from now on carry
  `topics`, which an older durin cannot load — the upgrade is forward-only. (#585)
- A search parses each entity page once; the pinned-refs cache is bounded. (#585)
- At warm level an entity page's excerpt bounds its name, attributes and body
  together, so a page with many attributes no longer overflows the automatic
  recall's budget. (#588)
- `memory.recall` records `rendered_chars`; `context.composition` records
  `eager_frozen_turn`; new `memory.eager_surface` event. (#585, #586)

**WebUI and TUI**

- A tool bubble keeps its result body across mount; an empty recall leaves no
  bubble and no empty cluster; the offline placeholder no longer cites a
  document. (#583)
- `tool.read_file` declares the shape of its verbatim reads. (#583)

## 0.10.0 — 2026-09-08

### Highlights

- **Memory comes to the turn, not the other way round.** Before the model
  sees a user message, durin runs one warm memory search with the message as
  the query and fences the hits into the API copy of that message as a
  `<memory-context>` block — never stored in the session, never in the cached
  prompt prefix. The identity prompt tells the model the block is a starting
  point, not the whole of memory; the model's own `memory_search` in the same
  turn collapses hits the prefetch already showed into pointer lines. Slash
  commands, short messages and every non-interactive session kind (workflow
  nodes, subagents, cron and automation runs) are skipped; a timeout or error
  backs the prefetch off for a while. New `memory.prefetch` config, on by
  default, with its per-turn cost stated in the guide. (#576)

- **The chat shows what memory recalled.** A turn with prefetch hits renders
  a `🧠 N memories recalled` chip in the thread, next to the other tool chips.
  Reading a file brings along the memory notes that mention that file;
  drilling a reference document brings the entities distilled from it — the
  file-context pattern, keyed to the artifact in use, at the top of the tool
  result so a truncated tail never hides it. New `memory.artifact_recall`
  config, on by default. (#577, #581)

- **Sessions leave a trace and pick up where the last one ended.** A nightly
  dream pass summarises every conversation left idle for a few hours without
  compacting or `/new`, into the same session-summary store the compactor
  writes. A fresh session on a single-user channel (webui, CLI) opens with the
  newest summary from that channel as a `PREVIOUS SESSION SUMMARY` block for
  its first turns, and `session_search` can read an earlier session by key.
  New `memory.continuity` config and `memory.dream.session_summaries_enabled`.
  (#575)

- **The always-on memory surface is repaired and bounded.** The audit that
  started this cycle found the hot layer repeating the pinned pages in every
  prompt, a "Known Entities" section that was always empty, a `/new` that
  filed the closed conversation where nothing could find it, and the
  `turn.memory_usage` telemetry event that was never written. All four are
  fixed. The Library catalog in the pinned block now lists titles only (capped
  by `memory.library.awareness_max_docs`, abstracts opt-in) and the
  principal's page body is capped with a pointer to the full page. (#573, #574)

### Changes

**Memory**

- `turn.memory_usage` is emitted through the session logger with
  `pinned_chars`, `hot_chars` and `prefetch_hits`; `memory.prefetch` records
  each turn's hits, chars, duration and skip reason. (#573, #576)
- Pinned pages are excluded from the hot layer's canonical block and treated
  as already in context by the search dedup; the pinned block renders
  everything the canonical block used to (aliases, relations, identifiers,
  sources). The hot layer's "Known Entities" section is replaced by page
  counts per type. (#573)
- `/new` files the closed conversation as its own indexed session-summary
  record (searchable, never replayed) and clears the key's archived-context
  summary so the next conversation starts clean. (#573)
- One entity-tree walk per prompt build instead of two; the search dedup's
  pinned set and the library subjects map are cached briefly between builds.
  (#573, #574)
- `memory.library.awareness_max_docs` (default 20) and
  `memory.library.awareness_abstracts` (default off) bound the Library
  awareness catalog; only the listed reference files are opened. (#574)
- Session summaries: the nightly `session_summary` pass keeps a per-session
  cursor, the compactor skips the span the pass already summarised, both
  cursors restart when the session file shrank, and the summary file's
  read-modify-write runs under the file lock. (#575)
- `memory_search` entity hits show the page's name, attributes and a body
  excerpt at warm level and the full body at cold, with a truthful
  completeness qualifier. (#575)
- `session_search(session_key=…)` searches an earlier session read-only. (#575)
- The prefetch block is its own line in the `/status` context breakdown
  instead of being billed as the user's message. (#576)
- `read_file` appends up to `memory.artifact_recall.max_notes` memory notes
  that mention the file (matched on a path boundary, so a note about
  `src/app.py` never attaches to a read of `app.py`); `memory_drill` on a
  reference document appends the entities distilled from it, whichever URI
  form the drill received. Both fail open. (#577)

- The memory notes on a file read and the entities on a reference drill ride at
  the top of the tool result, so a long file or document that the loop truncates
  at the tail still carries them. (#581)
- `context.composition` is emitted for every turn build through the session
  logger, with the prefetch as its own line; the compaction's token probe no
  longer emits composition rows nor overwrites the payload `/status` and the
  CLI footer display. (#581)

**WebUI**

- `🧠 N memories recalled` chip on turns with a memory prefetch. (#577)

**Compaction**

- The token-path compaction reports `already_summarized` instead of
  `summary_failed` when the nightly pass already covered the span. (#576)

**Runtime**

- `automation:` session keys count as autonomous alongside `cron:`,
  `workflow:` and `subagent:` for the approval and prefetch gates. (#576)

**Data**

- Weekly vendored refresh of the MCP floor and the model catalog. (#565, #567)

## 0.9.3 — 2026-09-07

### Highlights

- **The memory graph canvas is gone.** After real use, the force-directed
  graph in the Memory section added nothing over the table and cards, so it
  was removed. Entities now offers **Table** and **Cards**, the type filter,
  and the detail panel with its **Related** ring — the entity's direct
  neighbours, which is the neighbourhood view that actually gets used. The
  graph-only semantic-search results panel goes with it; the search box keeps
  filtering the table and cards by name, alias and summary. A stored "graph"
  view preference falls back to Table. (#571)

- **One message at a time in the Memory pane.** While loading, or on an empty
  workspace, the pane used to show two contradictory explanations at once —
  "Loading…" or "No entity pages yet" stacked over the table's own "No
  entities match the current search or filters". The pane now has exclusive
  states (error, loading, empty workspace, or the list), and inside the list
  the empty text says why: nothing matched the search, or the type filter is
  hiding everything — the first-run state of a workspace whose entities are
  all still unconsolidated, since phantoms are hidden by default. (#571)

### Changes

**Memory**

- `GET /api/v1/memory/graph/overview` and the `cluster` scope of
  `GET /api/v1/memory/subgraph` are removed, along with the server-side
  clustering behind them. `/subgraph` keeps serving the ego neighbourhood the
  Related ring reads, cached by a signature of the memory tree. (#571)
- The type filter lists only types the browser can show — session and
  reference scaffolding never get a row — and the canvas-only "no
  connections" pseudo-type is gone. (#571)

**Workflows**

- A deep-linked run detail (opened from an automation or a chat card) no
  longer sticks on "Loading…" when the run's manifest arrives before the view
  has re-rendered with the selection. (#571)

**Docs**

- The README's memory illustration shows the entity table and its detail
  panel instead of the retired graph. (#571)

**Dependencies**

- pypdf 6.16.1. (#570)

## 0.9.2 — 2026-08-31

### Highlights

- **Opening a migrated automation no longer crashes the dashboard.** The
  loops migration moves old run records into place without converting them,
  and the new Automations detail view assumed the new schema — so on a
  migrated workspace, the first click into an automation's history
  white-screened the entire app. Legacy records are now normalized when read
  (never rewritten on disk): they get a proper cause, the old status
  vocabulary maps onto the new one, and a loops-era record stuck at
  `running` finally becomes visible to the orphan sweep. The section also
  gained an error boundary, so any future bad row degrades to an in-place
  notice with a retry instead of a blank page. (#566)

## 0.9.1 — 2026-08-26

### Highlights

- **The loops migration no longer gives a standing pipeline an off switch.**
  A migrated multi-case loop — one with a `correlate` pattern and/or parallel
  concurrency, serving many tickets/cases at once — was getting a life
  condition with `achieved_when: "any_completed"`, which disables the whole
  automation after its first completed run: the pipeline would have switched
  itself off, silently, the first time it succeeded. Found by running a real
  ticket through a freshly migrated pipeline. Multi-case loops now migrate
  with no life at all (plus a warning naming the reason); single-case loops —
  the shape a life actually models — keep the mapping. If you migrated before
  this release and your automation carries a `correlate` trigger or parallel
  concurrency, remove its `life` block. (#563)

## 0.9.0 — 2026-08-26

### Highlights

- **Automations replace Loops.** Standing work got rebuilt from the ground up:
  an **automation** binds triggers — a schedule, a matching channel message, a
  webhook, or another automation finishing — to a workflow, then routes the
  outcome (delivery channel + how chatty to be) separately from its help lane
  (where approvals and questions land). An automation can carry a **life
  condition** — *"until invoice 4471 is paid"* — count its attempts, escalate
  when stuck, and switch its own triggers off the day the goal is reached.
  Existing loop definitions, runs, and queues **migrate automatically on first
  start**; the loops API, tool, and UI are gone. (#554, #555, #556, #557)

- **Workflows can pause for a real approval.** A node marked `approval: true`
  parks the run with a typed proposal; "approve", "reject", or free text
  ("make it shorter") resolve it — from the dashboard's inbox, chat, or a
  channel reply, with bilingual keywords. Send-with-receipt makes channel
  replies land back in the right thread (Slack status takeover, email
  thread-root digests). (#551)

- **You can see it, and you can stop it.** The new Automations section shows
  every definition, the live run with per-node progress, and a full history
  with each run's cause, delivery record, and approval verdict. A running run
  takes a graceful **Stop** (the current step finishes; a second click force
  stops); an operator stop is deliberately invisible — it never notifies, never
  chains, and never counts against the life condition. Answering a paused run
  no longer blocks until the workflow finishes — it returns immediately and
  resumes in the background. (#557, #558)

### Changes

**Automations**

- Trigger bindings: schedule / channel (filters + optional semantic match +
  `correlate` patterns) / webhook (`POST /api/v1/hooks/{hook}`) / chain, OR-ed
  per automation; chain cycles are rejected at save. (#554)
- Delivery vs help routing with `notify: always | failures_only | when_notable
  | never` (+ `silent_labels`); counterpart-tagged questions answer in the
  originating thread; a run fired from chat always reports back to that chat.
  (#554)
- Life conditions: `achieved_when` (`any_completed` or `label:<L>`),
  `max_attempts`, `on_stuck` (`notify` / `escalate_pause`); achieved
  automations disable themselves and remove their cron triggers. (#554, #556)
- HTTP stop for runs (graceful/`hard`), with the stop intent stamped on the
  record so a restart never relaunches an operator-stopped run; cancelled runs
  finalize `interrupted` — no delivery under any policy, no chains,
  streak-transparent. (#557, #559)
- Non-blocking answer on both the API and the `automations` chat tool; a
  failed background resume finalizes the run instead of stranding it. (#557)
- Boot migration converts loop definitions/runs/claims/queues; `automation:*`
  cron jobs are protected from toggle/run/remove; queued busy events keep
  their webhook cause. (#554, #557)
- The `cron` and `automations` tools now cross-reference each other, and
  `cron list` labels automation-owned rows — the agent picks the right tool
  for "what automations do I have?". (#557)

**Workflows**

- Approval pause (`approval: true` + `ask_kind`), terminal route labels
  (`final_route_label`), send receipts per channel, and service-path progress
  frames on the `runs:feed` websocket. (#551)

**WebUI**

- Automations section: definitions list with a "needs you" tray, five-group
  editor (triggers incl. webhook URL + secret reveal, delivery, help, life),
  detail view with live run card, stop/force-stop, one-click pause/resume,
  run history with cause/delivery/approval records, and drill-in to the
  workflow run. Inbox actions: approve / revise / reject. (#555, #557)
- The whole section ships in all nine languages; the legacy `loops` config
  section is hidden from the settings editor; the detail view stays live while
  runs are in flight. (#557, #558)
- Cron settings show automation triggers as read-only rows with an "open
  automation" link. (#555)

**Docs**

- The README's automations section carries its own mockup again, replacing the
  retired loops one; guide and internals docs follow the new subsystem. (#560)

## 0.8.2 — 2026-08-22

### Highlights

- **"What did this run cost?" is now one tool call.** `workflow_runs` gained a
  `cost` action: the per-run token table — every node with visits collapsed,
  subworkflow children included, reused nodes counted at zero — computed from
  the run's own telemetry. An empty result says so explicitly instead of
  rendering zeros. (#548)

- **A workflow node's model choice now behaves like the chat's.** Node and
  persona model references resolve through the same machinery as `/model`: a
  `"provider model"` pair works (it used to be passed raw and would have broken
  the call), a plain model name picks up its per-model config parameters —
  which now actually reach the node's calls — and personas can pin a
  `temperature` ("the reviewer runs cold"). Resolution is cached per run,
  falls back safely on a bad reference, and everything a node resolves enters
  its reuse identity, so changed parameters never serve stale work. Along the
  way: `/model` itself had silently dropped `top_p`/`top_k`/`repeat_penalty`
  from per-model config since forever — fixed for every caller. (#549)

### Changes

**Tools**

- `workflow_runs`: `cost` action (anchored file matching, midnight-spanning
  runs covered); `search` filters by date (`since`/`until`, end-of-day
  inclusive); correct TUI startup category. (#547, #548)
- `run_workflow` rejects `resume_run_id` + `work_key` together — a resumed run
  keeps the key it was started with. (#547)

**Workflows & config**

- Node/persona model refs resolve via presets; per-model generation params
  (temperature, sampling) apply to node calls; `PersonaConfig.temperature`
  (webui persona editor included); `repeat_penalty` joins the reuse params
  identity (existing artifacts re-run once and re-stamp). (#549)

## 0.8.1 — 2026-08-21

### Highlights

- **Identical work is no longer repeated.** Every artifact a workflow writes now
  carries its producer's identity — which node definition, which model, which
  configuration, fed by which input — and a node marked `reuse: "if-unchanged"`
  skips itself when all of it matches, serving the recorded artifact instead of
  re-paying the tokens. A new `work_key` gives runs a stable working folder to
  share (loops pass their ticket-correlation key automatically), runs sharing a
  key serialize instead of racing, a paused run resumes into its own folder, and
  six signals — definition, model, provider, params, input, content — guard
  against ever serving stale work. Measured motivation: a re-run of an
  already-solved support ticket burned 48 minutes and 1.45M tokens rebuilding
  artifacts that were sitting on disk. (#538, #539, #544, #545)

- **The engine stopped defeating its own prompt cache.** The forced verdict
  calls (deliver / route / re-entry) used to swap the tool list on the last
  call of every node, invalidating the provider cache and re-paying the whole
  conversation — ~14% of a pipeline run's fresh tokens. Verdict tools now ride
  the node's tool list from the first turn, a valid early delivery or route
  verdict is accepted on the spot, and the redundant end-of-turn call is
  skipped. (#540, #543)

- **The API stopped flying blind.** `/v1/chat/completions` reports the tokens a
  turn really consumed (streaming included), workflows launch directly via
  `POST /api/v1/workflows/{name}/runs` without paying an agent turn, launched
  runs can actually be cancelled — the stop flag now clears strictly before the
  terminal record is written — and an invalid `work_key` is rejected at the
  door instead of producing a ghost run. (#541, #543, #545)

- **The agent consults past executions instead of re-running them.** A new
  read-only `workflow_runs` tool searches and inspects prior runs — with each
  run's model and workflow version visible so the agent can judge whether old
  work is still trustworthy, and a standing instruction to say when an answer
  is built on prior work and how old it is. (#542)

### Changes

**Workflows**

- Artifact provenance: `work/.provenance.json` + producer fields on run
  manifests (`spec_hash`, `durin_version`, per-node `model`/`provider`/
  `node_hash`); legacy manifests unaffected, verified against production data.
  (#538)
- `reuse: "if-unchanged"`, validated fail-loud: incompatible combinations
  (`detached`, parallel branches, `context: "shared"`, `branches_from` without
  a declared pool) are parse-time errors with reasons. (#539, #543, #545)
- `work_key`: stable, collision-proof working folders; same-key serialization
  via cross-process lock; keyed folders idle for 30 days are swept at most
  daily, sparing parked runs. (#544, #545)
- The declared-artifacts contract evaluates what THIS run produced — leftovers
  in a shared folder neither appear as outputs nor satisfy the contract. (#545)
- Reused nodes are excluded from typical-duration estimates; run records carry
  `origin_run_id`. (#539)

**Providers & telemetry**

- `FallbackProvider` reports the real provider name in `provider.call` events
  and reuse identity. (#543)

**API**

- Real usage on `/v1` (sums over the turn's calls; final SSE chunk). Direct
  workflow launch endpoint (202 + run_id, `workflows:write`). Cancellation
  wired for service-launched runs. `work_key` validated at every edge. (#541,
  #543, #545)

**Tools**

- `workflow_runs` (search/show over past runs, plan-mode allowed); `run_workflow`
  gains `work_key`. (#542, #544)

## 0.8.0 — 2026-08-20

### Highlights

- **"Who spent the tokens?" is now answerable from telemetry alone.** Every LLM
  round-trip — the chat loop, workflow nodes, judges, memory and dream work, the
  vision and audio helpers — logs one `provider.call` event naming the provider,
  the model, the prompt/cached/completion token counts, the wall-clock duration
  and how the call ended. Workflow nodes were previously invisible: a run could
  burn hours of model time without leaving a single telemetry line — each node
  now writes its own telemetry file, tool calls and LLM round-trips included.
  Born from a real audit day where the provider's dashboard showed hundreds of
  millions of tokens and durin's telemetry could only account for a fraction of
  its own share. (#534)

- **Structured output stops failing with the wrong story.** A workflow node that
  had already done its work could still abort with `'ticket_id' is a required
  property` — when the truth was that the delivery payload got cut at the
  output-token limit and repaired into a partial object. The delivery call now
  runs with the model's real output budget (it was silently capped at a
  4096-token default), a truncation is named as a truncation and the retry is
  steered toward a more concise payload, and a provider failure aborts
  immediately with the provider's message instead of burning retries on a dead
  call. (#536)

### Changes

**Telemetry**

- New `provider.call` event emitted at the provider layer for every completed
  call through the retry wrappers, and from workflow nodes' direct calls and the
  `interpret_image`/`interpret_audio` helpers; the factory stamps each provider's
  config-registry name so events attribute to `zai_coding_plan`, not a class
  name. (#534)
- Workflow nodes bind their session logger for the whole node execution, so
  `workflow_<run>_<node>` telemetry files exist at all. (#534)

**Workflows**

- The forced-tool calls (route verdicts, re-entry assessments, structured-output
  delivery) ride `chat_with_retry`: transient transport failures retry, output
  budget resolves to the model's configured cap, and long generations keep the
  streaming transport alive. (#536)
- The structured-output delivery loop reads `finish_reason`: truncation and
  provider errors are reported as what they are, and a complete valid payload
  flagged at the limit is still accepted. (#536)

**Data**

- Weekly vendored model catalog and MCP floor refreshes. (#531, #532)

## 0.7.0 — 2026-08-15

### Highlights

- **Another agent can now talk to durin.** The gateway answers at
  `/v1/chat/completions` in the shape every OpenAI-compatible client already
  speaks, so anything that can point at a base URL — a coding agent, a script,
  another assistant — can hold a conversation with durin instead of just reading
  its API. It streams, it accepts file uploads, and it is closed by default:
  reaching it takes a token scoped to chat, issued by you. The old `durin serve`
  command is gone; the gateway is the one server. (#526)

- **Scanned documents work end to end now, not just in the happy case.** 0.6.0
  taught durin to read a scan; this release makes it survive contact with real
  documents. A book attached in chat used to vanish silently — the instruction to
  ingest it was composed and then discarded — and the gateway froze for as long as
  a conversion took. Both are fixed, along with the memory the OCR engine used to
  leave behind in the gateway forever: transcription now runs in a short-lived
  process that takes its ~1.4 GB with it when it exits. (#525)

- **A scan that cannot be read says so, and one you already added is not read
  twice.** A document whose every page comes back blank used to be published as an
  empty, unfindable Library entry; it now fails with a reason, and distinguishes
  blank paper from printed text this engine cannot decipher. Re-adding a document
  you already have returns what you had — instantly, no second transcription, no
  duplicate job — and a book you added while OCR was switched off upgrades itself
  the moment you turn OCR on. (#527)

- **A background transcription that failed can be retried, and picks up where it
  stopped.** Nothing could restart a failed job before: the work was simply lost.
  `tasks(action="retry")` revives it and resumes from the pages already
  transcribed — a book that failed at page four of forty re-does thirty-seven
  pages, not forty. Every failure message now names that recovery. (#527)

- **Nine more scripts, downloaded only if you choose one.** Cyrillic, Arabic,
  Greek, Korean, Devanagari, Thai, Tamil, Telugu and East-Slavic recognition are
  selectable under Settings → Documents. The built-in pack still covers Chinese,
  Japanese and Latin-script languages fully offline; picking another downloads its
  model once, on first use, into `~/.durin/models/ocr`, and every place that asks
  you to choose says what that costs. Your documents never leave the machine
  either way. (#527)

- **Stopping a workflow can now actually stop it.** A stop only ever took effect
  between steps, so an agent step in the middle of a model turn ran to the end no
  matter what you pressed. `force=true` — or simply pressing stop a second time —
  interrupts the turn itself, including inside nested sub-workflows, and a run
  that is winding down shows as `stopping` instead of pretending to be healthy.
  What a tool call already started still finishes on its own, and the interface
  says so rather than promising more. (#529)

### Changes

**API**

- New OpenAI-compatible surface on the gateway: `/v1/chat/completions` (streaming
  and multipart uploads), `/v1/models`, gated by the new `chat:write` scope and a
  configurable request timeout. Removed the separate `durin serve` command and its
  module, and the `[I] API Server` entry in the onboarding wizard. (#526)

**Documents**

- Attaching a scanned document in chat reaches the model with the filename, the
  path and what to do with it, on every channel; unreadable attachments are
  reported rather than dropped. (#525)
- Conversion no longer runs on the gateway's event loop, and deciding that a book
  belongs in a background job costs a probe instead of a full conversion —
  measured 18.8 s → 0.05 s on a 400-page scan. (#525)
- Background OCR is capped at one worker atomically, chains to the next queued
  book, and self-heals a worker killed outright within a minute. Waiting books are
  shown as `queued` rather than as running with a live clock. (#525)
- Per-page recognition scores are recorded and logged. They are deliberately not
  used to accept or reject a page: measured, the scores of confident nonsense
  overlap those of correct text from a noisy scan, and the docs say so. (#527)
- The transcribed text of a finished book no longer lives in the job database
  forever: it is deleted once the book is in your Library, while a failed job
  keeps its pages so a retry can resume, and terminal jobs are pruned after
  thirty days. (#527)
- The configuration guide documents the `documents` section; the install guide
  notes that slim Linux images need `libgl1` for the OCR extra. (#527)

**Workflows**

- Two-mode cancellation (graceful and hard), `stopping` as a visible state in the
  work panel, the composer strip and the `tasks` tool, and a force-stop that
  reaches nested runs, parallel branches, fan-out workers and detached launches.
  (#529)
- A run started after you changed the default model now uses the model you saved,
  instead of the one that was current when the gateway booted. (#504)

**Fixes**

- The extras auto-installer respects `install.auto_install_extras: false`. Three
  call sites had no configuration in hand and installed anyway, silently
  overriding the setting. Its refusal now also names the install commands durin
  actually documents, rather than a bare `pip install`. (#527)
- Liveness probing on Windows no longer risks killing the process it is checking:
  `os.kill(pid, 0)` is a console-control event there, and a known CPython
  fall-through turns it into a terminate. Both copies of the probe are now one
  Windows-safe implementation. (#527)

**Dependencies**

- Bump cryptography 49.0.0 → 50.0.0. (#513)
- Bump the python group: three updates across one directory. (#516)

## 0.6.0 — 2026-08-14

### Highlights

- **durin can read scanned documents.** A PDF with no text layer — a book someone
  scanned, a contract that came back from a photocopier, an archived file — used to
  extract to nothing and fail. durin now measures how much of a document it can
  actually read, page by page, and transcribes the pages it cannot with an OCR
  engine that runs on your machine. Nothing is uploaded and nothing is sent to a
  model in the cloud: the engine ships inside the package and reads the pixels
  locally. It is off until you turn it on, under **Settings → Documents**, which
  also tells you what it costs before you do. (#523)

- **A book no longer blocks the conversation.** Transcribing four hundred pages is
  minutes of work, and durin used to have nowhere to put work like that — a
  document was converted while you waited. Anything longer than a few pages now
  becomes a background job: the document is stored immediately, the transcription
  runs in its own process, and you watch it advance page by page in the work panel
  or by asking durin how it is going. When it finishes, the book is a searchable
  document in your Library like any other. (#523)

- **That work survives things going wrong.** Each page is saved the moment it is
  transcribed, so a job interrupted at page three hundred and eighty resumes at
  three hundred and eighty rather than starting over — and restarting durin picks
  up jobs that were running when it stopped instead of losing them. A document
  that yields nothing, an engine that is missing, a page that fails: each one now
  ends with a reason you can read rather than a job that quietly never finishes.
  (#523)

- **Partially scanned documents are handled as what they are.** A report with three
  photocopied inserts is not a scan, and a scan is not a document with gaps. durin
  tells them apart: it transcribes just the inserts, keeps the text it could
  already read, and when something cannot be read it says which pages are missing
  and what came before them, instead of handing the model a document with silent
  holes in it. (#523)

### Changes

**Documents**

- New `documents` configuration section: the OCR switch and page budget, plus two
  limits that used to be fixed in code — the largest attachment durin will read and
  how much of a document it inlines. An oversized attachment is now reported in the
  conversation instead of being dropped without a word. (#523)
- Local OCR ships as an optional `[ocr]` extra, installed on demand when you enable
  the setting. (#523)

**Jobs**

- New background-job registry, generic over the kind of work, with OCR as its first
  user. Jobs appear alongside sub-agents and workflow runs in the work panel and in
  the agent's `tasks` tool, and can be stopped from there. (#523)

**Dependencies**

- Bump pypdf 6.14.2 → 6.15.0. (#521)
- Bump h2 4.3.0 → 4.4.1. (#520)

## 0.5.5 — 2026-08-06

### Highlights

- **Every step of a workflow run can now be opened.** A run told you *that* a
  step ran, how long it took and whether it passed — never what it actually
  did. The only thread back to the work was a session key printed as text, to
  be looked up by hand on disk. Clicking a step now opens a panel: an agent
  step shows its whole conversation, every tool call with its arguments **and**
  its result, and the model's reasoning where the provider returned it, drawn
  with the same blocks the chat uses. A script step shows the command it ran,
  its exit code and both streams. A step that keeps no record of its own — a
  sub-workflow, a parallel group — says so and points at the runs or branches
  that do. The panel opens from the executions screen and from the chat's work
  strip, so watching a run does not mean leaving the conversation. (#519)

- **A step still working shows its work as it happens.** The panel does not
  wait for the step to finish: a step's conversation is saved after every
  round, so the transcript fills in round by round while you watch, and the
  same panel simply stops moving once the step ends — it is the run's record
  afterwards, not a second screen. Opened from the chat it also names what the
  step is doing right now, down to the tool and the file or command it is
  working on. (#519)

- **A script step that worked used to leave nothing behind.** Its output only
  travelled onward to the next step and its errors were discarded, so a script
  that behaved was unreadable after the fact and a broken one left a stub. Runs
  now record what each script ran and everything it printed — including when it
  is killed by a timeout or a cancellation, where a hung script has usually
  already printed the very lines that explain where it got stuck. Stored
  secrets are stripped from all of it, the command line included. How much is
  kept is yours to set (`workflow.script_log_max_chars`). (#519)

## 0.5.4 — 2026-08-05

### Highlights

- **A mistyped `${secret:NAME}` no longer ships as the credential.** Only the
  exact form is a reference, and anything that was not one came back untouched
  — right for a real literal, but it meant a near miss like `{{secret:X}}`,
  `$secret:X` or a lowercase name was handed downstream as if it were the
  secret itself. A Sentry MCP server was spawned with the literal string
  `{{secret:SENTRY_AUTH_TOKEN}}` as its token and failed inside the server with
  an opaque authentication error, nothing pointing back at the config; the
  hunt that followed went through wrapper scripts and process arguments and
  never reached the brace that caused it. A dangling reference already failed
  loudly, and a mistyped one is no more usable, so it now fails the same way —
  naming the correct spelling, and for an MCP server naming the exact `env` or
  header key. The same error covers a reference embedded in a longer string
  (`Bearer ${secret:TOKEN}`), which durin never interpolated. (#517)

## 0.5.3 — 2026-08-04

### Highlights

- **Slack shows what it is doing instead of going quiet.** The reaction emoji
  is set once when a message arrives and the text stream only begins when the
  model finally writes prose, so a turn spending minutes on tool calls — an
  ordinary ticket investigation runs eight or more in a row — was
  indistinguishable from a bot that had crashed. Reasoning would have covered
  the gap, but Slack was the channel that never implemented it, so it was
  discarded even with `showReasoning` on. There is now a status line that says
  what is happening, and it is a *single* message per turn: it is edited in
  place as the work moves and is then taken over by the answer itself, rather
  than leaving one post per tool call in a channel people read. The reply never
  gets painted over by a late update, and a status line is never left stranded
  above the answer it announced. Turn it on per channel with
  `channels.slack.sendToolHints` (still off by default, since a hint stream is
  unwanted on some surfaces). (#514)

### Channels

- A streamed Slack reply resolves its destination the way a non-streamed one
  already did. `send` turned a `#channel` name, an `@handle` or a user id into
  a real conversation and `send_delta` did not, so a stream aimed at anything
  but a concrete conversation id would have posted nowhere. Nothing was losing
  messages over it — a streamed reply answers an inbound event, whose id is
  already concrete — but the asymmetry was one caller away from doing so. (#514)

## 0.5.2 — 2026-08-04

### Highlights

- **A long answer in Slack no longer disappears.** Slack caps an edited
  message at 4 000 characters — an order of magnitude below the 40 000 a new
  message may carry — and durin sized every edit with the larger number. Any
  streamed reply past 4 000 therefore failed every edit it attempted, and
  failed the same way three times, at which point the reply was dropped: a
  streamed turn suppresses the complete copy that would otherwise have been
  the fallback, so what stayed in the thread was whichever half-written
  preview happened to fit. A reply that outgrows an edit now rolls into a
  fresh message and keeps going, and the segments left behind are converted
  to Slack's formatting as they are frozen rather than stranded in raw
  Markdown. (#507)
- **And it survives Slack moving that limit.** The 4 000 is a claim about
  someone else's API, which is exactly what went stale to cause the above. So
  it is now a starting point, not a fact: a payload rejected for size halves
  the working budget, warns, and is delivered at the smaller size instead of
  being dropped. Any other Slack error still surfaces untouched — a revoked
  token is not mistaken for a long message. (#508)
- **A chat is labelled by what was last said in it.** The list sorts and dates
  a row by its most recent activity but was labelling it with the *first*
  message in the conversation. On a key that lives for weeks — a Slack channel
  accumulates indefinitely — those are different conversations, so a thread
  active this morning sat under "Today" wearing a greeting from a week ago.
  As a side effect the list no longer reads message bodies at all, on an
  endpoint the sidebar re-hits whenever any session changes. (#509)
- **The chat list stops hiding every channel conversation.** The sidebar's
  channel filter defaulted to web-only and reset on every page load, so Slack,
  Telegram and Discord chats vanished each time the page was refreshed, with
  nothing on screen indicating the list was filtered. The choice is now
  remembered. (#509)

### Models

- A reasoning model no longer fails the connection test for thinking. The
  dashboard's "Probar" button and `durin doctor --ping-model` send a
  deliberately tiny output budget, and a reasoning model can spend all of it
  before reaching visible text — so a model that worked perfectly well once
  saved was reported as returning an empty response. The check now passes on
  content, tool calls *or* reasoning. It also stopped reading a failure as
  success: providers return API errors as ordinary response text rather than
  raising, so a stalled stream used to ping green. (#502)

### API

- New `POST /api/v1/channels/post` (scope `channels:write`): post through a
  running channel *and* record it in the session that conversation belongs to.
  Workflow script nodes run as subprocesses and cannot reach the channel
  layer, so automation posts straight to the platform and the conversation
  ends up existing only there — an automated investigation nobody replied to
  left no chat at all, and a human answering it started from a blank session
  rather than continuing the work already posted. It records under the key the
  channel itself derives, so a later reply continues that same session. Where
  a loop's internal *status* goes is unchanged: it is still never reported to
  the external party a channel origin identifies. (#510)

## 0.5.1 — 2026-07-28

### Highlights

- **Restarting the box no longer counted as a loop failing.** 0.5.0 taught a
  loop run killed with its process to say `interrupted` and relaunch what never
  started — but only when the process died abruptly. A graceful
  `systemctl restart` cancelled the run instead, and it was recorded `error`
  with no reason: it counted toward the stuck-loop streak, so a loop could
  escalate because the machine was restarted rather than because it kept
  failing, and nothing was relaunched, so whatever triggered it went unserved.
  A run cut short by the gateway going down is now left alone for the next
  start's sweep, which finalizes it with a reason, reports it, and relaunches
  it when no work had started. A deliberate stop is still an error. (#497)
- **A `${secret:NAME}` reference is resolved everywhere a credential is read.**
  0.4.9 and 0.5.0 fixed this one site at a time; this release closes the sweep.
  `durin status` presented the reference string instead of the secret when
  probing a live gateway, and the cloud speech-to-text and text-to-speech
  services built their providers straight from the raw config value — so a
  credential kept out of the config file, the documented way, silently failed
  to authenticate. (#495, #499)

### Secrets

- The config write guard also rejects the dashboard's own mask, not just the
  tool-result redaction marker. Every web surface that displays a credential
  was audited for whether it could round-trip a mask back into storage. (#498)

### Memory

- A canonical entity page is one result again. The three retrieval arms
  disagreed on how to address it, so a single page arrived as two documents —
  taking two of the caller's result slots and splitting its score between
  them. (#496)

## 0.5.0 — 2026-07-28

### Highlights

- **A loop run that died with the gateway told nobody.** Two chat-fired runs
  were killed by gateway restarts; both manifests were rewritten to `error`
  with no `finished_at`, no reason, no log line and no notification. The agent
  that fired them sat waiting on a turn it could no longer influence, and the
  operator never learned either. Every loop run that ends now reports an
  outcome, and it goes back to whoever asked for the run — the conversation
  that fired it — falling back to the loop's `operator_channel` when nothing
  fired it interactively. An outcome that reaches nobody logs a warning
  instead of vanishing. (#493)
- **`interrupted` replaces the lie that a killed run had failed.** A run killed
  with its process did not fail — it never produced a result, so calling it
  `error` claimed work was tried and misread the goal-streak counter that
  decides when a loop is stuck. Interrupted runs are now their own terminal
  state, transparent to that streak and excluded from the convergence and
  escalation rates. When no workflow had started, the loop fires a replacement
  and names it; when work was already in flight it stops and reports the
  workflow run id, because steps may already have posted somewhere external.
  (#493)
- **Firing a loop from chat no longer holds the turn hostage.** `loops` with
  `action="fire"` ran the whole workflow inside the tool call, so the agent
  could not answer, and a restart mid-run killed the awaited call with nothing
  left behind. It now returns the run id immediately and the outcome arrives
  as a follow-up. (#493)
- **A rotated secret kept its scope, but durin said otherwise.** An agent was
  told a freshly rotated credential had `scope=none` and no longer announced it
  as an available environment variable, because the confirmation was built from
  the write request instead of from what was actually stored. The agent stopped
  trusting a working token and asked for it to be replaced. (#492)

### Loops

- Crash recovery moved off the file-only sweep thread onto the runtime, which
  is the only place that can deliver an outcome and fire a replacement. The
  relaunch decision is the existence of the workflow's manifest, not a count of
  completed nodes: a node is recorded only when it finishes, so a run killed
  inside its first node shows no nodes while being the likeliest to have
  already acted. (#493)
- Outcomes are never delivered into a counterpart's channel thread. That lane
  carries workflow-authored prose only; internal status and exception text stay
  on the operator side. (#493)
- A standing destination only hears actionable outcomes; a run somebody
  explicitly asked for reports back whatever happened, including success. (#493)
- Answering a run parked since before a gateway restart no longer risks the
  sweep finalizing it as interrupted while it is still running. (#493)

### Gateway and channels

- A `${secret:NAME}` reference in the websocket channel's static admin token is
  resolved before comparison. The reference string itself used to be the
  accepted password while the real secret was refused. (#490)
- A config that points at a secret which is not in the store now fails loudly
  instead of taking the whole HTTP surface down quietly: the gateway used to
  start, log a warning, and leave nothing listening — no dashboard, no API.
  (#491)

### Skills

- Feedback on a built-in skill has an exit again, and a curation pass is no
  longer lost. A "reviewed" chip that no longer suppresses anything is
  recognised as stale. In the skills list, a skill's name no longer collapses
  to zero width when its badges are crowded. (#489)

### Doctor

- `durin doctor` stops reporting a missing extra that durin no longer ships.
  The installed-extras list is append-only history, so any retired extra became
  a permanent warning with a suggested fix that could not work. (#488)

### Web UI

- Loop runs can show the `interrupted` state, in all nine locales, and an
  interrupted run's explanatory note is no longer styled as a failure. A run
  fired from a conversation now names that origin instead of rendering a blank
  row. (#493)

### Documentation

- The `loops` skill no longer tells agents that errors reach the operator —
  they never did, and an agent believing it is part of what made the incident
  invisible. It now describes outcome delivery, the non-blocking `fire`
  contract, and `interrupted`. (#493)

## 0.4.9 — 2026-07-27

### Highlights

- **A Slack channel could authenticate with the word `«redacted»`.** Reading a
  config file through a tool masked every credential-keyed field, including the
  ones holding a `${secret:NAME}` reference — a pointer, not a credential. An
  agent that read the config and wrote it back persisted that view, so
  `channels.slack.bot_token` ended up literally storing the redaction marker
  and the channel failed with `invalid_auth` while the secret store was
  untouched. References are now printed as themselves, and the single config
  write path refuses to persist a redaction marker into a credential field at
  all. Editing a channel's config also cycles the running channel, so a saved
  change takes effect without a gateway restart. (#482)
- **Plan mode stopped rejecting plans for being written in Spanish.** A plan
  had to carry an English `## Verification` heading; a plan that ended in
  `## Verificación` was refused and had to be written out again — and the retry
  came back shorter. Success criteria are now a separate argument, so nothing
  about the prose is inspected and a plan in any language is accepted. (#475)
- **A proposed plan is no longer sent again on every turn.** On channels
  without native rendering — Telegram, Slack, Discord, WhatsApp, email, Matrix
  — the full plan text was re-published at the end of each turn until you
  approved it. Leaving plan mode with `/mode` never stopped it, because only
  `/build` cleared the pending plan. Delivery now happens once, a revised plan
  is sent again, and `/mode` closes the plan it leaves behind. (#478)

### Security

- `${secret:NAME}` references survive redaction, and `save_config` rejects a
  credential-keyed field whose value is a redaction marker, naming the offending
  paths. A literal credential sitting next to a reference is still masked. (#482)
- Whole-skill saves through `POST /api/v1/skills/{name}/save` stamp an explicit
  `Actor: user` git trailer. The actor used to be inferred from the commit
  subject, which held only because the default rationale contained the words
  "via web" — dream's curation filters user edits by actor precisely so it does
  not silently revert work you did by hand. (#481)

### Channels

- A config write to `channels.<name>.<field>` cycles the running channel, so a
  live channel no longer keeps serving the settings it was built with. Stopped
  channels stay stopped. (#482)

### Plan mode

- Verification criteria are a required `verification` argument rather than a
  heading matched in the plan's prose; the plan file is still one markdown
  document. (#475)
- A rejected `exit_plan_mode` no longer renders a plan card with an approve
  button in the web UI, or leaves Approve/Refine rows in the TUI. Failed tool
  calls fold into the activity trace instead of being presented as something
  that happened. (#475)
- The plan-mode prompt no longer asks the model to repeat the whole plan in its
  next message — the channel already renders it. (#475)
- Leaving plan mode via `/mode` records the plan as cancelled instead of
  leaving its event open forever. (#478)

### Gateway

- `durin gateway restart` works again. The fallback that resolves which
  executable to re-invoke returned a single string with spaces, used as the
  program name of a shell-less spawn, so it was exec'd as one literal path and
  always failed. It also named a module that is not runnable. The resolver now
  returns argv parts and looks beside the running interpreter before giving up,
  which covers `sudo -u durin`, whose reduced PATH hides `~/.local/bin`. (#486)

### Providers

- The `local` extra and its in-process llama.cpp provider are removed. The
  provider could not emit tool calls, so it could never run the agent; local
  models are served through Ollama, LM Studio or vLLM, which speak the OpenAI
  API including tools. **If you installed `durin-agent[local]`, drop that
  extra** — it no longer exists. (#483)

### Memory

- `memory/history.jsonl` is documented and enforced as a write-only archive of
  the consolidator's raw output. Its reader half — a cursor-driven queue whose
  consumer was replaced by the per-session dream cursor — is gone. Nothing about
  what is written changes. (#479)

### Internal

- Six helpers whose replacements were already in use are removed, along with a
  websocket todos snapshot for an event that was never built. (#480, #484)
- Weekly vendored refreshes of the MCP floor and the model catalog. (#476, #477)

## 0.4.8 — 2026-07-24

### Highlights

- **A confirmation the agent writes for itself is no longer an approval.**
  Four tools that add or rewrite executable state — MCP servers, skills,
  skill edits, dependency installs — decided whether they had permission by
  reading a `confirm` field out of their own call arguments. A value the model
  writes can never be evidence that a person agreed, and the tools carrying it
  are available to cron jobs, dreams and workflows, where there is nobody to
  ask at all. Permission now comes from the context the run happens in, which
  only the runtime can set. With no one reachable the action does not run: it
  is recorded, and `durin approvals` shows what is waiting. (#473)
- **Loop triggers can finally say where a message came from and who sent it.**
  Channel triggers matched on four fixed text fields, so "only in this room"
  and "only app notifications, not people" were both inexpressible; on Slack
  app posts never arrived at all. Filters are now an open map over facts every
  channel populates under the same names, plus a per-channel bag for what has
  no cross-channel meaning. (#472)

### Security

- Privileged actions are gated by the execution context (the runtime-minted
  session key plus a live consumer able to deliver an answer); an unrecognised
  context counts as autonomous. Requests that cannot run are staged under
  `<workspace>/.approvals/` and listed by `durin approvals`. A policy of `auto`
  stays exempt — that authority was granted in configuration, ahead of the run.
  (#473)
- Blocking questions no longer wait on contexts that can never answer: the
  non-interactive list missed dreams, workflows and the dream supervisor, so an
  `ask_user_question` inside a dream sat for five minutes waiting for a reply
  that could not arrive. (#473)

### Channels

- Slack app and bot posts reach loop triggers, and `group_policy: mention` no
  longer hides them from a trigger that asked for them. (#472)

## 0.4.7 — 2026-07-24

### Memory

- The refine verdict cache no longer reopens settled pairs when the
  always_on pass re-ranks its pinned set: the `always_on` attribute is
  curation state, not identity content, and is now excluded from the
  judgment fingerprint. Found in the live verification of 0.4.6 (8 of 35
  cached pairs reopened by 10 overnight flag flips). (#470)

## 0.4.6 — 2026-07-24

### Highlights

- **The nightly dream stops re-doing last night's work.** Full dreams were
  running 2.5–3.5 hours, 90% of it in the dedup judge — ~600 standing entity
  pairs re-sent to the LLM every night, 83% of them the exact pairs already
  ruled "different" the night before. Settled verdicts are now remembered
  (keyed by both pages' actual content and the judge's identity), so a pair
  only returns to the LLM when something about it changes. Expected effect:
  refine drops from hours to minutes and aux-model token spend falls ~90%.
  (#468)
- **Entity descriptions stop being overwritten by the last document
  processed.** Document seeding and session discovery wrote each source's
  "significance" sentence — why the entity matters *to that source* — as the
  entity's body, and newest-wins precedence meant central entities were
  rewritten on every pass (one organization page: 18 rewrites in 4 days,
  ending as whichever document happened to be processed last). Significance
  now only fills an empty body; described entities keep their description
  while still accruing relations, aliases, and sources. (#467)

### Memory

- New field-patch kind `body_if_absent`, used by the document-seeding and
  discovery passes; the learnings write keeps `body_replace` (there the body
  is the item's content). (#467)
- Verdict cache in `memory/.refine_verdicts.json`: plain Tier-1 "different"
  verdicts are memoized against a fingerprint of judgment-bearing fields
  (source/provenance accrual does not reopen a settled pair) plus the judge
  template and model; cache hits emit `memory.absorb.skipped` with reason
  `cached_verdict`, so the hit rate is visible in telemetry. Borderline
  verdicts are never cached and user tombstones remain a separate, permanent
  mechanism. (#468)

## 0.4.5 — 2026-07-24

### Highlights

- **Every editable surface now has history.** Workflow edits made in the
  dashboard — save, delete, duplicate, rename — now commit to the version
  store like the agent's own edits always did, each mutation under its own
  subject instead of one coarse sweep. Loops, previously the last surface
  with no history at all, get the same treatment: every change from the
  webui, the agent, or the CLI is reviewable and reversible. (#459, #460)
- **A pipeline node that runs out of budget gets a second chance.** A work
  node that exhausted its turn budget used to force a synthesis and die if
  that synthesis failed schema validation — whether the run survived was a
  coin flip on how the final turn happened to phrase itself. Nodes can now
  declare `max_reentries` with a `reentry_prompt`, and the exhaustion path
  is schema-aware: the forced synthesis is asked for the structured payload
  directly instead of prose that may or may not contain it. (#461)
- **The gateway hands retained memory back to the OS.** A heavy failed run
  could leave the process holding gigabytes of freed-but-unreturned glibc
  arena pages — indistinguishable from a leak in the old telemetry (a live
  diagnosis found 3.8GB resident with ~190MB actually live). The periodic
  memory tick now reports the allocator's live-vs-retained split and, past
  a threshold of retained freed memory, calls `malloc_trim(0)` and records
  what came back. (#465)

### Workflows

- Renaming a workflow follows into the loops that run it, and deleting one
  refuses while a loop or a sub-flow node still references it — the same
  dependency barrier skills gained for dreams, applied to the workflow
  registry. (#464)
- The registry directories are guarded against generic file writes: registry
  content changes go through the services that version them. (#459)

### Memory

- Dream passes refuse autonomous changes to skills a workflow depends on:
  fuse can no longer remove a referenced source skill, and restructure asks
  before rewriting prose a work node injects into its prompt. (#463)

### Security

- The skill scanner correlates environment access with network reach instead
  of flagging every `os.environ` mention: a script reading a bucket name with
  no way to send it anywhere is no longer `caution`, while one reading a
  credential and calling out keeps the flag. (#462)

### Observability

- `gateway.memory` telemetry and `GET /api/v1/diagnostics/memory` carry
  `malloc_system_mb` / `malloc_in_use_mb` / `malloc_free_mb` (0.0 off
  glibc), separating "objects are growing" from "the allocator retains
  freed pages"; a trim emits `gateway.memory.trimmed` with the observed
  RSS before and after. (#465)

## 0.4.4 — 2026-07-23

### Highlights

- **Screens stop resetting under you.** Every few minutes the dashboard would
  silently reload whatever you were looking at — lists refetched, the selected
  item snapped back to the first one, and unsaved edits in the workflow editor
  were discarded. The bootstrap token is re-minted ahead of expiry, and that
  rotation was flowing through the view tree, remounting every screen's data
  on each cycle. The token now lives in the API layer, so a rotation is
  invisible to the interface. (#457)
- **Secrets survive concurrent writers.** A `durin secret rm` racing the
  gateway storing an OAuth token could silently lose one of the two writes:
  saving a secret store re-wrote an in-memory snapshot taken outside the
  cross-process lock. Saving is now reachable only from the locked mutators,
  so the lost update is structurally impossible rather than merely avoided.
  (#456)

### WebUI

- The freshest bootstrap token is held in the HTTP layer and substituted on
  every authenticated call, instead of being passed down as view state; the
  proactive pre-expiry refresh and the 401 re-auth path both update it. (#457)

### Security

- `SecretStore.save()` is no longer public: the five mutators persist inside
  the cross-process lock, and the seven call sites that re-saved a stale
  snapshot afterwards are gone. (#456)

### Dependencies

- `pypdf` 6.13.3 → 6.14.2. (#455)

## 0.4.3 — 2026-07-23

### Highlights

- **The workflow canvas now speaks the full engine model.** Runtime-resolved
  branch candidates draw as dashed edges (no more floating disconnected
  nodes), data-flow edges from `inputs_from` render with their own toggle,
  and cards surface titles, runtime-aware parallel summaries, personas, and
  badges for schemas, files, skills, and secrets. Routing nodes can declare a
  candidate pool that the runtime is contractually held to. (#451)
- **Memory-view polish from live use.** Graph labels are now chosen by local
  density — one per spatial cell, evenly spaced at every zoom, and a sparse
  region labels everything — instead of a global cap that picked a
  seemingly arbitrary subset in uniform regions. An open entity panel now
  follows the ego focus: drilling to another entity carries the panel along
  instead of leaving it stuck on the previous one. (#452, #453)

### WebUI

- Memory view preference migrated to a versioned key: a stored graph default
  from before the list-first redesign resets to the list once; choices made
  after the migration (including the graph) persist. (#452)
- A search-result click still deliberately opens the entity panel
  (jump-to-node); hub and loose-node drills never open a closed panel; a
  manual selection inside an ego is never overridden. (#453)

## 0.4.2 — 2026-07-23

### Highlights

- **The memory section now leads with what you touched last, not a map.**
  Memoria opens on the recency-sorted list (then cards, then graph); each
  entity's panel gains a "Related" mini graph — its 1-hop neighborhood,
  clickable to hop entity-to-entity, with "View in graph" jumping into the
  exploratory graph already centered there. The standalone graph defaults to
  the ungrouped view with the most-connected entities emphasized, and
  grouping (by structure or by type) is an explicit choice. (#449)
- **Entity importance is honest now.** The overview used to weigh entities by
  a mention count that is always zero on current workspaces; importance is
  now relation degree plus log-damped distinct-session evidence, so hubs
  reflect what durin actually knows and works with — and high-churn
  operational entities can't drown the structure as session volume grows.
  Noise stays hidden by default behind verifiable structural filters
  (sessions, phantoms, no-connections), never an inferred "importance". (#449)
- **Skill curation closes its loop.** Reviewing a gated skill now adopts it —
  the verdict clears the gate permanently and each finding carries a per-file
  acknowledgement — and invalid quarantined skills get a deterministic repair
  path instead of silent expulsion; broken frontmatter no longer ejects a
  gated skill or strands its suggestions. (#446, #447, #448)

### Memory

- `GET /api/v1/memory/graph/overview` accepts `groupBy=community|type`;
  cluster drills follow the active dimension, caches are kept per dimension,
  and bubble thresholds fit real relation-graph density. (#449)
- Overview and drill payloads carry the degree/session score as node weight,
  so radii and label priority track the live signal with no client
  contract change. (#449)

### WebUI

- Memory view: list-by-recency default, reordered switcher (Table, Cards,
  Graph), Related mini ego-graph in the entity panel, group-by selector,
  disconnected-nodes filter with honest counts — strings in all nine
  locales. (#449)

### Workflows

- Workflows and node ids can be renamed from the editor, with references
  rewritten consistently. (#445)

### MCP

- Transient `invalid_grant` responses during the OAuth code exchange are
  retried instead of failing the connection outright. (#443)

## 0.4.1 — 2026-07-23

### Highlights

- **Builtin workflows now follow upgrades.** Bundled workflow seeds used to
  freeze at install day; now they reconcile on every start with provenance
  tracking: a seed you never edited updates itself (committed to the workflow
  version history, so it is revertible), and a seed you customized surfaces a
  reviewable suggestion — a banner on the Workflows screen with the diff and
  apply/dismiss, plus a `durin doctor` notice — never a silent overwrite.
  Existing installs are adopted in place: untouched copies become tracked,
  diverged ones ask once. (#441)
- **Workflow parallelism is now a global setting, split by branch kind.**
  Settings → Concurrency gains a "Workflow branches" group: LLM branches
  (default 2, provider-bound) and script branches (default 4 — cheap, and
  they run under their own lane so they never queue behind LLM branches). A
  node-level `max_concurrency` remains honored as a uniform override, but
  templates and the editor no longer set one — width is configuration, not
  authoring. (#441)
- **The Executions screen was rebuilt as a master-detail view.** Runs on the
  left, the selected run's per-node detail on the right, nested sub-workflow
  runs expand inline, and node output renders as markdown. (#439)
- **The memory graph got a two-layer view built for scale.** A server-side
  clustered overview (semantic-only structure with outlier hubs and a bounded
  payload) replaces the single force-directed canvas that capped out on real
  workspaces, and the client drills from overview into cluster and
  neighborhood views with semantic zoom and constant-size labels — verified
  at 30x today's graph size. (#440)

### Memory

- New `GET /api/v1/memory/graph/overview`: uncapped aggregation, deterministic
  communities, display caps with a drillable overflow bubble, tree-signature
  cache. Sessions and phantoms never shape the structure. (#440)

### Workflows

- Seeding metadata files (`.seeds.json`, suggestions, tombstones) are
  invisible to workflow listings and the improvement pass. (#441)
- New API surface for seed suggestions: list, apply, dismiss. (#441)

### WebUI

- Executions: master-detail split with nested sub-runs and markdown output. (#439)
- Concurrency settings: workflow branch caps, editable live (en/es). (#441)
- Workflows screen: builtin-update banner with per-item diff. (#441)

## 0.4.0 — 2026-07-22

### Highlights

- **The workflow engine grew up as a pipeline engine.** Six improvements, all
  sourced from a real four-stage support-ticket pipeline running in
  production: a sub-workflow child's terminal status now reaches the parent
  (a pipeline can no longer "complete" past a stage that never ran — a child
  that pauses for input pauses the whole run resumably, a failed child aborts
  it naming the stage) (#431); a parallel node can select its branches at
  RUN time from a routing script's output (`branches_from`), ending the
  one-static-block-per-combination workaround (#431); script nodes may run
  as parallel branches, so a deterministic fetch can overlap an LLM analysis
  instead of serializing behind it (#433); a work or script node can be
  `detached` — launched off the critical path for side effects like
  persisting to memory, joined before the run finishes, and unable to sink
  the run if it fails (#435); and an aborted run can RESUME at its failed
  node with the exact input it had — a transient API error at one node no
  longer costs the whole pipeline again (#436).
- **Nodes now have real I/O contracts.** `inputs_from` composes a node's
  input from the labeled outputs of named earlier nodes (plus the current
  edge), so a script chain between producer and consumer no longer needs
  courier files; `output_schema` makes a node deliver a schema-validated
  payload through a forced tool call — a malformed payload is retried
  immediately inside the node with the exact validation error instead of
  costing a full downstream loop-back — and `output_file` has the ENGINE
  write the validated JSON into the working folder, so the file cannot be
  malformed. The bundled seed workflows' fan-out list producers all declare
  schemas now, ending the prose-wrapped-JSON-array bug class at the source.
  (#437)
- **A running workflow shows its work, live.** The chat's work strip and
  in-thread pill, the web UI's work panel, the Runs (executions) view, and
  the terminal UI all now name the node currently active, how long it has
  been running, which round of tool use it is on, and what it is doing right
  now (which tool, on what file or query) — the same picture on every
  surface. Once a workflow has completed runs to learn from, the executions
  view also shows each node's typical duration next to how long this pass
  actually took, which files a node produced, and how long a whole run of
  this workflow usually takes. (#428)
- **A run's progress is never lost.** Reload the page mid-run and the active
  node, its elapsed time, and its round are exactly where you left them. If
  the gateway itself restarts partway through a node, the rounds that node
  had already completed are preserved in its session instead of vanishing
  with the process. (#428)
- **Context compaction actually fires now — and shows its work.** The
  compaction trigger, its measured savings, and the resulting context state
  are visible instead of silent; trimmed session files become append-only
  archive history that stays searchable in-session instead of disappearing.
  (#425, #426, #427)

### Changes

- **Workflows** — child status propagation + sub-workflow `duration_s` in the
  parent trace (#431); `branches_from` runtime-selected parallel branches
  (#431); script nodes as parallel branches, with per-branch `exit_code` in
  the trace (#433); choose/union branch forks copy the run's working folder
  only — never the durin workspace around it (#432); `detached: true`
  launch-and-continue nodes (#435); failure resume: aborted manifests store
  the failed node and the exact upstream it received, and `resume_run_id`
  retries that node alone (#436); `inputs_from`, `output_schema` (forced
  `deliver` tool, server-side jsonschema validation, in-node retry) and
  engine-written `output_file` (#437); `input_files` land under their
  original basename — documented everywhere agents read (#431).
- **Seed workflows** — the five fan-out list producers (research-to-answer,
  brainstorming, review-changes, writing-plans, build-specs) declare
  `output_schema` (#437).
- **Web UI (workflow editor)** — third parallel mode (runtime-selected
  branches), script nodes selectable as branches, `detached` toggle,
  `inputs_from` checklist, `output_schema` editor with parse-on-blur and an
  `output_file` field; run-visibility surfaces from #428 across chat, panel
  and executions.
- **Sessions** — compaction trigger reachable, measured, and visible (#425);
  index-rebase-safe park (#426); file-cap trims become append-only archive
  history, searchable in-session (#427).
- **Dependencies** — `jsonschema` promoted from transitive to explicit core
  dependency (#437); pillow 12.3.0 (#424), setuptools 83.0.0 (#434), CI
  actions group (#430).

### Fixes

- **Concurrent workflow runs can no longer prune a live run's working folder.**
  Run folders are pruned to the most recent `workflow.keep_runs`, but the cut
  was by folder age alone — a long-running node freezes its folder's age, so
  enough runs starting during it could delete a mid-flight run's files out
  from under it. Runs that are still executing (or paused waiting for input,
  which resume into the same folder) are now exempt from pruning and don't
  consume retention slots, matching the protection run manifests already had.
  (#429)

## 0.3.4 — 2026-07-21

### Highlights

- **GLM stops answering the same question twice, and the provider path heals
  itself.** On a multi-step tool turn the assistant's own narration was being
  stripped from what the model saw on the next step, so models that narrate
  every step — GLM in particular — re-emitted the same acknowledgment over and
  over. Content now rides alongside tool calls the way the OpenAI standard
  intends. The same change hardens the OpenAI-compatible path: lone surrogate
  characters that reasoning models occasionally emit are scrubbed before they
  can crash the request, overloaded endpoints (Z.AI Coding Plan's "service
  temporarily overloaded") back off progressively instead of hammering, and a
  new reactive recovery strips a parameter an endpoint rejects and retries once
  — so a new model whose endpoint drops support self-heals without a
  hand-maintained list. (#422)
- **Skill authoring is now a governed boundary.** Authoring a skill goes through
  a draft → publish path with a registry write-lock and provenance instead of
  writing files straight into `skills/`. Agent-authored skills are attributed
  and no longer indistinguishable from an unverified external drop. (#419)
- **A calmer, more legible web dashboard.** The redundant top goal banner is
  gone; interactive tool blocks are toned to durin's palette; rich fenced-block
  previews (mermaid, vega-lite, sandboxed html/svg) get a real zoom inspector, a
  download, and hardened error handling instead of leaking a raw parse-error
  graphic; mermaid diagrams follow the durin theme; and the ask-user answer
  field auto-grows like the composer. (#411, #414, #415, #416, #417)
- **The agent can read its own changelog.** `CHANGELOG.md` now ships inside the
  installed package, and `durin changelog` prints the running version's entry
  (or `--all`, or a named version) so a running agent — or you — can check what
  changed. (#418)

### Changes

- **Providers** — assistant content is kept alongside `tool_calls`; lone UTF-16
  surrogates are scrubbed before the request is encoded; DeepSeek thinking-mode
  `reasoning_content` is padded with a space (V4 Pro rejects the empty string);
  overloaded endpoints use a wider retry backoff; a reactive strip-on-error
  recovery drops a rejected request parameter and retries once. (#422)
- **Skills** — governed authoring: draft → publish, registry lock, provenance,
  attributed agent-authored backstop. (#419)
- **CLI** — `durin changelog [--all | <version>]`, with `CHANGELOG.md` bundled
  in the installed package. (#418)
- **Web UI** — removed the top goal banner (#411); calmer interactive tool
  blocks (#414); rich-preview zoom / download / error hardening (#415);
  auto-growing ask-user field (#416); theme-aware mermaid diagrams (#417).
- **Tools** — PDFs are read via `pypdf` rather than the undeclared `pymupdf`.
  (#412)
- **Model data** — weekly automated refresh of the vendored model catalog
  (community sources + NVIDIA id ground truth). (#413)
- **Project** — a structured bug-report issue form that blocks blank issues
  (#420); dropped a dead docs pointer from the release workflow (#421).

## 0.3.3 — 2026-07-19

### Highlights

- **Background workers can finally see, read, and remember.** Sub-agents and
  workflow work nodes now get the image/audio interpretation bridges (when
  aux models are configured), document→markdown conversion, memory writes
  (entity upsert, document ingest, lineage reads), notebook editing, and a
  bounded `sleep` for polling external jobs. All of these were main-agent-only
  — mostly by omission, not decision. What stays out is now an explicit,
  commented policy: no user asking, no channel sends, no nested spawn or
  workflow runs, no cron/loop creation, no destructive memory ops, no skill
  self-modification. (#408)
- **The tool surface is now legible — to you and to the agent.** The `spawn`
  tool tells the delegating agent exactly what a sub-agent can and cannot do;
  the workflows skill spells out what `tools: "default"` contains; the
  workflow editor's mode dropdown lists your custom modes (previously
  hardcoded — custom modes, the mechanism for per-node tool allowlists, were
  unselectable); and the modes editor badges which tools are
  background-capable, so you can see which allowlist entries will actually
  reach a node or sub-agent. (#408, #409)
- **Workflow saves now warn about silent tool-surface surprises.** Saving a
  workflow (from the agent tools or the web editor) returns advisory warnings
  for a node `mode` that isn't a registered mode — at run time a typo silently
  falls back to `build`, i.e. FULL access — and for mode-allowlist entries
  that can never load in a work node. The save still succeeds; the surprise
  doesn't wait until run time. (#409)

### Changes

- **Agent core:** read-only additions (bridges, document conversion, entity
  and lineage reads, `sleep`) join the `plan`/`explore`/`read` mode
  allowlists, so a read-only verify node can inspect a screenshot without
  gaining write access; `sleep`'s "allowed in every mode" contract is now
  actually true. Aux bridge construction moved to a shared module
  (`durin/agent/aux_bridges.py`) — handles rebuild per spawn (hot-reload
  friendly) and are cached per workflow run.
- **API:** `GET /api/v1/tools` entries carry `background`; workflow save
  responses carry `warnings` (contract + typed client regenerated).
- **WebUI:** mode badges and save-warning notices localized across all nine
  languages.

## 0.3.2 — 2026-07-19

### Highlights

- **One embedding model for the whole system.** durin now runs a standing
  embedding service — a gateway-supervised loopback server holding a single
  warm model copy that every process shares (gateway, dream worker, TUI).
  Before, each process loaded its own ~0.5-1GB copy, and two coexisted during
  every dream. The service caches results by content hash, so re-indexing
  unchanged text costs zero compute — a big win on small servers. If the
  service isn't reachable, embedding quietly falls back to the previous
  per-process behavior: nothing ever stops working. (#406)
- **Voice engines no longer sit in memory unused.** Startup now only verifies
  the speech models are downloaded (~1.2GB of STT+TTS engines used to load
  into every gateway at boot — including headless servers that never speak).
  The engines load on first use and unload after 15 minutes idle
  (configurable; `0` keeps them resident for latency-sensitive setups). (#406)

### Changes

- **Memory:** `memory.embedding.isolation` gains `"service"` (the new
  default) with knobs `service_port` and `service_max_rss_mb`; the gateway
  supervises the server (respawn with backoff, RSS-cap restart, clean
  teardown). New telemetry: `memory.embedding.service_fallback`.
- **Voice:** new knobs `tts.idle_unload_s` and `transcription.idle_unload_s`
  (default 900); first-install model downloads are verified at boot and
  recorded under `~/.durin/voice-verified/`.

## 0.3.1 — 2026-07-19

### Highlights

- **The memory dream can no longer take down the host.** A production incident
  traced a full-box freeze to the dream's discovery pass feeding an entire
  session transcript into full-text search as a "query" — ~800MB of allocations
  per call, per session. Search queries are now hard-bounded at the router (any
  caller, any size), discovery passes a compact recent window, and the fatal
  input now costs ~3MB. (#402)
- **Runaway dreams die alone, not with the machine.** The dream worker runs in
  its own process group under an RSS watchdog that terminates the whole tree
  above a configurable cap, and reactive dreams skip spawning while system
  memory is tight — a killed or skipped dream simply retries on the next
  trigger. Every pass now reports its memory footprint, and the worker keeps
  its own rotating log so a long run is auditable instead of a black box. (#402)
- **No more ghost "running" workflows.** Run manifests record which process
  owns them; at boot and every few minutes, runs whose owner died are marked
  crashed immediately — no more six-hour grace during which the UI showed a
  live timer for a run killed by a restart. Poking a ghost with `tasks
  status/stop` repairs it on the spot with an honest answer. (#402)
- **Work strip above the composer:** background work (sub-agents and workflow
  runs) is visible at a glance while you chat, with live per-node progress.
  (#401)

### Changes

- **Memory:** vector-index maintenance in the nightly dream — the LanceDB
  table is compacted verify-or-rollback (one production table had accreted
  2,929 versions; maintenance shrank it 294MB → 2.6MB with search verified
  intact, rebuilding from current rows when the underlying library corrupts
  the vector read path). A search hit pointing at a missing entity page no
  longer aborts the pass; losing embedding-pool isolation now emits telemetry.
- **Workflows/loops:** ownership-based crash reconciliation (see highlights)
  applies to loop runs too, so a `single`-concurrency loop can't stay jammed
  behind a stale manifest.
- **Observability:** the gateway emits a periodic `gateway.memory` footprint
  event and serves `GET /api/v1/diagnostics/memory` on demand (RSS, child
  processes, threads, gc, host headroom); telemetry events emitted from
  background threads are no longer silently dropped.
- **Config:** new knobs `memory.dream.max_rss_mb` (worker-tree RSS cap;
  0 = automatic) and `memory.dream.min_available_mb` (reactive-dream
  memory floor; 0 = disabled).

## 0.3.0 — 2026-07-18

### Highlights

- **Script nodes can authenticate:** a workflow script node declares the stored
  secrets it needs (`"secrets": ["ZENDESK_API_TOKEN"]`) and they arrive as
  environment variables — so an authenticated `curl` stays a zero-token,
  instant script step instead of becoming a full agent turn. Injection requires
  the secret's `exec` scope grant, unresolvable names abort the run pre-flight
  naming the node, and script output is redacted against the secret store so a
  leaked credential can never persist into sessions or run records. (#399)
- **Workflows declare what they produce:** the output descriptor accepts an
  `artifacts` list — the files the run promises to leave in its working folder.
  Every node sees the contract while working, and promised files missing after
  completion are reported as a warning in the result, the manifest, and
  `tasks(status)`, so a composed pipeline learns the gap immediately instead of
  failing confusingly downstream. (#399)
- **No more sleep+status babysitting:** background workflow results were always
  push-delivered as a follow-up message, but the tool guidance taught the agent
  to poll with sleep+status loops — blocking the chat for minutes. The guidance
  now teaches the real contract (report the run, end the turn, the follow-up
  wakes you), and a deterministic backstop makes `sleep` remind the agent about
  running push-delivered work at wake time, correcting a polling loop on its
  first iteration. (#399)
- **Mid-run visibility for workflow runs:** the run manifest records the shared
  working folder from the first write plus per-node durations, and
  `tasks(status)` renders the folder path, each node's latest-pass duration,
  and a listing of the folder's current files — a live window onto a run's
  artifacts while it executes. (#399)

### Changes

- **Workflows:** script-node `secrets` field in the visual editor; declared
  artifacts editable on the Output canvas object (one `path | description` per
  line); secret-resolution errors point the agent at the `workflows` skill;
  `run_workflow`'s description now names multi-way `cases` routing and the
  `__needs_input__` terminal. (#399)
- **Skills:** the `workflows` skill teaches the background waiting contract,
  script-node secrets, and the declared-artifacts contract across its overview,
  authoring schema, and patterns. (#399)
- **Web UI:** scalable type-filter popover for the memory Entities toolbar.
  (#398)
- **CLI:** `durin status` counts entities, Library documents, and fragments
  separately. (#397)

## 0.2.0 — 2026-07-18

First stable release. Highlights: the memory Entities view family (graph,
cards, table) with Obsidian-style gestures and camera controls, MCP OAuth
tokens surviving gateway restarts, and session-entity graph edges drawn from
page provenance. Full pull-request list:
[v0.2.0 release notes](https://github.com/mmarmol/durin/releases/tag/v0.2.0).
