"""OC-305 / #944 §5 PR-D: approved-rule wiring and read-only preview API."""
from __future__ import annotations

import copy

from folith import book_bible
from folith import book_bible_approval as approval
from folith import book_bible_ripple as ripple
from folith import translation_candidates as tc
from folith.engine import book_bible_ops as ops


def _pair(uid, source, target, **extra):
    pair = {
        "segment_uid": uid,
        "source": source,
        "target": target,
        "reviewed": False,
        "review_status": "not_reviewed",
        "target_provenance": "generated",
        "from_tm": False,
    }
    pair.update(extra)
    return pair


def _occ(uid, source, surface, **extra):
    start = extra.pop("start", None)
    if start is None:
        start = source.index(surface)
    item = {
        "segment_uid": uid,
        "start": start,
        "end": start + len(surface),
        "surface": surface,
        "speaker": "周衡",
        "addressee": "林岚",
        "usage": "address",
        "status": "confirmed",
    }
    item.update(extra)
    return item


def _rule_row(rule_id, *, rendering, scope="book", version=2,
              exceptions=None, speaker="周衡", addressee="林岚",
              usage="address", status="approved", **extra):
    row = {
        "rule_id": rule_id,
        "version": version,
        "status": status,
        "speaker": speaker,
        "addressee": addressee,
        "usage": usage,
        "scope": scope,
        "rendering": rendering,
        "order_id": "bo-1",
        "order_version": 2,
    }
    if exceptions:
        row["exceptions"] = list(exceptions)
    row.update(extra)
    return row


def _approved_payload(rules, *, proposals=None, status="approved",
                      version=2, order_id="bo-1"):
    return {
        "schema_version": 1,
        "seq": 2,
        "work_order": {
            "order_id": order_id,
            "version": version,
            "status": status,
            "approved_version": version if status == "approved" else None,
        },
        "proposals": list(proposals or ()),
        "approved_rules": list(rules),
    }


def _demo_state():
    pairs = [
        _pair("c7", "第七章：周衡见到林岚。", "第七章：周衡见到阿岚。"),
        _pair("c8", "第八章：周衡见到林岚。", "第八章：周衡见到阿岚。"),
        _pair("locked", "锁定句：周衡对林岚说。",
              "锁定句：周衡对她说阿岚。", locked=True),
        _pair("unknown", "未知说话人：对林岚说。",
              "未知说话人：对她说阿岚。"),
        _pair("ch9", "第九章：周衡对林岚说话。",
              "第九章：周衡对阿岚说话。"),
    ]
    new_rules = [
        _rule_row(
            "r-transition", rendering="阿岚", scope="from_chapter:8",
            exceptions=[{"scope": "chapter:9", "rendering": "林小姐",
                         "reason": "正式场合"}]),
        _rule_row("r-default", rendering="林小姐", scope="book"),
        # Malformed stale projection row tied to a pending proposal: must
        # never enter production rules.
        _rule_row("r-pending", rendering="错误待批译名", scope="book",
                  source_proposal_id="pending-p"),
    ]
    proposals = [{
        "proposal_id": "pending-p", "version": 1, "kind": "address_rule",
        "source": "林岚", "target": "错误待批译名", "speaker": "周衡",
        "addressee": "林岚", "usage": "address", "scope": "book",
        "status": "pending_approval", "order_id": "bo-1",
        "order_version": 2,
    }]
    state = {
        "pairs": pairs,
        "paras": [pair["source"] for pair in pairs],
        "findings": [],
        "glossary": [],
        "entity_registry": [],
        "book_bible_approval": _approved_payload(
            new_rules, proposals=proposals),
    }
    old_rules = {"rules": [
        _rule_row("r-old-transition", rendering="阿岚",
                  scope="from_chapter:7", version=1,
                  order_id="bo-old", order_version=1),
        _rule_row("r-old-default", rendering="林小姐", scope="book",
                  version=1, order_id="bo-old", order_version=1),
    ]}
    occurrences = [
        _occ("c7", pairs[0]["source"], "林岚",
             chapter=7, paragraph=0),
        _occ("c8", pairs[1]["source"], "林岚",
             chapter=8, paragraph=1),
        _occ("locked", pairs[2]["source"], "林岚",
             chapter=7, paragraph=2),
        _occ("unknown", pairs[3]["source"], "林岚",
             speaker="", chapter=7, paragraph=3),
        _occ("ch9", pairs[4]["source"], "林岚",
             chapter=9, paragraph=4),
    ]
    c7_signature = tc.pair_signature(pairs[0])
    findings = [
        {"finding_id": "f-1", "segment_uid": "c7",
         "baseline": c7_signature},
        {"issue_id": "f-2", "segment_index": 0,
         "baseline": c7_signature},
        # A finding for a different translation baseline is not attached.
        {"finding_id": "f-3", "segment_uid": "c7",
         "baseline": {**c7_signature, "target": "别的基线译文。"}},
        {"finding_id": "f-4", "segment_index": 1},
    ]
    return state, old_rules, occurrences, findings


def test_preview_api_carries_fingerprints_baseline_finding_ids_and_is_read_only():
    state, old_rules, occurrences, findings = _demo_state()
    before = (copy.deepcopy(state), copy.deepcopy(old_rules),
              copy.deepcopy(occurrences), copy.deepcopy(findings))

    preview = ops.preview_book_bible_ripple(
        state, old_rules=old_rules, occurrences=occurrences,
        findings=findings)

    # Chapter 7's address changes; chapter 8 stays; locked/unknown/ch9 are
    # classified correctly.
    assert [item.segment_uid for item in preview.applicable] == ["c7"]
    assert [item.segment_uid for item in preview.already_ok] == ["c8"]
    assert [item.segment_uid for item in preview.protected] == ["locked"]
    assert preview.protected[0].protection == ("locked",)
    assert preview.needs_review[0].segment_uid == "unknown"
    assert preview.needs_review[0].reason == "missing_speaker"
    assert [item.segment_uid for item in preview.exception] == ["ch9"]
    assert preview.exception[0].reason == "name_exception"
    assert "正式场合" in preview.exception[0].detail

    # Pending proposal / stale approved_rules projection never enters rules.
    records = book_bible.approved_rule_records(state)
    assert [row["rule_id"] for row in records] == [
        "r-transition", "r-default"]
    assert all(row["rule_id"] != "r-pending" for row in records)
    assert all("错误待批译名" not in str(item.new_decision)
               for item in preview.applicable)

    # Preview rows carry baseline, merged finding IDs, edits and diffs.
    assert len(preview.rows) == 1
    row = preview.rows[0]
    assert row["segment_uid"] == "c7"
    assert row["segment_index"] == 0
    assert row["baseline"] == tc.pair_signature(state["pairs"][0])
    assert row["before"] == "第七章：周衡见到阿岚。"
    assert row["after"] == "第七章：周衡见到林小姐。"
    assert row["changed"] is True
    assert row["edits"] and row["edits"][0]["old_text"] == "阿岚"
    assert row["edits"][0]["new_text"] == "林小姐"
    assert row["target_spans"] == [[
        row["edits"][0]["target_start"], row["edits"][0]["target_end"]]]
    assert row["finding_ids"] == ["f-1", "f-2"]
    assert row["issue_ids"] == ["f-1", "f-2"]
    assert row["old_decision"] == "阿岚" and row["new_decision"] == "林小姐"
    assert row["old_rule_version"] == 1 and row["new_rule_version"] == 2
    assert row["occurrences"][0]["segment_uid"] == "c7"
    assert preview.already_ok[0].finding_ids == ("f-4",)
    assert preview.already_ok[0].segment_index == 1
    assert set(preview.baselines) == {"c7", "c8", "locked", "unknown", "ch9"}
    assert preview.baselines["c7"] == tc.pair_signature(state["pairs"][0])

    # Fingerprints and deterministic preview ID are exposed and consistent.
    assert preview.preview_id.startswith("rb-")
    assert preview.rules_fingerprint == ripple.rules_fingerprint(
        book_bible.approved_rule_set(state))
    assert preview.old_rules_fingerprint == ripple.rules_fingerprint(
        old_rules)
    assert preview.new_rules_fingerprint == preview.rules_fingerprint
    assert preview.evidence_fingerprint == ripple.evidence_fingerprint(
        occurrences)
    assert preview.approval_fingerprint
    assert preview["preview_id"] == preview.preview_id
    assert preview["rules_fingerprint"] == preview.rules_fingerprint
    assert preview["rule_fingerprint"] == preview.rules_fingerprint
    assert preview["evidence_fingerprint"] == preview.evidence_fingerprint
    assert preview["rows"] == preview.rows
    data = preview.to_dict()
    assert data["preview_id"] == preview.preview_id
    assert data["rules_fingerprint"] == preview.rules_fingerprint
    assert data["rows"] == preview.rows
    assert preview.preview_id == "rb-" + ripple.preview_fingerprint(preview)[:16]

    # Idempotent repeated preview and deep-unchanged inputs.
    repeated = ops.preview_book_bible_ripple(
        state, old_rules=old_rules, occurrences=occurrences,
        findings=findings)
    assert repeated.preview_id == preview.preview_id
    assert repeated.rows == preview.rows
    assert repeated.rules_fingerprint == preview.rules_fingerprint
    assert repeated.evidence_fingerprint == preview.evidence_fingerprint
    assert state == before[0]
    assert old_rules == before[1]
    assert occurrences == before[2]
    assert findings == before[3]
    assert "translation_candidates" not in state

    # Unapproved work order exposes no production rules.
    pending_state = copy.deepcopy(state)
    pending_state["book_bible_approval"]["work_order"]["status"] = \
        "pending_approval"
    pending_state["book_bible_approval"]["work_order"]["approved_version"] = None
    assert book_bible.approved_rule_records(pending_state) == []
    assert book_bible.approved_rules(pending_state) == []
    assert book_bible.bible_rule_set(pending_state).rules == ()
    # Reading pending state stays read-only too.
    assert pending_state != before[0]
    pending_before = copy.deepcopy(pending_state)
    book_bible.approved_rule_records(pending_state)
    assert pending_state == pending_before


def test_derived_occurrences_wire_same_surname_polysemy_and_long_compound():
    state = {
        "pairs": [
            _pair("u1", "林岚和林知夏在夜里读《白夜》，讨论大模型。", "译文一"),
            _pair("u2", "我们讨论大模型，也讨论模型。", "译文二"),
        ],
        "paras": [
            "林岚和林知夏在夜里读《白夜》，讨论大模型。",
            "我们讨论大模型，也讨论模型。",
        ],
        "entity_registry": [
            {"id": "e-linlan", "source_form": "林岚",
             "preferred_target": "林岚译", "entity_type": "person",
             "aliases": [], "status": "locked"},
            {"id": "e-linxia", "source_form": "林知夏",
             "preferred_target": "林知夏译", "entity_type": "person",
             "aliases": ["知夏"], "status": "locked"},
            {"id": "e-baiye-title", "source_form": "白夜",
             "preferred_target": "《白夜》", "entity_type": "book_title",
             "aliases": [], "status": "locked"},
            {"id": "e-baiye-person", "source_form": "白夜",
             "preferred_target": "白夜", "entity_type": "person",
             "aliases": [], "status": "locked"},
            {"id": "e-bigmodel", "source_form": "大模型",
             "preferred_target": "大模型", "entity_type": "other_proper_noun",
             "aliases": [], "status": "locked"},
            {"id": "e-model", "source_form": "模型",
             "preferred_target": "模型", "entity_type": "other_proper_noun",
             "aliases": [], "status": "locked"},
        ],
    }
    before = copy.deepcopy(state)
    records = book_bible.bible_occurrence_records(state)
    assert state == before

    by_surface = {}
    for item in records:
        by_surface.setdefault(item.surface, []).append(item)
    # Same surname, different people stay distinct.
    assert [item.candidate_ids for item in by_surface["林岚"]] == [("e-linlan",)]
    assert [item.candidate_ids for item in by_surface["林知夏"]] == [
        ("e-linxia",)]
    # One surface with two meanings in one segment keeps both candidates.
    assert len(by_surface["白夜"]) == 1
    assert set(by_surface["白夜"][0].candidate_ids) == {
        "e-baiye-title", "e-baiye-person"}
    assert by_surface["白夜"][0].status == "needs_review"
    # Long compound protects the shorter term inside it; standalone later
    # occurrence of the short term is still recalled.
    u2_surfaces = [(item.surface, item.start, item.end)
                   for item in records if item.segment_uid == "u2"]
    assert u2_surfaces == [("大模型", 4, 7), ("模型", 11, 13)]
    assert not any(start == 5 for _surface, start, _end in u2_surfaces)

    # Explicit occurrence records passed through the ops reader are copied
    # and never mutated.
    explicit = [{"segment_uid": "u1", "start": 0, "end": 2,
                 "surface": "林岚", "status": "confirmed"}]
    before_explicit = copy.deepcopy(explicit)
    assert ops.occurrence_records(state, occurrences=explicit) == explicit
    assert explicit == before_explicit


def test_preview_helpers_project_all_categories_and_recompute_deterministically():
    old = {"rules": [{
        "status": "approved", "version": 1, "speaker": "周衡",
        "addressee": "林岚", "usage": "address", "scope": "book",
        "rendering": "阿岚",
    }]}
    new = {"rules": [{
        "status": "approved", "version": 2, "speaker": "周衡",
        "addressee": "林岚", "usage": "address", "scope": "book",
        "rendering": "林小姐",
    }]}
    segments = {"u1": {"segment_uid": "u1", "source": "周衡对林岚说话。"},
                "u2": {"segment_uid": "u2", "source": "锁定：周衡对林岚说话。"}}
    occurrences = [
        {"segment_uid": "u1", "start": 3, "end": 5, "surface": "林岚",
         "speaker": "周衡", "addressee": "林岚", "usage": "address",
         "status": "confirmed", "chapter": 7, "paragraph": 1},
        {"segment_uid": "u2", "start": 6, "end": 8, "surface": "林岚",
         "speaker": "周衡", "addressee": "林岚", "usage": "address",
         "status": "confirmed", "chapter": 7, "paragraph": 2},
    ]
    translations = {
        "u1": {"target": "周衡对阿岚说话。"},
        "u2": {"target": "锁定：周衡对阿岚说话。", "locked": True},
    }
    baseline = {
        "u1": {"source": "周衡对林岚说话。", "target": "周衡对阿岚说话。"},
        "u2": {"source": "锁定：周衡对林岚说话。",
               "target": "锁定：周衡对阿岚说话。"},
    }
    findings = {"u1": ["f-a"], "u2": ["f-b"]}
    before = (copy.deepcopy(segments), copy.deepcopy(old),
              copy.deepcopy(new), copy.deepcopy(occurrences),
              copy.deepcopy(translations), copy.deepcopy(baseline),
              copy.deepcopy(findings))

    preview = ripple.preview_ripple(
        segments, old, new, occurrences, translations,
        baseline=baseline, findings=findings)
    assert preview.rows[0]["finding_ids"] == ["f-a"]
    assert preview.rows[0]["baseline"] == ripple.baseline_signature(
        baseline["u1"])
    all_rows = ripple.project_preview_rows(preview, include_all=True)
    assert {row["segment_uid"] for row in all_rows} == {"u1", "u2"}
    protected = [row for row in all_rows if row["category"] == "protected"]
    assert protected and protected[0]["segment_uid"] == "u2"
    assert protected[0]["finding_ids"] == ["f-b"]

    recomputed = ripple.recompute_preview(
        segments, old, new, occurrences, translations,
        baseline=baseline, findings=findings)
    assert recomputed.preview_id == preview.preview_id
    assert ripple.recompute_preview_rows(
        segments, old, new, occurrences, translations,
        baseline=baseline, findings=findings) == preview.rows
    assert (segments, old, new, occurrences, translations, baseline,
            findings) == before


def test_pending_and_rejected_proposals_never_enter_preview_and_approval_is_idempotent():
    state = {
        "pairs": [_pair("u1", "周衡对林岚说话。", "周衡对阿岚说话。")],
        "paras": ["周衡对林岚说话。"],
        "book_bible_approval": _approved_payload(
            [
                _rule_row("r-good", rendering="林小姐", version=1),
                _rule_row("r-bad-status", rendering="待批坏行",
                          status="pending_approval"),
            ],
            proposals=[
                {"proposal_id": "pending-1", "version": 1,
                 "kind": "address_rule", "source": "林岚",
                 "target": "待批译名", "speaker": "周衡",
                 "addressee": "林岚", "usage": "address", "scope": "book",
                 "status": "pending_approval", "order_id": "bo-1",
                 "order_version": 2},
                {"proposal_id": "rejected-1", "version": 1,
                 "kind": "address_rule", "source": "林岚",
                 "target": "被拒译名", "speaker": "周衡",
                 "addressee": "林岚", "usage": "address", "scope": "book",
                 "status": "rejected", "order_id": "bo-1",
                 "order_version": 2},
            ],
            version=1,
        ),
    }
    # Align the approved work order/rule versions in this fixture.
    state["book_bible_approval"]["work_order"]["version"] = 1
    state["book_bible_approval"]["work_order"]["approved_version"] = 1
    state["book_bible_approval"]["approved_rules"][0]["order_version"] = 1
    before = copy.deepcopy(state)

    assert [row["rule_id"] for row in
            book_bible.approved_rule_records(state)] == ["r-good"]
    occurrences = [
        _occ("u1", state["paras"][0], "林岚", chapter=7, paragraph=0),
    ]
    old_rules = {"rules": [{
        "status": "approved", "version": 1, "speaker": "周衡",
        "addressee": "林岚", "usage": "address", "scope": "book",
        "rendering": "阿岚",
    }]}
    preview = ops.preview_book_bible_ripple(
        state, old_rules=old_rules, occurrences=occurrences)
    assert [item.new_decision for item in preview.applicable] == ["林小姐"]
    assert all("待批" not in str(item.new_decision)
               for item in preview.applicable)
    assert all("被拒" not in str(item.new_decision)
               for item in preview.applicable)
    again = ops.preview_book_bible_ripple(
        state, old_rules=old_rules, occurrences=occurrences)
    assert again.preview_id == preview.preview_id
    assert again.rows == preview.rows
    assert state == before
    # Editing a still-pending proposal never changes approved production
    # rules, rows or the preview id.
    pending_edited = copy.deepcopy(state)
    pending_edited["book_bible_approval"]["proposals"][0]["target"] = \
        "新待批译名"
    pending_preview = ops.preview_book_bible_ripple(
        pending_edited, old_rules=old_rules, occurrences=occurrences)
    assert pending_preview.preview_id == preview.preview_id
    assert pending_preview.rows == preview.rows

    # Existing approval state machine: repeating approval of one version is
    # idempotent and never writes/duplicates decisions.
    proposals = [approval.Proposal(
        id="p-1", kind=approval.KIND_ADDRESS_RULE, source="林岚",
        target="林小姐", speaker="周衡", addressee="林岚",
        usage="address", scope="book")]
    order = approval.work_order(proposals, order_id="bo-repeat", version=1)
    pending = approval.submit_for_approval(order)
    first = approval.approve_work_order(pending)
    second = approval.approve_work_order(first.work_order)
    assert first.changed is True and first.start_allowed is True
    assert second.changed is False and second.start_allowed is False
    assert second.work_order.start_count == 1
    assert second.work_order.started_version == 1

def test_workspace_preview_wrapper_is_read_only_and_serialisable():
    from folith.application import workspace

    state, old_rules, occurrences, findings = _demo_state()
    before = copy.deepcopy(state)
    data = workspace.preview_book_bible_ripple(
        "demo-job", state=state, old_rules=old_rules,
        occurrences=occurrences, findings=findings)
    assert isinstance(data, dict)
    assert data["preview_id"].startswith("rb-")
    assert data["rows"][0]["segment_uid"] == "c7"
    assert data["rows"][0]["finding_ids"] == ["f-1", "f-2"]
    assert data["rules_fingerprint"]
    assert data["evidence_fingerprint"]
    assert state == before
