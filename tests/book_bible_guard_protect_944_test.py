"""OC-293 / #944: protection-in-review and impact/operation guard (pure logic)."""
from __future__ import annotations

from folith import book_bible_guard as guard
from folith import translation_candidates as candidates
from folith.book_bible_ripple import preview_ripple


def _old_rules(rendering="阿岚"):
    return {"rules": [{
        "status": "approved", "version": 1, "speaker": "周衡",
        "addressee": "林岚", "usage": "address", "scope": "book",
        "rendering": rendering,
    }]}


def _occ(uid, source="周衡对林岚说话。", **extra):
    start = source.index("林岚")
    item = {
        "segment_uid": uid, "start": start, "end": start + 2,
        "surface": "林岚", "speaker": "周衡", "addressee": "林岚",
        "usage": "address", "status": "confirmed", "chapter": 7,
        "paragraph": 1,
    }
    item.update(extra)
    return item


# ---------------- protection reasons ----------------

def test_each_protection_reason_is_reported_and_skipped():
    assert guard.protection_marks({"human_edited": True}) == ("human_edited",)
    assert guard.protection_marks({"human_accepted": True}) == ("human_accepted",)
    assert guard.protection_marks({"human_confirmed": True}) == ("human_accepted",)
    assert guard.protection_marks({"confirmed": True}) == ("human_confirmed",)
    assert guard.protection_marks({"locked": True}) == ("locked",)
    assert guard.protection_marks({"readonly": True}) == ("readonly",)
    assert guard.protection_marks({"excluded": True}) == ("excluded",)
    assert guard.protection_marks({"reviewed": True}) == ("reviewed",)

    # CAT unsaved draft by flag, by mapping itself and by external draft store.
    assert guard.protection_marks({"has_draft": True}) == ("cat_draft",)
    assert guard.protection_marks({"draft_text": "未落盘草稿"}) == ("cat_draft",)
    assert guard.protection_marks(
        {}, drafts={"s1": {"text": "草稿", "baseline": "旧译"}},
        uid="s1") == ("cat_draft",)
    assert guard.protection_marks(
        {"has_draft": True}, {"locked": True}) == ("locked", "cat_draft")

    # Existing pending candidate by flag, list and persisted state field.
    assert guard.protection_marks({"pending_candidate": True}) == ("pending_candidate",)
    assert guard.protection_marks(
        {}, pending_candidates=[{"segment_uid": "s1", "status": "pending"}],
        uid="s1") == ("pending_candidate",)
    assert guard.protection_marks(
        {}, pending_candidates=[{"segment_uid": "s1", "status": "adopted"}],
        uid="s1") == ()
    state = {"pairs": [{"segment_uid": "s1"}],
             "translation_candidates": [{"segment_uid": "s1",
                                         "status": "pending"}]}
    assert guard.protection_marks(state=state, uid="s1") == ("pending_candidate",)

    protection = guard.classify_protection({"human_edited": True})
    assert protection.protected and protection.reasons == ("human_edited",)
    assert protection.labels == ("人工编辑",)
    assert guard.skip_reason(protection.reasons) == "protected:human_edited"
    assert "人工编辑" not in guard.skip_reason(protection.reasons)
    assert "人工编辑" in guard.skip_detail(protection.reasons)


# ---------------- impact tiers ----------------

def test_three_impact_tiers_are_classified():
    assert guard.classify_impact(
        [{"segment_uid": "s1", "chapter": 1}]) == guard.TIER_SEGMENT
    assert guard.classify_impact(
        [{"segment_uid": "s1", "chapter": 1},
         {"segment_uid": "s1", "chapter": 1}]) == guard.TIER_SEGMENT
    assert guard.classify_impact(
        [{"segment_uid": "s1", "chapter": 1},
         {"segment_uid": "s2", "chapter": 1}]) == guard.TIER_CHAPTER
    assert guard.classify_impact(
        [{"segment_uid": "s1", "chapter": 1},
         {"segment_uid": "s2", "chapter": 2}]) == guard.TIER_BOOK
    assert guard.classify_impact(
        [{"segment_uid": "s1"}, {"segment_uid": "s2"}],
        chapters={"s1": 1, "s2": 1}) == guard.TIER_CHAPTER
    assessment = guard.assess_impact(
        [{"segment_uid": "s1", "chapter": 1},
         {"segment_uid": "s2", "chapter": 2}])
    assert assessment.tier == guard.TIER_BOOK
    assert assessment.requires_preview is True
    assert assessment.requires_confirmation is True
    assert guard.classify_impact({"segment_uid": "s1"}) == guard.TIER_SEGMENT


# ---------------- whole-book preview confirmation ----------------

def test_whole_book_requires_preview_and_explicit_confirmation():
    book_changes = [
        {"segment_uid": "s1", "chapter": 1},
        {"segment_uid": "s2", "chapter": 2},
    ]
    preview = {"repair_id": "repair-book-1",
               "changes": [{"index": 0, "before": "阿岚", "after": "林小姐"}]}

    missing_preview = guard.authorize_change(
        book_changes, confirmed=True)
    assert not missing_preview.allowed
    assert missing_preview.code == "preview_required"

    unconfirmed = guard.authorize_change(
        book_changes, preview=preview, confirmed=False)
    assert not unconfirmed.allowed
    assert unconfirmed.code == "confirmation_required"

    stale = guard.authorize_change(
        book_changes, preview=preview, live_preview={"repair_id": "other"},
        confirmed=True)
    assert not stale.allowed and stale.code == "stale_preview"

    allowed = guard.authorize_change(
        book_changes, preview=preview,
        live_preview=dict(preview), confirmed=True)
    assert allowed.allowed and allowed.tier == guard.TIER_BOOK
    assert allowed.requires_preview and allowed.requires_confirmation

    # Single-segment changes do not require a book preview; chapter changes
    # still require an explicit confirmation.
    assert guard.authorize_change(
        [{"segment_uid": "s1", "chapter": 1}], confirmed=False).allowed
    assert not guard.authorize_change(
        [{"segment_uid": "s1", "chapter": 1},
         {"segment_uid": "s2", "chapter": 1}], confirmed=False).allowed
    assert guard.authorize_change(
        [{"segment_uid": "s1", "chapter": 1},
         {"segment_uid": "s2", "chapter": 1}], confirmed=True).allowed


def test_protected_segment_blocks_change_even_with_confirmation():
    decision = guard.authorize_change(
        [{"segment_uid": "s1", "chapter": 1}], confirmed=True,
        drafts={"s1": {"text": "在编辑的草稿", "baseline": "旧译"}})
    assert not decision.allowed
    assert decision.code == "protected_segment"
    assert decision.protected == ("cat_draft",)
    assert decision.reason == "protected:cat_draft"

    decision = guard.authorize_change(
        [{"segment_uid": "s1", "chapter": 1}], confirmed=True,
        segments=[{"segment_uid": "s1", "locked": True}])
    assert not decision.allowed and "locked" in decision.protected


# ---------------- model permissions ----------------

def test_model_cannot_commit_text_approve_start_or_freeze_delivery():
    for operation in (
            "commit_text", "apply_consistency_repair", "adopt_candidate",
            "start_task", "approve_start", "export_delivery",
            "freeze_delivery"):
        assert guard.model_allowed(operation, actor="model") is False, operation
        decision = guard.authorize_operation(
            operation, actor="model", confirmed=True)
        assert not decision.allowed and decision.code == "model_forbidden"
    assert guard.model_allowed("submit_candidates", actor="model") is True
    assert guard.model_allowed("read_only", actor="llm") is True
    assert guard.authorize_operation(
        "submit_candidates", actor="model").allowed is True
    assert guard.authorize_operation(
        "submit_candidates", actor="human").allowed is True
    assert not guard.authorize_change(
        [{"segment_uid": "s1"}], confirmed=True, actor="assistant").allowed


# ---------------- one-time rewrite + aggregation + manual queue ----------------

def test_duplicate_issue_is_rewritten_at_most_once():
    finding = {
        "finding_id": "f-dup", "segment_uid": "s1", "segment_index": 0,
        "severity": "actionable", "baseline": {"target": "旧译"},
    }
    ledger = guard.RewriteLedger()
    assert ledger.claim("f-dup") is True
    assert ledger.claim("f-dup") is False
    assert ledger.used("f-dup") is True

    second_ledger = guard.RewriteLedger()
    first = guard.plan_auto_rewrites([finding], ledger=second_ledger)
    second = guard.plan_auto_rewrites([finding], ledger=second_ledger)
    assert first[0]["status"] == "planned"
    assert first[0]["finding_ids"] == ["f-dup"]
    assert second[0]["status"] == "skipped"
    assert second[0]["reason"] == "already_rewritten"

    # Existing candidate records / triage records also count as used; no new
    # persisted field is needed.
    state = {"translation_candidates": [
        {"segment_uid": "s1", "status": "pending", "finding_ids": ["f-old"]}],
        "finding_triage": {
            "f-triage": {"committed": True, "candidate_id": "c-1"}}}
    assert guard.already_auto_rewritten("f-old", state=state) is True
    assert guard.already_auto_rewritten("f-triage", state=state) is True
    assert guard.already_auto_rewritten("f-new", state=state) is False
    assert guard.claim_auto_rewrite("f-new", state=state) is True
    assert guard.can_auto_rewrite("f-old", state=state) is False

    # Duplicate IDs inside one input never create two rewrites.
    plans = guard.plan_auto_rewrites([finding, finding])
    assert len(plans) == 1
    assert plans[0]["finding_ids"] == ["f-dup"]


def test_same_segment_same_baseline_issues_are_aggregated_with_all_ids():
    state = {
        "pairs": [
            {"segment_uid": "s1", "source": "原文。", "target": "旧译。"},
            {"segment_uid": "s2", "source": "另一段。", "target": "旧译二。"},
        ],
    }
    findings = [
        {"finding_id": "f1", "segment_index": 0, "segment_uid": "s1",
         "severity": "actionable"},
        {"finding_id": "f2", "segment_index": 0, "segment_uid": "s1",
         "severity": "actionable"},
        {"finding_id": "f3", "segment_index": 1, "segment_uid": "s2",
         "severity": "actionable"},
    ]
    groups = guard.aggregate_issues(findings, state=state)
    assert len(groups) == 2
    assert groups[0]["segment_uid"] == "s1"
    assert groups[0]["finding_ids"] == ["f1", "f2"]
    assert groups[0]["count"] == 2
    assert groups[1]["segment_uid"] == "s2"
    assert groups[1]["finding_ids"] == ["f3"]

    # A different baseline on the same segment forms a separate group.
    findings.append({"finding_id": "f4", "segment_index": 0,
                     "segment_uid": "s1", "severity": "actionable",
                     "baseline": {"source": "原文。", "target": "别的基线"}})
    groups = guard.aggregate_issues(findings, state=state)
    assert len(groups) == 3

    draft = guard.candidate_draft_for_group(
        groups[0], "新译。", origin="book_bible_ripple")
    assert draft["finding_ids"] == ["f1", "f2"]

    merged = guard.merge_drafts([
        {"segment_uid": "s1", "segment_index": 0, "candidate_target": "新译。",
         "baseline": {"target": "旧译。"}, "finding_ids": ["f1"]},
        {"segment_uid": "s1", "segment_index": 0, "candidate_target": "新译。",
         "baseline": {"target": "旧译。"}, "finding_ids": ["f2"]},
    ], state=state)
    assert len(merged) == 1
    assert merged[0]["finding_ids"] == ["f1", "f2"]


def test_uncommitted_candidate_enters_manual_human_queue():
    routed = guard.candidate_disposition(False, finding_ids=["f1"],
                                         segment_uid="s1")
    assert routed["committed"] is False
    assert routed["queue"] == guard.MANUAL_QUEUE == "human"
    assert routed["manual_queue"] is True
    assert routed["requires_human"] is True
    assert routed["finding_ids"] == ["f1"]

    entry = guard.manual_queue_entry(
        {"committed": False, "finding_ids": ["f9"], "segment_uid": "s9"},
        reason="needs_review")
    assert entry["committed"] is False and entry["manual_queue"] is True
    assert entry["finding_ids"] == ["f9"]
    assert guard.requires_human_queue({"committed": False}) is True
    assert guard.requires_human_queue({"committed": True}) is False
    assert guard.candidate_disposition(True)["manual_queue"] is False


# ---------------- ripple integration + candidate pending protection ----------------

def test_ripple_preview_protects_cat_draft_and_pending_candidate():
    segments = {"s1": "周衡对林岚说话。", "s2": "周衡对林岚说话。"}
    occurrences = [_occ("s1"), _occ("s2")]
    translations = {"s1": "周衡对阿岚说话。", "s2": "周衡对阿岚说话。"}
    preview = preview_ripple(
        segments, _old_rules("阿岚"), _old_rules("林小姐"), occurrences,
        translations,
        drafts={"s1": {"text": "正在编辑的草稿", "baseline": "周衡对阿岚说话。"}},
        pending_candidates=[{"segment_uid": "s2", "status": "pending"}],
    )
    assert not preview.applicable and not preview.diffs
    protected = {item.segment_uid: item for item in preview.protected}
    assert set(protected) == {"s1", "s2"}
    assert protected["s1"].protection == ("cat_draft",)
    assert protected["s1"].reason == "protected:cat_draft"
    assert "草稿" in protected["s1"].detail
    assert protected["s2"].protection == ("pending_candidate",)
    assert protected["s2"].reason == "protected:pending_candidate"
    assert "候选" in protected["s2"].detail

    # Existing previews can also be filtered with the same guard.
    raw = preview_ripple(
        segments, _old_rules("阿岚"), _old_rules("林小姐"), occurrences,
        translations)
    assert len(raw.applicable) == 2
    filtered = guard.filter_ripple_preview(
        raw, drafts={"s1": {"text": "草稿"}},
        pending_candidates=[{"segment_uid": "s2", "status": "pending"}])
    assert not filtered.applicable and not filtered.diffs
    assert {item.segment_uid for item in filtered.protected} == {"s1", "s2"}

    # Whole-book (multi-chapter) ripple needs preview confirmation.
    multi_occ = [_occ("s1", chapter=1), _occ("s2", chapter=2)]
    multi = preview_ripple(
        {"s1": segments["s1"], "s2": segments["s2"]},
        _old_rules("阿岚"), _old_rules("林小姐"), multi_occ, translations)
    assert guard.classify_ripple_impact(multi) == guard.TIER_BOOK
    decision = guard.authorize_change(
        multi.applicable, preview=multi, confirmed=False)
    assert not decision.allowed and decision.code == "confirmation_required"
    assert guard.authorize_change(
        multi.applicable, preview=multi, confirmed=True).allowed


def test_existing_pending_candidate_is_not_overwritten_by_background_result():
    state = {"translation_candidates": []}
    old = candidates.make_record(
        candidate_id="c-old", segment_uid="s1", segment_index=0,
        pair={"source": "原文。", "target": "旧译。"},
        candidate_target="人工待审候选。", origin=candidates.ORIGIN_TARGETED,
        finding_ids=["f-old"])
    candidates.add_record(state, old)
    background = candidates.make_record(
        candidate_id="c-bg", segment_uid="s1", segment_index=0,
        pair={"source": "原文。", "target": "旧译。"},
        candidate_target="后台新结果。", origin=candidates.ORIGIN_REVIEW,
        finding_ids=["f-new"])
    candidates.add_record(state, background)
    pending = candidates.pending_records(state)
    assert [record["candidate_id"] for record in pending] == ["c-old"]
    assert background["status"] == candidates.STATUS_STALE
    assert background["conflict"] == "pending_candidate_protected"
    assert guard.preserve_pending_candidate(old, background) is True
    assert guard.preserve_pending_candidate(
        old, {**background, "origin": candidates.ORIGIN_TERM}) is False


def test_unification_repair_skips_pending_candidate_and_cat_draft():
    from folith import consistency_repair, models
    entry = models.normalize_glossary_entry({
        "source": "iGhetti", "target": "伊盖蒂人", "preferred": "伊盖蒂人",
        "status": "locked", "behavior": "translate", "scope": "document"})
    state = {
        "glossary": [entry],
        "pairs": [
            {"segment_uid": "u1", "source": "The iGhetti came.",
             "target": "iGhetti came."},
            {"segment_uid": "u2", "source": "The iGhetti left.",
             "target": "iGhetti left."},
            {"segment_uid": "u3", "source": "The iGhetti stayed.",
             "target": "iGhetti stayed."},
        ],
        "translation_candidates": [
            {"segment_uid": "u1", "status": "pending", "candidate_id": "c1"}],
        "drafts": {"u2": {"text": "草稿", "baseline": "iGhetti left."}},
    }
    items = consistency_repair.suggestions(state)
    assert len(items) == 1
    item = items[0]
    assert [row["index"] for row in item["changes"]] == [2]
    protected = {row["index"]: row for row in item["protected"]}
    assert set(protected) == {0, 1}
    assert protected[0]["reason"] == "pending_candidate"
    assert protected[1]["reason"] == "cat_draft"


def test_operations_layer_blocks_model_dangerous_authorization():
    import pytest
    from folith.application import operations
    with pytest.raises(operations.ConfirmationRequiredError) as excinfo:
        operations.authorize_operation(
            operations.OPERATION_APPLY_CONSISTENCY_REPAIR,
            actor="model", confirmed=True)
    assert "模型" in str(excinfo.value)
    assert operations.authorize_operation(
        operations.OPERATION_SUBMIT_CANDIDATES, actor="model")
