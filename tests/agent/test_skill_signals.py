"""Hindsight skill-signal extraction — the dream detects skill corrections/gaps
from a session's turns and feeds the observation queue (no agent initiative)."""
import json

from durin.agent.skill_observations import log_observation, open_observations
from durin.agent.skill_signals import (
    build_skill_signal_prompt,
    discover_skill_signals,
    parse_skill_signals,
)


def _stub(text):
    def inv(prompt, **kw):
        return text
    return inv


# --- parse_skill_signals ----------------------------------------------------

def test_parse_skill_signals_validates_and_normalizes_gap_prefix():
    raw = (
        "```json\n"
        '[{"skill":"git-helper","kind":"correction","issue":"step 2 wrong",'
        '"improvement":"prefer rebase"},'
        ' {"skill":"deploy","kind":"gap","issue":"no skill covers it",'
        '"improvement":"author a deploy flow"},'
        ' {"skill":"x","kind":"correction","issue":"","improvement":"y"},'
        ' {"skill":"z","kind":"bogus","issue":"i","improvement":"m"}]\n'
        "```"
    )
    # empty-field and bad-kind items dropped; gap normalized to new:<name>
    assert parse_skill_signals(raw) == [
        {"skill": "git-helper", "kind": "correction",
         "issue": "step 2 wrong", "improvement": "prefer rebase"},
        {"skill": "new:deploy", "kind": "gap",
         "issue": "no skill covers it", "improvement": "author a deploy flow"},
    ]


def test_parse_skill_signals_non_list_is_empty():
    assert parse_skill_signals('{"a": 1}') == []
    assert parse_skill_signals("no json here") == []


# --- build_skill_signal_prompt ----------------------------------------------

def test_build_prompt_includes_turn_indexed_loads_header():
    p = build_skill_signal_prompt(
        "the turns", [{"skill": "git-helper", "op": "read", "turn": 3}])
    assert "git-helper@3" in p
    assert "the turns" in p


def test_a_skill_loaded_with_skill_view_counts_as_loaded():
    """skill_view is the dedicated load tool; a skill it loaded must not look
    unloaded, or the pass reports a procedure that skill covers as a gap."""
    p = build_skill_signal_prompt(
        "the turns", [{"skill": "mxhero-support-api", "op": "view", "turn": 3}])
    assert "mxhero-support-api@3" in p
    assert "(none recorded)" not in p


def test_the_signal_pass_sees_the_catalog_and_open_gaps(tmp_path):
    """A gap is only for work no skill covers; the pass can only tell when it
    sees what exists, and can reuse an open gap's name for the same work."""
    skill = tmp_path / "skills" / "mxhero-support-api" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: mxhero-support-api\ndescription: Query mxHero APIs and "
                     "container logs in Athena\n---\n# API\n", encoding="utf-8")
    log_observation(tmp_path, skill="new:release-runbook", kind="gap",
                    issue="no skill covers releases", improvement="write one")
    prompts = []

    def _capture(prompt, **kw):
        prompts.append(prompt)
        return "[]"

    discover_skill_signals(tmp_path, "USER: trace this email", llm_invoke=_capture)

    assert "mxhero-support-api" in prompts[0]
    assert "container logs in Athena" in prompts[0]
    assert "release-runbook" in prompts[0]


def test_a_gap_logged_many_times_takes_one_line_of_the_open_gaps(tmp_path):
    """A recurring gap is one record per sighting. Listed record by record
    it filled the list, and a gap seen once was never shown — so it got a new
    name when it came back and never counted as seen twice."""
    from durin.agent.skill_signals import _OPEN_GAPS_SHOWN, _open_gaps_text

    log_observation(tmp_path, skill="new:release-runbook", kind="gap",
                    issue="no skill covers releases", improvement="write one",
                    session="websocket_first")
    for i in range(_OPEN_GAPS_SHOWN + 5):
        log_observation(tmp_path, skill="new:ticket-triage", kind="gap",
                        issue=f"ticket{i} customer{i} queue{i} reply{i} lookup{i} done by hand",
                        improvement="write one", session=f"slack_{i}")

    from durin.agent.skill_observations import open_observations
    assert len(open_observations(tmp_path)) > _OPEN_GAPS_SHOWN

    text = _open_gaps_text(tmp_path)

    assert text.count("ticket-triage") == 1
    assert "release-runbook" in text


def test_the_signal_pass_is_shown_turned_down_gaps_by_name(tmp_path):
    """Named afresh, a turned-down procedure would start over as a new gap."""
    from durin.agent.skill_observations import GAP_HANDOVERS, note_gap_handovers
    from durin.agent.skill_signals import _open_gaps_text

    for n in range(GAP_HANDOVERS):
        log_observation(tmp_path, skill="new:ticket-triage", kind="gap",
                        issue=f"case{n} step{n} queue{n} sorted{n} by hand",
                        improvement="write one", session=f"slack_{n}")
        note_gap_handovers(tmp_path, ["ticket-triage"])

    assert "- ticket-triage:" in _open_gaps_text(tmp_path)

    logged = discover_skill_signals(
        tmp_path, "USER: sort the queue", session="slack_9",
        llm_invoke=lambda prompt, **kw: '[{"skill": "new:ticket-triage", "kind": "gap", '
                                         '"issue": "sorted by hand again", "improvement": "x"}]')
    assert logged == []


def test_a_gap_named_after_an_existing_skill_becomes_an_improvement_on_it(tmp_path):
    skill = tmp_path / "skills" / "athena-boto3-query" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: athena-boto3-query\ndescription: run Athena SQL\n---\n# q\n",
                     encoding="utf-8")

    res = log_observation(tmp_path, skill="new:athena-boto3-query", kind="gap",
                          issue="needs a way to run Athena SQL", improvement="add defaults")

    assert res.get("ok"), res
    [rec] = open_observations(tmp_path)
    assert rec["skill"] == "athena-boto3-query"
    assert rec["kind"] == "improvement"


def test_prompt_keeps_most_recent_turns_when_truncating():
    # Corrections land at the END of an interaction, so truncation must keep the
    # tail, not the head (unlike entity discovery, which head-truncates).
    turns = "EARLY_MARKER " + ("x" * 13000) + " LATE_MARKER"
    p = build_skill_signal_prompt(turns, [])
    assert "LATE_MARKER" in p
    assert "EARLY_MARKER" not in p


# --- discover_skill_signals -------------------------------------------------

def test_discover_skill_signals_logs_observations(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    raw = ('[{"skill":"git-helper","kind":"correction",'
           '"issue":"used merge not rebase","improvement":"prefer rebase in step 2"}]')
    out = discover_skill_signals(
        ws, "USER: no, rebase\nTOOL: name: git-helper",
        skill_loads=[{"skill": "git-helper", "op": "read", "turn": 2}],
        llm_invoke=_stub(raw))
    assert len(out) == 1
    assert out[0]["skill"] == "git-helper"
    obs = open_observations(ws, skill="git-helper")
    assert len(obs) == 1
    assert obs[0]["kind"] == "correction"
    assert "rebase" in obs[0]["improvement"]


def test_discover_skill_signals_empty_turns_makes_no_call(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    def boom(prompt, **kw):
        raise AssertionError("LLM must not be called for empty turns")

    assert discover_skill_signals(ws, "   ", llm_invoke=boom) == []


# --- wiring: stage 3 of the extract dream -----------------------------------

def test_run_extract_for_session_logs_skill_signals(tmp_path):
    from durin.memory.extract_runner import run_extract_for_session

    ws = tmp_path / "ws"
    ws.mkdir()
    sdir = ws / "sessions"
    sdir.mkdir()
    p = sdir / "s1.jsonl"
    rows = [
        {"_type": "metadata", "key": "s1"},
        {"role": "user", "content": "do a git flow"},
        {"role": "assistant", "tool_calls": [
            {"function": {"name": "read_file",
                          "arguments": '{"path": "skills/git-helper/SKILL.md"}'}}]},
        {"role": "user", "content": "no, rebase not merge"},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    signal = ('[{"skill":"git-helper","kind":"correction",'
              '"issue":"used merge not rebase","improvement":"prefer rebase in step 2"}]')
    res = run_extract_for_session(
        ws, p, llm_invoke=_stub(signal), discover=False, skill_signals=True)
    assert res["skill_signals"]
    assert any(o["skill"] == "git-helper" for o in open_observations(ws))


def test_run_extract_for_session_skill_signals_off_logs_nothing(tmp_path):
    from durin.memory.extract_runner import run_extract_for_session

    ws = tmp_path / "ws"
    ws.mkdir()
    sdir = ws / "sessions"
    sdir.mkdir()
    p = sdir / "s2.jsonl"
    rows = [
        {"_type": "metadata", "key": "s2"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "ok"},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    def boom(prompt, **kw):
        raise AssertionError("no LLM call when both stages are off")

    res = run_extract_for_session(
        ws, p, llm_invoke=boom, discover=False, skill_signals=False)
    assert res["skill_signals"] == []
    assert open_observations(ws) == []


def test_a_catalog_larger_than_the_budget_still_names_every_skill(tmp_path):
    """A skill the pass cannot see reads as a gap. When the catalog outgrows
    its budget the descriptions shrink; no name is dropped."""
    from durin.agent.skill_signals import _CATALOG_CHARS, _catalog_text

    names = [f"procedure-number-{i:03d}-for-some-system" for i in range(150)]
    for name in names:
        skill = tmp_path / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: {'Does a long thing. ' * 20}\n"
                         f"---\n# {name}\n", encoding="utf-8")

    text = _catalog_text(tmp_path, budget=_CATALOG_CHARS)

    assert all(f"- {name}" in text for name in names)
    assert "not listed" not in text
    assert len(text) <= _CATALOG_CHARS


def _described_skills(ws, count):
    names = [f"procedure-number-{i:03d}-for-some-system" for i in range(count)]
    for name in names:
        skill = ws / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: {'Does a long thing. ' * 20}\n"
                         f"---\n# {name}\n", encoding="utf-8")
    return names


def test_the_catalog_budget_follows_the_memory_models_window(tmp_path, monkeypatch):
    """Live, a fixed 8,000 characters left each of ~150 skills about 26
    characters of description on a model with a million tokens of room, and
    the pass logged gaps for procedures those skills covered. The budget is a
    share of the model's window, never under the old floor."""
    import durin.agent.skill_signals as signals
    import durin.providers.factory as factory

    _described_skills(tmp_path, 150)
    whole = " ".join(("Does a long thing. " * 20).split())

    monkeypatch.setattr(factory, "preset_context_window", lambda config, preset: 1_000_000)
    assert signals._catalog_budget() == 150_000
    assert f"- procedure-number-007-for-some-system: {whole}" in signals._catalog_text(
        tmp_path).splitlines()

    monkeypatch.setattr(factory, "preset_context_window", lambda config, preset: 32_000)
    assert signals._catalog_budget() == signals._CATALOG_CHARS
    assert len(signals._catalog_text(tmp_path)) <= signals._CATALOG_CHARS


def test_the_skills_nearest_to_the_turns_are_shown_whole_whatever_the_catalogs_size(
        tmp_path, monkeypatch):
    """On a model too small for the whole catalog the list shrinks to names,
    and the skill that covers the conversation would be unreadable. The pass
    is also shown the few skills a search finds nearest to the turns, each
    with its whole description."""
    import durin.agent.skill_signals as signals

    _described_skills(tmp_path, 300)
    covering = tmp_path / "skills" / "open-question-answering" / "SKILL.md"
    covering.parent.mkdir(parents=True)
    description = ("Answer support tickets that are product or specification questions "
                   "rather than incidents, grounded in the documentation and the code.")
    covering.write_text(f"---\nname: open-question-answering\ndescription: {description}\n"
                        "---\n# Answering\n", encoding="utf-8")
    monkeypatch.setattr(signals, "_catalog_budget", lambda: signals._CATALOG_CHARS)
    prompts = []

    def _capture(prompt, **kw):
        prompts.append(prompt)
        return "[]"

    discover_skill_signals(
        tmp_path, "USER: this ticket is a product specification question, answer it from "
                  "the documentation\nASSISTANT: answered from the documentation",
        llm_invoke=_capture)
    closest = prompts[0].split(
        "SKILLS CLOSEST TO THIS CONVERSATION (name: whole description):")[1].split(
        "EXISTING SKILLS (name: what it covers):")[0]
    assert f"- open-question-answering: {description}" in closest
    catalog = prompts[0].split("EXISTING SKILLS (name: what it covers):")[1]
    assert f"- open-question-answering: {description}" not in catalog, (
        "this catalog is too large for whole descriptions; the search is what shows it")


def test_a_small_catalog_keeps_its_descriptions(tmp_path):
    from durin.agent.skill_signals import _catalog_text

    skill = tmp_path / "skills" / "release-runbook" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: release-runbook\ndescription: Cut a release and "
                     "publish its notes\n---\n# Release\n", encoding="utf-8")

    assert "- release-runbook: Cut a release and publish its notes" in _catalog_text(
        tmp_path).splitlines()


# --- a recurrence under another name counts as the same gap -------------------

def _gap_signal(name, issue="reconciled the two ledgers by hand again",
                improvement="export both ledgers, diff by invoice id, post the delta"):
    return json.dumps([{"skill": f"new:{name}", "kind": "gap",
                        "issue": issue, "improvement": improvement}])


def _signal_then_match(signal_reply, match_reply, calls=None):
    """The model behind the pass: the first prompt is the signal pass, a
    later one is the question about a flagged gap."""
    def inv(prompt, **kw):
        if calls is not None:
            calls.append(prompt)
        return match_reply if "GAPS ALREADY FLAGGED\n" in prompt and "NEW GAP\n" in prompt \
            else signal_reply
    return inv


def test_a_procedure_seen_again_under_another_name_counts_as_the_same_gap(tmp_path):
    from durin.agent.skill_observations import open_gaps

    log_observation(tmp_path, skill="new:ledger-reconciliation", kind="gap",
                    issue="compared the billing and payment ledgers by hand",
                    improvement="export both ledgers and diff by invoice id",
                    session="chat_first")

    logged = discover_skill_signals(
        tmp_path, "USER: the ledgers disagree again", session="chat_second",
        llm_invoke=_signal_then_match(_gap_signal("invoice-mismatch-audit"),
                                      "ledger-reconciliation"))

    assert [s["skill"] for s in logged] == ["new:ledger-reconciliation"]
    gaps = open_gaps(tmp_path)
    assert [g["skill"] for g in gaps] == ["new:ledger-reconciliation"]
    assert gaps[0]["occasions"] == 2


def test_the_question_carries_each_flagged_gaps_whole_procedure(tmp_path):
    procedure = "export both ledgers, " + "then check the next batch, " * 20 + "post the delta"
    log_observation(tmp_path, skill="new:ledger-reconciliation", kind="gap",
                    issue="compared the ledgers by hand", improvement=procedure,
                    session="chat_first")
    calls = []

    discover_skill_signals(
        tmp_path, "USER: the ledgers disagree again", session="chat_second",
        llm_invoke=_signal_then_match(_gap_signal("invoice-mismatch-audit"), "NONE", calls))

    assert len(calls) == 2
    assert procedure in calls[1]
    assert "invoice-mismatch-audit" in calls[1]


def test_a_different_procedure_stays_a_gap_of_its_own(tmp_path):
    from durin.agent.skill_observations import open_gaps

    log_observation(tmp_path, skill="new:ledger-reconciliation", kind="gap",
                    issue="compared the ledgers by hand", improvement="diff by invoice id",
                    session="chat_first")

    discover_skill_signals(
        tmp_path, "USER: rotate the signing key", session="chat_second",
        llm_invoke=_signal_then_match(_gap_signal("signing-key-rotation"), "NONE"))

    assert {g["skill"]: g["occasions"] for g in open_gaps(tmp_path)} == {
        "new:ledger-reconciliation": 1, "new:signing-key-rotation": 1}


def test_an_answer_that_names_no_flagged_gap_changes_nothing(tmp_path):
    from durin.agent.skill_observations import open_gaps

    log_observation(tmp_path, skill="new:ledger-reconciliation", kind="gap",
                    issue="compared the ledgers by hand", improvement="diff by invoice id",
                    session="chat_first")

    for reply in ("probably the ledger one", "some-other-gap", ""):
        discover_skill_signals(
            tmp_path, "USER: rotate the signing key", session="chat_second",
            llm_invoke=_signal_then_match(_gap_signal("signing-key-rotation"), reply))

    assert {g["skill"] for g in open_gaps(tmp_path)} == {
        "new:ledger-reconciliation", "new:signing-key-rotation"}


def test_a_failed_question_keeps_the_gap_under_its_own_name(tmp_path):
    from durin.agent.skill_observations import open_gaps

    log_observation(tmp_path, skill="new:ledger-reconciliation", kind="gap",
                    issue="compared the ledgers by hand", improvement="diff by invoice id",
                    session="chat_first")

    def inv(prompt, **kw):
        if "NEW GAP\n" in prompt:
            raise RuntimeError("endpoint down")
        return _gap_signal("signing-key-rotation")

    logged = discover_skill_signals(
        tmp_path, "USER: rotate the signing key", session="chat_second", llm_invoke=inv)

    assert [s["skill"] for s in logged] == ["new:signing-key-rotation"]
    assert len(open_gaps(tmp_path)) == 2


def test_no_question_is_asked_when_nothing_is_flagged_or_the_name_is_reused(tmp_path):
    calls = []
    discover_skill_signals(
        tmp_path, "USER: the ledgers disagree", session="chat_first",
        llm_invoke=_signal_then_match(_gap_signal("ledger-reconciliation"), "NONE", calls))
    assert len(calls) == 1          # nothing flagged yet

    discover_skill_signals(
        tmp_path, "USER: the ledgers disagree again", session="chat_second",
        llm_invoke=_signal_then_match(
            _gap_signal("ledger-reconciliation", issue="a second, differently worded sighting"),
            "NONE", calls))
    assert len(calls) == 2          # the pass reused the name itself


def test_a_turned_down_procedure_seen_under_another_name_opens_nothing(tmp_path):
    from durin.agent.skill_observations import GAP_HANDOVERS, note_gap_handovers, open_gaps

    for n in range(GAP_HANDOVERS):
        log_observation(tmp_path, skill="new:queue-sorting", kind="gap",
                        issue=f"case{n} step{n} queue{n} sorted{n} by hand",
                        improvement="write one", session=f"chat_{n}")
        note_gap_handovers(tmp_path, ["queue-sorting"])
    assert open_gaps(tmp_path) == []

    logged = discover_skill_signals(
        tmp_path, "USER: sort the queue", session="chat_9",
        llm_invoke=_signal_then_match(_gap_signal("backlog-triage"), "queue-sorting"))

    assert logged == []
    assert open_gaps(tmp_path) == []


def test_the_event_counts_the_gaps_recognised_under_another_name(tmp_path, monkeypatch):
    import durin.agent.tools._telemetry as tel

    events = []
    monkeypatch.setattr(tel, "emit_tool_event", lambda name, data: events.append((name, data)))
    log_observation(tmp_path, skill="new:ledger-reconciliation", kind="gap",
                    issue="compared the ledgers by hand", improvement="diff by invoice id",
                    session="chat_first")

    discover_skill_signals(
        tmp_path, "USER: the ledgers disagree again", session="chat_second",
        llm_invoke=_signal_then_match(_gap_signal("invoice-mismatch-audit"),
                                      "new:ledger-reconciliation"))

    data = [d for n, d in events if n == "memory.dream.skill_signals"][-1]
    assert data["gaps_matched"] == 1
    assert data["skills"] == ["new:ledger-reconciliation"]
