"""Regression tests for tabular QA, incremental parity, untranslated reporting, and legacy defaults (#1098)."""
from __future__ import annotations

import copy
import json
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import delivery_notes, incremental_delivery as inc, translation_target  # noqa: E402
from folith.application import task_setup  # noqa: E402
from folith.tabular import export as tab_export, pipeline as tab_pipe  # noqa: E402


def _make_bilingual_csv_state():
    csv_bytes = (
        "id,source,target\n"
        "u1,Hello {0},你好\n"
        "u2,Save {name} files,\n"
        "u3,Locked {0},\n"
        "u4,Items: %d,项目：%d\n"
        "u5,Untranslated row,\n"
    ).encode("utf-8")
    mapping = {
        "has_header": True,
        "columns": {0: "id", 1: "source", 2: "target"},
    }
    paras, _skipped, facts = tab_pipe.extract_tabular_source(
        "ui.csv", csv_bytes, mapping=mapping
    )
    tab = tab_pipe.build_tabular_state(facts)
    state = core.new_job_state("ui.csv")
    state["paras"] = list(paras)
    state["tabular"] = tab
    state["p1_done"] = True
    state["p2_done"] = True
    state["target_lang"] = "简体中文"
    state["delivery_config"]["deliver_original_tabular"] = True
    uids = tab["unit_ids"]
    state["pairs"] = [
        {
            "source": "Hello {0}",
            "target": "你好",  # pre-existing broken placeholder from file!
            "initial_target": "你好",
            "target_provenance": "imported_existing",
            "human_edited": False,
            "reviewed": False,
            "review_status": "not_reviewed",
            "external_segment": {"external_id": uids[0]},
        },
        {
            "source": "Save {name} files",
            "target": "保存 {name} 文件",
            "initial_target": "",
            "reviewed": False,
            "review_status": "not_reviewed",
            "external_segment": {"external_id": uids[1]},
        },
        {
            "source": "Locked {0}",
            "target": "",
            "initial_target": "",
            "readonly": True,
            "readonly_reason": "locked",
            "target_provenance": "tabular_locked",
            "reviewed": False,
            "review_status": "not_reviewed",
            "external_segment": {"external_id": uids[2]},
        },
        {
            "source": "Items: %d",
            "target": "项目：%d",
            "initial_target": "项目：%d",
            "target_provenance": "imported_existing",
            "human_edited": False,
            "reviewed": False,
            "review_status": "not_reviewed",
            "external_segment": {"external_id": uids[3]},
        },
        {
            "source": "Untranslated row",
            "target": "已译行",
            "initial_target": "",
            "reviewed": False,
            "review_status": "not_reviewed",
            "external_segment": {"external_id": uids[4]},
        },
    ]
    return state, csv_bytes


def test_untouched_imported_existing_broken_vars_is_actionable_not_blocking():
    state, csv_bytes = _make_bilingual_csv_state()

    findings = tab_export.check_tabular_pairs(state, csv_bytes)
    assert len(findings) == 1
    f0 = findings[0]
    assert f0["segment_index"] == 0
    assert f0["severity"] == "actionable"
    assert "源文件里的已有译文变量不一致，未改动" in f0["summary"]

    # Delivery validation must NOT block on untouched existing broken variables
    val = core.validate_delivery_translation_state(copy.deepcopy(state))
    assert val["blocking"] is False
    assert val["blocking_findings"] == []
    assert any(
        f.get("segment_index") == 0 and f.get("severity") == "actionable"
        for f in val["qa_findings"]
    )

    # Export succeeds and keeps row:2 untouched in file
    out_bytes, report, _name = tab_export.export_tabular_bytes(state, csv_bytes)
    assert "u1,Hello {0},你好" in out_bytes.decode("utf-8")
    assert report["untranslated_count"] == 0

    # Once user edits the cell (still broken), it becomes blocking and blocks export
    edited = copy.deepcopy(state)
    edited["pairs"][0]["target"] = "你好世界"
    edited["pairs"][0]["human_edited"] = True
    edited_findings = tab_export.check_tabular_pairs(edited, csv_bytes)
    assert edited_findings[0]["severity"] == "blocking"
    edited_val = core.validate_delivery_translation_state(copy.deepcopy(edited))
    assert edited_val["blocking"] is True
    with pytest.raises(tab_export.TabularBrokenPlaceholderError):
        tab_export.export_tabular_bytes(edited, csv_bytes)

    # Even without human_edited flag, changing target away from initial_target is blocking
    changed_target = copy.deepcopy(state)
    changed_target["pairs"][0]["target"] = "你好啊"
    assert tab_export.check_tabular_pairs(changed_target)[0]["severity"] == "blocking"

    # Enabling retranslate_existing also escalates to blocking
    retrans = copy.deepcopy(state)
    retrans["tabular"]["retranslate_existing"] = True
    retrans_findings = tab_export.check_tabular_pairs(retrans, csv_bytes)
    assert retrans_findings[0]["severity"] == "blocking"
    with pytest.raises(tab_export.TabularBrokenPlaceholderError):
        tab_export.export_tabular_bytes(retrans, csv_bytes)


def test_export_reports_untranslated_count_top_20_and_localized_delivery_note_all_7_locales():
    # Build a 25-unit JSON file where 23 units are left untranslated
    data = {f"k{i:02d}": f"Line {i}" for i in range(25)}
    raw = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    paras, _skipped, facts = tab_pipe.extract_tabular_source("messages.json", raw)
    tab = tab_pipe.build_tabular_state(facts)
    state = core.new_job_state("messages.json")
    state["paras"] = list(paras)
    state["tabular"] = tab
    state["p1_done"] = True
    state["p2_done"] = True
    state["pairs"] = [
        {
            "source": src,
            "target": f"已译 {i}" if i < 2 else "",
            "external_segment": {"external_id": uid},
        }
        for i, (src, uid) in enumerate(zip(paras, tab["unit_ids"]))
    ]

    bundle = {}
    skipped = {}
    notes = []
    tab_export.append_delivery_assets(
        bundle, skipped, {"deliver_original_tabular": True}, state, raw, notes
    )
    assert not skipped
    assert "translation.json" in bundle
    report = json.loads(bundle["tabular_export_report.json"].decode("utf-8"))
    assert report["untranslated_count"] == 23
    assert len(report["untranslated_unit_ids"]) == 20
    assert report["untranslated_unit_ids"][0] == tab["unit_ids"][2]
    assert report["untranslated_unit_ids"][-1] == tab["unit_ids"][21]

    # Structured delivery note emitted and localized in all 7 UI languages
    untranslated_notes = [
        n for n in notes
        if isinstance(n, dict) and n.get("code") == delivery_notes.ORIGINAL_TABULAR_UNTRANSLATED
    ]
    assert untranslated_notes == [
        delivery_notes.note(delivery_notes.ORIGINAL_TABULAR_UNTRANSLATED, count=23)
    ]

    from folith.qt import delivery_notes as qt_notes, i18n

    prev_lang = i18n.language()
    try:
        rendered_by_lang = {}
        for lang in ("zh-CN", "en", "de", "es", "fr", "ru", "ar"):
            i18n.set_language(lang)
            text = qt_notes.render_note(untranslated_notes[0])
            assert text, f"empty note for {lang}"
            assert "23" in text, f"missing count in {lang}: {text}"
            assert "tabular_export_report.json" in text, f"missing report ref in {lang}: {text}"
            rendered_by_lang[lang] = text
        # Every non-zh locale must actually be translated (not raw Chinese fallback)
        for lang in ("en", "de", "es", "fr", "ru", "ar"):
            assert rendered_by_lang[lang] != rendered_by_lang["zh-CN"], lang
    finally:
        i18n.set_language(prev_lang)


def test_ordinary_task_validation_omits_locked_empty_count_matching_incremental():
    pairs = [
        {"source": "First paragraph.", "target": "第一段译文。"},
        {"source": "Second paragraph.", "target": "第二段译文。"},
    ]
    t_rep = translation_target.validate_translation_pairs(pairs)
    assert "locked_empty_count" not in t_rep

    state = core.new_job_state("ordinary.docx")
    state.update(
        p1_done=True,
        p2_done=True,
        target_lang="简体中文",
        paras=[p["source"] for p in pairs],
        pairs=pairs,
    )
    full = core.validate_delivery_translation_state(copy.deepcopy(state))
    assert "locked_empty_count" not in full
    inc_rep = inc.validate_delivery_translation_state_incremental(state, [])
    assert inc_rep == full


def test_tabular_incremental_matches_full_across_50_random_edits_with_locked_and_placeholders():
    rng = random.Random(1098)
    rows = ["id,source,target"]
    for i in range(24):
        if i % 6 == 0:
            rows.append(f"r{i},Locked item {{{i}}},")
        elif i % 6 == 1:
            # Untouched existing with broken placeholder
            rows.append(f"r{i},Hello {{name}} #{i},你好 #{i}")
        else:
            rows.append(f"r{i},Save {{count}} items #{i},")
    csv_bytes = ("\n".join(rows) + "\n").encode("utf-8")
    mapping = {
        "has_header": True,
        "columns": {0: "id", 1: "source", 2: "target"},
    }
    paras, _skipped, facts = tab_pipe.extract_tabular_source(
        "game.csv", csv_bytes, mapping=mapping
    )
    tab = tab_pipe.build_tabular_state(facts)
    state = core.new_job_state("game.csv")
    state["paras"] = list(paras)
    state["tabular"] = tab
    state["p1_done"] = True
    state["p2_done"] = True
    state["target_lang"] = "简体中文"
    pairs = []
    for i, (src, uid) in enumerate(zip(paras, tab["unit_ids"])):
        if i % 6 == 0:
            pairs.append({
                "source": src,
                "target": "",
                "initial_target": "",
                "readonly": True,
                "readonly_reason": "locked",
                "target_provenance": "tabular_locked",
                "external_segment": {"external_id": uid},
            })
        elif i % 6 == 1:
            pairs.append({
                "source": src,
                "target": f"你好 #{i}",
                "initial_target": f"你好 #{i}",
                "target_provenance": "imported_existing",
                "human_edited": False,
                "external_segment": {"external_id": uid},
            })
        else:
            pairs.append({
                "source": src,
                "target": f"保存 {{count}} 项 #{i}",
                "initial_target": "",
                "external_segment": {"external_id": uid},
            })
    state["pairs"] = pairs

    # Populate cache via initial call
    first = inc.validate_delivery_translation_state_incremental(state, [])
    assert first == core.validate_delivery_translation_state(copy.deepcopy(state))
    assert first["locked_empty_count"] == 4

    # Immediate single-segment break & fix check
    state["pairs"][2]["target"] = "保存 项 #2"  # broke {count}
    broken_rep = inc.validate_delivery_translation_state_incremental(state, [2])
    assert inc.last_run_stats()["cache_hit"] is True
    assert inc.last_run_stats()["segments_revalidated"] == 1
    assert broken_rep == core.validate_delivery_translation_state(copy.deepcopy(state))
    assert broken_rep["blocking"] is True
    assert any(
        f.get("segment_index") == 2 and f.get("reason") == "tabular_broken_placeholders"
        for f in broken_rep["blocking_findings"]
    )

    state["pairs"][2]["target"] = "保存 {count} 项 #2"  # fixed {count}
    fixed_rep = inc.validate_delivery_translation_state_incremental(state, [2])
    assert inc.last_run_stats()["cache_hit"] is True
    assert fixed_rep == core.validate_delivery_translation_state(copy.deepcopy(state))
    assert not any(
        f.get("segment_index") == 2 and f.get("reason") == "tabular_broken_placeholders"
        for f in fixed_rep["blocking_findings"]
    )

    # 50 random edits: break, fix, empty, edit existing, batch-edit 2 rows
    editable_idxs = [i for i in range(len(pairs)) if i % 6 != 0]
    for step in range(50):
        if step % 10 == 9:
            # Multi-segment edit exercises _segment_results_batch
            chosen = rng.sample(editable_idxs, 3)
        else:
            chosen = [rng.choice(editable_idxs)]
        for idx in chosen:
            pair = state["pairs"][idx]
            mode = rng.choice(["break", "fix", "empty", "restore_existing", "toggle_human"])
            if mode == "break":
                pair["target"] = f"坏掉的变量 #{idx}"
            elif mode == "fix":
                if idx % 6 == 1:
                    pair["target"] = f"你好 {{name}} #{idx}"
                else:
                    pair["target"] = f"保存 {{count}} 项 #{idx}"
            elif mode == "empty":
                pair["target"] = ""
            elif mode == "restore_existing" and idx % 6 == 1:
                pair["target"] = pair["initial_target"]
                pair["human_edited"] = False
            elif mode == "toggle_human":
                pair["human_edited"] = not bool(pair.get("human_edited"))
        inc_res = inc.validate_delivery_translation_state_incremental(state, chosen)
        full_res = core.validate_delivery_translation_state(copy.deepcopy(state))
        assert inc.last_run_stats()["cache_hit"] is True, f"step {step} missed cache"
        assert inc_res == full_res, f"mismatch at step {step}, chosen={chosen}"

    # Warm-up cache path must also equal full
    warm_state = copy.deepcopy(state)
    warm_state.pop(inc.CACHE_KEY, None)
    warm_res = inc.warm_delivery_validation_cache(warm_state, chunk_size=5, yield_seconds=0)
    assert warm_res == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_legacy_job_defaults_deliver_original_tabular_false_and_ordinary_summary_hides_it(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "legacy-no-tabular-key"
    state = core.new_job_state("paper.pdf")
    state["delivery_config"].pop("deliver_original_tabular", None)
    assert "deliver_original_tabular" not in state["delivery_config"]
    core.save_job_state(job_id, state)

    loaded = core.load_job_state(job_id)
    normalized = core.normalize_delivery_config(loaded["delivery_config"])
    assert normalized["deliver_original_tabular"] is False

    # Ordinary PDF / DOCX / TXT asset preview never includes translation.tabular
    for fname in ("paper.pdf", "book.docx", "notes.txt"):
        cfg = dict(normalized, deliver_original_tabular=True)
        assets = task_setup.expected_delivery_asset_names(cfg, source_filename=fname)
        assert not any("tabular" in a for a in assets), (fname, assets)
