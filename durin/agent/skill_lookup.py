"""Which installed skills are closest to a piece of text.

The dream decides two things about skills without the agent in the room: that
a procedure has no skill (the signal pass) and that a logged gap should become
one (the skill-extract pass). Both are a question about the catalog, and a
catalog does not fit a prompt once it grows — on a live instance with some 150
skills each one reached the signal pass as a name and twenty-odd characters of
its description, and the extractor saw names alone, so skills were authored for
procedures existing ones already covered. The agent itself does not read the
catalog either: it searches it. This is that search for the dream's passes —
the same pipeline ``memory_search`` runs with ``kinds="skill"`` — so "nothing
covers this" is checked against every skill however many there are, and the
few that come back are shown in full.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = ["closest_skills", "closest_skills_text"]

_URI_PREFIX = "skill/"
# A conversation or a gap's description is far longer than a search query: the
# words it uses most are the query, and ranking against the catalog discounts
# the ones every skill shares.
_MAX_TERMS = 200
_MIN_TERM_CHARS = 3
# How much of each SKILL.md body is ranked, and how a match in the name or
# the description counts against one in the body.
_BODY_CHARS = 16_000
_WEIGHTS = (3.0, 2.0, 1.0)
_WORD = re.compile(r"\w+", re.UNICODE)
# The index search takes a query, not a document: the end of a long text.
_INDEX_QUERY_CHARS = 2000


def _terms(text: str) -> list[str]:
    counts: dict[str, int] = {}
    for word in _WORD.findall(text.lower()):
        if len(word) >= _MIN_TERM_CHARS and not word.isdigit():
            counts[word] = counts.get(word, 0) + 1
    return sorted(counts, key=lambda w: (-counts[w], w))[:_MAX_TERMS]


def _ranked_from_files(workspace: Path, text: str, limit: int) -> list[str]:
    """Skill names ranked by BM25 over name, description and body, read from
    the SKILL.md files themselves — so it answers on a workspace whose search
    index is missing or behind, and for a skill written a moment ago."""
    from durin.memory.paths import walk_skills
    from durin.memory.skill_page import SkillPage

    terms = _terms(text)
    if not terms:
        return []
    rows = []
    for skill_md in walk_skills(workspace):
        page = SkillPage.from_file(skill_md)
        if page is None or page.disabled:
            continue
        rows.append((skill_md.parent.name, page.name or "", page.description or "",
                     (page.body or "")[:_BODY_CHARS]))
    if not rows:
        return []
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE VIRTUAL TABLE s USING fts5("
                   "slug UNINDEXED, name, description, body, "
                   "tokenize = \"unicode61 remove_diacritics 2\")")
        db.executemany("INSERT INTO s VALUES (?, ?, ?, ?)", rows)
        query = " OR ".join(f'"{term}"' for term in terms)
        found = db.execute(
            "SELECT slug FROM s WHERE s MATCH ? ORDER BY bm25(s, 0.0, ?, ?, ?) LIMIT ?",
            (query, *_WEIGHTS, limit)).fetchall()
    finally:
        db.close()
    return [slug for (slug,) in found]


def _ranked_from_index(workspace: Path, text: str, limit: int,
                       vector_index: object) -> list[str]:
    """Skill names from the search pipeline ``memory_search`` runs: with a
    vector index it finds a skill that says the same thing in other words, or
    in another language than the conversation's."""
    from durin.memory.scope import ScopePredicate
    from durin.memory.search_pipeline import run_search_pipeline

    result = run_search_pipeline(
        Path(workspace), text[-_INDEX_QUERY_CHARS:], vector_index=vector_index, limit=limit,
        scope=ScopePredicate.for_search("all", "skill"))
    names = []
    for hit in result.hits:
        uri = str(getattr(hit, "uri", "") or "")
        if uri.startswith(_URI_PREFIX):
            names.append(uri[len(_URI_PREFIX):].split("#", 1)[0].strip("/"))
    return names


def closest_skills(workspace: Path, text: str, *, limit: int = 5,
                   vector_index: object | None = None) -> list[tuple[str, str]]:
    """``(name, description)`` of the installed skills that best match ``text``,
    best first; empty when nothing matches.

    Search failing is never the caller's failure: the passes that ask go on
    with what they had before."""
    workspace = Path(workspace)
    text = (text or "").strip()
    if not text or limit <= 0:
        return []
    try:
        from durin.agent.skills_store import list_skills_info

        described = {str(info["name"]): " ".join(str(info.get("description") or "").split())
                     for info in list_skills_info(workspace)}
    except Exception as exc:  # noqa: BLE001
        logger.warning("closest_skills: cannot list skills: %s", exc)
        return []
    if not described:
        return []
    names: list[str] = []
    if vector_index is not None:
        try:
            names += _ranked_from_index(workspace, text, limit, vector_index)
        except Exception as exc:  # noqa: BLE001 — the files still answer
            logger.warning("closest_skills: index search unavailable: %s", exc)
    try:
        names += _ranked_from_files(workspace, text, limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("closest_skills: file search unavailable: %s", exc)
    found: list[tuple[str, str]] = []
    for name in names:
        # A skill removed since it was indexed is not a skill to point at.
        if name in described and name not in {n for n, _ in found}:
            found.append((name, described[name]))
        if len(found) >= limit:
            break
    return found


def closest_skills_text(workspace: Path, text: str, *, limit: int = 5,
                        vector_index: object | None = None) -> str:
    """:func:`closest_skills` as prompt lines, each skill with its whole
    description; ``""`` when there is none."""
    return "\n".join(
        f"- {name}: {description}" if description else f"- {name}"
        for name, description in closest_skills(
            workspace, text, limit=limit, vector_index=vector_index))
