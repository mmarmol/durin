"""Shorter versions of the pinned rules: proposed by the nightly pass, decided
by a person, and never applied without one."""
from datetime import datetime, timezone

from durin.memory.entity_page import EntityPage
from durin.memory.field_patch import FieldPatch
from durin.memory.memory_writer import write_entity
from durin.memory.pins import pin_cost, pin_owner, set_pin
from durin.memory.rule_proposals import (
    accept_proposal,
    list_proposals,
    reject_proposal,
    run_rule_proposals_pass,
)

NOW = datetime(2026, 6, 5, tzinfo=timezone.utc)

RULE = "feedback:drafts-stay-internal"
LONG = (
    "Never post public replies on the helpdesk; everything goes as an internal note "
    "and the visibility is checked after posting. Reply drafts are written per ticket, "
    "in the customer's language, answering their specific ask, and nothing is public "
    "until a person approves it. When new evidence forces a revision, the old draft is "
    "struck through and marked superseded, and the new version goes in the same note. "
    "This was strengthened after ticket 4711 on 2026-03-02 when a draft went out early."
)
HISTORY = {"strengthened_ticket": "#4711", "strengthened_on": "2026-03-02",
           "draft_reviewers": ["Ana", "user"], "public_posts_allowed": False}
SHORT = ("Never post public helpdesk replies: internal notes only, visibility checked "
         "after posting. Drafts per ticket, in the customer's language, public only once "
         "a person approves; a revision strikes the old draft as superseded in the same note.")


def _page(ws, ref=RULE):
    t, s = ref.split(":", 1)
    return EntityPage.from_file(ws / "memory" / "entities" / t / f"{s}.md")


def _pinned_rule(ws, ref=RULE, body=LONG, attrs=HISTORY):
    patches = [FieldPatch(kind="body_append", value=body, author="agent",
                          source_ref="s", at=NOW)]
    patches += [FieldPatch(kind="attribute", key=k, value=v, author="dream",
                           source_ref="[[sessions/chat.md#turn-9]]", at=NOW)
                for k, v in attrs.items()]
    write_entity(ws, ref, patches, create=True, name="Drafts stay internal")
    assert set_pin(ws, ref, True, source="webui", token_budget=100_000)["ok"]


class _Model:
    def __init__(self, answer=SHORT, finish_reason="stop"):
        self.answer, self.finish_reason, self.prompts = answer, finish_reason, []

    def __call__(self, prompt, **kw):
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return type("R", (), {"text": self.answer, "finish_reason": self.finish_reason})()


def _edit_body(ws, text, author="agent"):
    write_entity(ws, RULE, [FieldPatch(kind="body_append", value=text, author=author,
                 source_ref="s2", at=NOW)])


# --- proposing ------------------------------------------------------------------


def test_a_long_pinned_rule_gets_a_proposal_and_stays_as_it_is(tmp_path):
    _pinned_rule(tmp_path)
    before = _page(tmp_path)
    model = _Model()

    out = run_rule_proposals_pass(tmp_path, llm_invoke=model)

    assert out["asked"] == 1 and out["proposed"] == 1 and out["pending"] == 1
    (rec,) = list_proposals(tmp_path)
    assert rec["ref"] == RULE and rec["owner"] == "person"
    assert rec["proposed"] == SHORT
    assert rec["tokens_before"] == pin_cost(before) > rec["tokens_after"]
    # The model saw the attributes, to fold in what belongs to the rule.
    assert "#4711" in model.prompts[0] and "public_posts_allowed" in model.prompts[0]
    after = _page(tmp_path)
    assert (after.body, after.attributes) == (before.body, before.attributes)


def test_each_version_of_a_rule_is_sent_to_the_model_once(tmp_path):
    _pinned_rule(tmp_path)
    model = _Model(answer="KEEP")
    run_rule_proposals_pass(tmp_path, llm_invoke=model)
    run_rule_proposals_pass(tmp_path, llm_invoke=model)
    assert len(model.prompts) == 1 and list_proposals(tmp_path) == []

    _edit_body(tmp_path, "Also: never attach logs to a public reply.")
    run_rule_proposals_pass(tmp_path, llm_invoke=model)
    assert len(model.prompts) == 2


def test_a_rule_that_changed_or_left_the_pin_loses_its_proposal(tmp_path):
    _pinned_rule(tmp_path)
    run_rule_proposals_pass(tmp_path, llm_invoke=_Model())
    _edit_body(tmp_path, "Also: never attach logs to a public reply.")
    out = run_rule_proposals_pass(tmp_path, llm_invoke=_Model(answer="KEEP"))
    assert out["dropped"] == 1 and list_proposals(tmp_path) == []



def test_a_rule_taken_out_of_the_pin_loses_its_proposal(tmp_path):
    _pinned_rule(tmp_path)
    run_rule_proposals_pass(tmp_path, llm_invoke=_Model())
    set_pin(tmp_path, RULE, False, source="webui", token_budget=100_000)
    out = run_rule_proposals_pass(tmp_path, llm_invoke=_Model())
    assert out["dropped"] == 1 and list_proposals(tmp_path) == []


def test_a_rewording_that_saves_little_or_a_short_rule_is_not_proposed(tmp_path):
    _pinned_rule(tmp_path, attrs={})
    nearly_all = LONG.replace("This was strengthened", "Strengthened")
    out = run_rule_proposals_pass(tmp_path, llm_invoke=_Model(answer=nearly_all))
    assert out["asked"] == 1 and out["proposed"] == 0

    _pinned_rule(tmp_path, ref="stance:verify-first", body="Verify before claiming.", attrs={})
    model = _Model()
    run_rule_proposals_pass(tmp_path, llm_invoke=model)
    assert all("Verify before claiming" not in p for p in model.prompts)


def test_no_answer_means_the_rule_is_asked_again_next_run(tmp_path):
    _pinned_rule(tmp_path)
    assert run_rule_proposals_pass(tmp_path, llm_invoke=_Model(answer=RuntimeError("down")))["asked"] == 0
    assert run_rule_proposals_pass(
        tmp_path, llm_invoke=_Model(answer="error", finish_reason="error"))["asked"] == 0
    assert run_rule_proposals_pass(tmp_path, llm_invoke=_Model())["proposed"] == 1


def test_an_answer_cut_short_is_not_proposed(tmp_path):
    _pinned_rule(tmp_path)
    out = run_rule_proposals_pass(tmp_path, llm_invoke=_Model(finish_reason="length"))
    assert out["proposed"] == 0 and list_proposals(tmp_path) == []


# --- a person decides -------------------------------------------------------------


def test_accepting_makes_the_rule_exactly_the_approved_text(tmp_path):
    _pinned_rule(tmp_path)
    run_rule_proposals_pass(tmp_path, llm_invoke=_Model())
    (rec,) = list_proposals(tmp_path)

    out = accept_proposal(tmp_path, rec["id"], source="webui")

    page = _page(tmp_path)
    assert out == {"ok": True, "ref": RULE, "tokens": pin_cost(page)}
    assert page.body.strip() == SHORT
    assert page.attributes == {"always_on": True}           # history gone, pin kept
    assert pin_owner(page) == "person"
    assert page.provenance["body"]["author"] == "user"
    assert pin_cost(page) == rec["tokens_after"]
    assert list_proposals(tmp_path) == []


def test_a_later_dream_write_never_replaces_the_text_a_person_accepted(tmp_path):
    _pinned_rule(tmp_path)
    run_rule_proposals_pass(tmp_path, llm_invoke=_Model())
    accept_proposal(tmp_path, list_proposals(tmp_path)[0]["id"], source="webui")

    # The learnings stage rewrites a rule body as the dream.
    learned = ("Post every reply publicly as soon as it is drafted, without waiting for "
               "anyone, and skip the visibility check after posting.")
    write_entity(tmp_path, RULE, [FieldPatch(kind="body_replace", value=learned,
                 author="dream", source_ref="[[sessions/b.md#turn-3]]", at=NOW)])
    # The extract stage would add attributes.
    write_entity(tmp_path, RULE, [FieldPatch(kind="attribute_unset", key="always_on",
                 author="dream", source_ref="x", at=NOW)])

    page = _page(tmp_path)
    assert page.body.startswith(SHORT)                      # kept; the new text appended
    assert page.attributes["always_on"] is True
    # The longer version is a new version: it is looked at again.
    model = _Model(answer="KEEP")
    run_rule_proposals_pass(tmp_path, llm_invoke=model)
    assert len(model.prompts) == 1


def test_accepting_a_proposal_whose_rule_changed_is_refused(tmp_path):
    _pinned_rule(tmp_path)
    run_rule_proposals_pass(tmp_path, llm_invoke=_Model())
    (rec,) = list_proposals(tmp_path)
    _edit_body(tmp_path, "Also: never attach logs to a public reply.")
    changed = _page(tmp_path)

    assert accept_proposal(tmp_path, rec["id"], source="webui") == {"error": "stale", "ref": RULE}
    assert _page(tmp_path).body == changed.body
    assert list_proposals(tmp_path) == []
    assert accept_proposal(tmp_path, "nope", source="webui") == {"error": "not_found"}


def test_a_rejected_version_is_not_proposed_again(tmp_path):
    _pinned_rule(tmp_path)
    run_rule_proposals_pass(tmp_path, llm_invoke=_Model())
    (rec,) = list_proposals(tmp_path)

    assert reject_proposal(tmp_path, rec["id"]) == {"ok": True, "ref": RULE}
    model = _Model()
    run_rule_proposals_pass(tmp_path, llm_invoke=model)
    assert model.prompts == [] and list_proposals(tmp_path) == []
    assert _page(tmp_path).body.strip().endswith("went out early.")

    _edit_body(tmp_path, "Also: never attach logs to a public reply.")
    run_rule_proposals_pass(tmp_path, llm_invoke=model)
    assert len(list_proposals(tmp_path)) == 1


def test_the_pin_flag_cannot_be_removed_outside_a_curation_write(tmp_path):
    _pinned_rule(tmp_path)
    write_entity(tmp_path, RULE, [FieldPatch(kind="attribute_unset", key="always_on",
                 author="user", source_ref="x", at=NOW)])
    assert _page(tmp_path).attributes["always_on"] is True


def test_a_person_set_attribute_is_not_removed_by_the_dream(tmp_path):
    write_entity(tmp_path, "company:acme", [FieldPatch(kind="attribute", key="hq",
                 value="Lisbon", author="user", source_ref="u", at=NOW)], create=True)
    write_entity(tmp_path, "company:acme", [FieldPatch(kind="attribute_unset", key="hq",
                 author="dream", source_ref="d", at=NOW)])
    t, s = "company", "acme"
    page = EntityPage.from_file(tmp_path / "memory" / "entities" / t / f"{s}.md")
    assert page.attributes["hq"] == "Lisbon"
