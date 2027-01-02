"""#796 E2: Preserve EPUB inline emphasis across deterministic repair, review overlay, retranslation, and manual edits."""
from __future__ import annotations

import io
import json
import zipfile
from xml.etree import ElementTree as ET

import pytest

import core
from epub_export_test import synthetic_epub
from folith import delivery as _delivery
from folith import epub_emphasis
from folith.epub import build_translation_epub


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return {name: book.read(name) for name in book.namelist()}


def _make_epub_state(source: bytes, job_id: str) -> dict:
    paras, _w, report = core.extract_document_paragraphs_with_report("book.epub", source)
    state = core.new_job_state("book.epub")
    state["job_id"] = job_id
    state["source_lang"] = "English"
    state["target_lang"] = "简体中文"
    state["source_paras"] = list(paras)
    units, _seg = core._apply_source_segmentation(state, list(paras), mode="sentence")
    state["paras"] = list(units)
    state["extraction_report"] = report
    state["pairs"] = []
    state["glossary"] = []
    state["document_profile"] = {}
    return state


# ---------------------------------------------------------------------------
# 1. Deterministic repair keeps untouched italics & safely drops touched spans
# ---------------------------------------------------------------------------

def test_deterministic_repair_preserves_untouched_italic_and_drops_touched_span(monkeypatch):
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": (
                "<p>She read <em>Les Miserables</em> and cited the archive, see [12].</p>"
                "<p>He whispered <em>never again</em> while checking the archive, see [14].</p>"
            ),
        }],
        title="Repair Emphasis Book",
    )
    state = _make_epub_state(source, "job-e2-repair")

    calls = {"n": 0}

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # Initial translation omits required citations [12] and [14] -> triggers deterministic repair
            return json.dumps([
                "她读了⟦em1⟧悲惨世界⟦/em1⟧，并引用了档案。",
                "他在核对档案时低语⟦em1⟧绝不再犯⟦/em1⟧。",
            ], ensure_ascii=False)
        # Deterministic repair:
        # - Seg 0 restores [12] outside italic -> italic "悲惨世界" untouched (MUST be preserved!)
        # - Seg 1 restores [14] AND rewrites inside italic ("绝不再犯" -> "永不重演") -> italic safely drops
        return json.dumps([
            "她读了悲惨世界，并引用了档案，见[12]。",
            "他在核对档案时低语永不重演，见[14]。",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    out = core.translate_stage(
        state, "job-e2-repair", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    assert calls["n"] >= 2, "deterministic repair pass should have executed"
    assert out["pairs"][0]["target"] == "她读了悲惨世界，并引用了档案，见[12]。"
    assert out["pairs"][1]["target"] == "他在核对档案时低语永不重演，见[14]。"

    # Seg 0 keeps italic; seg 1 safely falls back without stale spans
    spans0, fb0 = epub_emphasis.valid_pair_spans(out["pairs"][0], out["pairs"][0]["target"])
    assert fb0 is None
    assert [(s["tag"], out["pairs"][0]["target"][s["start"]:s["end"]]) for s in spans0] == [
        ("em", "悲惨世界")
    ]
    spans1, fb1 = epub_emphasis.valid_pair_spans(out["pairs"][1], out["pairs"][1]["target"])
    assert spans1 == []
    assert fb1 == "edited_after_translation"

    epub_bytes, _rep = build_translation_epub(out, source)
    ch_xml = _unzip(epub_bytes)["EPUB/chapter-0001.xhtml"].decode("utf-8")
    ET.fromstring(_unzip(epub_bytes)["EPUB/chapter-0001.xhtml"])
    assert "<em>悲惨世界</em>" in ch_xml
    assert "永不重演" in ch_xml
    assert "⟦" not in ch_xml and "⟧" not in ch_xml


# ---------------------------------------------------------------------------
# 2. Independent review adopting suggested_target preserves untouched italic
# ---------------------------------------------------------------------------

def test_independent_review_suggested_target_preserves_emphasis(monkeypatch):
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": "<p>She called it <em>the great silence</em> after the storm.</p>",
        }],
        title="Review Overlay Emphasis",
    )
    state = _make_epub_state(source, "job-e2-review-overlay")
    review_calls = {"n": 0}

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        if "专业翻译人员" in sys_prompt:
            return json.dumps(["暴风雨后，她称之为⟦em1⟧大寂静⟦/em1⟧。"], ensure_ascii=False)
        review_calls["n"] += 1
        if review_calls["n"] == 1:
            # First review suggests wording improvement outside italic span
            return json.dumps([{
                "segment_id": 0,
                "severity": "actionable",
                "category": "style_register",
                "summary": "措辞更自然",
                "explanation": "开头措辞可以更自然流畅。",
                "recommendation": "改为「风暴过后」。",
                "suggested_target": "风暴过后，她称之为大寂静。",
            }], ensure_ascii=False)
        # Blind validation of suggested_target passes cleanly
        return json.dumps([], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    out = core.translate_stage(
        state, "job-e2-review-overlay", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=True, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    assert out["pairs"][0]["target"] == "风暴过后，她称之为大寂静。"
    spans, fb = epub_emphasis.valid_pair_spans(out["pairs"][0], out["pairs"][0]["target"])
    assert fb is None
    assert [(s["tag"], out["pairs"][0]["target"][s["start"]:s["end"]]) for s in spans] == [
        ("em", "大寂静")
    ]
    epub_bytes, rep = build_translation_epub(out, source)
    ch_xml = _unzip(epub_bytes)["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "<em>大寂静</em>" in ch_xml
    assert rep["inline_emphasis_preserved_count"] == 1


# ---------------------------------------------------------------------------
# 3. Targeted retranslation injects/extracts markers & adoption preserves emphasis
# ---------------------------------------------------------------------------

def test_targeted_retranslation_and_candidate_adoption_preserve_emphasis(monkeypatch):
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": (
                "<p>She read <em>Les Miserables</em> at dusk.</p>"
                "<p><em>Whole paragraph epigraph stays markerless.</em></p>"
            ),
        }],
        title="Retranslate Emphasis",
    )
    job_id = "job-e2-retranslate"
    state = _make_epub_state(source, job_id)
    state["pairs"] = [
        {
            "source": state["paras"][0],
            "target": "黄昏时分她读了悲惨世界。",
            "reviewed": False,
            "review_status": "not_reviewed",
            "target_provenance": "generated",
        },
        {
            "source": state["paras"][1],
            "target": "整段题词原译。",
            "reviewed": False,
            "review_status": "not_reviewed",
            "target_provenance": "generated",
        },
    ]
    core.save_job_state(job_id, state)

    seen_prompts: list[str] = []

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        seen_prompts.append(user_prompt)
        active = user_prompt.split("待翻译段落")[-1]
        if "Les Miserables" in active:
            assert "⟦em1⟧Les Miserables⟦/em1⟧" in active
            return json.dumps(["暮色中她翻阅了⟦em1⟧悲惨世界⟦/em1⟧。"], ensure_ascii=False)
        # Whole-paragraph italic must NOT inject prompt markers on retranslation either
        assert "⟦em" not in active
        return json.dumps(["整段题词的新译文。"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    updated, created = _delivery.retranslate_segments(
        job_id, [0, 1], "DeepSeek", "sk-test", "deepseek-chat", "简体中文",
    )
    assert created == [0, 1]
    assert len(seen_prompts) == 2
    pending = [
        c for c in (updated.get("translation_candidates") or [])
        if c.get("status") == "pending"
    ]
    assert len(pending) == 2
    for cand in pending:
        assert "⟦" not in cand["candidate_target"] and "⟧" not in cand["candidate_target"]

    # Adopt both candidates
    for cand in pending:
        res = core.adopt_translation_candidate(job_id, cand["candidate_id"])
        assert res["committed"] is True

    final_state = core.load_job_state(job_id)
    assert final_state["pairs"][0]["target"] == "暮色中她翻阅了悲惨世界。"
    assert final_state["pairs"][1]["target"] == "整段题词的新译文。"
    epub_bytes, rep = build_translation_epub(final_state, source)
    ch_xml = _unzip(epub_bytes)["EPUB/chapter-0001.xhtml"].decode("utf-8")
    ET.fromstring(_unzip(epub_bytes)["EPUB/chapter-0001.xhtml"])
    assert "<em>悲惨世界</em>" in ch_xml
    assert "<em>整段题词的新译文。</em>" in ch_xml
    assert rep["inline_emphasis_fallback_count"] == 0


# ---------------------------------------------------------------------------
# 4. Manual edit preserves mid-paragraph italic on punctuation edit & drops on span rewrite
# ---------------------------------------------------------------------------

def test_manual_edit_keeps_untouched_italic_and_drops_rewritten_italic():
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": "<p>She called it <em>the great silence</em> yesterday.</p>",
        }],
        title="Manual Edit Emphasis",
    )
    job_id = "job-e2-manual-edit"
    state = _make_epub_state(source, job_id)
    initial_target = "昨天她称之为大寂静。"
    state["pairs"] = [{
        "source": state["paras"][0],
        "target": initial_target,
        "reviewed": True,
        "review_status": "reviewed_clean",
        "target_provenance": "generated",
        "inline_styles": [{"tag": "em", "start": 6, "end": 9}],
        "inline_styles_hash": epub_emphasis.target_text_hash(initial_target),
    }]
    core.save_job_state(job_id, state)

    # 1) Punctuation tweak at end -> mid-paragraph italic MUST survive
    after_punct = core.save_translation_edit(job_id, 0, "昨天她称之为大寂静！")
    spans, fb = epub_emphasis.valid_pair_spans(after_punct["pairs"][0], after_punct["pairs"][0]["target"])
    assert fb is None
    assert [(s["tag"], after_punct["pairs"][0]["target"][s["start"]:s["end"]]) for s in spans] == [
        ("em", "大寂静")
    ]
    epub_bytes, _rep = build_translation_epub(after_punct, source)
    assert "<em>大寂静</em>！" in _unzip(epub_bytes)["EPUB/chapter-0001.xhtml"].decode("utf-8")

    # 2) Rewrite the italicized word itself -> drops safely to plain text and records reason
    after_rewrite = core.save_translation_edit(job_id, 0, "昨天她称之为无声深渊！")
    spans2, fb2 = epub_emphasis.valid_pair_spans(after_rewrite["pairs"][0], after_rewrite["pairs"][0]["target"])
    assert spans2 == []
    assert fb2 == "edited_after_translation"
    epub_bytes2, rep2 = build_translation_epub(after_rewrite, source)
    ch_xml2 = _unzip(epub_bytes2)["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "<em>" not in ch_xml2
    assert "昨天她称之为无声深渊！" in ch_xml2
    assert rep2["inline_emphasis_fallback_count"] == 1


# ---------------------------------------------------------------------------
# 5. Malformed/crossed/dropped markers on retranslation leave zero residual ⟦...⟧ & zero lost text
# ---------------------------------------------------------------------------

def test_retranslation_malformed_crossed_missing_markers_leave_zero_residuals(monkeypatch):
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": (
                "<p>They saw <em>bright</em> and <strong>dark</strong> clouds.</p>"
                "<p>She whispered <em>never again</em> softly.</p>"
            ),
        }],
        title="Malformed Retranslate",
    )
    job_id = "job-e2-malformed"
    state = _make_epub_state(source, job_id)
    state["pairs"] = [
        {"source": state["paras"][0], "target": "旧译一。"},
        {"source": state["paras"][1], "target": "旧译二。"},
    ]
    core.save_job_state(job_id, state)

    def broken_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        active = user_prompt.split("待翻译段落")[-1]
        if "bright" in active:
            # Crossed nesting
            return json.dumps(["他们看见⟦em1⟧明亮⟦strong2⟧与⟦/em1⟧乌黑⟦/strong2⟧的云。"], ensure_ascii=False)
        # Missing closing marker
        return json.dumps(["她轻声低语⟦em1⟧绝不再犯。"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", broken_llm)
    updated, created = _delivery.retranslate_segments(
        job_id, [0, 1], "DeepSeek", "sk-test", "deepseek-chat", "简体中文",
    )
    assert created == [0, 1]
    pending = [c for c in updated["translation_candidates"] if c.get("status") == "pending"]
    for cand in pending:
        core.adopt_translation_candidate(job_id, cand["candidate_id"])

    final_state = core.load_job_state(job_id)
    assert final_state["pairs"][0]["target"] == "他们看见明亮与乌黑的云。"
    assert final_state["pairs"][1]["target"] == "她轻声低语绝不再犯。"
    for p in final_state["pairs"]:
        assert "⟦" not in p["target"] and "⟧" not in p["target"]
    epub_bytes, _rep = build_translation_epub(final_state, source)
    ch_xml = _unzip(epub_bytes)["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "他们看见明亮与乌黑的云。" in ch_xml
    assert "她轻声低语绝不再犯。" in ch_xml
    assert "⟦" not in ch_xml and "⟧" not in ch_xml


# ---------------------------------------------------------------------------
# 6. Mandatory Save-Path Safety Test A: emphasis error still saves translation (only drops styles)
# ---------------------------------------------------------------------------

def test_save_translation_edit_still_saves_text_when_emphasis_processing_errors(monkeypatch):
    from folith import epub_emphasis_keep

    source = synthetic_epub(
        [{"href": "ch1.xhtml", "body": "<p>She called it <em>the great silence</em> yesterday.</p>"}],
        title="Safety Error Test",
    )
    job_id = "job-e2-safety-emphasis-error"
    state = _make_epub_state(source, job_id)
    initial_target = "昨天她称之为大寂静。"
    state["pairs"] = [{
        "source": state["paras"][0],
        "target": initial_target,
        "reviewed": True,
        "inline_styles": [{"tag": "em", "start": 6, "end": 9}],
        "inline_styles_hash": epub_emphasis.target_text_hash(initial_target),
    }]
    core.save_job_state(job_id, state)

    def boom(*args, **kwargs):
        raise RuntimeError("simulated emphasis projection crash")

    monkeypatch.setattr(epub_emphasis_keep, "reproject_target_spans", boom)
    updated = core.save_translation_edit(job_id, 0, "昨天她称之为大寂静！")
    assert updated["pairs"][0]["target"] == "昨天她称之为大寂静！"
    assert not updated["pairs"][0].get("inline_styles")
    assert not updated["pairs"][0].get("inline_styles_hash")

    # Verify persisted on disk
    reloaded = core.load_job_state(job_id)
    assert reloaded["pairs"][0]["target"] == "昨天她称之为大寂静！"
    assert not reloaded["pairs"][0].get("inline_styles")


# ---------------------------------------------------------------------------
# 7. Mandatory Save-Path Safety Test B: mid-operation failure never mutates existing saved translation
# ---------------------------------------------------------------------------

def test_save_translation_edit_mid_failure_never_mutates_existing_saved_translation(monkeypatch):
    source = synthetic_epub(
        [{"href": "ch1.xhtml", "body": "<p>She called it <em>the great silence</em> yesterday.</p>"}],
        title="Safety Atomic Test",
    )
    job_id = "job-e2-safety-mid-failure"
    state = _make_epub_state(source, job_id)
    initial_target = "昨天她称之为大寂静。"
    initial_spans = [{"tag": "em", "start": 6, "end": 9}]
    initial_hash = epub_emphasis.target_text_hash(initial_target)
    state["pairs"] = [{
        "source": state["paras"][0],
        "target": initial_target,
        "reviewed": True,
        "inline_styles": list(initial_spans),
        "inline_styles_hash": initial_hash,
    }]
    sig = core.save_job_state(job_id, state)
    sig_text = sig if isinstance(sig, str) else core._state_signature_text(sig)
    hint = core.load_job_state(job_id)
    core._state_hint.remember(hint, job_id, sig_text)

    # Case B1: failure during post-edit invariant check (before disk write)
    def fail_invariants(*args, **kwargs):
        raise RuntimeError("simulated mid-operation invariant failure")

    monkeypatch.setattr(core, "_recheck_delivery_invariants_for_segments", fail_invariants)
    with pytest.raises(RuntimeError, match="simulated mid-operation invariant failure"):
        core.save_translation_edit(
            job_id, 0, "失败的改译内容", state_hint=hint, state_signature=sig_text
        )

    # Existing on-disk translation AND caller's hint must both remain completely untouched
    reloaded = core.load_job_state(job_id)
    assert reloaded["pairs"][0]["target"] == initial_target
    assert reloaded["pairs"][0]["inline_styles"] == initial_spans
    assert reloaded["pairs"][0]["inline_styles_hash"] == initial_hash
    assert hint["pairs"][0]["target"] == initial_target
    assert hint["pairs"][0]["inline_styles"] == initial_spans
    monkeypatch.undo()

    # Case B2: failure inside save_job_state itself
    def fail_save(*args, **kwargs):
        raise OSError("simulated disk write failure")

    monkeypatch.setattr(core, "save_job_state", fail_save)
    with pytest.raises(OSError, match="simulated disk write failure"):
        core.save_translation_edit(
            job_id, 0, "写盘失败的改译内容", state_hint=hint, state_signature=sig_text
        )
    monkeypatch.undo()

    reloaded2 = core.load_job_state(job_id)
    assert reloaded2["pairs"][0]["target"] == initial_target
    assert reloaded2["pairs"][0]["inline_styles"] == initial_spans
    assert reloaded2["pairs"][0]["inline_styles_hash"] == initial_hash
    assert hint["pairs"][0]["target"] == initial_target


# ---------------------------------------------------------------------------
# 8. Restore undo brings italics back & every target-mutation path preserves emphasis
# ---------------------------------------------------------------------------

def _emphasis_snapshot(pair: dict) -> dict:
    return {
        k: pair[k]
        for k in ("target", "inline_styles", "inline_styles_hash", "inline_styles_fallback", "whole_paragraph_styles")
        if k in pair
    }


def test_restore_translation_edit_restores_emphasis_and_handles_legacy_snapshot():
    source = synthetic_epub(
        [{"href": "ch1.xhtml", "body": "<p>She called it <em>the great silence</em> yesterday.</p>"}],
        title="Restore Emphasis",
    )
    job_id = "job-e2-restore-undo"
    state = _make_epub_state(source, job_id)
    orig_target = "昨天她称之为大寂静。"
    state["pairs"] = [{
        "source": state["paras"][0],
        "target": orig_target,
        "reviewed": True,
        "review_status": "reviewed_clean",
        "target_provenance": "generated",
        "inline_styles": [{"tag": "em", "start": 6, "end": 9}],
        "inline_styles_hash": epub_emphasis.target_text_hash(orig_target),
    }]
    before_snap = _emphasis_snapshot(state["pairs"][0])
    core.save_job_state(job_id, state)

    # 1) Edit shifts italic position (prefix added) -> hash changes -> undo MUST bring back original spans + hash
    edited = core.save_translation_edit(job_id, 0, "就在昨天她称之为大寂静。")
    assert edited["pairs"][0]["inline_styles"] == [{"tag": "em", "start": 8, "end": 11}]
    restored = core.restore_translation_edit(job_id, 0)
    assert _emphasis_snapshot(restored["pairs"][0]) == before_snap
    epub_bytes, _ = build_translation_epub(restored, source)
    assert "<em>大寂静</em>" in _unzip(epub_bytes)["EPUB/chapter-0001.xhtml"].decode("utf-8")

    # 2) Edit rewrites inside italic -> drops inline_styles & adds inline_styles_fallback -> undo removes fallback & restores spans
    edited2 = core.save_translation_edit(job_id, 0, "昨天她称之为无声深渊。")
    assert "inline_styles" not in edited2["pairs"][0]
    assert edited2["pairs"][0].get("inline_styles_fallback", {}).get("reason") == "edited_after_translation"
    restored2 = core.restore_translation_edit(job_id, 0)
    assert _emphasis_snapshot(restored2["pairs"][0]) == before_snap

    # 3) Legacy snapshot (no emphasis keys in _translation_edit_restore) works without error and keeps existing spans
    legacy_job = "job-e2-restore-legacy"
    legacy_state = _make_epub_state(source, legacy_job)
    legacy_state["pairs"] = [{
        "source": legacy_state["paras"][0],
        "target": "临时改译版本。",
        "human_edited": True,
        "inline_styles": [{"tag": "em", "start": 6, "end": 9}],
        "inline_styles_hash": epub_emphasis.target_text_hash(orig_target),
        "_translation_edit_restore": {
            "target": orig_target,
            "reviewed": True,
            "review_status": "reviewed_clean",
            "target_provenance": "generated",
            "from_tm": False,
        },
    }]
    core.save_job_state(legacy_job, legacy_state)
    legacy_restored = core.restore_translation_edit(legacy_job, 0)
    assert legacy_restored["pairs"][0]["target"] == orig_target
    assert epub_emphasis.valid_pair_spans(legacy_restored["pairs"][0], orig_target) == (
        [{"tag": "em", "start": 6, "end": 9}], None
    )


def test_terminology_replacement_preserves_emphasis_and_undo_restores_exact_fields():
    from folith.engine import glossary_ops

    source = synthetic_epub(
        [{"href": "ch1.xhtml", "body": "<p>She studied <em>Les Miserables</em> under the Treaty of Peace.</p>"}],
        title="Term Replacement Emphasis",
    )
    job_id = "job-e2-term-replace"
    state = _make_epub_state(source, job_id)
    orig_target = "她在和平协定下研读了悲惨世界。"
    entry = {"id": "t-treaty", "source": "Treaty of Peace", "preferred": "和平条约", "target": "和平条约", "status": "approved"}
    state["glossary"] = [entry]
    state["pairs"] = [{
        "source": state["paras"][0],
        "target": orig_target,
        "reviewed": True,
        "review_status": "reviewed_clean",
        "target_provenance": "generated",
        "inline_styles": [{"tag": "em", "start": 10, "end": 14}],
        "inline_styles_hash": epub_emphasis.target_text_hash(orig_target),
    }]
    before_snap = _emphasis_snapshot(state["pairs"][0])
    core.save_job_state(job_id, state)

    preview = glossary_ops.preview_terminology_replacement(
        core.load_job_state(job_id), "t-treaty", "和平协定", [0]
    )
    assert len(preview["changes"]) == 1
    assert glossary_ops.apply_terminology_replacement(job_id, preview) == 1

    after = core.load_job_state(job_id)
    assert after["pairs"][0]["target"] == "她在和平条约下研读了悲惨世界。"
    spans, fb = epub_emphasis.valid_pair_spans(after["pairs"][0], after["pairs"][0]["target"])
    assert fb is None
    assert [(s["tag"], after["pairs"][0]["target"][s["start"]:s["end"]]) for s in spans] == [("em", "悲惨世界")]

    restored = core.restore_translation_edit(job_id, 0)
    assert _emphasis_snapshot(restored["pairs"][0]) == before_snap


def test_entity_consistency_repair_paths_preserve_emphasis_and_restore_exact_fields():
    from folith.engine import consistency_repair, glossary_ops

    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": (
                "<p>Valjean read <em>Les Miserables</em> in Paris.</p>"
                "<p>Valjean discussed the treaty in Paris.</p>"
            ),
        }],
        title="Consistency Repair Emphasis",
    )

    def _seed_job(job_id: str) -> tuple[dict, dict]:
        st = _make_epub_state(source, job_id)
        t0 = "冉阿让在巴黎读了悲惨世界。"
        t1 = "让·瓦尔让在巴黎讨论了条约。"
        st["pairs"] = [
            {
                "source": st["paras"][0],
                "target": t0,
                "reviewed": True,
                "review_status": "reviewed_clean",
                "target_provenance": "generated",
                "inline_styles": [{"tag": "em", "start": 8, "end": 12}],
                "inline_styles_hash": epub_emphasis.target_text_hash(t0),
            },
            {
                "source": st["paras"][1],
                "target": t1,
                "reviewed": True,
                "review_status": "reviewed_clean",
                "target_provenance": "generated",
            },
        ]
        from folith.entity_registry import EntityRegistry
        reg = EntityRegistry()
        reg.observe("Valjean", "冉阿让", segment_id=0, entity_type="person")
        reg.observe("Valjean", "让·瓦尔让", segment_id=1, entity_type="person")
        st["entity_registry"] = reg.to_list()
        snap = _emphasis_snapshot(st["pairs"][0])
        core.save_job_state(job_id, st)
        return st, snap

    # Path A: glossary_ops.apply_entity_repair
    _, snap_a = _seed_job("job-e2-ent-a")
    st_a = core.load_job_state("job-e2-ent-a")
    prev_a = glossary_ops.preview_entity_repair(st_a, "Valjean", "让·瓦尔让")
    assert prev_a
    updated_a, idxs_a = glossary_ops.apply_entity_repair(
        "job-e2-ent-a", "Valjean", "让·瓦尔让", prev_a
    )
    assert 0 in idxs_a
    p0_a = updated_a["pairs"][0]
    assert p0_a["target"] == "让·瓦尔让在巴黎读了悲惨世界。"
    spans_a, fb_a = epub_emphasis.valid_pair_spans(p0_a, p0_a["target"])
    assert fb_a is None
    assert [(s["tag"], p0_a["target"][s["start"]:s["end"]]) for s in spans_a] == [("em", "悲惨世界")]
    restored_a = core.restore_translation_edit("job-e2-ent-a", 0)
    assert _emphasis_snapshot(restored_a["pairs"][0]) == snap_a

    # Path B: consistency_repair.apply_consistency_repair
    _, snap_b = _seed_job("job-e2-ent-b")
    st_b = core.load_job_state("job-e2-ent-b")
    suggestions = consistency_repair.consistency_repair_suggestions(st_b)
    assert suggestions
    prev_b = consistency_repair.preview_consistency_repair(st_b, suggestions[0]["repair_id"])
    res_b = consistency_repair.apply_consistency_repair("job-e2-ent-b", prev_b)
    p0_b = res_b["state"]["pairs"][0]
    spans_b, fb_b = epub_emphasis.valid_pair_spans(p0_b, p0_b["target"])
    assert fb_b is None
    assert [(s["tag"], p0_b["target"][s["start"]:s["end"]]) for s in spans_b] == [("em", "悲惨世界")]
    restored_b = core.restore_translation_edit("job-e2-ent-b", 0)
    assert _emphasis_snapshot(restored_b["pairs"][0]) == snap_b

    # Path C: core.apply_entity_repair_skipping_readonly
    _, snap_c = _seed_job("job-e2-ent-c")
    st_c = core.load_job_state("job-e2-ent-c")
    prev_c = glossary_ops.preview_entity_repair(st_c, "Valjean", "让·瓦尔让")
    updated_c, idxs_c, _skipped = core.apply_entity_repair_skipping_readonly(
        "job-e2-ent-c", "Valjean", "让·瓦尔让", prev_c
    )
    assert 0 in idxs_c
    p0_c = updated_c["pairs"][0]
    assert p0_c["target"] == "让·瓦尔让在巴黎读了悲惨世界。"
    spans_c, fb_c = epub_emphasis.valid_pair_spans(p0_c, p0_c["target"])
    assert fb_c is None
    assert [(s["tag"], p0_c["target"][s["start"]:s["end"]]) for s in spans_c] == [("em", "悲惨世界")]
    restored_c = core.restore_translation_edit("job-e2-ent-c", 0)
    assert _emphasis_snapshot(restored_c["pairs"][0]) == snap_c


def test_candidate_adoption_undo_restores_exact_emphasis_and_retranslate_computes_map_once(monkeypatch):
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": (
                "<p>She read <em>Les Miserables</em> at dusk.</p>"
                "<p>He cited <strong>The Odyssey</strong> at dawn.</p>"
            ),
        }],
        title="Candidate Undo And Cache",
    )
    job_id = "job-e2-cand-undo"
    state = _make_epub_state(source, job_id)
    t0 = "黄昏时她读了悲惨世界。"
    t1 = "黎明时他引用了奥德赛。"
    state["pairs"] = [
        {
            "source": state["paras"][0],
            "target": t0,
            "reviewed": False,
            "review_status": "not_reviewed",
            "target_provenance": "generated",
            "inline_styles": [{"tag": "em", "start": 6, "end": 10}],
            "inline_styles_hash": epub_emphasis.target_text_hash(t0),
        },
        {
            "source": state["paras"][1],
            "target": t1,
            "reviewed": False,
            "review_status": "not_reviewed",
            "target_provenance": "generated",
            "inline_styles": [{"tag": "strong", "start": 7, "end": 10}],
            "inline_styles_hash": epub_emphasis.target_text_hash(t1),
        },
    ]
    before_snap0 = _emphasis_snapshot(state["pairs"][0])
    core.save_job_state(job_id, state)

    map_calls = {"count": 0}
    real_seg_map = epub_emphasis.segment_emphasis_map

    def counting_seg_map(st):
        map_calls["count"] += 1
        return real_seg_map(st)

    monkeypatch.setattr(epub_emphasis, "segment_emphasis_map", counting_seg_map)

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        active = user_prompt.split("待翻译段落")[-1]
        if "Les Miserables" in active:
            return json.dumps(["暮色中她翻阅了⟦em1⟧悲惨世界⟦/em1⟧。"], ensure_ascii=False)
        return json.dumps(["破晓时他提及了⟦strong1⟧奥德赛⟦/strong1⟧。"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    updated, created = _delivery.retranslate_segments(
        job_id, [0, 1], "DeepSeek", "sk-test", "deepseek-chat", "简体中文",
    )
    assert created == [0, 1]
    assert map_calls["count"] == 1, f"expected segment_emphasis_map called once, got {map_calls['count']}"

    cand0 = next(
        c for c in updated["translation_candidates"]
        if c.get("status") == "pending" and c.get("segment_index") == 0
    )
    res = core.adopt_translation_candidate(job_id, cand0["candidate_id"])
    assert res["committed"] is True
    adopted_p0 = core.load_job_state(job_id)["pairs"][0]
    assert adopted_p0["target"] == "暮色中她翻阅了悲惨世界。"
    assert epub_emphasis.valid_pair_spans(adopted_p0, adopted_p0["target"]) == (
        [{"tag": "em", "start": 7, "end": 11}], None
    )

    # Undo candidate adoption via restore_translation_edit -> exact pre-adoption fields restored!
    restored = core.restore_translation_edit(job_id, 0)
    assert _emphasis_snapshot(restored["pairs"][0]) == before_snap0

