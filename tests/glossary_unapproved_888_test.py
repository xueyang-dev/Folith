"""#888: unapproved terms and locked-conflicting auto suggestions stay out of prompts."""
from __future__ import annotations

import io

from folith import knowledge, models, terminology
from folith.engine import glossary_checks
from folith.engine.glossary_checks import parse_termbase_csv


def _csv(rows):
    text = "Source,Target,Behavior,Status\n" + "\n".join(rows) + "\n"
    return parse_termbase_csv(io.BytesIO(text.encode("utf-8")))


def _selected_and_block(segment, entries):
    selected, _ = terminology.select_glossary_for_segments([segment], entries)
    return selected, terminology.glossary_block(selected)


def test_unapproved_user_term_stays_out_until_approved():
    entries = _csv([
        "folding,折行,translate,Approved",
        "restored output,复原输出,translate,Unapproved",
        "pending term,待定译名,translate,Pending",
    ])
    assert [(e["source"], e["status"], e.get("source_status")) for e in entries] == [
        ("folding", "locked", "approved"),
        ("restored output", "provisional", "unapproved"),
        ("pending term", "provisional", "pending"),
    ]
    segment = "restored output and pending term and folding."
    selected, block = _selected_and_block(segment, entries)
    assert "restored output" not in block and "复原输出" not in block
    assert "pending term" in block and "待定译名" in block
    assert "folding" in block and "折行" in block
    assert "restored output" not in glossary_checks.glossary_block(models.normalize_glossary(entries))

    entries[1]["status"] = "locked"  # term page approval
    assert models.normalize_glossary(entries)[1]["source_status"] == "unapproved"
    selected, block = _selected_and_block(segment, entries)
    assert "restored output" in block and "复原输出" in block
    assert "restored output" in glossary_checks.glossary_block(models.normalize_glossary(entries))


def test_user_pending_and_provisional_conflicts_are_still_injected():
    entries = _csv([
        "folding,折行,translate,Approved",
        "Line Folding Procedure,行折叠流程,translate,provisional",
        "Paper Folding Procedure,纸张折叠流程,translate,Pending",
    ])
    selected, block = _selected_and_block(
        "Line Folding Procedure and Paper Folding Procedure", entries)
    assert "folding" in block and "折行" in block
    assert "Line Folding Procedure" in block and "行折叠流程" in block
    assert "Paper Folding Procedure" in block and "纸张折叠流程" in block
    assert [e["source"] for e in selected] == [
        "folding", "Line Folding Procedure", "Paper Folding Procedure"]


def test_auto_provisional_conflicting_with_locked_is_not_injected():
    locked = models.normalize_glossary_entry({
        "source": "folding", "target": "折行", "behavior": "translate", "status": "locked"})
    candidate = knowledge._make_candidate({
        "source_expression": "Line Folding Procedure",
        "observed_target": "行折叠流程", "kind": "term"},
        ["Line Folding Procedure"], [], 0)
    hint = knowledge.provisional_hints([candidate], authoritative_entries=[locked])[0]
    assert hint["source_status"] == "auto"
    _, block = _selected_and_block("Line Folding Procedure", [locked, hint])
    assert "行折叠流程" not in block and "折行" in block

    kept = models.normalize_glossary_entry({
        "source": "Line Wrapping", "target": "自动换行",
        "behavior": "translate", "status": "provisional", "source_status": "auto"})
    selected, block = _selected_and_block(
        "Line Wrapping and Line Folding Procedure", [locked, hint, kept])
    assert "Line Wrapping" in block and "自动换行" in block
    assert "行折叠流程" not in block


def test_new_locked_marker_filters_unmarked_legacy_candidate():
    locked = _csv(["folding,折行,translate,Approved"])[0]
    unmarked = models.normalize_glossary_entry({
        "source": "Line Folding Procedure", "target": "行折叠流程",
        "behavior": "translate", "status": "provisional"})
    selected, block = _selected_and_block("Line Folding Procedure", [locked, unmarked])
    assert "行折叠流程" not in block and "折行" in block
    assert [e["source"] for e in selected] == ["folding"]


def test_legacy_entries_without_provenance_keep_previous_prompt():
    entries = [
        models.normalize_glossary_entry({
            "source": "folding", "target": "折行", "behavior": "translate", "status": "locked"}),
        models.normalize_glossary_entry({
            "source": "Line Folding Procedure", "target": "行折叠流程",
            "behavior": "translate", "status": "provisional"}),
        models.normalize_glossary_entry({
            "source": "restored output", "target": "复原输出",
            "behavior": "translate", "status": "provisional"}),
    ]
    segment = "Line Folding Procedure and restored output and folding."
    selected, block = _selected_and_block(segment, entries)
    assert "Line Folding Procedure" in block and "行折叠流程" in block
    assert "restored output" in block and "复原输出" in block
    assert "folding" in block and "折行" in block
