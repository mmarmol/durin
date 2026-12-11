"""Tests for the extracted dream orchestration (durin/memory/dream_orchestrator.py)."""

from __future__ import annotations

import pytest

from durin.config.schema import Config, ModelPresetConfig


def _mk_stub(calls, name, ret):
    def f(*args, **kwargs):
        calls.append(name)
        return dict(ret)

    return f


@pytest.fixture()
def stubbed_passes(monkeypatch):
    """Stub every dream pass at its source module; return the call recorder."""
    calls: list[str] = []
    import durin.agent.skill_curation as skill_curation
    import durin.agent.skill_usage as skill_usage
    import durin.memory.always_on_dream as always_on_dream
    import durin.memory.distill_dream as distill_dream
    import durin.memory.dream_passes as dream_passes
    import durin.memory.model_resolve as model_resolve
    import durin.memory.relation_hygiene as relation_hygiene
    import durin.memory.rule_proposals as rule_proposals
    import durin.workflow.workflow_improve_dream as workflow_improve_dream

    monkeypatch.setattr(dream_passes, "dream_vector_index", lambda ws, cfg: None)
    monkeypatch.setattr(
        dream_passes,
        "run_extract_pass",
        _mk_stub(calls, "extract", {"sessions": 2, "entities": 3, "yielded": False}),
    )
    monkeypatch.setattr(
        dream_passes,
        "run_derived_from_pass",
        _mk_stub(calls, "derived_from", {"links": 1, "sessions": 1}),
    )
    monkeypatch.setattr(
        distill_dream,
        "run_distill_reference_pass",
        _mk_stub(calls, "distill", {"references": 0, "outlined": 0, "skipped": 0}),
    )
    monkeypatch.setattr(
        distill_dream,
        "run_seed_entities_pass",
        _mk_stub(calls, "seed", {"references": 0, "seeded_docs": 0, "entities": 0, "skipped": 0}),
    )
    monkeypatch.setattr(
        distill_dream,
        "run_curate_topics_pass",
        _mk_stub(calls, "topics", {"topics": 0}),
    )
    monkeypatch.setattr(
        dream_passes,
        "run_skill_extract_pass",
        _mk_stub(calls, "skill_extract", {"skills_touched": 4}),
    )
    monkeypatch.setattr(
        dream_passes,
        "run_refine_pass",
        _mk_stub(calls, "refine", {"merged": ["a", "b"], "kept_separate": []}),
    )
    monkeypatch.setattr(
        relation_hygiene,
        "run_consolidate_relations_pass",
        _mk_stub(calls, "relations", {"types_before": 0, "types_after": 0,
                                      "pages_changed": 0, "merged_duplicates": 0}),
    )
    monkeypatch.setattr(
        always_on_dream,
        "run_always_on_pass",
        _mk_stub(calls, "always_on", {"selected": 0, "tokens": 0}),
    )
    monkeypatch.setattr(
        rule_proposals,
        "run_rule_proposals_pass",
        _mk_stub(calls, "rule_proposals", {"pinned": 0, "asked": 0, "proposed": 0,
                                           "dropped": 0, "pending": 0, "duration_ms": 0}),
    )
    monkeypatch.setattr(
        workflow_improve_dream,
        "run_workflow_improve_pass",
        _mk_stub(calls, "workflow_improve", {"workflows": 0, "proposals": 0}),
    )
    monkeypatch.setattr(
        skill_curation,
        "curate_catalog",
        _mk_stub(calls, "curate", {"reviewed": 0, "applied": 5, "deferred": 0,
                                   "observations": {}}),
    )
    monkeypatch.setattr(
        skill_curation,
        "suggest_manual_skills",
        _mk_stub(calls, "suggest", {"reviewed": 0, "suggested": 0, "suppressed": 0}),
    )
    monkeypatch.setattr(skill_usage, "collect_recent_skill_calls", lambda *a, **k: [])

    # The memory preset as resolve_aux_preset returns one: the model with
    # its provider and limits.
    preset = ModelPresetConfig(model="test-model", provider="openai", context_window_tokens=32_768, max_tokens=4_096)
    monkeypatch.setattr(model_resolve, "resolve_aux_preset", lambda *a, **k: preset)
    return calls


def _cfg() -> Config:
    cfg = Config()
    cfg.memory.dream.distill_references_enabled = True
    cfg.memory.dream.seed_entities_from_docs_enabled = True
    cfg.memory.dream.curate_topics_enabled = True
    cfg.memory.dream.consolidate_relations_enabled = True
    cfg.memory.dream.skill_suggestions_enabled = True
    return cfg


def test_full_dream_order_summary_and_progress(stubbed_passes, tmp_path):
    from durin.memory.dream_orchestrator import run_full_dream

    events: list[dict] = []
    summary = run_full_dream(_cfg(), tmp_path, progress=events.append)

    assert stubbed_passes == [
        "extract",
        "derived_from",
        "distill",
        "seed",
        "topics",
        "skill_extract",
        "refine",
        "relations",
        "always_on",
        "rule_proposals",
        "workflow_improve",
        "curate",
        "suggest",
    ]
    assert summary == {
        "sessions": 2,
        "entities": 3,
        "merged": 2,
        "skills_created": 4,
        "skills_improved": 5,
    }
    assert events[0] == {"kind": "run_started"}
    assert events[-1] == {"kind": "run_finished", "ok": True}


def test_rule_proposals_follow_their_setting(stubbed_passes, tmp_path):
    from durin.memory.dream_orchestrator import run_full_dream

    cfg = _cfg()
    cfg.memory.dream.rule_proposals_enabled = False
    run_full_dream(cfg, tmp_path)

    assert "always_on" in stubbed_passes
    assert "rule_proposals" not in stubbed_passes


def test_the_session_summary_pass_is_sized_by_the_memory_model(stubbed_passes, tmp_path, monkeypatch):
    """The nightly pass's calls run on the memory model, so the dream sizes
    them by what that model takes: its window less its output ceiling and
    compaction's safety buffer."""
    from durin.agent.memory import Consolidator
    from durin.memory import session_summary_dream
    from durin.memory.dream_orchestrator import run_full_dream

    seen: list[dict] = []
    monkeypatch.setattr(
        session_summary_dream, "run_session_summary_pass",
        lambda *a, **k: seen.append(k) or {"sessions": 0, "written": 0, "skipped": 0, "duration_ms": 0},
    )
    run_full_dream(_cfg(), tmp_path, progress=lambda _e: None)

    assert [k["budget_tokens"] for k in seen] == [32_768 - 4_096 - Consolidator._SAFETY_BUFFER]


def test_skill_judges_see_the_finish_reason(stubbed_passes, tmp_path, monkeypatch):
    """Curation and suggestions are handed the provider's whole response, so
    an answer cut at the output limit reads as cut, not as a complete one."""
    import durin.agent.skill_curation as skill_curation
    import durin.memory.llm_invoke as llm_invoke
    from durin.memory.dream_orchestrator import run_full_dream

    judges: dict = {}

    def capture(name, ret):
        def f(*args, **kwargs):
            judges[name] = kwargs["judge"]
            return dict(ret)
        return f

    monkeypatch.setattr(skill_curation, "curate_catalog", capture(
        "curate", {"reviewed": 0, "applied": 0, "deferred": 0, "observations": {}}))
    monkeypatch.setattr(skill_curation, "suggest_manual_skills", capture(
        "suggest", {"reviewed": 0, "suggested": 0, "suppressed": 0}))
    monkeypatch.setattr(llm_invoke, "default_llm_invoke",
                        lambda prompt, **kw: llm_invoke.LLMResponse(
                            text='{"actions": [', finish_reason="length"))

    run_full_dream(_cfg(), tmp_path)

    assert judges["curate"]("p").finish_reason == "length"
    assert judges["suggest"]("p").finish_reason == "length"


def test_skill_reviews_get_the_passes_time_cap(stubbed_passes, tmp_path, monkeypatch):
    """Curation and suggestions honor memory.dream.max_seconds_per_run like
    every other dream pass."""
    import durin.agent.skill_curation as skill_curation
    from durin.memory.dream_orchestrator import run_full_dream

    caps: dict = {}

    def capture(name, ret):
        def f(*args, **kwargs):
            caps[name] = kwargs.get("max_seconds")
            return dict(ret)
        return f

    monkeypatch.setattr(skill_curation, "curate_catalog", capture(
        "curate", {"reviewed": 0, "applied": 0, "deferred": 0, "observations": {}}))
    monkeypatch.setattr(skill_curation, "suggest_manual_skills", capture(
        "suggest", {"reviewed": 0, "suggested": 0, "suppressed": 0}))
    cfg = _cfg()
    cfg.memory.dream.max_seconds_per_run = 1234

    run_full_dream(cfg, tmp_path)

    assert caps == {"curate": 1234, "suggest": 1234}


def test_full_dream_pass_failure_raises_after_finish_event(stubbed_passes, tmp_path, monkeypatch):
    import durin.memory.dream_passes as dream_passes
    from durin.memory.dream_orchestrator import run_full_dream

    def boom(*a, **k):
        raise ValueError("pass exploded")

    monkeypatch.setattr(dream_passes, "run_extract_pass", boom)

    events: list[dict] = []
    with pytest.raises(RuntimeError):
        run_full_dream(_cfg(), tmp_path, progress=events.append)
    assert events[0] == {"kind": "run_started"}
    assert events[-1] == {"kind": "run_finished", "ok": False}


def test_reactive_dream_extract_only(stubbed_passes, tmp_path):
    from durin.memory.dream_orchestrator import run_reactive_dream

    events: list[dict] = []
    summary = run_reactive_dream(
        _cfg(), tmp_path, trigger="session_close", progress=events.append
    )
    assert stubbed_passes == ["extract"]
    assert summary == {
        "sessions": 2,
        "entities": 3,
        "merged": 0,
        "skills_created": 0,
        "skills_improved": 0,
    }
    assert events[0] == {"kind": "run_started"}
    assert events[-1] == {"kind": "run_finished", "ok": True}


def test_dream_lock_exclusive(tmp_path):
    """A held dream lock rejects a second acquirer. cross_process_lock is
    reentrant per thread, so the contender must run on another thread (flock
    conflicts between distinct fds even within one process)."""
    import threading

    from durin.memory.dream_orchestrator import DreamAlreadyRunningError, dream_lock

    outcome: dict = {}

    def contender():
        try:
            with dream_lock(tmp_path):
                outcome["acquired"] = True
        except DreamAlreadyRunningError:
            outcome["rejected"] = True

    with dream_lock(tmp_path):
        t = threading.Thread(target=contender)
        t.start()
        t.join(timeout=10)
    assert outcome == {"rejected": True}


def test_reactive_dream_emits_rss_waypoints(stubbed_passes, tmp_path):
    """The 2026-07-18 worker ran 52 minutes with zero persisted signal about
    its memory. Pass boundaries now emit an rss waypoint (progress + telemetry)
    so a ballooning pass is attributable post-mortem."""
    from durin.memory.dream_orchestrator import run_reactive_dream

    events: list[dict] = []
    run_reactive_dream(
        _cfg(), tmp_path, trigger="post_compaction", progress=events.append
    )
    rss_events = [e for e in events if e.get("kind") == "rss"]
    assert rss_events, "expected at least one rss waypoint"
    assert rss_events[0]["phase"] == "extract"
    assert rss_events[0]["rss_mb"] > 0
    assert "children_mb" in rss_events[0]


def test_full_dream_emits_rss_waypoints(stubbed_passes, tmp_path):
    from durin.memory.dream_orchestrator import run_full_dream

    events: list[dict] = []
    run_full_dream(_cfg(), tmp_path, progress=events.append)
    phases = [e["phase"] for e in events if e.get("kind") == "rss"]
    assert "extract" in phases
    assert "refine" in phases


def test_the_refine_pass_gets_the_configured_judge_reasoning_effort(stubbed_passes, tmp_path, monkeypatch):
    import durin.memory.dream_passes as dream_passes
    from durin.memory.dream_orchestrator import run_full_dream

    seen: list[dict] = []
    monkeypatch.setattr(
        dream_passes, "run_refine_pass",
        lambda *a, **k: seen.append(k) or {"merged": [], "kept_separate": []},
    )
    cfg = _cfg()
    run_full_dream(cfg, tmp_path, progress=lambda _e: None)
    cfg.memory.dream.auto_absorb.judge_reasoning_effort = "low"
    run_full_dream(cfg, tmp_path, progress=lambda _e: None)

    assert [k["judge_reasoning_effort"] for k in seen] == [None, "low"]
