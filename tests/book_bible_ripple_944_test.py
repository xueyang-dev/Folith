"""OC-290 / #944 §4: read-only ripple preview (pure logic, in-memory)."""
from __future__ import annotations

import copy

from folith.book_bible_occurrences import Occurrence
from folith.book_bible_ripple import (
    CATEGORY_NEEDS_REVIEW,
    preview_ripple,
)
from folith.book_bible_rules import (
    AddressException,
    AddressRule,
    RelationFact,
    RuleScope,
    RuleSet,
)


def _relations():
    return (
        RelationFact("周衡", "林岚", "哥哥", "older_brother",
                     status="approved", version=2, segment=18,
                     quote="周衡是林岚的哥哥。"),
        RelationFact("林知夏", "林岚", "妹妹", "younger_sister",
                     status="approved", version=1, segment=20,
                     quote="林知夏是林岚的妹妹。"),
    )


def _rules(transition_chapter, *, exception=False):
    rules = (
        AddressRule(
            status="approved", version=2, addressee="林岚", speaker="周衡",
            usage="address", scope=RuleScope.book(), rendering="林小姐",
            source_segment=18,
        ),
        AddressRule(
            status="approved", version=2, addressee="林岚", speaker="周衡",
            usage="address", relation="哥哥",
            scope=RuleScope.from_chapter(transition_chapter),
            rendering="阿岚", source_segment=21,
            exceptions=(AddressException(
                scope=RuleScope.chapter(9), rendering="林小姐",
                reason="正式场合"),) if exception else (),
        ),
        AddressRule(
            status="approved", version=1, addressee="林岚", speaker="林知夏",
            usage="address", relation="妹妹", scope=RuleScope.book(),
            rendering="姐姐", source_segment=20,
        ),
        AddressRule(
            status="approved", version=1, addressee="林岚", speaker="旁白",
            usage="narration", scope=RuleScope.book(), rendering="林岚",
            source_segment=2,
        ),
    )
    return RuleSet(rules=rules, relations=_relations())


def _occ(uid, source, surface, *, chapter, paragraph, speaker="周衡",
         addressee="林岚", usage="address", status="confirmed", **extra):
    start = source.index(surface)
    item = {
        "segment_uid": uid,
        "start": start,
        "end": start + len(surface),
        "surface": surface,
        "speaker": speaker,
        "addressee": addressee,
        "usage": usage,
        "status": status,
        "chapter": chapter,
        "paragraph": paragraph,
    }
    item.update(extra)
    return item


def _demo_inputs():
    segments = {
        "c7-zhou": "第七章：周衡见到林岚。",
        "c8-zhou": "第八章：周衡见到林岚。",
        "sister": "林知夏叫林岚姐姐。",
        "narration": "旁白提到林岚。",
        "locked": "锁定句：周衡对林岚说。",
        "unknown": "未知说话人：对林岚说。",
        "changed": "第七章：周衡再次见到林岚。",
    }
    occurrences = [
        _occ("c7-zhou", segments["c7-zhou"], "林岚",
             chapter=7, paragraph=70),
        _occ("c8-zhou", segments["c8-zhou"], "林岚",
             chapter=8, paragraph=90),
        _occ("sister", segments["sister"], "林岚",
             chapter=7, paragraph=71, speaker="林知夏"),
        _occ("narration", segments["narration"], "林岚",
             chapter=7, paragraph=72, speaker="旁白", usage="narration"),
        _occ("locked", segments["locked"], "林岚",
             chapter=7, paragraph=73),
        _occ("unknown", segments["unknown"], "林岚",
             chapter=7, paragraph=74, speaker=""),
        _occ("changed", segments["changed"], "林岚",
             chapter=7, paragraph=75),
    ]
    translations = {
        "c7-zhou": "第七章：周衡见到阿岚。",
        "c8-zhou": "第八章：周衡见到阿岚。",
        "sister": "林知夏叫林岚姐姐。",
        "narration": "旁白提到林岚。",
        "locked": {"target": "锁定句：周衡对她说阿岚。", "locked": True},
        "unknown": "未知说话人：对她说阿岚。",
        "changed": "第七章：周衡再次见到岚姐。",
    }
    return segments, occurrences, translations


def test_demo_turning_point_moved_to_chapter_eight():
    segments, occurrences, translations = _demo_inputs()
    before = (copy.deepcopy(segments), copy.deepcopy(occurrences),
              copy.deepcopy(translations))
    old_rules, new_rules = _rules(7), _rules(8)
    old_snapshot, new_snapshot = copy.deepcopy(old_rules), copy.deepcopy(new_rules)

    preview = preview_ripple(
        segments, old_rules, new_rules, occurrences, translations)

    # Chapter 7's 周衡 address is the only applicable rewrite: old rule says
    # 阿岚, new rule falls back to the book default 林小姐.  Current target has
    # 阿岚, so a safe replacement and a merged diff are produced.
    applicable = {item.segment_uid: item for item in preview.applicable}
    assert set(applicable) == {"c7-zhou"}
    item = applicable["c7-zhou"]
    assert item.old_decision == "阿岚" and item.new_decision == "林小姐"
    assert item.span == (len("第七章：周衡见到"),
                         len("第七章：周衡见到") + 2)
    assert item.target_span is not None
    assert item.reason == "safe_replacement"
    assert item.old_target_text == "阿岚"
    assert item.new_target_text == "林小姐"

    # Chapter 8, the sister's address and narration were already conforming.
    already = {item.segment_uid: item for item in preview.already_ok}
    assert set(already) == {"c8-zhou", "sister", "narration"}
    assert already["c8-zhou"].old_decision == "阿岚"
    assert already["c8-zhou"].new_decision == "阿岚"
    assert already["sister"].old_decision == already["sister"].new_decision == "姐姐"
    assert already["narration"].old_decision == already["narration"].new_decision == "林岚"

    # The locked sentence is listed separately with its skip reason.
    protected = {item.segment_uid: item for item in preview.protected}
    assert set(protected) == {"locked"}
    assert protected["locked"].protection == ("locked",)
    assert protected["locked"].reason == "protected:locked"
    assert "锁定" in protected["locked"].detail

    # Unknown speaker stays needs_review; changed target text is changed.
    review = {item.segment_uid: item for item in preview.needs_review}
    assert review["unknown"].reason == "missing_speaker"
    assert review["unknown"].new_decision is None
    changed = {item.segment_uid: item for item in preview.changed}
    assert set(changed) == {"changed"}
    assert changed["changed"].old_decision == "阿岚"
    assert changed["changed"].new_decision == "林小姐"
    assert changed["changed"].reason == "translation_changed"
    assert not preview.exception

    # Only the applicable segment got a diff, applied right-to-left.
    assert len(preview.diffs) == 1
    diff = preview.diffs[0]
    assert diff.segment_uid == "c7-zhou"
    assert diff.before == "第七章：周衡见到阿岚。"
    assert diff.after == "第七章：周衡见到林小姐。"
    assert diff.changed
    assert len(diff.edits) == 1
    assert diff.edits[0].old_text == "阿岚"
    assert diff.edits[0].new_text == "林小姐"
    assert preview["applicable"] == preview.applicable
    assert preview.get("diffs") == preview.diffs

    # Pure preview: inputs and rules are untouched (deep comparison).
    assert segments == before[0]
    assert occurrences == before[1]
    assert translations == before[2]
    assert old_rules == old_snapshot and new_rules == new_snapshot


def test_exception_uses_existing_rule_exception_path_without_editing():
    segments = {"ch9": "第九章：周衡对林岚说话。"}
    occurrences = [_occ("ch9", segments["ch9"], "林岚",
                        chapter=9, paragraph=100)]
    translations = {"ch9": "第九章：周衡对阿岚说话。"}
    preview = preview_ripple(
        segments, _rules(7), _rules(8, exception=True),
        occurrences, translations)
    assert len(preview.exception) == 1
    item = preview.exception[0]
    assert item.old_decision == "阿岚" and item.new_decision == "林小姐"
    assert item.reason == "name_exception"
    assert "正式场合" in item.detail
    assert not preview.applicable and not preview.diffs


def test_same_segment_multiple_occurrences_are_merged_right_to_left():
    text = "同一段里周衡叫林岚，随后又对林岚说话。"
    segments = {"multi": text}
    first = text.index("林岚")
    second = text.index("林岚", first + 1)
    occurrences = [
        _occ("multi", text, "林岚", chapter=7, paragraph=3,
             start=first, end=first + 2),
        _occ("multi", text, "林岚", chapter=7, paragraph=3,
             start=second, end=second + 2),
    ]
    translations = {"multi": "译文：周衡叫阿岚，随后又对阿岚说话。"}
    preview = preview_ripple(
        segments, _rules(7), _rules(8), occurrences, translations)
    assert len(preview.applicable) == 2
    diff = preview.diffs[0]
    assert diff.before == "译文：周衡叫阿岚，随后又对阿岚说话。"
    assert diff.after == "译文：周衡叫林小姐，随后又对林小姐说话。"
    assert len(diff.edits) == 2
    # Edits are emitted right-to-left and applied against the original text.
    assert diff.edits[0].target_start > diff.edits[1].target_start
    assert [edit.old_text for edit in diff.edits] == ["阿岚", "阿岚"]
    assert [edit.new_text for edit in diff.edits] == ["林小姐", "林小姐"]
    assert diff.edits_left_to_right[0].target_start < diff.edits_left_to_right[1].target_start


def test_overlapping_ranges_are_never_applied():
    # Target spans overlap explicitly.
    segments = {"target-overlap": "原文哈哈哈哈。"}
    occurrences = [
        {
            "segment_uid": "target-overlap", "start": 2, "end": 4,
            "surface": "哈哈", "speaker": "甲", "addressee": "乙",
            "usage": "address", "status": "confirmed", "chapter": 1,
            "paragraph": 1, "target_span": (0, 2),
        },
        {
            "segment_uid": "target-overlap", "start": 4, "end": 6,
            "surface": "哈哈", "speaker": "甲", "addressee": "乙",
            "usage": "address", "status": "confirmed", "chapter": 1,
            "paragraph": 1, "target_span": (1, 3),
        },
    ]
    rules = {
        "rules": [{
            "status": "approved", "version": 1, "speaker": "甲",
            "addressee": "乙", "usage": "address", "scope": "book",
            "rendering": "嘿嘿",
        }],
    }
    old_rules = {
        "rules": [{
            "status": "approved", "version": 1, "speaker": "甲",
            "addressee": "乙", "usage": "address", "scope": "book",
            "rendering": "哈哈",
        }],
    }
    preview = preview_ripple(
        segments, old_rules, rules, occurrences, {"target-overlap": "哈哈哈。"})
    assert not preview.applicable and not preview.diffs
    assert {item.reason for item in preview.needs_review} == {
        "overlapping_target_spans"}
    assert all(item.category == CATEGORY_NEEDS_REVIEW
               for item in preview.needs_review)

    # Source spans overlap: never guess which alignment is intended.
    source_text = "原文哈哈哈。"
    overlap_occ = [
        _occ("source-overlap", source_text, "哈哈", chapter=1, paragraph=1,
             start=2, end=4, speaker="甲", addressee="乙"),
        _occ("source-overlap", source_text, "哈哈", chapter=1, paragraph=1,
             start=3, end=5, speaker="甲", addressee="乙"),
    ]
    source_preview = preview_ripple(
        {"source-overlap": source_text}, old_rules, rules, overlap_occ,
        {"source-overlap": "译文哈哈哈。"})
    assert not source_preview.applicable and not source_preview.diffs
    assert {item.reason for item in source_preview.needs_review} == {
        "overlapping_source_spans"}


def test_longer_known_form_is_protected_and_ascii_boundaries_hold():
    segments = {"protect": "原文林岚。"}
    occurrences = [_occ("protect", segments["protect"], "林岚",
                        chapter=7, paragraph=10)]
    translations = {"protect": "当前译名：耶鲁大学。"}
    rules_old = {
        "rules": [{
            "status": "approved", "version": 1, "speaker": "周衡",
            "addressee": "林岚", "usage": "address", "scope": "book",
            "rendering": "耶鲁",
        }],
    }
    rules_new = {
        "rules": [{
            "status": "approved", "version": 1, "speaker": "周衡",
            "addressee": "林岚", "usage": "address", "scope": "book",
            "rendering": "耶鲁大学",
        }],
    }
    preview = preview_ripple(
        segments, rules_old, rules_new, occurrences, translations)
    # The target already has the longer new form: no 耶鲁大学大学 corruption.
    assert len(preview.already_ok) == 1
    assert not preview.applicable and not preview.diffs

    # A standalone old form still replaces safely.
    standalone = preview_ripple(
        segments, rules_old, rules_new, occurrences,
        {"protect": "当前译名：耶鲁。"})
    assert len(standalone.applicable) == 1
    assert standalone.diffs[0].after == "当前译名：耶鲁大学。"

    # ASCII word-boundary protection: AI must not match inside MAIN.
    ascii_old = {
        "rules": [{
            "status": "approved", "version": 1, "speaker": "周衡",
            "addressee": "林岚", "usage": "address", "scope": "book",
            "rendering": "AI",
        }],
    }
    ascii_new = {
        "rules": [{
            "status": "approved", "version": 1, "speaker": "周衡",
            "addressee": "林岚", "usage": "address", "scope": "book",
            "rendering": "人工智能",
        }],
    }
    ascii_preview = preview_ripple(
        segments, ascii_old, ascii_new, occurrences,
        {"protect": "The MAIN plan."})
    assert not ascii_preview.applicable and not ascii_preview.diffs
    assert ascii_preview.changed and ascii_preview.changed[0].reason == "translation_changed"


def test_protection_flags_and_alignment_failures():
    segments = {
        "edited": "原文林岚。", "accepted": "原文林岚。",
        "readonly": "原文林岚。", "excluded": "原文林岚。",
        "ambiguous": "原文林岚。", "stale": "原文林岚。",
        "proposed": "原文林岚。", "missing": "原文林岚。",
    }
    occurrences = []
    translations = {}
    flags = {
        "edited": {"human_edited": True},
        "accepted": {"human_accepted": True},
        "readonly": {"readonly": True},
        "excluded": {"excluded": True},
    }
    for uid, flag in flags.items():
        occurrences.append(_occ(uid, segments[uid], "林岚",
                                chapter=7, paragraph=11))
        translations[uid] = {"target": "译文阿岚。", **flag}
    # A single occurrence with two old-rendering matches is ambiguous.
    occurrences.append(_occ("ambiguous", segments["ambiguous"], "林岚",
                            chapter=7, paragraph=11))
    translations["ambiguous"] = "阿岚和阿岚。"
    # Stale source occurrence.
    stale_occ = _occ("stale", segments["stale"], "林岚",
                     chapter=7, paragraph=11)
    stale_occ["start"] = 0
    stale_occ["end"] = 2
    stale_occ["surface"] = "别的"
    occurrences.append(stale_occ)
    translations["stale"] = "译文阿岚。"
    # Unconfirmed occurrence status.
    occurrences.append(_occ("proposed", segments["proposed"], "林岚",
                            chapter=7, paragraph=11, status="proposed"))
    translations["proposed"] = "译文阿岚。"
    # No translation yet.
    occurrences.append(_occ("missing", segments["missing"], "林岚",
                            chapter=7, paragraph=11))
    translations.pop("missing", None)

    preview = preview_ripple(
        segments, _rules(7), _rules(8), occurrences, translations)
    protected = {item.segment_uid: item for item in preview.protected}
    assert set(protected) == set(flags)
    assert protected["edited"].protection == ("human_edited",)
    assert protected["accepted"].protection == ("human_accepted",)
    assert protected["readonly"].protection == ("readonly",)
    assert protected["excluded"].protection == ("excluded",)
    assert all(item.reason.startswith("protected:") for item in preview.protected)
    assert not preview.diffs
    review = {item.segment_uid: item for item in preview.needs_review}
    assert review["ambiguous"].reason == "ambiguous_alignment"
    assert review["stale"].reason == "stale_occurrence"
    assert review["proposed"].reason == "occurrence_not_confirmed"
    assert review["missing"].reason == "missing_translation"


def test_occurrence_dataclass_integration_and_source_overlap_ambiguity():
    source = "原文林岚。"
    confirmed = Occurrence(
        segment_uid="occ", start=2, end=4, surface="林岚",
        candidate_ids=("林岚",), entity_id="林岚", usage="address",
        status="confirmed",
        evidence=({"speaker": "周衡", "chapter": 7, "paragraph": 20},),
    )
    preview = preview_ripple(
        {"occ": source}, _rules(7), _rules(8), [confirmed],
        {"occ": "译文阿岚。"})
    assert len(preview.applicable) == 1
    assert preview.applicable[0].old_decision == "阿岚"
    assert preview.diffs[0].after == "译文林小姐。"

    proposed = Occurrence(
        segment_uid="occ", start=2, end=4, surface="林岚",
        candidate_ids=("林岚",), entity_id="林岚", usage="address",
        status="proposed",
        evidence=({"speaker": "周衡", "chapter": 7, "paragraph": 20},),
    )
    reviewed = preview_ripple(
        {"occ": source}, _rules(7), _rules(8), [proposed],
        {"occ": "译文阿岚。"})
    assert not reviewed.applicable and not reviewed.diffs
    assert reviewed.needs_review[0].reason == "occurrence_not_confirmed"

    # Missing speaker in a confirmed occurrence uses the rule resolver path.
    missing_speaker = Occurrence(
        segment_uid="occ", start=2, end=4, surface="林岚",
        candidate_ids=("林岚",), entity_id="林岚", usage="address",
        status="confirmed",
        evidence=({"speaker": "", "chapter": 7, "paragraph": 20},),
    )
    missing = preview_ripple(
        {"occ": source}, _rules(7), _rules(8), [missing_speaker],
        {"occ": "译文阿岚。"})
    assert missing.needs_review[0].reason == "missing_speaker"


def test_row_inputs_and_explicit_span_boundary_guards():
    segments = [
        {"segment_uid": "row-1", "source": "原文林岚。", "chapter": 7,
         "paragraph": 1, "speaker": "周衡", "addressee": "林岚",
         "usage": "address"},
        {"segment_uid": "row-2", "source": "原文AI。", "chapter": 7,
         "paragraph": 2, "speaker": "周衡", "addressee": "林岚",
         "usage": "address"},
    ]
    translations = [
        {"segment_uid": "row-1", "target": "译文阿岚。"},
        "MAIN and AI.",
    ]
    occurrences = [
        {"segment_uid": "row-1", "start": 2, "end": 4, "surface": "林岚",
         "status": "confirmed"},
        {"segment_uid": "row-2", "start": 2, "end": 4, "surface": "AI",
         "status": "confirmed", "target_span": (1, 3)},
    ]
    ascii_old = {
        "rules": [{
            "status": "approved", "version": 1, "speaker": "周衡",
            "addressee": "林岚", "usage": "address", "scope": "book",
            "rendering": "AI",
        }],
    }
    ascii_new = {
        "rules": [{
            "status": "approved", "version": 1, "speaker": "周衡",
            "addressee": "林岚", "usage": "address", "scope": "book",
            "rendering": "人工智能",
        }],
    }
    # row-1 uses the address rules; row-2 uses separate AI rules below.
    preview = preview_ripple(
        segments, _rules(7), _rules(8), occurrences[:1], translations)
    assert [item.segment_uid for item in preview.applicable] == ["row-1"]
    assert preview.diffs[0].after == "译文林小姐。"

    boundary = preview_ripple(
        segments, ascii_old, ascii_new, occurrences[1:], translations)
    assert not boundary.applicable and not boundary.diffs
    assert boundary.needs_review[0].reason == "boundary_unsafe"
