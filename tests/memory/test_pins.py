"""Who owns a pin, and every way a pin can change: the nightly pass, a
person's choice, the agent acting on a person's wish, a merge, a rename, an
unmerge, extraction, and a file edited by hand."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from durin.memory.absorption import EntityAbsorption
from durin.memory.always_on_dream import run_always_on_pass
from durin.memory.entity_page import EntityPage
from durin.memory.field_patch import FieldPatch
from durin.memory.memory_writer import write_entity
from durin.memory.pins import pin_cost, pin_overview, pin_owner, set_pin
from durin.memory.principal import list_always_on, mark_always_on

NOW = datetime(2026, 6, 5, tzinfo=timezone.utc)


def _rule(ws, ref, text, name=None):
    write_entity(ws, ref, [FieldPatch(kind="body_append", value=text, author="agent",
                 source_ref="s", at=NOW)], create=True, name=name or ref)


def _page(ws, ref):
    t, s = ref.split(":", 1)
    return EntityPage.from_file(ws / "memory" / "entities" / t / f"{s}.md")


def _cost(ws, ref):
    return pin_cost(_page(ws, ref))


def _long(n=40):
    return " ".join(f"Clause {i}: keep the answer short and to the point." for i in range(n))


# --- a person's choice stands --------------------------------------------------


def test_a_rule_a_person_pinned_stays_while_the_pass_refits_its_own(tmp_path):
    _rule(tmp_path, "feedback:reply-language", "Reply in the user's language.")
    _rule(tmp_path, "stance:verify-first", "Verify before claiming.")
    _rule(tmp_path, "practice:weekly-report", "Run the weekly report script.")
    budget = _cost(tmp_path, "feedback:reply-language") + _cost(tmp_path, "stance:verify-first")
    run_always_on_pass(tmp_path, token_budget=budget)

    out = set_pin(tmp_path, "practice:weekly-report", True, source="webui", token_budget=budget)

    assert out["ok"] and pin_owner(_page(tmp_path, "practice:weekly-report")) == "person"
    pinned = set(list_always_on(tmp_path))
    assert "practice:weekly-report" in pinned
    assert sum(_cost(tmp_path, r) for r in pinned) <= budget
    # The person's page was the last one written and still outlives every run.
    for _ in range(2):
        again = run_always_on_pass(tmp_path, token_budget=budget)
        assert again["changed"] == 0
        assert again["person"] == 1
        assert set(list_always_on(tmp_path)) == pinned


def test_a_rule_a_person_unpinned_is_never_pinned_by_the_pass_again(tmp_path):
    _rule(tmp_path, "stance:verify-first", "Verify before claiming.")
    run_always_on_pass(tmp_path, token_budget=10_000)
    assert list_always_on(tmp_path) == ["stance:verify-first"]

    out = set_pin(tmp_path, "stance:verify-first", False, source="webui", token_budget=10_000)

    assert out["ok"] and list_always_on(tmp_path) == []
    write_entity(tmp_path, "stance:verify-first", [FieldPatch(
        kind="body_replace", value="Verify before claiming, always.", author="agent",
        source_ref="s2", at=datetime.now(timezone.utc))])
    out = run_always_on_pass(tmp_path, token_budget=10_000)
    assert list_always_on(tmp_path) == [] and out["changed"] == 0


def test_the_pass_cannot_overwrite_a_persons_flag_and_reports_no_change(tmp_path):
    _rule(tmp_path, "stance:verify-first", "Verify before claiming.")
    set_pin(tmp_path, "stance:verify-first", True, source="webui", token_budget=10_000)

    assert mark_always_on(tmp_path, "stance:verify-first", False, create=False) is False
    assert list_always_on(tmp_path) == ["stance:verify-first"]


def test_pinning_writes_nothing_but_the_flag(tmp_path):
    path = tmp_path / "memory" / "entities" / "stance" / "mine.md"
    EntityPage(type="stance", name="Mine", body="Never invent facts.").save(path)
    _rule(tmp_path, "stance:other", "Be terse.")       # commits the hand-written page
    before = _page(tmp_path, "stance:mine")

    set_pin(tmp_path, "stance:mine", True, source="webui", token_budget=10_000)

    after = _page(tmp_path, "stance:mine")
    assert after.attributes["always_on"] is True
    assert after.updated_at == before.updated_at
    assert after.author == before.author == "user_authored"
    assert after.body == before.body


def test_a_person_takes_over_a_flag_the_pass_set(tmp_path):
    _rule(tmp_path, "stance:verify-first", "Verify before claiming.")
    run_always_on_pass(tmp_path, token_budget=10_000)
    assert pin_owner(_page(tmp_path, "stance:verify-first")) == "auto"

    set_pin(tmp_path, "stance:verify-first", True, source="webui", token_budget=10_000)

    assert pin_owner(_page(tmp_path, "stance:verify-first")) == "person"
    assert list_always_on(tmp_path) == ["stance:verify-first"]


def test_a_pin_that_does_not_fit_with_the_persons_other_pins_is_refused(tmp_path):
    _rule(tmp_path, "stance:a", "Guidance A, stated plainly.")
    _rule(tmp_path, "stance:b", "Guidance B, stated plainly.")
    budget = _cost(tmp_path, "stance:a") + 2
    assert set_pin(tmp_path, "stance:a", True, source="webui", token_budget=budget)["ok"]

    out = set_pin(tmp_path, "stance:b", True, source="webui", token_budget=budget)

    assert out["error"] == "over_budget" and out["budget"] == budget
    assert out["person_pins"] == [
        {"ref": "stance:a", "name": "stance:a", "tokens": _cost(tmp_path, "stance:a")}]
    assert list_always_on(tmp_path) == ["stance:a"]
    assert "always_on" not in _page(tmp_path, "stance:b").attributes
    # Taking one out makes room for the other.
    assert set_pin(tmp_path, "stance:a", False, source="webui", token_budget=budget)["ok"]
    assert set_pin(tmp_path, "stance:b", True, source="webui", token_budget=budget)["ok"]
    assert list_always_on(tmp_path) == ["stance:b"]


def test_only_guidance_pages_that_exist_can_be_pinned(tmp_path):
    _rule(tmp_path, "topic:billing", "How billing works.")
    assert set_pin(tmp_path, "topic:billing", True, source="webui")["error"] == "not_eligible"
    assert set_pin(tmp_path, "stance:missing", True, source="webui")["error"] == "not_found"
    assert not (tmp_path / "memory" / "entities" / "stance" / "missing.md").exists()


def test_a_persons_pin_is_kept_whatever_its_size_and_with_a_zero_budget_too(tmp_path):
    _rule(tmp_path, "practice:runbook", "Run the script.")
    _rule(tmp_path, "stance:verify-first", "Verify before claiming.")
    assert set_pin(tmp_path, "practice:runbook", True, source="webui", token_budget=10_000)["ok"]

    # The page grows past the per-rule ceiling and past the whole budget.
    write_entity(tmp_path, "practice:runbook", [FieldPatch(
        kind="body_replace", value=_long(120), author="agent", source_ref="s2",
        at=datetime.now(timezone.utc))])
    out = run_always_on_pass(tmp_path, token_budget=200)
    assert list_always_on(tmp_path) == ["practice:runbook"]     # nothing of the pass's fits
    assert out["over_budget"] is True and out["changed"] in (0, 1)

    out = run_always_on_pass(tmp_path, token_budget=0)
    assert list_always_on(tmp_path) == ["practice:runbook"]
    assert out["person"] == 1 and out["changed"] == 0


def test_the_overview_lists_every_pin_with_its_owner_and_the_shared_budget(tmp_path):
    _rule(tmp_path, "stance:mine", "Never invent facts.", name="Verified only")
    _rule(tmp_path, "stance:auto", "Be terse.", name="Terse")
    set_pin(tmp_path, "stance:mine", True, source="webui", token_budget=10_000)

    view = pin_overview(tmp_path, 10_000)

    assert [(p["ref"], p["owner"]) for p in view["pins"]] == [
        ("stance:mine", "person"), ("stance:auto", "auto")]
    assert view["pins"][0]["name"] == "Verified only"
    assert view["tokens"] == _cost(tmp_path, "stance:mine") + _cost(tmp_path, "stance:auto")
    assert view["person_tokens"] == _cost(tmp_path, "stance:mine")
    assert view["budget"] == 10_000 and view["over_budget"] is False


def test_a_flag_edited_by_hand_with_no_record_is_the_passes_to_manage(tmp_path):
    _rule(tmp_path, "practice:runbook", _long(120))
    path = tmp_path / "memory" / "entities" / "practice" / "runbook.md"
    page = EntityPage.from_file(path)
    page.attributes["always_on"] = True                 # typed into the file by hand
    page.save(path)

    assert pin_owner(_page(tmp_path, "practice:runbook")) == "auto"
    run_always_on_pass(tmp_path, token_budget=10_000)           # above the per-rule ceiling
    assert list_always_on(tmp_path) == []


# --- what a model extracts cannot move a pin -----------------------------------


@pytest.mark.parametrize("value", [True, False])
def test_an_extracted_attribute_named_after_the_flag_is_dropped(tmp_path, value):
    _rule(tmp_path, "stance:verify-first", "Verify before claiming.")
    set_pin(tmp_path, "stance:verify-first", not value, source="webui", token_budget=10_000)
    _rule(tmp_path, "stance:other", "Be terse.")

    for ref in ("stance:verify-first", "stance:other"):
        write_entity(tmp_path, ref, [
            FieldPatch(kind="attribute", key="always_on", value=value, author="dream",
                       source_ref="extract", at=datetime.now(timezone.utc)),
            FieldPatch(kind="attribute", key="scope", value="every reply", author="dream",
                       source_ref="extract", at=datetime.now(timezone.utc))])

    assert _page(tmp_path, "stance:verify-first").attributes["always_on"] is (not value)
    assert "always_on" not in _page(tmp_path, "stance:other").attributes
    assert _page(tmp_path, "stance:other").attributes["scope"] == "every reply"


# --- a merge carries the pin -----------------------------------------------------


def _absorb(ws, canonical, absorbed):
    absorber = EntityAbsorption(ws)
    absorber._get_alias_index().build()
    assert absorber.absorb(canonical, absorbed, reason="same rule")


def test_a_pinned_rule_absorbed_into_a_page_the_pass_left_out_stays_pinned(tmp_path):
    # The surviving page carries an "off" the pass wrote on a night the
    # budget was full; the absorbed one is pinned. The rule's text now lives
    # in the survivor, so the survivor is pinned.
    _rule(tmp_path, "feedback:short-answers", "Keep answers short.")
    _rule(tmp_path, "feedback:brevity", "Prefer brevity over detail.")
    mark_always_on(tmp_path, "feedback:brevity", True, create=False)
    mark_always_on(tmp_path, "feedback:brevity", False, create=False)
    mark_always_on(tmp_path, "feedback:short-answers", True, create=False)

    _absorb(tmp_path, "feedback:brevity", "feedback:short-answers")

    survivor = _page(tmp_path, "feedback:brevity")
    assert survivor.attributes["always_on"] is True and pin_owner(survivor) == "auto"
    assert "Keep answers short." in survivor.body
    out = run_always_on_pass(tmp_path, token_budget=10_000)
    assert list_always_on(tmp_path) == ["feedback:brevity"] and out["changed"] == 0


def test_when_the_merged_rule_no_longer_fits_the_last_one_pinned_leaves(tmp_path):
    _rule(tmp_path, "feedback:first", "Always state the source of a figure.")
    _rule(tmp_path, "feedback:short-answers", "Keep answers short.")
    _rule(tmp_path, "feedback:last", "Always close with the next step to take.")
    _rule(tmp_path, "feedback:brevity", "Prefer brevity over detail, in every reply.")
    for ref in ("feedback:first", "feedback:short-answers", "feedback:last"):
        mark_always_on(tmp_path, ref, True, create=False)

    _absorb(tmp_path, "feedback:brevity", "feedback:short-answers")
    # Room for the merged rule and one of the other two, not for all three.
    budget = _cost(tmp_path, "feedback:brevity") + _cost(tmp_path, "feedback:first") + 2
    assert budget < sum(_cost(tmp_path, r) for r in
                        ("feedback:brevity", "feedback:first", "feedback:last"))

    run_always_on_pass(tmp_path, token_budget=budget)
    assert set(list_always_on(tmp_path)) == {"feedback:first", "feedback:brevity"}
    assert run_always_on_pass(tmp_path, token_budget=budget)["changed"] == 0


def test_a_merge_keeps_a_persons_choice_from_either_page(tmp_path):
    # pinned by a person, absorbed into a page with no flag
    _rule(tmp_path, "stance:kept", "Never invent facts.")
    _rule(tmp_path, "stance:target", "Only state what was verified.")
    set_pin(tmp_path, "stance:kept", True, source="webui", token_budget=10_000)
    set_pin(tmp_path, "stance:target", False, source="webui", token_budget=10_000)
    _rule(tmp_path, "stance:plain", "State sources.")
    _absorb(tmp_path, "stance:plain", "stance:kept")
    assert pin_owner(_page(tmp_path, "stance:plain")) == "person"
    assert _page(tmp_path, "stance:plain").attributes["always_on"] is True

    # unpinned by a person; absorbing a rule the pass pinned does not pin it
    _rule(tmp_path, "stance:auto", "Be terse.")
    mark_always_on(tmp_path, "stance:auto", True, create=False)
    _absorb(tmp_path, "stance:target", "stance:auto")
    target = _page(tmp_path, "stance:target")
    assert target.attributes["always_on"] is False and pin_owner(target) == "person"
    run_always_on_pass(tmp_path, token_budget=10_000)
    assert "stance:target" not in list_always_on(tmp_path)


def test_a_merge_of_two_pages_with_no_flag_adds_none(tmp_path):
    _rule(tmp_path, "stance:a", "Guidance A.")
    _rule(tmp_path, "stance:b", "Guidance B.")
    _absorb(tmp_path, "stance:a", "stance:b")
    assert "always_on" not in _page(tmp_path, "stance:a").attributes


def test_a_merge_decided_in_the_review_queue_carries_the_pin_too(tmp_path):
    from durin.memory.pair_resolution import Resolution, apply_resolution

    _rule(tmp_path, "feedback:short-answers", "Keep answers short.")
    _rule(tmp_path, "feedback:brevity", "Prefer brevity over detail.")
    mark_always_on(tmp_path, "feedback:short-answers", True, create=False)

    apply_resolution(tmp_path, Resolution(kind="merge", survivor="feedback:brevity"),
                     "feedback:brevity", "feedback:short-answers", actor="user")

    assert _page(tmp_path, "feedback:brevity").attributes["always_on"] is True


def test_an_unmerge_gives_the_absorbed_rule_back_with_its_pin(tmp_path):
    from durin.memory.deletion import unmerge

    _rule(tmp_path, "feedback:short-answers", "Keep answers short.")
    _rule(tmp_path, "feedback:brevity", "Prefer brevity over detail.")
    set_pin(tmp_path, "feedback:short-answers", True, source="webui", token_budget=10_000)
    _absorb(tmp_path, "feedback:brevity", "feedback:short-answers")

    assert unmerge(tmp_path, "feedback:brevity", "feedback:short-answers")

    back = _page(tmp_path, "feedback:short-answers")
    assert back.attributes["always_on"] is True and pin_owner(back) == "person"
    out = run_always_on_pass(tmp_path, token_budget=10_000)
    assert {"feedback:short-answers", "feedback:brevity"} <= set(list_always_on(tmp_path))
    assert out["person"] == 2


def test_a_renamed_rule_keeps_its_pin_and_its_owner(tmp_path):
    from durin.memory.entity_rename import rename_entity

    _rule(tmp_path, "stance:verify-first", "Verify before claiming.")
    _rule(tmp_path, "stance:auto", "Be terse.")
    set_pin(tmp_path, "stance:verify-first", True, source="webui", token_budget=10_000)

    rename_entity(tmp_path, "stance:verify-first", "verified-only")
    rename_entity(tmp_path, "stance:auto", "terse")

    assert pin_owner(_page(tmp_path, "stance:verified-only")) == "person"
    assert pin_owner(_page(tmp_path, "stance:terse")) == "auto"
    assert set(list_always_on(tmp_path)) == {"stance:verified-only", "stance:terse"}
    assert run_always_on_pass(tmp_path, token_budget=10_000)["changed"] == 0


def test_a_deleted_pinned_rule_leaves_the_pin_without_breaking_the_pass(tmp_path):
    from durin.memory.deletion import delete_entity

    _rule(tmp_path, "stance:verify-first", "Verify before claiming.")
    _rule(tmp_path, "stance:other", "Be terse.")
    set_pin(tmp_path, "stance:verify-first", True, source="webui", token_budget=10_000)

    delete_entity(tmp_path, "stance:verify-first")

    out = run_always_on_pass(tmp_path, token_budget=10_000)
    assert list_always_on(tmp_path) == ["stance:other"] and out["person"] == 0


# --- the agent, on a person's wish ------------------------------------------------


def _tool(ws, monkeypatch, session_key, budget=10_000):
    import durin.memory.pins as pins
    import durin.telemetry.logger as tl
    from durin.agent.tools.memory_upsert_entity import MemoryUpsertEntityTool

    monkeypatch.setattr(tl, "current_telemetry",
                        lambda: SimpleNamespace(session_key=session_key) if session_key else None)
    monkeypatch.setattr(pins, "configured_budget", lambda: budget)
    return MemoryUpsertEntityTool(workspace=str(ws))


def test_the_agent_pins_a_rule_when_a_person_is_in_the_conversation(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, "websocket:chat-1")

    out = asyncio.run(tool.execute(ref="feedback:reply-language", name="Reply language",
                                   body="Always reply in Spanish.", pinned=True))

    assert out["pin"]["applied"] is True and out["pin"]["pinned"] is True
    page = _page(tmp_path, "feedback:reply-language")
    assert page.attributes["always_on"] is True and pin_owner(page) == "person"

    out = asyncio.run(tool.execute(ref="feedback:reply-language", pinned=False))
    assert out["pin"]["applied"] is True
    assert list_always_on(tmp_path) == []


@pytest.mark.parametrize("session_key", [
    "cron:weekly", "cron_dream", "workflow:run-1", "automation:a1", "subagent:x", None])
def test_no_pin_is_taken_from_a_run_with_no_person_in_it(tmp_path, monkeypatch, session_key):
    tool = _tool(tmp_path, monkeypatch, session_key)

    out = asyncio.run(tool.execute(ref="feedback:reply-language", name="Reply language",
                                   body="Always reply in Spanish.", pinned=True))

    assert out["committed"] is True                       # the page itself is written
    assert out["pin"]["applied"] is False
    assert "always_on" not in _page(tmp_path, "feedback:reply-language").attributes


def test_the_agent_is_told_why_a_pin_was_not_applied(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, "slack:C1", budget=30)
    asyncio.run(tool.execute(ref="stance:a", name="A", body="Guidance A, stated plainly.",
                             pinned=True))

    full = asyncio.run(tool.execute(ref="stance:b", name="B",
                                    body="Guidance B, stated at much greater length " * 4,
                                    pinned=True))
    assert full["pin"]["applied"] is False and "budget" in full["pin"]["reason"]
    # The person is asked to choose one to take out, so the agent gets the
    # list to show them: every rule they pinned, named, with what it costs.
    assert full["pin"]["pinned_by_person"] == [
        {"ref": "stance:a", "name": "A", "tokens": _cost(tmp_path, "stance:a")}]

    wrong =asyncio.run(tool.execute(ref="topic:billing", name="Billing", body="x", pinned=True))
    assert wrong["pin"]["applied"] is False and "feedback" in wrong["pin"]["reason"]


def test_a_call_without_the_argument_touches_no_pin(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, "websocket:chat-1")
    out = asyncio.run(tool.execute(ref="feedback:reply-language", name="Reply language",
                                   body="Always reply in Spanish."))
    assert out == {"ref": "feedback:reply-language", "committed": True}
