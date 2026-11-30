"""closest_skills: the dream's way to ask "does a skill already cover this?"
of a catalog too large to read."""
from pathlib import Path

from durin.agent.skill_lookup import closest_skills, closest_skills_text


def _skill(ws: Path, name: str, description: str, body: str = "Steps.\n") -> None:
    d = ws / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\n{body}",
        encoding="utf-8")


def _catalog(ws: Path, filler: int = 0) -> None:
    _skill(ws, "open-question-answering",
           "Answer support tickets that are product or specification questions rather "
           "than incidents, grounded in the documentation and the code.")
    _skill(ws, "release-runbook", "Cut a release and publish its notes.")
    _skill(ws, "log-search", "Find a message in the mail logs by its queue identifier.",
           body="Query the partitioned table with the day and the sender domain.\n")
    for n in range(filler):
        _skill(ws, f"filler-{n:03d}", f"Unrelated procedure number {n} about gardening.")


def test_it_finds_the_skill_that_covers_a_described_procedure(tmp_path):
    _catalog(tmp_path)
    found = closest_skills(
        tmp_path, "A support ticket asked a product specification question and it was "
                  "answered from the documentation with no skill loaded")
    assert found[0][0] == "open-question-answering"
    assert found[0][1].startswith("Answer support tickets that are product")


def test_the_whole_description_comes_back_however_large_the_catalog(tmp_path):
    """The reason this exists: in a catalog of hundreds a prompt can carry
    each skill's name and little else, and the one that matters is unreadable."""
    _catalog(tmp_path, filler=300)
    found = closest_skills(tmp_path, "answer a product specification question on a ticket",
                           limit=3)
    assert len(found) <= 3
    assert ("open-question-answering",
            "Answer support tickets that are product or specification questions rather "
            "than incidents, grounded in the documentation and the code.") in found


def test_a_match_in_the_body_counts(tmp_path):
    _catalog(tmp_path)
    assert closest_skills(tmp_path, "partitioned table by sender domain")[0][0] == "log-search"


def test_it_needs_no_search_index_and_sees_a_skill_written_a_moment_ago(tmp_path):
    _catalog(tmp_path)
    assert not (tmp_path / ".durin").exists(), "no index was built for this workspace"
    _skill(tmp_path, "invoice-export", "Export the monthly invoices as a spreadsheet.")
    assert closest_skills(tmp_path, "monthly invoices spreadsheet")[0][0] == "invoice-export"


def test_accents_and_case_do_not_hide_a_match(tmp_path):
    _skill(tmp_path, "facturacion", "Exporta la facturación mensual a una hoja de cálculo.")
    assert closest_skills(tmp_path, "FACTURACION mensual")[0][0] == "facturacion"


def test_nothing_related_is_nothing_found(tmp_path):
    _catalog(tmp_path)
    assert closest_skills(tmp_path, "zzzz qqqq") == []
    assert closest_skills(tmp_path, "") == []
    assert closest_skills(tmp_path / "missing", "release") == []


def test_a_search_that_cannot_run_costs_the_caller_nothing(tmp_path, monkeypatch):
    import durin.agent.skill_lookup as lookup
    _catalog(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("index down")

    monkeypatch.setattr(lookup, "_ranked_from_index", boom)
    assert closest_skills(tmp_path, "cut a release", vector_index=object())[0][0] == "release-runbook"
    monkeypatch.setattr(lookup, "_ranked_from_files", boom)
    assert closest_skills(tmp_path, "cut a release") == []


def test_the_index_ranks_first_when_there_is_one(tmp_path, monkeypatch):
    """With a vector index the pipeline finds what words alone miss — the same
    thing said differently, or in another language than the skill's."""
    import durin.agent.skill_lookup as lookup
    _catalog(tmp_path)
    monkeypatch.setattr(lookup, "_ranked_from_index",
                        lambda ws, text, limit, vi: ["log-search", "gone-since-indexed"])
    found = closest_skills(tmp_path, "cut a release", vector_index=object())
    assert [n for n, _ in found][:2] == ["log-search", "release-runbook"]


def test_the_prompt_lines_carry_each_description(tmp_path):
    _catalog(tmp_path)
    assert closest_skills_text(tmp_path, "cut a release and publish notes") .startswith(
        "- release-runbook: Cut a release and publish its notes.")
    assert closest_skills_text(tmp_path, "zzzz") == ""
