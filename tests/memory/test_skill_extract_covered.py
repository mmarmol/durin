"""Before a logged gap becomes a skill, the pass is shown the installed skills
nearest to it and has a way to close the gap against one — live, it saw the
catalog as names alone and authored skills for procedures existing ones
already covered under another name."""
import asyncio
import json

from durin.agent.skill_observations import (
    closed_gaps,
    log_observation,
    open_gaps,
    open_observations,
)
from durin.agent.tools.skill_gap_covered import SkillGapCoveredTool
from durin.memory.dream_passes import _build_skill_extract_tools, _skill_extract_messages

_DESCRIPTION = ("Answer support tickets that are product or specification questions "
                "rather than incidents, grounded in the documentation and the code.")


def _skill(ws, name="open-question-answering", description=_DESCRIPTION):
    d = ws / "skills" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\nSteps.\n",
        encoding="utf-8")


def _gap(ws, name="open-question-ticket-handling", occasions=2):
    sdir = ws / "sessions"
    sdir.mkdir(parents=True, exist_ok=True)
    for n in range(occasions):
        (sdir / f"s{n}.jsonl").write_text(
            json.dumps({"role": "user", "content": "a ticket asked a product question"}) + "\n",
            encoding="utf-8")
        log_observation(
            ws, skill=f"new:{name}", kind="gap",
            issue=f"ticket {n}: a product specification question was answered from the "
                  "documentation with no skill loaded",
            improvement="classify as a question, answer from the documentation, hand off",
            session=f"s{n}")


def _run(tool, **kwargs):
    return json.loads(asyncio.run(tool.execute(**kwargs)))


def test_the_pass_is_shown_the_skill_that_covers_a_gap_with_its_whole_description(tmp_path):
    _skill(tmp_path)
    for n in range(200):
        _skill(tmp_path, f"filler-{n:03d}", f"Unrelated procedure {n} about gardening.")
    _gap(tmp_path)
    user = _skill_extract_messages(tmp_path)[1]["content"]
    block = user.split("=== EXISTING SKILLS CLOSEST TO EACH GAP ===")[1].split("=== ")[0]
    assert "[new:open-question-ticket-handling]" in block
    assert f"- open-question-answering: {_DESCRIPTION}" in block


def test_a_gap_with_nothing_near_says_so(tmp_path):
    _gap(tmp_path, name="release-runbook")
    user = _skill_extract_messages(tmp_path)[1]["content"]
    assert "(no installed skill matches)" in user


def test_the_pass_can_search_the_installed_skills_and_close_a_gap_as_covered(tmp_path):
    names = set(_build_skill_extract_tools(tmp_path, fs=None, gap_names=["x"]).tool_names)
    assert {"memory_search", "skill_gap_covered", "skill_write"} <= names


def test_the_prompt_puts_an_existing_skill_before_a_new_one(tmp_path):
    _skill(tmp_path)
    _gap(tmp_path)
    system = _skill_extract_messages(tmp_path)[0]["content"]
    assert "skill_gap_covered" in system
    assert system.index("skill_gap_covered") < system.index("skill_acquire_seed")


def test_closing_a_gap_as_covered_ends_it_and_keeps_what_the_skill_lacks(tmp_path):
    _skill(tmp_path)
    _gap(tmp_path, occasions=3)
    tool = SkillGapCoveredTool(tmp_path, gap_names=["open-question-ticket-handling"])

    out = _run(tool, gap="new:open-question-ticket-handling", skill="open-question-answering",
               missing="hand the answer to the ticket owner in the thread")

    assert out["ok"] and out["covered_by"] == "open-question-answering"
    assert open_gaps(tmp_path) == []
    closed = closed_gaps(tmp_path)
    assert [g["covered_by"] for g in closed] == ["open-question-answering"]
    assert sorted(closed[0]["sessions"]) == ["s0", "s1", "s2"], "one record carries every sighting"
    improvements = [o for o in open_observations(tmp_path) if o["kind"] == "improvement"]
    assert [o["skill"] for o in improvements] == ["open-question-answering"]
    assert improvements[0]["improvement"] == "hand the answer to the ticket owner in the thread"


def test_a_gap_closed_as_covered_stays_closed_when_the_procedure_comes_back(tmp_path):
    """The recurrence that built the duplicates: every new ticket of the kind
    added an occasion to the open gap until it passed the bar."""
    _skill(tmp_path)
    _gap(tmp_path)
    _run(SkillGapCoveredTool(tmp_path, gap_names=["open-question-ticket-handling"]),
         gap="open-question-ticket-handling", skill="open-question-answering")
    again = log_observation(
        tmp_path, skill="new:open-question-ticket-handling", kind="gap",
        issue="another product question ticket, no skill loaded", improvement="same steps",
        session="s9")
    assert again.get("closed") is True
    assert open_gaps(tmp_path) == []
    assert _skill_extract_messages(tmp_path) is None, "nothing is handed to the pass again"


def test_it_closes_only_a_gap_it_was_handed_against_a_skill_that_exists(tmp_path):
    _skill(tmp_path)
    _gap(tmp_path)
    tool = SkillGapCoveredTool(tmp_path, gap_names=["open-question-ticket-handling"])
    assert "error" in _run(tool, gap="some-other-gap", skill="open-question-answering")
    assert "error" in _run(tool, gap="open-question-ticket-handling", skill="no-such-skill")
    assert len(open_gaps(tmp_path)) == 1
