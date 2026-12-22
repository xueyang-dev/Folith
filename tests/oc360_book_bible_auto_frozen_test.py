"""OC-360 / #944: distinguish auto-frozen terms from human-confirmed entries."""
from __future__ import annotations

import pytest

from folith import book_bible, book_bible_proposal_producer, book_bible_runtime


def _state():
    return {
        "paras": ["manual term and auto term and pending term."],
        "pairs": [{"source": "manual term and auto term and pending term.",
                   "target": "手工译名与自动译名及候选译名。"}],
        "glossary": [
            {"id": "manual-1", "source": "manual term", "target": "手工译名",
             "preferred": "手工译名", "status": "locked",
             "behavior": "translate", "origin": "user"},
            {"id": "auto-1", "source": "auto term", "target": "自动译名",
             "preferred": "自动译名", "status": "locked",
             "behavior": "translate", "origin": "auto_frozen"},
            {"id": "pending-1", "source": "pending term", "target": "候选译名",
             "preferred": "候选译名", "status": "candidate",
             "behavior": "translate"},
        ],
    }


def test_public_entries_separate_auto_locked_from_human_confirmed():
    state = _state()
    bible = book_bible.build_book_bible(state)
    by_source = {entry["source"]: entry for entry in bible["entries"]}

    manual = by_source["manual term"]
    auto = by_source["auto term"]
    pending = by_source["pending term"]
    assert manual["confirmed"] is True
    assert manual["status"] == "confirmed"
    assert manual["auto_locked"] is False
    assert auto["confirmed"] is False
    assert auto["status"] == "auto_locked"
    assert auto["auto_locked"] is True
    assert auto["locked"] is True
    assert auto["provenance"] == "auto_frozen"
    assert pending["confirmed"] is False
    assert pending["status"] == "candidate"
    assert pending["auto_locked"] is False

    assert [entry["source"] for entry in bible["confirmed"]] == ["manual term"]
    assert [entry["source"] for entry in bible["auto_locked"]] == ["auto term"]
    assert all(entry["source"] != "auto term" for entry in bible["candidates"])
    assert bible["stats"]["confirmed"] == 1
    assert bible["stats"]["auto_locked"] == 1
    assert bible["stats"]["candidates"] == len(bible["candidates"])
    assert "auto term" not in {entry["source"] for entry in bible["candidates"]}

    markdown = book_bible.render_markdown(bible)
    assert "## 已确认条目" in markdown
    assert "## 自动锁定条目" in markdown
    assert "| auto term | 自动译名 |" in markdown
    assert "| manual term | 手工译名 |" in markdown
    auto_row = next(line for line in markdown.splitlines()
                    if line.startswith("| auto term |"))
    assert "自动锁定" in auto_row


def test_runtime_prompt_keeps_auto_locked_constraint_without_human_claim():
    state = _state()
    constraints = book_bible_runtime.render_runtime_constraints(
        state, [state["paras"][0]], segment_ids=[0])
    assert book_bible_runtime.BOOK_BIBLE_CONSTRAINTS_TITLE in constraints
    assert "已锁定；仅当前批次" in constraints
    assert "人工已确认" not in constraints
    assert "使用「手工译名」" in constraints
    assert "使用「自动译名」" in constraints
    assert "已锁定规则" in constraints
    assert "已确认规则" not in constraints


def test_book_bible_dialog_distinguishes_three_statuses():
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from folith.qt.book_bible_dialog import BookBibleDialog

    app = QApplication.instance() or QApplication([])
    state = _state()
    bible = book_bible.build_book_bible(state)
    dialog = BookBibleDialog(bible)
    try:
        items = {}
        for index in range(dialog.tree.topLevelItemCount()):
            item = dialog.tree.topLevelItem(index)
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            items[entry["source"]] = (item, entry)
        manual_item, _ = items["manual term"]
        auto_item, _ = items["auto term"]
        pending_item, _ = items["pending term"]
        assert manual_item.text(4) == "已确认"
        assert manual_item.text(1) == "手工译名"
        assert auto_item.text(4) == "自动锁定"
        assert auto_item.text(1) == "自动译名"
        assert not (auto_item.flags() & Qt.ItemFlag.ItemIsEditable)
        assert pending_item.text(4) == "待确认"
        assert pending_item.text(1) == "候选译名"
        assert dialog.summary_label.text() == (
            f"已确认 1 条 · 自动锁定 1 条 · 待确认 {len(bible['candidates'])} 条")
        assert "自动锁定来自自动抽取，未经人工确认" in dialog.hint_label.text()
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_approval_proposals_skip_auto_frozen_and_runtime_still_enforces_it():
    state = _state()
    proposals = book_bible_proposal_producer.build_proposals(state)
    assert all(row["source"] != "auto term" for row in proposals)
    assert any(row["source"] == "pending term" for row in proposals)
    assert book_bible.approved_rule_records(state) == []
    assert book_bible_runtime.derive_runtime(state).rules


def test_user_updated_auto_frozen_entry_becomes_confirmed(tmp_path, monkeypatch):
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "oc360b-user-edit"
    state = core.new_job_state("book.docx")
    state["glossary"] = core.normalize_glossary([{
        "id": "auto-term", "source": "Mr. Bingley", "target": "彬格莱先生",
        "preferred": "彬格莱先生", "status": "locked",
        "behavior": "translate", "origin": "auto_frozen",
    }])
    core.save_job_state(job_id, state)
    updated, ok, message = core.update_glossary_entry(
        job_id, "auto-term", preferred="宾利先生")
    assert ok, message
    assert updated["glossary"][0]["origin"] == "auto_frozen"
    action = updated["human_actions"][-1]
    assert action["action"] == "glossary_entry_updated"
    assert action["finding_id"] == "glossary:auto-term"
    assert action["actor"] == "user"

    bible = book_bible.build_book_bible(updated)
    entry = next(item for item in bible["entries"]
                 if item["id"] == "auto-term")
    assert entry["confirmed"] is True
    assert entry["status"] == "confirmed"
    assert entry["auto_locked"] is False
    assert entry["provenance"] == "auto_frozen"
    assert bible["auto_locked"] == []
    assert [item["source"] for item in bible["confirmed"]] == ["Mr. Bingley"]


@pytest.mark.parametrize("action", [
    {"action": "glossary_entry_updated", "finding_id": "glossary:auto-1",
     "actor": "system", "actor_type": "human"},
    {"action": "glossary_entry_updated", "finding_id": "glossary:auto-1",
     "actor": "model", "actor_type": "human"},
    {"action": "glossary_entry_updated", "finding_id": "glossary:auto-1",
     "actor": "user", "actor_type": "model"},
    {"action": "glossary_entry_updated", "finding_id": "glossary:auto-1",
     "actor": "auto", "actor_type": "human"},
    {"action": "glossary_entry_updated", "finding_id": "glossary:auto-1",
     "actor": "worker", "actor_type": "human"},
    {"action": "glossary_status_updated", "finding_id": "glossary:auto-1",
     "actor": "system", "actor_type": "human"},
])
def test_automatic_action_records_do_not_make_auto_frozen_confirmed(action):
    state = _state()
    state["human_actions"] = [dict(action)]
    bible = book_bible.build_book_bible(state)
    entry = next(item for item in bible["entries"]
                 if item["source"] == "auto term")
    assert entry["confirmed"] is False
    assert entry["status"] == "auto_locked"
    assert entry["auto_locked"] is True
    assert entry["provenance"] == "auto_frozen"


def test_batch_status_change_leaves_a_human_record_that_confirms(tmp_path,
                                                                  monkeypatch):
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "oc360b-status-edit"
    state = core.new_job_state("book.docx")
    state["glossary"] = core.normalize_glossary([{
        "id": "auto-1", "source": "auto term", "target": "自动译名",
        "preferred": "自动译名", "status": "provisional",
        "behavior": "translate", "origin": "auto_frozen",
    }])
    core.save_job_state(job_id, state)
    updated = core.set_glossary_entry_status(job_id, ["auto-1"], "locked")
    action = updated["human_actions"][-1]
    assert action["action"] == "glossary_status_updated"
    assert action["finding_id"] == "glossary:auto-1"
    assert action["actor"] == "user"
    bible = book_bible.build_book_bible(updated)
    entry = next(item for item in bible["entries"]
                 if item["id"] == "auto-1")
    assert entry["confirmed"] is True
    assert entry["auto_locked"] is False
    assert entry["provenance"] == "auto_frozen"
