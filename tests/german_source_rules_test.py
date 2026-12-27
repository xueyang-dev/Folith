from folith.engine.glossary_checks import check_number_structure
from folith.segmentation import _split_sentences
from folith.context import _render_grouped_batch


def test_grouped_prompt_separates_indexes():
    prompt = _render_grouped_batch(["Text", "3. Liste"], [1, 1])
    assert "1. Text" not in prompt and "\n3. Liste" in prompt


def test_archive_counts():
    for src, good, bad in [
        ("110 000 Briefe", "11万封信件", "10万封信件"),
        ("von 5,1 auf 7,1 Prozent", "从5.1%升至7.1%", "从5.2%升至7.1%"),
    ]:
        assert not check_number_structure(src, good, "简体中文")
        assert check_number_structure(src, bad, "简体中文")


def test_german_references():
    for text in ["Berger, L. (2024). Titel. Verlag.", "Verein e.V. (Hrsg.) (2022). Atlas. Bremen."]:
        assert _split_sentences(text, language="Deutsch") == [text]
    assert len(_split_sentences("Er ging. Sie blieb.", language="Deutsch")) == 2


def test_question_context_without_forcing_kinship_changes():
    from folith.engine.glossary_checks import check_token_structure as check
    assert check("Ihr Bruder kam.", "她的弟弟来了。", "简体中文")[0]["severity"] == "informational"
    assert not check("Ihr jüngerer Bruder kam.", "她的弟弟来了。", "简体中文")
    assert check("Anmerkungen und Literatur", "注释与文学", "简体中文")
    assert not check("Anmerkungen und Literatur", "注释与参考文献", "简体中文")
    assert not check("Die Schwester kam.", "妹妹来了。", "简体中文")
