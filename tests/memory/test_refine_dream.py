from datetime import datetime, timezone

from durin.memory.entity_page import EntityPage
from durin.memory.field_patch import FieldPatch
from durin.memory.memory_writer import write_entity
from durin.memory.refine_dream import (
    add_flagged,
    add_tombstone,
    is_tombstoned,
    read_flagged,
    remove_flagged,
    run_refine,
)

NOW = datetime(2026, 6, 5, tzinfo=timezone.utc)


def _judge_stub(verdict, conf, counter=None):
    def inv(prompt, **kw):
        if counter is not None:
            counter["n"] += 1
        return (f"===VERDICT===\n{verdict}\n===CONFIDENCE===\n{conf}\n"
                f"===REASONING===\nstub reasoning\n===END===")
    return inv


def _two_dupes(ws):
    # two entities sharing the alias "mxHERO" -> a merge candidate
    write_entity(ws, "company:mxhero",
                 [FieldPatch(kind="alias", value="mxHERO", author="agent",
                             source_ref="s", at=NOW)], create=True, name="mxHERO Inc.")
    write_entity(ws, "company:mxhero_inc",
                 [FieldPatch(kind="alias", value="mxHERO", author="agent",
                             source_ref="s", at=NOW)], create=True, name="mxHERO Incorporated")


def test_tombstone_roundtrip(tmp_path):
    assert not is_tombstoned(tmp_path, "company:a", "company:b")
    add_tombstone(tmp_path, "company:b", "company:a")   # order-independent
    assert is_tombstoned(tmp_path, "company:a", "company:b")


def test_refine_merges_same(tmp_path):
    _two_dupes(tmp_path)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 96))
    assert out["merged"], out
    assert not (tmp_path / "memory/entities/company/mxhero_inc.md").exists()  # absorbed
    assert (tmp_path / "memory/entities/company/mxhero.md").exists()          # canonical


def test_refine_respects_tombstone(tmp_path):
    _two_dupes(tmp_path)
    add_tombstone(tmp_path, "company:mxhero", "company:mxhero_inc")
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 99))
    assert not out["merged"]
    assert any(s["reason"] == "tombstoned" for s in out["skipped"])
    assert (tmp_path / "memory/entities/company/mxhero_inc.md").exists()      # NOT merged


def test_refine_keeps_different(tmp_path):
    _two_dupes(tmp_path)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("different", 90))
    assert not out["merged"]
    assert out["kept_separate"]
    assert (tmp_path / "memory/entities/company/mxhero_inc.md").exists()


def test_refine_skips_user_managed(tmp_path):
    _two_dupes(tmp_path)
    p = tmp_path / "memory/entities/company/mxhero.md"
    page = EntityPage.from_file(p)
    page.author = "user_authored"                      # user opted to manage it
    p.write_text(page.to_markdown(), encoding="utf-8")
    counter = {"n": 0}
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 99, counter))
    assert any(s["reason"] == "user_managed" for s in out["skipped"])
    assert counter["n"] == 0                            # judge not reached
    assert not out["merged"]


def test_refine_merge_preserves_relations_and_attributes(tmp_path):
    # the canonical's relations + attributes must survive the absorb — the new
    # model carries the entity graph + structured facts on the page, and
    # _merge_pages used to drop them (data loss / G1).
    write_entity(tmp_path, "company:mxhero",
                 [FieldPatch(kind="alias", value="mxHERO", author="agent", source_ref="s", at=NOW),
                  FieldPatch(kind="relation", value={"to": "person:alex", "type": "founded_by"},
                             author="agent", source_ref="s", at=NOW),
                  FieldPatch(kind="attribute", key="hq", value="US",
                             author="dream", source_ref="s", at=NOW)],
                 create=True, name="mxHERO Inc.")
    write_entity(tmp_path, "company:mxhero_inc",
                 [FieldPatch(kind="alias", value="mxHERO", author="agent", source_ref="s", at=NOW)],
                 create=True, name="mxHERO Incorporated")
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 98))
    assert out["merged"]
    page = EntityPage.from_file(tmp_path / "memory/entities/company/mxhero.md")
    assert {"to": "person:alex", "type": "founded_by"} in page.relations
    assert page.attributes.get("hq") == "US"


def _set_created(ws, ref, dt):
    t, _, s = ref.partition(":")
    p = ws / "memory/entities" / t / f"{s}.md"
    page = EntityPage.from_file(p)
    page.created_at = dt
    p.write_text(page.to_markdown(), encoding="utf-8")


def test_refine_skips_pair_created_this_run(tmp_path):
    # Run-scoped quarantine: a pair created at/after the run start is the run's
    # own fresh output and is never merged this run.
    _two_dupes(tmp_path)
    _set_created(tmp_path, "company:mxhero", datetime(2026, 6, 10, tzinfo=timezone.utc))
    _set_created(tmp_path, "company:mxhero_inc", datetime(2026, 6, 10, tzinfo=timezone.utc))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 99),
                     run_started_at=datetime(2026, 6, 9, tzinfo=timezone.utc))
    assert not out["merged"]
    assert any(s["reason"] == "quarantine" for s in out["skipped"])
    assert (tmp_path / "memory/entities/company/mxhero_inc.md").exists()


def test_refine_merges_pair_predating_run(tmp_path):
    # Entities that existed before the run started are eligible immediately.
    _two_dupes(tmp_path)
    _set_created(tmp_path, "company:mxhero", datetime(2026, 6, 10, tzinfo=timezone.utc))
    _set_created(tmp_path, "company:mxhero_inc", datetime(2026, 6, 10, tzinfo=timezone.utc))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 99),
                     run_started_at=datetime(2026, 6, 11, tzinfo=timezone.utc))
    assert out["merged"]
    assert not (tmp_path / "memory/entities/company/mxhero_inc.md").exists()


def test_refine_no_cutoff_merges(tmp_path):
    # run_started_at=None disables the quarantine (standalone refine).
    _two_dupes(tmp_path)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 99), run_started_at=None)
    assert out["merged"]


# ---------------------------------------------------------------------------
# Tier-2 routing tests (Task 5)
# ---------------------------------------------------------------------------

def test_refine_tier2_escalates_unclear_and_merges(tmp_path, monkeypatch):
    """Tier-1 unclear@80 → escalate → same@97 → merged."""
    import durin.memory.refine_dream as rd

    _two_dupes(tmp_path)
    from durin.memory.absorb_judge import JudgeResult
    monkeypatch.setattr(rd, "_escalate_judge",
                        lambda ws, a, b, **kw: JudgeResult("same", 97, "confirmed same"))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("unclear", 80),
                     confidence_threshold=95, escalate_floor=70)
    assert out["merged"], out
    assert not (tmp_path / "memory/entities/company/mxhero_inc.md").exists()


def test_refine_tier2_escalates_unclear_and_keeps(tmp_path, monkeypatch):
    """Tier-1 unclear@80 → escalate → different@85 → kept."""
    import durin.memory.refine_dream as rd

    _two_dupes(tmp_path)
    from durin.memory.absorb_judge import JudgeResult
    monkeypatch.setattr(rd, "_escalate_judge",
                        lambda ws, a, b, **kw: JudgeResult("different", 85, "not the same"))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("unclear", 80),
                     confidence_threshold=95, escalate_floor=70)
    assert not out["merged"], out
    assert out["kept_separate"]


def test_refine_tier2_escalates_same_in_borderline_window(tmp_path, monkeypatch):
    """Tier-1 same@75 (in [floor, threshold)) → escalate → same@97 → merged."""
    import durin.memory.refine_dream as rd

    _two_dupes(tmp_path)
    from durin.memory.absorb_judge import JudgeResult
    monkeypatch.setattr(rd, "_escalate_judge",
                        lambda ws, a, b, **kw: JudgeResult("same", 97, "confirmed"))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 75),
                     confidence_threshold=95, escalate_floor=70)
    assert out["merged"], out


def test_refine_tier2_no_escalation_when_floor_zero(tmp_path, monkeypatch):
    """escalate_floor=0 disables Tier-2; unclear@80 → kept (old behavior)."""
    import durin.memory.refine_dream as rd

    _two_dupes(tmp_path)
    called = {"n": 0}

    def _fake_escalate(ws, a, b, **kw):
        called["n"] += 1
        from durin.memory.absorb_judge import JudgeResult
        return JudgeResult("same", 97, "should not be called")

    monkeypatch.setattr(rd, "_escalate_judge", _fake_escalate)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("unclear", 80),
                     confidence_threshold=95, escalate_floor=0)
    assert called["n"] == 0
    assert not out["merged"]
    assert out["kept_separate"]


def test_refine_tier2_no_escalation_same_above_threshold(tmp_path, monkeypatch):
    """same@97 >= threshold → merges directly, no escalation."""
    import durin.memory.refine_dream as rd

    _two_dupes(tmp_path)
    called = {"n": 0}

    def _fake_escalate(ws, a, b, **kw):
        called["n"] += 1
        from durin.memory.absorb_judge import JudgeResult
        return JudgeResult("same", 99, "should not be called")

    monkeypatch.setattr(rd, "_escalate_judge", _fake_escalate)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 97),
                     confidence_threshold=95, escalate_floor=70)
    assert called["n"] == 0
    assert out["merged"]


def test_refine_tier2_same_merges_at_its_own_floor(tmp_path, monkeypatch):
    """Tier-1 same@75 → escalate → same@85: below the cheap judge's 95 but at
    or above the investigating judge's own floor (80) → merged."""
    import durin.memory.refine_dream as rd
    _two_dupes(tmp_path)
    from durin.memory.absorb_judge import JudgeResult
    monkeypatch.setattr(rd, "_escalate_judge",
                        lambda ws, a, b, **kw: JudgeResult("same", 85, "investigated: same"))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 75),
                     confidence_threshold=95, escalate_floor=70,
                     tier2_confidence_threshold=80)
    assert out["merged"] and out["merged"][0]["confidence"] == 85
    assert rd.read_flagged(tmp_path) == []


def test_refine_tier2_same_below_its_floor_is_flagged(tmp_path, monkeypatch):
    """Tier-2 same@75 with the Tier-2 floor at 80 → not merged, flagged for review."""
    import durin.memory.refine_dream as rd
    _two_dupes(tmp_path)
    from durin.memory.absorb_judge import JudgeResult
    monkeypatch.setattr(rd, "_escalate_judge",
                        lambda ws, a, b, **kw: JudgeResult("same", 75, "leaning same"))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 72),
                     confidence_threshold=95, escalate_floor=70,
                     tier2_confidence_threshold=80)
    assert not out["merged"]
    flagged = rd.read_flagged(tmp_path)
    assert len(flagged) == 1 and flagged[0]["verdict"] == "same" and flagged[0]["confidence"] == 75


def test_refine_tier2_floor_defaults_to_the_cheap_judge_floor(tmp_path, monkeypatch):
    """Without a Tier-2 floor, an investigated same@85 stays below 95 → flagged (old behavior)."""
    import durin.memory.refine_dream as rd
    _two_dupes(tmp_path)
    from durin.memory.absorb_judge import JudgeResult
    monkeypatch.setattr(rd, "_escalate_judge",
                        lambda ws, a, b, **kw: JudgeResult("same", 85, "investigated: same"))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 75),
                     confidence_threshold=95, escalate_floor=70)
    assert not out["merged"]
    assert len(rd.read_flagged(tmp_path)) == 1


def test_refine_tier2_floor_never_lowers_the_cheap_judge_bar(tmp_path, monkeypatch):
    """A cheap-judge same@90 is not merged by the Tier-2 floor (80): only an
    investigated verdict earns the lower bar. 90 sits in the escalation window,
    so the pair escalates; the investigating judge says different → kept."""
    import durin.memory.refine_dream as rd
    _two_dupes(tmp_path)
    from durin.memory.absorb_judge import JudgeResult
    monkeypatch.setattr(rd, "_escalate_judge",
                        lambda ws, a, b, **kw: JudgeResult("different", 88, "not the same"))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 90),
                     confidence_threshold=95, escalate_floor=70,
                     tier2_confidence_threshold=80)
    assert not out["merged"]
    assert out["kept_separate"]


def test_refine_tier2_best_effort_on_error(tmp_path, monkeypatch):
    """Tier-2 exception → pair kept (best-effort; never aborts pass)."""
    import durin.memory.refine_dream as rd

    _two_dupes(tmp_path)

    def _raise(ws, a, b, **kw):
        raise RuntimeError("agent timeout")

    monkeypatch.setattr(rd, "_escalate_judge", _raise)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("unclear", 80),
                     confidence_threshold=95, escalate_floor=70)
    assert not out["merged"]
    assert any("tier2_error" in str(k.get("reason", "")) for k in out["kept_separate"])


# ---------------------------------------------------------------------------
# Task 6: flagged-pairs store + escalation routing
# ---------------------------------------------------------------------------

def test_flagged_roundtrip(tmp_path):
    """add_flagged stores a record; read_flagged returns it."""
    add_flagged(tmp_path, "company:a", "company:b",
                verdict="different", confidence=85, reasoning="they differ")
    records = read_flagged(tmp_path)
    assert len(records) == 1
    r = records[0]
    assert sorted(r["pair"]) == ["company:a", "company:b"]
    assert r["verdict"] == "different"
    assert r["confidence"] == 85
    assert r["reasoning"] == "they differ"
    assert "at" in r


def test_flagged_dedup_keeps_newest(tmp_path):
    """Duplicate pair key (same sorted refs) keeps the newest record."""
    add_flagged(tmp_path, "company:a", "company:b",
                verdict="different", confidence=80, reasoning="first")
    add_flagged(tmp_path, "company:b", "company:a",
                verdict="unclear", confidence=72, reasoning="second")
    records = read_flagged(tmp_path)
    assert len(records) == 1
    assert records[0]["reasoning"] == "second"


def test_flagged_multiple_pairs(tmp_path):
    """Two distinct pairs → two records."""
    add_flagged(tmp_path, "company:a", "company:b",
                verdict="different", confidence=80, reasoning="r1")
    add_flagged(tmp_path, "person:x", "person:y",
                verdict="unclear", confidence=60, reasoning="r2")
    records = read_flagged(tmp_path)
    assert len(records) == 2


def test_refine_escalated_non_merge_writes_flagged(tmp_path, monkeypatch):
    """Escalated pair with Tier-2 verdict != same → flagged record written."""
    import durin.memory.refine_dream as rd

    _two_dupes(tmp_path)
    from durin.memory.absorb_judge import JudgeResult
    monkeypatch.setattr(rd, "_escalate_judge",
                        lambda ws, a, b, **kw: JudgeResult("unclear", 70, "agent unsure"))
    run_refine(tmp_path, llm_invoke=_judge_stub("unclear", 80),
               confidence_threshold=95, escalate_floor=70)
    records = read_flagged(tmp_path)
    assert len(records) == 1
    assert records[0]["verdict"] == "unclear"
    assert "agent unsure" in records[0]["reasoning"]


def test_refine_non_escalated_kept_not_flagged(tmp_path):
    """Non-escalated kept pairs (floor=0) are NOT written to flagged store."""
    _two_dupes(tmp_path)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("different", 90),
                     confidence_threshold=95, escalate_floor=0)
    assert out["kept_separate"]
    records = read_flagged(tmp_path)
    assert records == []


def test_refine_judge_error_emits_skipped_event(tmp_path, monkeypatch):
    import durin.agent.tools._telemetry as tel
    events = []
    monkeypatch.setattr(tel, "emit_tool_event",
                        lambda name, data: events.append((name, data)))
    _two_dupes(tmp_path)
    # An invoke that never yields a parseable verdict -> JudgeError after retries.
    out = run_refine(tmp_path, llm_invoke=lambda prompt, **kw: "no verdict markers")
    assert any(s["reason"].startswith("judge_error") for s in out["skipped"])
    skips = [d for n, d in events if n == "memory.absorb.skipped"]
    assert any(d.get("reason") == "judge_error" for d in skips)


def test_refine_load_failed_emits_skipped_event(tmp_path, monkeypatch):
    import durin.agent.tools._telemetry as tel
    import durin.memory.refine_dream as refine_dream
    events = []
    monkeypatch.setattr(tel, "emit_tool_event",
                        lambda name, data: events.append((name, data)))
    _two_dupes(tmp_path)
    real_load_page = refine_dream._load_page

    def _load_page_one_missing(ws, ref):
        if ref == "company:mxhero_inc":
            return None
        return real_load_page(ws, ref)

    monkeypatch.setattr(refine_dream, "_load_page", _load_page_one_missing)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 96))
    assert any(s["reason"] == "load_failed" for s in out["skipped"])
    skips = [d for n, d in events if n == "memory.absorb.skipped"]
    assert any(d.get("reason") == "load_failed" for d in skips)


def test_flagged_empty_workspace(tmp_path):
    """read_flagged on a workspace with no flagged file returns empty list."""
    assert read_flagged(tmp_path) == []


# ---------------------------------------------------------------------------
# remove_flagged
# ---------------------------------------------------------------------------


def test_remove_flagged_drops_matching_pair(tmp_path):
    add_flagged(tmp_path, "company:a", "company:b",
                verdict="unclear", confidence=70, reasoning="r")
    remove_flagged(tmp_path, "company:a", "company:b")
    assert read_flagged(tmp_path) == []


def test_remove_flagged_order_independent(tmp_path):
    """Argument order (a, b) vs (b, a) resolves to the same sorted key."""
    add_flagged(tmp_path, "company:a", "company:b",
                verdict="unclear", confidence=70, reasoning="r")
    remove_flagged(tmp_path, "company:b", "company:a")
    assert read_flagged(tmp_path) == []


def test_remove_flagged_leaves_other_pairs(tmp_path):
    add_flagged(tmp_path, "company:a", "company:b",
                verdict="unclear", confidence=70, reasoning="r1")
    add_flagged(tmp_path, "person:x", "person:y",
                verdict="different", confidence=85, reasoning="r2")
    remove_flagged(tmp_path, "company:a", "company:b")
    remaining = read_flagged(tmp_path)
    assert len(remaining) == 1
    assert sorted(remaining[0]["pair"]) == ["person:x", "person:y"]


def test_remove_flagged_noop_on_missing(tmp_path):
    """No error when pair is not in the store."""
    remove_flagged(tmp_path, "company:a", "company:b")  # file doesn't exist — no error

    add_flagged(tmp_path, "person:x", "person:y",
                verdict="unclear", confidence=70, reasoning="r")
    remove_flagged(tmp_path, "company:a", "company:b")  # different pair — no error
    assert len(read_flagged(tmp_path)) == 1


def test_refine_capped_escalation_flags_pair(tmp_path, monkeypatch):
    """Past the per-run escalation cap, a borderline pair is flagged for the
    Bandeja instead of silently keeping the cheap verdict."""
    import durin.memory.refine_dream as rd

    _two_dupes(tmp_path)
    monkeypatch.setattr(rd, "_MAX_ESCALATIONS_PER_RUN", 0)
    monkeypatch.setattr(
        rd, "_escalate_judge",
        lambda ws, a, b, **kw: (_ for _ in ()).throw(
            AssertionError("must not escalate past the cap")))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("unclear", 80),
                     confidence_threshold=95, escalate_floor=70)
    assert not out["merged"]
    flagged = read_flagged(tmp_path)
    assert len(flagged) == 1
    assert flagged[0]["reasoning"].startswith("escalation cap")


def test_refine_absorb_events_carry_entity_type(tmp_path, monkeypatch):
    """judged/auto_merged events must carry the entity type so per-class
    duplicate churn (e.g. feedback/stance/practice) is measurable."""
    import durin.agent.tools._telemetry as tel

    events = []
    monkeypatch.setattr(tel, "emit_tool_event",
                        lambda name, data: events.append((name, data)))
    _two_dupes(tmp_path)
    run_refine(tmp_path, llm_invoke=_judge_stub("same", 96))
    judged = [d for n, d in events if n == "memory.absorb.judged"]
    merged = [d for n, d in events if n == "memory.absorb.auto_merged"]
    assert judged and judged[0]["entity_type"] == "company"
    assert merged and merged[0]["entity_type"] == "company"


# --- verdict cache -----------------------------------------------------------


def test_refine_cached_different_skips_rejudge(tmp_path):
    # A standing "different" pair must be judged ONCE, not every night: the
    # live box re-judged 361 of 437 pairs (83%) between two consecutive
    # dreams, ~3h of aux-LLM calls per run.
    _two_dupes(tmp_path)
    counter = {"n": 0}
    out1 = run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 1
    assert out1["kept_separate"]

    out2 = run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 1, "second run must not re-invoke the judge"
    assert any(s["reason"] == "cached_verdict" for s in out2["skipped"])
    assert not out2["kept_separate"]


def test_refine_rejudges_when_judged_content_changes(tmp_path):
    _two_dupes(tmp_path)
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 1

    write_entity(tmp_path, "company:mxhero",
                 [FieldPatch(kind="body_replace", value="Now described very differently.",
                             author="dream", source_ref="s2", at=NOW)])
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 2, "a body change must invalidate the cached verdict"


def test_a_model_change_keeps_the_remembered_verdicts(tmp_path):
    """A verdict answers a question — these two pages, by these criteria — and
    moving the memory model to a newer one changes neither. Re-judging every
    remembered pair on a model upgrade cost a large workspace months of
    nightly passes, so the model that judged is recorded, not compared."""
    import json

    _two_dupes(tmp_path)
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter), model="m1")
    out = run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter), model="m2")
    assert counter["n"] == 1
    assert [s["reason"] for s in out["skipped"]] == ["cached_verdict"]
    cache = json.loads((tmp_path / "memory" / ".refine_verdicts.json").read_text(encoding="utf-8"))
    assert {e["model"] for e in cache.values()} == {"m1"}, "who judged stays on record"


def test_a_verdict_remembered_under_the_old_template_and_model_identity_still_holds(tmp_path):
    """Entries written before the model left the identity carry
    ``<template hash>|<model>``: they are the same verdicts and stay valid."""
    import json

    from durin.memory import absorb_judge

    _two_dupes(tmp_path)
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter), model="m1")
    path = tmp_path / "memory" / ".refine_verdicts.json"
    cache = json.loads(path.read_text(encoding="utf-8"))
    for entry in cache.values():
        entry["judge"] = f"{absorb_judge.judge_template_fingerprint()}|m1"
        entry.pop("model", None)
    path.write_text(json.dumps(cache), encoding="utf-8")
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter), model="m2")
    assert counter["n"] == 1


def test_refine_metadata_accrual_keeps_cached_verdict(tmp_path):
    # derived_from / provenance accrual (the churn every seeding pass causes)
    # must NOT reopen a settled pair — only judgment-bearing fields do.
    _two_dupes(tmp_path)
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    write_entity(tmp_path, "company:mxhero",
                 [FieldPatch(kind="derived_from", value="reference:some-doc",
                             author="dream", source_ref="ref:doc", at=NOW)])
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 1


def test_refine_below_threshold_same_is_remembered_only_for_the_recheck_cooldown(tmp_path):
    """A borderline unmerged "same" is not a settled verdict. It is remembered
    for the recheck cooldown — re-judging it every run would starve the rest
    of the candidates under a budget — and re-examined once that expires;
    with the cooldown at 0 it is re-judged every run."""
    _two_dupes(tmp_path)
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("same", 50, counter), recheck_cooldown_s=0)
    run_refine(tmp_path, llm_invoke=_judge_stub("same", 50, counter), recheck_cooldown_s=0)
    assert counter["n"] == 2
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("same", 50, counter), recheck_cooldown_s=3600)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 50, counter), recheck_cooldown_s=3600)
    assert counter["n"] == 1
    assert any(sk["reason"] == "cached_verdict" for sk in out["skipped"])


def test_refine_always_on_flip_keeps_cached_verdict(tmp_path):
    # always_on is curation state (flipped by the always_on pass after every
    # run as the pinned set re-ranks), not identity content — verified live:
    # 10 flag flips across two consecutive runs reopened 8 of 35 cached pairs.
    from durin.memory.principal import mark_always_on

    _two_dupes(tmp_path)
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 1
    mark_always_on(tmp_path, "company:mxhero", True)
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 1, "an always_on flip must not reopen a settled pair"


def test_refine_judge_identity_is_the_cheap_judge_template(tmp_path, monkeypatch):
    """Settled verdicts are cached under the judge identity: the cheap judge's
    template. A new identity re-judges every cached pair — on a
    large workspace thousands of paid calls, night after night — so the
    investigating Tier-2 judge's prompts and tools are not part of it:
    changing them keeps the cache, while a template change re-judges."""
    import json

    from durin.memory import absorb_judge, tier2_judge

    _two_dupes(tmp_path)
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter), model="m1")
    cache = json.loads((tmp_path / "memory" / ".refine_verdicts.json").read_text(encoding="utf-8"))
    assert {e["judge"] for e in cache.values()} == {absorb_judge.judge_template_fingerprint()}

    monkeypatch.setattr(tier2_judge, "_GUIDE", "another guide\n")
    monkeypatch.setattr(tier2_judge, "_TASK", "another task {a} {b} {extra}")
    monkeypatch.setattr(tier2_judge, "_FINAL_BRIEF", "another brief {a} {b} {extra} {notes}")
    monkeypatch.setattr(tier2_judge, "_build_tools", lambda workspace: None)
    out = run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter), model="m1")
    assert counter["n"] == 1, "a Tier-2 judge change must not re-judge cached pairs"
    assert [s["reason"] for s in out["skipped"]] == ["cached_verdict"]

    original = absorb_judge._TEMPLATE_PATH.read_text(encoding="utf-8")
    block = absorb_judge._load_template()
    edited = tmp_path / "absorb_judge.md"
    edited.write_text(original.replace(block, block + "\nOne more instruction."), encoding="utf-8")
    monkeypatch.setattr(absorb_judge, "_TEMPLATE_PATH", edited)
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter), model="m1")
    assert counter["n"] == 2, "a change to the cheap judge's template re-judges"


def test_refine_tier2_failure_is_flagged_remembered_and_reported(tmp_path, monkeypatch):
    """Tier-1 same@75 → escalate → the sub-agent raises. Live, the pair then
    left no trace at all — not flagged, not remembered, not logged — and was
    re-judged (and re-escalated, ~90 s each) on every run of every night. The
    failure must be visible, the pair must reach the review surface, and the
    verdict cache must hold it for the recheck cooldown like any other
    unsettled pair."""
    import durin.memory.refine_dream as rd

    _two_dupes(tmp_path)
    events = []
    monkeypatch.setattr(rd, "_emit", lambda event, **d: events.append((event, d)))

    def _boom(ws, a, b, **kw):
        raise RuntimeError("missing ===VERDICT=== block")
    monkeypatch.setattr(rd, "_escalate_judge", _boom)

    first = {"n": 0}
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 75, first),
                     confidence_threshold=95, escalate_floor=70, recheck_cooldown_s=3600)
    assert not out["merged"]
    assert first["n"] == 1
    assert any(k.get("reason", "").startswith("tier2_error") for k in out["kept_separate"])

    failed = [d for e, d in events if e == "memory.absorb.escalation_failed"]
    assert len(failed) == 1
    assert failed[0]["canonical"] and failed[0]["absorbed"]
    assert failed[0]["verdict"] == "same" and failed[0]["confidence"] == 75
    assert "VERDICT" in failed[0]["error"]

    flagged = read_flagged(tmp_path)
    assert len(flagged) == 1
    assert flagged[0]["verdict"] == "same" and flagged[0]["confidence"] == 75
    assert "tier-2" in flagged[0]["reasoning"].lower()

    second = {"n": 0}
    out = run_refine(tmp_path, llm_invoke=_judge_stub("same", 75, second),
                     confidence_threshold=95, escalate_floor=70, recheck_cooldown_s=3600)
    assert second["n"] == 0, "the pair is held for the cooldown, not re-judged"
    assert [s["reason"] for s in out["skipped"]] == ["cached_verdict"]


def test_refine_own_resolution_of_another_pair_keeps_cached_verdict(tmp_path):
    """Resolving a pair as related writes an edge into one of its pages. That
    edge carries no evidence about the page's other pairs — it was drawn from
    pages already judged — so it must not reopen them. Measured live: 42 of
    53 pairs re-judged in one night were reopened this way, each with the
    same verdict as before."""
    from durin.memory.pair_resolution import RelationSpec, Resolution, apply_resolution

    _two_dupes(tmp_path)
    write_entity(tmp_path, "company:acme",
                 [FieldPatch(kind="alias", value="Acme", author="agent",
                             source_ref="s", at=NOW)], create=True, name="Acme")
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 1

    apply_resolution(
        tmp_path,
        Resolution(kind="relate", source="tier2",
                   relation=RelationSpec("company:mxhero", "partners_with", "company:acme")),
        "company:mxhero", "company:acme", actor="dream",
    )
    page = EntityPage.from_file(tmp_path / "memory" / "entities" / "company" / "mxhero.md")
    assert {"to": "company:acme", "type": "partners_with"} in page.relations

    out = run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 1, "the dream's own resolution of another pair reopened a settled one"
    assert [s["reason"] for s in out["skipped"]] == ["cached_verdict"]


def test_refine_a_relation_from_elsewhere_reopens_the_pair(tmp_path):
    """Only the dream's own resolution edges are left out: an edge the agent
    or a person writes is new content the judge reads, so the pair is
    judged again."""
    _two_dupes(tmp_path)
    counter = {"n": 0}
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    write_entity(tmp_path, "company:mxhero",
                 [FieldPatch(kind="relation", value={"to": "company:acme", "type": "partners_with"},
                             author="agent", source_ref="sessions/s.md", at=NOW)])
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90, counter))
    assert counter["n"] == 2


def test_a_pair_skipped_the_same_way_every_night_writes_no_event_of_its_own(tmp_path, monkeypatch):
    """Live, a nightly dream wrote one event per pair it did not judge — about
    6,000 lines, nine in ten of the file, the same pairs every night — on a
    stream that stops writing at 10,000 events, where the pass's own end and
    the run summary come last. A pair whose skip is its standing state
    (remembered verdict, different types, kept apart by the user, user-owned)
    is counted, not announced."""
    import durin.agent.tools._telemetry as tel
    _two_dupes(tmp_path)
    run_refine(tmp_path, llm_invoke=_judge_stub("different", 90))
    events = []
    monkeypatch.setattr(tel, "emit_tool_event", lambda name, data: events.append((name, data)))
    out = run_refine(tmp_path, llm_invoke=_judge_stub("different", 90))
    assert [s["reason"] for s in out["skipped"]] == ["cached_verdict"]
    assert [d for n, d in events if n == "memory.absorb.skipped"] == []


def test_the_pair_review_end_event_counts_the_skipped_pairs_by_reason(tmp_path, monkeypatch):
    import durin.agent.tools._telemetry as tel
    from durin.memory import dream_passes
    events = []
    monkeypatch.setattr(tel, "emit_tool_event", lambda name, data: events.append((name, data)))
    monkeypatch.setattr(dream_passes, "run_refine", lambda workspace, **kw: {
        "merged": [], "kept_separate": [], "resolved": [], "candidates": 5, "judged": 0,
        "skipped": [{"pair": ["a:x", "a:y"], "reason": "cached_verdict"},
                    {"pair": ["a:x", "a:z"], "reason": "cached_verdict"},
                    {"pair": ["a:x", "b:x"], "reason": "cross_type"},
                    {"pair": ["a:p", "a:q"], "reason": "judge_error:missing ===VERDICT=== block"}]})
    dream_passes.run_refine_pass(tmp_path, enabled=True)
    end = [d for n, d in events if n == "memory.dream.end"]
    assert end and end[0]["skipped"] == {"cached_verdict": 2, "cross_type": 1, "judge_error": 1}
