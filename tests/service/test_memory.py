"""SP1: MemoryService — focused unit tests.

Calls the service directly (no HTTP) using a tmp memory workspace seeded the
same way ``test_memory_entry_endpoints.py`` and ``test_graph_api_entries.py``
do.  Covers: a read (entry), the forget mutation (all 4 result/status cases),
an async (search, mocked backend), and a path-seg route (entity 404).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from durin.memory import graph as _graph
from durin.service.memory import (
    ForgetResult,
    MemoryDocumentQuery,
    MemoryDocumentsQuery,
    MemoryEntityQuery,
    MemoryEntryQuery,
    MemoryForgetCommand,
    MemoryResult,
    MemorySearchQuery,
    MemoryService,
    MemorySubgraphQuery,
)
from durin.service.principal import Principal
from durin.service.types import ForbiddenError, NotFoundError, ValidationFailedError

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _seed_entry(
    ws: Path,
    *,
    class_name: str,
    entry_id: str,
    body: str = "obs",
    entities: tuple[str, ...] = ("person:alice",),
) -> Path:
    ent_lines = (
        "entities:\n" + "".join(f"  - {e}\n" for e in entities)
        if entities
        else ""
    )
    fm = (
        f"id: {entry_id}\n"
        f"headline: {entry_id} headline\n"
        f"valid_from: 2026-05-30\n"
        f"{ent_lines}"
    )
    p = ws / "memory" / class_name / f"{entry_id}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\n{fm}---\n\n{body}\n", encoding="utf-8")
    return p


def _service(tmp_path: Path) -> MemoryService:
    return MemoryService(workspace_resolver=lambda: tmp_path)


# ---------------------------------------------------------------------------
# Read: entry (happy path + 404)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_entry_returns_payload(tmp_path: Path) -> None:
    _seed_entry(tmp_path, class_name="episodic", entry_id="obs-1", body="Alice loves rust")
    svc = _service(tmp_path)
    result = await svc.entry(MemoryEntryQuery(uri="memory/episodic/obs-1"), Principal.local())
    assert isinstance(result, MemoryResult)
    assert result.data["uri"] == "memory/episodic/obs-1"
    assert result.data["class_name"] == "episodic"
    assert "Alice loves rust" in result.data["body"]


@pytest.mark.asyncio
async def test_entry_raises_not_found(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    with pytest.raises(NotFoundError) as exc_info:
        await svc.entry(MemoryEntryQuery(uri="memory/episodic/ghost"), Principal.local())
    assert "ghost" in exc_info.value.message


# ---------------------------------------------------------------------------
# Write: forget — all 4 result/status cases
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_forget_archives_entry(tmp_path: Path) -> None:
    _seed_entry(tmp_path, class_name="episodic", entry_id="obs-2")
    svc = _service(tmp_path)
    result = await svc.forget(MemoryForgetCommand(uri="memory/episodic/obs-2"), Principal.local())
    assert isinstance(result, ForgetResult)
    assert result.result == "archived"
    assert not (tmp_path / "memory" / "episodic" / "obs-2.md").exists()
    assert (tmp_path / "memory" / "archive" / "episodic" / "obs-2.md").exists()


@pytest.mark.asyncio
async def test_forget_not_found(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    with pytest.raises(NotFoundError) as exc:
        await svc.forget(
            MemoryForgetCommand(uri="memory/episodic/nonexistent"), Principal.local()
        )
    assert exc.value.details["result"] == "not_found"


@pytest.mark.asyncio
async def test_forget_protected(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    with pytest.raises(ForbiddenError) as exc:
        await svc.forget(
            MemoryForgetCommand(uri="memory/entities/person/marcelo"), Principal.local()
        )
    assert exc.value.details["result"] == "protected"


@pytest.mark.asyncio
async def test_forget_invalid_uri(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    with pytest.raises(ValidationFailedError) as exc:
        await svc.forget(MemoryForgetCommand(uri="garbage"), Principal.local())
    assert exc.value.details["result"] == "invalid"


# ---------------------------------------------------------------------------
# Async read: search (mocked backend)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_calls_api(tmp_path: Path) -> None:
    fake_payload = {"results": [{"uri": "memory/episodic/x", "score": 0.9}]}
    fake_cfg = SimpleNamespace(
        workspace_path=tmp_path,
        memory=SimpleNamespace(enabled=False, embedding=SimpleNamespace(model="")),
    )
    with (
        patch("durin.config.loader.load_config", return_value=fake_cfg),
        patch(
            "durin.memory.graph_api.search_memory_api",
            new=AsyncMock(return_value=fake_payload),
        ),
    ):
        svc = _service(tmp_path)
        result = await svc.search(
            MemorySearchQuery(q="Alice", scope="all", level="warm", kinds="all"),
            Principal.local(),
        )
    assert isinstance(result, MemoryResult)
    assert result.data == fake_payload


@pytest.mark.asyncio
async def test_search_forwards_keywords(tmp_path: Path) -> None:
    """`MemorySearchQuery` accepts `keywords` and `svc.search` forwards it
    to `search_memory_api` — not just accepted and dropped."""
    fake_cfg = SimpleNamespace(
        workspace_path=tmp_path,
        memory=SimpleNamespace(enabled=False, embedding=SimpleNamespace(model="")),
    )
    with (
        patch("durin.config.loader.load_config", return_value=fake_cfg),
        patch(
            "durin.memory.graph_api.search_memory_api",
            new=AsyncMock(return_value={"results": []}),
        ) as mock_search,
    ):
        svc = _service(tmp_path)
        await svc.search(
            MemorySearchQuery(q="Alice", keywords="mmarmol@mxhero.com"),
            Principal.local(),
        )
    assert mock_search.await_args.kwargs["keywords"] == "mmarmol@mxhero.com"


# ---------------------------------------------------------------------------
# Path-seg route: entity 404
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_entity_raises_not_found(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    with pytest.raises(NotFoundError):
        await svc.entity(MemoryEntityQuery(ref="person:nobody"), Principal.local())


# ---------------------------------------------------------------------------
# Read: reference documents (the Library shelf) — list + detail + 404
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_documents_lists_ingested_references(tmp_path: Path) -> None:
    from durin.memory.reference import ingest_reference

    ingest_reference(tmp_path, "A Book", "# H\n\nbody.\n")
    svc = _service(tmp_path)
    result = await svc.documents(MemoryDocumentsQuery(), Principal.local())
    assert isinstance(result, MemoryResult)
    docs = result.data["documents"]
    assert len(docs) == 1
    assert docs[0]["title"] == "A Book"
    assert docs[0]["ref"] == "reference:a-book"


@pytest.mark.asyncio
async def test_document_detail_returns_payload(tmp_path: Path) -> None:
    from durin.memory.reference import ingest_reference

    ingest_reference(tmp_path, "A Book", "# Intro\n\nHello.\n", source="disk:/a.pdf")
    svc = _service(tmp_path)
    result = await svc.document(MemoryDocumentQuery(slug="a-book"), Principal.local())
    assert isinstance(result, MemoryResult)
    assert result.data["title"] == "A Book"
    assert result.data["source"] == "disk:/a.pdf"
    assert result.data["outline"] is None  # not distilled
    assert result.data["chunks_preview"]


@pytest.mark.asyncio
async def test_document_detail_raises_not_found(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    with pytest.raises(NotFoundError) as exc_info:
        await svc.document(MemoryDocumentQuery(slug="ghost"), Principal.local())
    assert "ghost" in exc_info.value.message


@pytest.mark.asyncio
async def test_documents_requires_memory_read(tmp_path: Path) -> None:
    restricted = Principal.remote(subject="t1", scopes=frozenset())
    svc = _service(tmp_path)
    with pytest.raises(ForbiddenError):
        await svc.documents(MemoryDocumentsQuery(), restricted)


# ---------------------------------------------------------------------------
# Scope enforcement: ForbiddenError when principal lacks the scope
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_entry_requires_memory_read(tmp_path: Path) -> None:
    restricted = Principal.remote(subject="t1", scopes=frozenset())
    svc = _service(tmp_path)
    with pytest.raises(ForbiddenError):
        await svc.entry(MemoryEntryQuery(uri="memory/episodic/x"), restricted)


@pytest.mark.asyncio
async def test_forget_requires_memory_write(tmp_path: Path) -> None:
    restricted = Principal.remote(subject="t1", scopes=frozenset())
    svc = _service(tmp_path)
    with pytest.raises(ForbiddenError):
        await svc.forget(MemoryForgetCommand(uri="memory/episodic/x"), restricted)


# ---------------------------------------------------------------------------
# Read: ego subgraph
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_graph_cache():
    _graph._clear_graph_cache()
    yield
    _graph._clear_graph_cache()


@pytest.mark.asyncio
async def test_subgraph_returns_ego_neighbourhood(tmp_path):
    _seed_entry(
        tmp_path,
        class_name="episodic",
        entry_id="obs-ego",
        entities=("person:alice", "person:bob"),
    )
    svc = _service(tmp_path)
    result = await svc.subgraph(
        MemorySubgraphQuery(ref="person:alice"), Principal.local()
    )
    assert result.data["focus"] == "person:alice"
    assert {n["id"] for n in result.data["nodes"]} >= {"person:alice", "person:bob"}


@pytest.mark.asyncio
async def test_subgraph_requires_memory_read(tmp_path):
    svc = _service(tmp_path)
    nobody = Principal.remote(subject="t1", scopes=frozenset())
    with pytest.raises(ForbiddenError):
        await svc.subgraph(MemorySubgraphQuery(ref="person:alice"), nobody)


# ---------------------------------------------------------------------------
# pins: a person's choice of what goes into every prompt
# ---------------------------------------------------------------------------


def _guidance(ws: Path, ref: str, text: str) -> None:
    from datetime import datetime, timezone

    from durin.memory.field_patch import FieldPatch
    from durin.memory.memory_writer import write_entity

    write_entity(ws, ref, [FieldPatch(kind="body_append", value=text, author="agent",
                 source_ref="s", at=datetime.now(timezone.utc))], create=True, name=ref)


@pytest.fixture
def pin_budget(monkeypatch):
    import durin.memory.pins as pins

    def _set(tokens: int) -> None:
        monkeypatch.setattr(pins, "configured_budget", lambda: tokens)
    _set(10_000)
    return _set


async def test_pinning_through_the_service_shows_in_the_overview_and_the_page(
        tmp_path: Path, pin_budget) -> None:
    from durin.service.memory import MemoryPinCommand

    _guidance(tmp_path, "stance:verify-first", "Verify before claiming.")
    svc = MemoryService(lambda: tmp_path)
    writer = Principal.local()

    out = await svc.set_pin(MemoryPinCommand(ref="stance:verify-first", pinned=True), writer)

    assert [(p.ref, p.owner) for p in out.pins] == [("stance:verify-first", "person")]
    assert out.budget == 10_000 and out.tokens == out.person_tokens > 0
    assert (await svc.pins(writer)).pins == out.pins
    detail = await svc.entity(MemoryEntityQuery(ref="stance:verify-first"), writer)
    assert detail.data["pin"] == {"eligible": True, "pinned": True, "owner": "person",
                                  "tokens": out.tokens}

    out = await svc.set_pin(MemoryPinCommand(ref="stance:verify-first", pinned=False), writer)
    assert out.pins == []


async def test_the_pin_route_answers_each_refusal_with_its_own_error(
        tmp_path: Path, pin_budget) -> None:
    from durin.service.memory import MemoryPinCommand
    from durin.service.types import ConflictError

    _guidance(tmp_path, "stance:a", "Guidance A, stated plainly.")
    _guidance(tmp_path, "stance:b", "Guidance B, stated plainly.")
    _guidance(tmp_path, "topic:billing", "How billing works.")
    svc = MemoryService(lambda: tmp_path)
    writer = Principal.local()

    with pytest.raises(NotFoundError):
        await svc.set_pin(MemoryPinCommand(ref="stance:missing", pinned=True), writer)
    with pytest.raises(ValidationFailedError):
        await svc.set_pin(MemoryPinCommand(ref="topic:billing", pinned=True), writer)
    from durin.memory.entity_page import EntityPage
    from durin.memory.pins import pin_cost

    room = pin_cost(EntityPage.from_file(
        tmp_path / "memory" / "entities" / "stance" / "a.md")) + 2
    pin_budget(room)
    await svc.set_pin(MemoryPinCommand(ref="stance:a", pinned=True), writer)
    with pytest.raises(ConflictError) as exc:
        await svc.set_pin(MemoryPinCommand(ref="stance:b", pinned=True), writer)
    assert exc.value.details["budget"] == room


async def test_pinning_needs_the_write_scope(tmp_path: Path, pin_budget) -> None:
    from durin.service.memory import MemoryPinCommand
    from durin.service.principal import Scope

    _guidance(tmp_path, "stance:a", "Guidance A.")
    svc = MemoryService(lambda: tmp_path)
    reader = Principal(subject="t", scopes=frozenset({Scope.MEMORY_READ.value}), kind="remote")

    with pytest.raises(ForbiddenError):
        await svc.set_pin(MemoryPinCommand(ref="stance:a", pinned=True), reader)
    assert (await svc.pins(reader)).pins == []


# ---------------------------------------------------------------------------
# rule proposals: a person decides each shorter version the dream proposed
# ---------------------------------------------------------------------------

_LONG_RULE = " ".join(f"Clause {i}: confirm the mailbox owner before any change."
                      for i in range(12))
_SHORT_RULE = "Confirm the mailbox owner before any change."


def _proposal(ws: Path) -> str:
    from durin.memory.pins import set_pin
    from durin.memory.rule_proposals import list_proposals, run_rule_proposals_pass

    _guidance(ws, "practice:mailbox-changes", _LONG_RULE)
    set_pin(ws, "practice:mailbox-changes", True, source="webui")

    class _Answer:
        text, finish_reason = _SHORT_RULE, "stop"

    run_rule_proposals_pass(ws, llm_invoke=lambda *a, **k: _Answer())
    return list_proposals(ws)[0]["id"]


async def test_accepting_a_rule_proposal_rewrites_the_pinned_rule(
        tmp_path: Path, pin_budget) -> None:
    from durin.service.memory import RuleProposalCommand, RuleProposalsQuery

    pid = _proposal(tmp_path)
    svc = MemoryService(lambda: tmp_path)
    writer = Principal.local()

    listed = await svc.rule_proposals(RuleProposalsQuery(), writer)
    assert [(p.id, p.ref, p.proposed) for p in listed.proposals] == [
        (pid, "practice:mailbox-changes", _SHORT_RULE)]

    pins = await svc.accept_rule_proposal(RuleProposalCommand(id=pid), writer)

    assert [p.ref for p in pins.pins] == ["practice:mailbox-changes"]
    assert pins.tokens == listed.proposals[0].tokens_after
    assert (await svc.rule_proposals(RuleProposalsQuery(), writer)).proposals == []
    with pytest.raises(NotFoundError):
        await svc.accept_rule_proposal(RuleProposalCommand(id=pid), writer)


async def test_a_stale_rule_proposal_is_refused_and_a_rejected_one_dropped(
        tmp_path: Path, pin_budget) -> None:
    from durin.service.memory import RuleProposalCommand, RuleProposalsQuery
    from durin.service.types import ConflictError

    pid = _proposal(tmp_path)
    svc = MemoryService(lambda: tmp_path)
    writer = Principal.local()
    _guidance(tmp_path, "practice:mailbox-changes", "Also: log every change.")

    with pytest.raises(ConflictError) as exc:
        await svc.accept_rule_proposal(RuleProposalCommand(id=pid), writer)
    assert exc.value.details == {"ref": "practice:mailbox-changes"}

    pid = _proposal(tmp_path)
    out = await svc.reject_rule_proposal(RuleProposalCommand(id=pid), writer)
    assert out.ok and out.ref == "practice:mailbox-changes"
    assert (await svc.rule_proposals(RuleProposalsQuery(), writer)).proposals == []
    with pytest.raises(NotFoundError):
        await svc.reject_rule_proposal(RuleProposalCommand(id=pid), writer)


async def test_deciding_a_rule_proposal_needs_the_write_scope(
        tmp_path: Path, pin_budget) -> None:
    from durin.service.memory import RuleProposalCommand, RuleProposalsQuery
    from durin.service.principal import Scope

    pid = _proposal(tmp_path)
    svc = MemoryService(lambda: tmp_path)
    reader = Principal(subject="t", scopes=frozenset({Scope.MEMORY_READ.value}), kind="remote")

    assert len((await svc.rule_proposals(RuleProposalsQuery(), reader)).proposals) == 1
    with pytest.raises(ForbiddenError):
        await svc.accept_rule_proposal(RuleProposalCommand(id=pid), reader)
    with pytest.raises(ForbiddenError):
        await svc.reject_rule_proposal(RuleProposalCommand(id=pid), reader)
