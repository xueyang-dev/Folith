"""网址里的锁定术语不算漏译；正文里的照旧报告。"""
from folith import terminology


def _glossary():
    return [
        {"source": "Lindqvist", "target": "林奎斯特", "status": "locked", "behavior": "translate"},
        {"source": "Harbor", "target": "港湾", "status": "locked", "behavior": "translate"},
    ]


def _check(src, tgt, **kwargs):
    return terminology.check_glossary_compliance(src, tgt, _glossary(), **kwargs)


def test_locked_term_only_inside_a_copied_url_is_not_reported():
    src = "3. See my essay at https://example.org/lindqvist-harbor.htm."
    tgt = "3. 参见拙文：https://example.org/lindqvist-harbor.htm。"
    assert _check(src, tgt) == []
    # 调用方可能传入按完整原文预先算好的命中。
    assert _check(src, tgt, _source_hit_indices=[0, 1]) == []


def test_term_in_the_sentence_is_still_blocking_next_to_a_url():
    src = "Lindqvist wrote it, see www.example.org/lindqvist."
    tgt = "这是 Lindqvist 写的，见 www.example.org/lindqvist。"
    findings = _check(src, tgt)
    assert [f["severity"] for f in findings] == ["blocking"]
    assert findings[0]["target_span"] == "Lindqvist"


def test_translated_term_next_to_a_url_is_counted_without_the_url():
    src = "Lindqvist, https://example.org/lindqvist"
    assert _check(src, "林奎斯特，https://example.org/lindqvist") == []


def test_url_that_was_not_copied_does_not_hide_a_leak():
    src = "Read https://example.org/lindqvist-essay today."
    findings = _check(src, "今天就读 Lindqvist 的文章。")
    assert [f["severity"] for f in findings] == ["blocking"]
