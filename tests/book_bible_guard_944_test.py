"""OC-301 / #944 PR-A: pure preview-row revalidation planner tests."""
from __future__ import annotations

from folith import book_bible_guard as guard
from folith.book_bible_batch_plan import PreviewPlan, revalidate_preview_rows


def _baseline(**overrides):
    base = {
        "source": "原文。", "target": "旧译。", "reviewed": False,
        "review_status": "", "target_provenance": "", "from_tm": False,
        "excluded": False, "human_accepted": False, "accepted_target": "",
    }
    base.update(overrides)
    return base


def _pair(uid="u1", *, source="原文。", target="旧译。", **extra):
    pair = {"segment_uid": uid, "source": source, "target": target}
    pair.update(extra)
    return pair


def _row(uid="u1", index=0, *, baseline=None, before="旧译。",
         after="新译。", finding_ids=(), **extra):
    row = {
        "segment_uid": uid, "segment_index": index,
        "baseline": _baseline() if baseline is None else baseline,
        "before": before, "after": after,
        "finding_ids": list(finding_ids),
    }
    row.update(extra)
    return row


def _context(*pairs, **extra):
    ctx = {
        "pairs": list(pairs or (_pair(),)),
        "rule_fingerprint": "rules-1",
        "evidence_fingerprint": "evidence-1",
        "drafts": {},
        "pending_candidates": [],
    }
    ctx.update(extra)
    return ctx


def _preview(*rows, **extra):
    data = {
        "preview_id": "rp-test",
        "rule_fingerprint": "rules-1",
        "evidence_fingerprint": "evidence-1",
        "rows": list(rows or (_row(),)),
    }
    data.update(extra)
    return data


def test_allowed_row_is_returned_with_tier_and_plan_shape():
    plan = revalidate_preview_rows(_preview(), _context())
    assert isinstance(plan, PreviewPlan)
    assert plan.status == "planned" and plan.allowed is True
    assert plan.tier == guard.TIER_SEGMENT
    assert plan.requires_preview is False
    assert plan.requires_confirmation is False
    assert plan["rows"] == plan["applied"] == plan["applicable"]
    assert len(plan.applied) == 1
    row = plan.applied[0]
    assert row["segment_uid"] == "u1"
    assert row["finding_ids"] == []
    assert row["status"] == "allowed" and row["allowed"] is True
    assert plan.changed_indexes == [0]
    assert plan.decision.allowed is True


def test_protection_reasons_are_reported_with_chinese_detail():
    cases = [
        ({"human_edited": True}, "protected:human_edited"),
        ({"human_accepted": True}, "protected:human_accepted"),
        ({"locked": True}, "protected:locked"),
        ({"readonly": True}, "protected:readonly"),
        ({"excluded": True}, "protected:excluded"),
        ({"reviewed": True}, "protected:reviewed"),
    ]
    for flag, expected in cases:
        pair = _pair(**flag)
        plan = revalidate_preview_rows(_preview(), _context(pair))
        assert plan.status == "nothing_applicable"
        assert plan.applied == []
        skipped = plan.skipped[0]
        assert skipped["reason"] == expected
        assert skipped["protection"] == [expected.split(":", 1)[1]]
        assert skipped["detail"]

    # Row-level protection flags are honored as well.
    plan = revalidate_preview_rows(
        _preview(_row(readonly=True)), _context(_pair()))
    assert plan.skipped[0]["reason"] == "protected:readonly"

    # human_confirmed field maps to the existing guard's human_accepted label;
    # the explicit confirmed marker maps to human_confirmed.
    plan = revalidate_preview_rows(
        _preview(_row(human_confirmed=True)), _context(_pair()))
    assert plan.skipped[0]["reason"].startswith("protected:")
    plan = revalidate_preview_rows(
        _preview(_row(confirmed=True)), _context(_pair()))
    assert plan.skipped[0]["reason"] == "protected:human_confirmed"


def test_cat_draft_and_pending_candidate_are_protected():
    draft_ctx = _context(drafts={"u1": {"text": "正在编辑的草稿",
                                       "baseline": "旧译。"}})
    plan = revalidate_preview_rows(_preview(), draft_ctx)
    assert plan.applied == []
    assert plan.skipped[0]["reason"] == "protected:cat_draft"
    assert "草稿" in plan.skipped[0]["detail"]

    pending_ctx = _context(pending_candidates=[
        {"segment_uid": "u1", "status": "pending", "candidate_id": "c1"}])
    plan = revalidate_preview_rows(_preview(), pending_ctx)
    assert plan.applied == []
    assert plan.skipped[0]["reason"] == "protected:pending_candidate"

    state_ctx = _context()
    state_ctx["state"] = {
        "translation_candidates": [
            {"segment_uid": "u1", "status": "pending"}],
    }
    plan = revalidate_preview_rows(_preview(), state_ctx)
    assert plan.skipped[0]["reason"] == "protected:pending_candidate"

    # An adopted/stale candidate does not protect the segment.
    old_ctx = _context(pending_candidates=[
        {"segment_uid": "u1", "status": "adopted"}])
    plan = revalidate_preview_rows(_preview(), old_ctx)
    assert len(plan.applied) == 1 and not plan.skipped


def test_baseline_uid_missing_and_target_changes_are_item_conflicts():
    # Baseline target changed.
    pair = _pair(target="别的新译。")
    plan = revalidate_preview_rows(_preview(), _context(pair))
    assert plan.skipped[0]["reason"] == "baseline_changed"
    assert "target" in plan.skipped[0]["detail"]

    # Source changed in baseline.
    pair = _pair(source="另一段原文。")
    plan = revalidate_preview_rows(_preview(), _context(pair))
    assert plan.skipped[0]["reason"] == "baseline_changed"
    assert "source" in plan.skipped[0]["detail"]

    # Review state changed in baseline (without triggering reviewed protection).
    pair = _pair(review_status="not_reviewed")
    plan = revalidate_preview_rows(_preview(), _context(pair))
    assert plan.skipped[0]["reason"] == "baseline_changed"
    assert "review_state_changed" in plan.skipped[0]["detail"]

    # Target changed after preview (no baseline needed).
    pair = _pair(target="手改译文。")
    plan = revalidate_preview_rows(
        _preview(_row(baseline=None, before="别的手改。")), _context(pair))
    assert plan.skipped[0]["reason"] in {
        "baseline_changed", "target_changed"}

    # UID mismatch and missing segment.
    plan = revalidate_preview_rows(_preview(), _context(_pair("u2")))
    assert plan.skipped[0]["reason"] == "segment_uid_mismatch"
    plan = revalidate_preview_rows(_preview(), {"pairs": [],
                                               "rule_fingerprint": "rules-1",
                                               "evidence_fingerprint": "evidence-1"})
    assert plan.skipped[0]["reason"] == "segment_missing"

    # Pairs mapping keyed by UID is supported too.
    plan = revalidate_preview_rows(
        _preview(), {"pairs": {"u1": _pair()},
                     "rule_fingerprint": "rules-1",
                     "evidence_fingerprint": "evidence-1"})
    assert len(plan.applied) == 1


def test_source_quality_evidence_and_rule_conflicts():
    plan = revalidate_preview_rows(
        _preview(), _context(_pair(), blocked_source_indexes=[0]))
    assert plan.skipped[0]["reason"] == "source_unconfirmed"

    # Global rule and evidence fingerprints reject the whole preview.
    plan = revalidate_preview_rows(_preview(), _context(rule_fingerprint="rules-2"))
    assert plan.status == "rejected" and plan.allowed is False
    assert plan.reason == "rules_changed" and plan.applied == []
    assert plan.skipped[0]["reason"] == "rules_changed"

    plan = revalidate_preview_rows(
        _preview(), _context(evidence_fingerprint="evidence-2"))
    assert plan.status == "rejected" and plan.reason == "evidence_changed"
    assert plan.applied == [] and plan.skipped[0]["reason"] == "evidence_changed"

    # Per-row evidence conflicts.
    for extra, expected in [
        ({"occurrence_status": "proposed"}, "needs_review"),
        ({"occurrence_status": "stale"}, "stale_occurrence"),
        ({"evidence_valid": False}, "evidence_changed"),
        ({"quote_matches": False}, "evidence_changed"),
        ({"stale_occurrence": True}, "stale_occurrence"),
    ]:
        plan = revalidate_preview_rows(
            _preview(_row(**extra)), _context(_pair()))
        assert plan.skipped[0]["reason"] == expected

    # Per-row rule metadata/decision conflicts.
    plan = revalidate_preview_rows(
        _preview(_row(rule_version=2)),
        _context(_pair(), rule_version=3))
    assert plan.skipped[0]["reason"] == "rules_changed"
    plan = revalidate_preview_rows(
        _preview(_row(decision_changed=True)), _context(_pair()))
    assert plan.skipped[0]["reason"] == "decision_changed"

    # Live occurrence record lookup and source span validation.
    plan = revalidate_preview_rows(
        _preview(_row(occurrence_id="occ1", start=0, end=3,
                      surface="原文。")),
        _context(_pair(), occurrences={"occ1": {
            "status": "confirmed", "surface": "另一个", "start": 0, "end": 3}}))
    assert plan.skipped[0]["reason"] == "evidence_changed"
    plan = revalidate_preview_rows(
        _preview(_row(start=0, end=3, surface="不同文")),
        _context(_pair(), source_texts={"u1": "原文。"}))
    assert plan.skipped[0]["reason"] == "stale_occurrence"


def test_alignment_overlap_and_edit_mismatch_are_conflicts():
    longer = _pair(target="旧译文字。")
    row = _row(baseline=_baseline(target="旧译文字。"), before="旧译文字。",
               after="新译文字。", edits=[
                   {"target_start": 0, "target_end": 3, "old_text": "旧译文",
                    "new_text": "新译。"},
                   {"target_start": 2, "target_end": 5, "old_text": "文字。",
                    "new_text": "文字。"},
               ])
    plan = revalidate_preview_rows(_preview(row), _context(longer))
    assert plan.skipped[0]["reason"] == "overlap"

    row = _row(edits=[
        {"target_start": 0, "target_end": 3, "old_text": "旧译。",
         "new_text": "新译。"}], after="不一致结果。")
    plan = revalidate_preview_rows(_preview(row), _context())
    assert plan.skipped[0]["reason"] == "preview_mismatch"

    row = _row(edits=[
        {"target_start": 0, "target_end": 3, "old_text": "旧文。",
         "new_text": "新译。"}])
    plan = revalidate_preview_rows(_preview(row), _context())
    assert plan.skipped[0]["reason"] == "translation_changed"

    row = _row(edits=[
        {"target_start": 0, "target_end": 3, "old_text": "旧译。",
         "new_text": "新译。"}], after="新译。")
    plan = revalidate_preview_rows(_preview(row), _context())
    assert len(plan.applied) == 1

    for extra, expected in [
        ({"category": "needs_review"}, "needs_review"),
        ({"category": "exception"}, "name_exception"),
        ({"category": "already_ok"}, "already_ok"),
        ({"verification_failed": True}, "verification_failed"),
        ({"cannot_align": True}, "cannot_align"),
    ]:
        plan = revalidate_preview_rows(
            _preview(_row(**extra)), _context())
        assert plan.skipped[0]["reason"] == expected


def test_same_segment_same_baseline_aggregates_all_finding_ids():
    rows = [
        _row(finding_ids=["f-1", "f-2"]),
        _row(finding_ids=["f-2", "f-3"]),
    ]
    plan = revalidate_preview_rows(_preview(*rows), _context())
    assert len(plan.applied) == 1
    aggregated = plan.applied[0]
    assert aggregated["finding_ids"] == ["f-1", "f-2", "f-3"]
    assert aggregated["issue_ids"] == ["f-1", "f-2", "f-3"]
    assert aggregated["count"] == 2 and aggregated["occurrences"] == 2
    assert len(aggregated["rows"]) == 2
    assert plan.finding_ids == ["f-1", "f-2", "f-3"]

    # Different baseline on the same segment is not merged with the first.
    other = _row("u2", 1, baseline=_baseline(source="另一原文。",
                                            target="另一旧译。"),
                 before="另一旧译。", after="另一新译。",
                 finding_ids=["f-4"])
    other_pair = _pair(uid="u2", source="另一原文。", target="另一旧译。")
    plan = revalidate_preview_rows(
        _preview(rows[0], other),
        _context(_pair(), other_pair, chapters={"u1": 1, "u2": 1},
                 confirmed=True))
    assert len(plan.applied) == 2
    assert {item["segment_uid"] for item in plan.applied} == {"u1", "u2"}

    # Rows with the same segment + baseline aggregate all finding IDs even
    # when a caller supplies additional issue rows for the same baseline.
    plan = revalidate_preview_rows(
        _preview(rows[0], _row(finding_ids=["f-9"], after="新译二。")),
        _context())
    assert len(plan.applied) == 1
    assert plan.applied[0]["finding_ids"] == ["f-1", "f-2", "f-9"]


def test_row_ordering_and_selected_subset_filtering():
    rows = [
        _row("u2", 1, baseline=_baseline(target="旧译。"),
             finding_ids=["f-2"]),
        _row("u1", 0, baseline=_baseline(), finding_ids=["f-1"]),
    ]
    ctx = _context(_pair("u1"), _pair("u2", target="旧译。"),
                   chapters={"u1": 1, "u2": 1}, confirmed=True)
    plan = revalidate_preview_rows(_preview(*rows), ctx)
    assert [item["segment_uid"] for item in plan.applied] == ["u1", "u2"]

    # Select only the row at position 0 (u2 in the unsorted input).
    plan = revalidate_preview_rows(_preview(*rows), dict(ctx, selected=[0]))
    assert [item["segment_uid"] for item in plan.applied] == ["u2"]
    assert len(plan.unselected) == 1
    assert plan.unselected[0]["segment_uid"] == "u1"
    assert plan.unselected[0]["reason"] == "not_selected"
    assert plan.unselected[0]["allowed"] is False

    # Select by UID or finding id.
    plan = revalidate_preview_rows(_preview(*rows), dict(ctx, selected=["u1"]))
    assert [item["segment_uid"] for item in plan.applied] == ["u1"]
    plan = revalidate_preview_rows(
        _preview(*rows), dict(ctx, selected=["f-2"]))
    assert [item["segment_uid"] for item in plan.applied] == ["u2"]

    # Same-segment duplicate rows: selecting position 0 selects only one.
    same = [_row(finding_ids=["f-1"]), _row(finding_ids=["f-2"])]
    plan = revalidate_preview_rows(_preview(*same), dict(_context(), selected=[0]))
    assert len(plan.applied) == 1 and plan.applied[0]["finding_ids"] == ["f-1"]
    assert len(plan.unselected) == 1


def test_tiers_and_model_rejection():
    seg_rows = [_row("u1", 0, chapter=1)]
    plan = revalidate_preview_rows(
        _preview(*seg_rows), _context(_pair("u1"), chapters={"u1": 1}))
    assert plan.tier == guard.TIER_SEGMENT
    assert plan.requires_confirmation is False

    chapter_rows = [
        _row("u1", 0, chapter=1, baseline=_baseline()),
        _row("u2", 1, chapter=1, baseline=_baseline()),
    ]
    chapter_ctx = _context(_pair("u1"), _pair("u2"),
                           chapters={"u1": 1, "u2": 1})
    plan = revalidate_preview_rows(_preview(*chapter_rows), chapter_ctx)
    assert plan.tier == guard.TIER_CHAPTER
    assert plan.requires_confirmation is True
    assert plan.applied == [] and plan.reason == "confirmation_required"
    plan = revalidate_preview_rows(
        _preview(*chapter_rows), dict(chapter_ctx, confirmed=True))
    assert plan.allowed is True and len(plan.applied) == 2

    book_rows = [
        _row("u1", 0, chapter=1, baseline=_baseline()),
        _row("u2", 1, chapter=2, baseline=_baseline()),
    ]
    book_ctx = _context(_pair("u1"), _pair("u2"),
                        chapters={"u1": 1, "u2": 2})
    plan = revalidate_preview_rows(_preview(*book_rows), book_ctx)
    assert plan.tier == guard.TIER_BOOK
    assert plan.requires_preview and plan.requires_confirmation
    assert plan.applied == [] and plan.reason == "confirmation_required"
    plan = revalidate_preview_rows(_preview(*book_rows), book_ctx)
    assert plan.reason == "confirmation_required"
    plan = revalidate_preview_rows(
        _preview(*book_rows), dict(book_ctx, confirmed=True))
    assert plan.status == "planned" and plan.allowed is True
    assert len(plan.applied) == 2

    # Model actors are rejected even with explicit confirmation.
    plan = revalidate_preview_rows(
        _preview(), dict(_context(), actor="model", confirmed=True))
    assert plan.status == "rejected" and plan.allowed is False
    assert plan.reason == "model_forbidden"
    assert plan.applied == []
    assert plan.skipped[0]["reason"] == "model_forbidden"
    plan = revalidate_preview_rows(
        _preview(), dict(_context(), actor_type="llm", confirmed=True))
    assert plan.reason == "model_forbidden"


def test_guard_module_exposes_planner_compatibility_wrapper():
    assert guard.revalidate_preview_rows is not None
    plan = guard.revalidate_preview_rows(_preview(), _context())
    assert plan.status == "planned"


def test_real_ripple_preview_rows_revalidate_pure():
    from folith.book_bible_ripple import preview_ripple
    old = {"rules": [{
        "status": "approved", "version": 1, "speaker": "周衡",
        "addressee": "林岚", "usage": "address", "scope": "book",
        "rendering": "阿岚",
    }]}
    new = {"rules": [{
        "status": "approved", "version": 1, "speaker": "周衡",
        "addressee": "林岚", "usage": "address", "scope": "book",
        "rendering": "林小姐",
    }]}
    segments = {"u1": "周衡对林岚说话。"}
    occurrences = [{
        "segment_uid": "u1", "start": 3, "end": 5, "surface": "林岚",
        "speaker": "周衡", "addressee": "林岚", "usage": "address",
        "status": "confirmed", "chapter": 7, "paragraph": 1,
    }]
    ripple = preview_ripple(
        segments, old, new, occurrences, {"u1": "周衡对阿岚说话。"})
    plan = revalidate_preview_rows(
        ripple, {"pairs": [{"segment_uid": "u1",
                            "source": segments["u1"],
                            "target": "周衡对阿岚说话。"}]})
    assert plan.status == "planned" and len(plan.applied) == 1
    assert plan.applied[0]["after"] == "周衡对林小姐说话。"
    assert plan.applied[0]["edits"]
