"""#454: delivery-preview validation and finding-fingerprint hotspot regressions.

Each test fails if the fix is reverted to the old implementation:
* ``delivery.unresolved_blocking`` must not fingerprint unrelated ``actionable``
  findings (zero ``finding_id`` calls when no blocking finding exists, and only
  blocking/colliding-bucket calls when blocking findings exist);
* ``script_leak.leaked_scripts`` must not scan ``source`` when ``target`` has no
  disallowed scripts, and must cache per-character/per-language lookups.
"""
from __future__ import annotations

from folith import delivery, script_leak


def _state_with_findings(actionable_count: int, blocking_count: int) -> dict:
    findings = [
        {
            "type": "review_finding",
            "review_event_id": f"rev-{i // 10}",
            "segment_index": i,
            "reason": "Style adjustment.",
            "severity": "actionable",
        }
        for i in range(actionable_count)
    ]
    for j in range(blocking_count):
        findings.append({
            "type": "number_mismatch",
            "review_event_id": f"blk-{j}",
            "segment_index": actionable_count + j,
            "reason": "Missing number.",
            "severity": "blocking",
        })
    return {"pairs": [], "findings": findings}


def test_unresolved_blocking_skips_fingerprinting_unrelated_actionable_findings(monkeypatch):
    calls = []
    real_finding_id = delivery.finding_id

    def spy_finding_id(finding, index=None):
        calls.append(finding.get("severity"))
        return real_finding_id(finding, index)

    monkeypatch.setattr(delivery, "finding_id", spy_finding_id)

    # Zero blocking findings: zero finding_id / SHA-256 calls (old code hashed all 300).
    state_zero = _state_with_findings(actionable_count=300, blocking_count=0)
    assert delivery.unresolved_blocking(state_zero) == []
    assert calls == [], f"无 blocking 时仍对 actionable 算了 {len(calls)} 次 finding_id"

    # 300 unrelated actionable + 5 blocking: only the 5 blocking rows are hashed.
    state_mixed = _state_with_findings(actionable_count=300, blocking_count=5)
    result = delivery.unresolved_blocking(state_mixed)
    assert len(result) == 5
    assert len(calls) == 5, f"不应为无关 actionable 算 finding_id：{len(calls)}"


def test_unresolved_blocking_preserves_cross_severity_merge_and_missing_target_blocking():
    """Exact parity with unresolved_findings for duplicate merging and empty targets."""
    state = {
        "p2_done": True,
        "pairs": [
            {"source": "Hello", "target": ""},
            {"source": "World", "target": "世界"},
        ],
        "findings": [
            # Empty-target completeness finding is blocking (#1020).
            {
                "type": "source_quality_gate",
                "segment_index": 0,
                "reason": "Empty target",
                "severity": "blocking",
            },
            # Cross-severity duplicate where actionable precedes blocking must preserve exact merge order.
            {
                "type": "term_mismatch",
                "review_event_id": "evt-1",
                "segment_index": 1,
                "reason": "Wrong term",
                "severity": "actionable",
                "evidence_refs": ["e1"],
            },
            {
                "type": "term_mismatch",
                "review_event_id": "evt-1",
                "segment_index": 1,
                "reason": "Wrong term",
                "severity": "blocking",
                "evidence_refs": ["e2"],
            },
            # Resolved blocking finding must stay excluded.
            {
                "type": "term_mismatch",
                "review_event_id": "evt-2",
                "segment_index": 1,
                "reason": "Old issue",
                "severity": "blocking",
                "resolved": True,
            },
        ],
    }
    expected = [f for f in delivery.unresolved_findings(state) if f.get("severity") == "blocking"]
    actual = delivery.unresolved_blocking(state)
    assert actual == expected
    assert len(actual) == 2
    assert next(f for f in actual if f.get("segment_index") == 0)["reason"] == "Empty target"
    merged = next(f for f in actual if f.get("segment_index") == 1)
    assert merged["duplicate_count"] == 2
    assert merged["evidence_refs"] == ["e1", "e2"]


def test_leaked_scripts_skips_source_scan_when_target_is_clean(monkeypatch):
    """When target has only allowed scripts, source must not be scanned at all."""
    def forbid_script_counts(_text):
        raise AssertionError("译文无禁用文字时不应扫描原文 script_counts")

    monkeypatch.setattr(script_leak, "script_counts", forbid_script_counts)

    # Clean Chinese target (han + latin only): returns {} without scanning source.
    assert script_leak.leaked_scripts("これは日本語の原文です。" * 20, "这是干净的中文译文 ABC。", "简体中文") == {}
    # Actual leak (kana in zh target) is still detected accurately.
    assert script_leak.leaked_scripts("これは原文です", "这是译文です", "简体中文") == {"kana": 2}
    # Kana in target NOT present in source is still ignored.
    assert script_leak.leaked_scripts("English source only", "译文です", "简体中文") == {}


def test_script_leak_caches_character_and_language_lookups():
    script_leak._script_of_char.cache_clear()
    script_leak._allowed_scripts_for_label.cache_clear()
    for _ in range(5):
        assert script_leak.leaked_scripts("Hello world", "你好世界", "简体中文") == {}
    assert script_leak._allowed_scripts_for_label.cache_info().hits >= 4
    assert script_leak._script_of_char.cache_info().hits >= 16
