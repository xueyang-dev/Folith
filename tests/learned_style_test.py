"""从旧译文里学文风：读资料、本机统计、存储（#1223）。样本都是为测试写的。"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

import core  # noqa: E402
from folith.application import learned_style_ops as ops  # noqa: E402
from folith.learned_style import measures, reader, store, traits  # noqa: E402

ZH = "简体中文"
SECRET = "灯塔守夜人把旧信收进抽屉"

STORY = [
    "“我还以为你不来了。”她说。",
    "“船晚了。”他说，“雾太大。”",
    "“你冷？”她问。",
    "“有一点。”他说。",
    f"{SECRET}。窗外的雨停了。他点亮了灯。",
    "早上，他沿着海边走了一圈。风从北面来。",
    "“信在哪儿？”她说。",
    "“你拿走了？”他说。",
]
PAPER = [
    "We measured sleep in 120 adults. We may have missed short naps, as noted elsewhere (Lee, 2019).",
    "The results suggest that longer commutes reduce sleep, rest, and leisure. Table 2 lists the models.",
    "However, the effect was small (4%). Night shifts may affect mood, appetite, and attention.",
    "These data suggest that timing matters [3]. We may need a larger sample to confirm the hypothesis.",
    "However, 12% of the workers did not reply. We asked them again after two weeks et al.",
]


def _docx(blocks) -> bytes:
    from docx import Document
    document = Document()
    for block in blocks:
        if isinstance(block, tuple):
            document.add_heading(block[0], level=1)
        elif isinstance(block, list):
            table = document.add_table(rows=0, cols=2)
            for left, right in block:
                cells = table.add_row().cells
                cells[0].text, cells[1].text = left, right
        else:
            document.add_paragraph(block)
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def _epub(chapters) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as book:
        book.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                      '<rootfiles><rootfile full-path="c.opf"/></rootfiles></container>')
        items = "".join(f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>'
                        for i in range(len(chapters)))
        refs = "".join(f'<itemref idref="c{i}"/>' for i in range(len(chapters)))
        book.writestr("c.opf", f'<package xmlns="http://www.idpf.org/2007/opf"><manifest>{items}</manifest>'
                      f"<spine>{refs}</spine></package>")
        for i, (title, paragraphs) in enumerate(chapters):
            body = "".join(f"<p>{text}</p>" for text in paragraphs)
            book.writestr(f"c{i}.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                          f"<h1>{title}</h1>{body}</body></html>")
    return stream.getvalue()


def _tmx(pairs, source="en-US", target="zh-CN") -> bytes:
    units = "".join(f'<tu><tuv xml:lang="{source}"><seg>{a}</seg></tuv><tuv xml:lang="{target}"><seg>{b}</seg></tuv></tu>'
                    for a, b in pairs)
    return f'<tmx version="1.4"><header srclang="{source}"/><body>{units}</body></tmx>'.encode()


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    return core.create_project("小说", source_lang="English", target_lang=ZH)["project_id"]


def _add(project, tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    candidate = ops.inspect_file(project, str(path))
    assert candidate.problem == "", candidate.facts
    return ops.add_sources(project, [candidate])[0]


# ------------------------------------------------------------------ 读资料

def test_docx_keeps_body_and_skips_front_and_back_matter():
    data = _docx([("译者序",), "这是序言里的话。" * 5, ("第一章",), *STORY * 20, ("参考文献",), "某书，某社，2001。"])
    reading = reader.read("旧港.docx", data, ZH)
    assert reading.skipped_sections == ["译者序", "参考文献"]
    assert {p.where for p in reading.passages} == {"第一章"}
    assert not any("序言" in p.text or "某社" in p.text for p in reading.passages)


def test_docx_bilingual_table_learns_the_translation_side_only():
    rows = [(f"She waited {i} days for the boat to come.", f"她等了{i}天，船才来到这个安静的港口。") for i in range(80)]
    reading = reader.read("对照.docx", _docx([rows]), ZH)
    assert len(reading.passages) == 80 and reading.source_language == "English"
    assert reading.passages[3].source.startswith("She waited 3")


def test_epub_reads_chapters_and_pairs_bilingual_paragraphs():
    body = [text for i in range(120) for text in (f"The fog came in again on day {i}.", f"第{i}天，雾又从海上漫了过来。")]
    reading = reader.read("双语.epub", _epub([("目录", ["第一章"]), ("第一章", body)]), ZH)
    assert reading.skipped_sections == ["目录"]
    assert reading.bilingual and reading.passages[5].source == "The fog came in again on day 5."
    assert reading.skipped_foreign == 0


def test_occasional_foreign_quotes_are_dropped_not_paired():
    body = ["他在门口站了很久，雨一直没有停。"] * 90 + ["To be or not to be, that is the question."] * 6
    reading = reader.read("随笔.epub", _epub([("第一章", body)]), ZH)
    assert reading.skipped_foreign == 6 and not reading.bilingual


def test_txt_without_blank_lines_and_gb18030():
    text = "第一章 雾\n" + "\n".join(STORY * 20)
    reading = reader.read("雾.txt", text.encode("gb18030"), ZH)
    assert len(reading.passages) == len(STORY) * 20
    assert reading.passages[0].where == "第一章 雾"


def test_a_few_kana_do_not_turn_a_chinese_book_into_japanese():
    text = "\n".join(["店名写着“の”。", *STORY * 20])
    assert reader.read("店.txt", text.encode(), ZH).language == ZH


def test_a_preface_that_would_swallow_the_book_is_kept():
    reading = reader.read("书.txt", "\n".join(["序言", "短短几句。", "朋友之舞", *STORY * 20]).encode(), ZH)
    assert reading.skipped_sections == [] and len(reading.passages) > len(STORY) * 20


def test_tmx_learns_the_target_side():
    pairs = [(f"The boat number {i} left early.", f"第{i}号船一早就离开了港口，没有等任何人。") for i in range(80)]
    reading = reader.read("山中.tmx", _tmx(pairs), ZH)
    assert reading.passages[0].text.startswith("第0号") and reading.passages[0].source.startswith("The boat")


@pytest.mark.parametrize("name,data,code", [
    ("a.pdf", b"x", "format"), ("a.docx", b"not a zip", "unreadable"), ("a.txt", b"", "empty"),
    ("a.txt", "太短了。".encode(), "too_short"),
    ("Letters.txt", b"Dear John, I will write again soon.\n\n" * 200, "language"),
    ("反向.tmx", _tmx([(f"第{i}句原文。", f"Sentence {i}.") for i in range(300)], "zh-CN", "en-US"), "language"),
    ("bomb.tmx", b'<!DOCTYPE t [<!ENTITY a "b">]><tmx/>', "unreadable"),
])
def test_unusable_files_say_why(name, data, code):
    with pytest.raises(reader.SourceProblem) as caught:
        reader.read(name, data, ZH)
    assert caught.value.code == code


# ------------------------------------------------------------------ 统计

def _measure(texts, key, language=ZH, genre=measures.FICTION):
    return measures.analyse(texts, language, genre)["measures"][key]


def test_dialogue_tags_count_once_and_before_or_after():
    texts = ["“走吧。”他说。", "她低声说：“再等等。”", "“为什么？”他问道。", "“好。”他站起来，走了。", "“行，”她说，“走。”"]
    say = _measure(texts, "zh.say")
    assert (say["hits"], say["total"]) == (3, 4)
    after = _measure(texts, "zh.tag_after")
    assert (after["hits"], after["total"]) == (3, 4)
    for segment, start, end in say["examples"]:
        assert texts[segment][start:end] == "说"


def test_questions_that_cannot_take_ma_are_left_out():
    texts = ["“你去哪儿？”", "“你去不去？”", "“他来了吗？”", "“你冷？”", "“走还是留？”"]
    found = _measure(texts, "zh.question_ma")
    assert (found["hits"], found["total"]) == (1, 2)


def test_written_quotes_fragments_articles_and_names_are_not_counted():
    texts = ["“雾很大。”他在信里写道。", "“那个？”", "“星期二？”", "他买了一个苹果，走了三十公里，又走了20公里。",
             "他到过奥克兰德，又到过山清水秀，才回来。"]
    found = measures.analyse(texts, ZH, measures.FICTION)["measures"]
    assert found["zh.say"]["total"] == 0 and found["zh.question_ma"]["total"] == 0
    assert (found["zh.numbers"]["hits"], found["zh.numbers"]["total"]) == (1, 2)
    assert found["zh.four"]["hits"] == 0


def test_english_series_need_real_lists():
    texts = ["Later, however, he came and went.", "They ate bread, cheese and fruit.", "It was red, white, and blue."]
    found = measures.analyse(texts, "English", measures.GENERAL)["measures"]["en.oxford"]
    assert (found["hits"], found["total"]) == (1, 2)


def test_history_full_of_quotes_is_not_a_novel():
    texts = ["1849年，“船来了。”他说。1850年，“走吧。”他说。"] * 60
    assert measures.analyse(texts, ZH)["genre"] == measures.GENERAL


def test_passive_ignores_bedding():
    assert _measure(["他盖着被子，棉被很厚。门被推开了。"], "zh.passive")["hits"] == 1


def test_sentence_length_ignores_dialogue_and_abbreviations():
    zh = _measure(["“这是一句非常非常非常非常长的对话，不应该算进去。”他说。", "雨停了。天亮了。"], "any.sentence_length")
    assert (zh["hits"], zh["total"]) == (6, 2)
    en = measures.analyse(["Mr. Lee paid 3.5 dollars. He left."], "English", measures.GENERAL)
    assert en["measures"]["any.sentence_length"]["total"] == 2


def test_genre_is_guessed_and_paper_never_gets_fiction_measures():
    assert measures.analyse(STORY * 20, ZH)["genre"] == measures.FICTION
    paper = measures.analyse(PAPER * 20, "English")
    assert paper["genre"] == measures.ACADEMIC
    assert not any(key.startswith("zh.") or key == "en.said" for key in paper["measures"])


def test_english_paper_traits():
    analysis = measures.analyse(PAPER * 60, "English")
    found = {t["key"]: t for t in traits.derive([{"id": "a", "analysis": analysis}], "English")}
    assert {"en.may.high", "en.suggest.high", "en.however.high", "en.oxford.high", "en.percent.high"} <= set(found)
    assert all(t["group"] != "dialogue" for t in found.values())


def test_opposite_sources_cancel_instead_of_averaging():
    def source(hits):
        return {"id": str(hits), "analysis": {"measures": {"zh.say": {
            "kind": "ratio", "hits": hits, "total": 100, "examples": [], "others": []}}}}
    assert traits.derive([source(95)], ZH)[0]["key"] == "zh.say.high"
    assert traits.derive([source(95), source(30)], ZH) == []
    assert traits.derive([source(95), source(80)], ZH)[0]["hits"] == 175


def test_low_ratio_reports_the_share_its_title_talks_about():
    analysis = {"measures": {"zh.numbers": {"kind": "ratio", "hits": 5, "total": 100, "examples": [], "others": []}}}
    found = traits.derive([{"id": "a", "analysis": analysis}], ZH)[0]
    assert found["title"] == "数字多用阿拉伯数字" and found["metric"] == "用阿拉伯数字的比例"
    assert (found["hits"], found["by_source"][0]["hits"]) == (95, 95)


def test_every_measure_has_a_rule_and_examples_point_into_the_text():
    assert {rule.key for rule in traits.RULES} == set(measures.MEASURES)
    texts = STORY * 20
    for key, found in measures.analyse(texts, ZH)["measures"].items():
        for segment, start, end in found["examples"] + found["others"]:
            assert texts[segment][start:end].strip(), key


# ------------------------------------------------------------------ 项目里的使用

def test_add_view_toggle_and_examples(project, tmp_path):
    first = _add(project, tmp_path, "北岸.txt", "\n".join(STORY * 20).encode())
    second = _add(project, tmp_path, "来信.txt", "\n".join(STORY[:4] * 40).encode())
    view = ops.view(project)
    say = next(t for t in view["traits"] if t["key"] == "zh.say.high")
    assert [s["id"] for s in view["sources"]] == [first, second] and view["enabled"]
    assert [part["id"] for part in say["by_source"]] == [first, second]
    shown = ops.examples(project, "zh.say.high", 2)
    assert [e["source_id"] for e in shown] == [first, second]
    assert all(e["text"][e["start"]:e["end"]] == "说" for e in shown)

    ops.set_source_enabled(project, second, False)
    fewer = next(t for t in ops.view(project)["traits"] if t["key"] == "zh.say.high")
    assert fewer["total"] == say["by_source"][0]["total"]
    assert {e["source_id"] for e in ops.examples(project, "zh.say.high")} == {first}


def test_choices_survive_new_sources_and_master_switch(project, tmp_path):
    _add(project, tmp_path, "北岸.txt", "\n".join(STORY * 20).encode())
    ops.set_trait(project, "zh.say.high", requirement="一律用“说”。", enabled=False)
    ops.set_enabled(project, False)
    _add(project, tmp_path, "来信.txt", "\n".join(STORY[:4] * 40).encode())
    view = ops.view(project)
    say = next(t for t in view["traits"] if t["key"] == "zh.say.high")
    assert not view["enabled"] and not say["enabled"] and say["rewritten"]
    assert say["requirement"] == "一律用“说”。"
    ops.set_trait(project, "zh.say.high", requirement="")
    say = next(t for t in ops.view(project)["traits"] if t["key"] == "zh.say.high")
    assert say["requirement"] == say["learned_requirement"] and not say["rewritten"]


def test_same_text_is_not_added_twice(project, tmp_path):
    _add(project, tmp_path, "北岸.txt", "\n".join(STORY * 20).encode())
    copy = tmp_path / "副本.txt"
    copy.write_bytes("\n".join(STORY * 20).encode())
    assert ops.inspect_file(project, str(copy)).problem == "duplicate"


def test_remove_leaves_no_text_anywhere(project, tmp_path):
    source = _add(project, tmp_path, "北岸.txt", "\n".join(STORY * 20).encode())
    assert "引导词以“说”为主" in ops.removal_impact(project, source)
    (tmp_path / "北岸.txt").unlink()
    ops.remove_source(project, source)
    left = [p for p in tmp_path.rglob("*") if p.is_file() and SECRET.encode() in p.read_bytes()]
    assert left == [] and ops.view(project)["traits"] == [] and ops.view(project)["sources"] == []


def test_text_stays_out_of_project_record_index_and_export(project, tmp_path):
    _add(project, tmp_path, "北岸.txt", "\n".join(STORY * 20).encode())
    folder = core.OUTPUT_DIR / "projects" / project
    assert SECRET not in (folder / "project.json").read_text("utf-8")
    assert SECRET not in json.dumps(json.loads((folder / store.DIRECTORY / "index.json").read_text("utf-8")),
                                    ensure_ascii=False)
    assert SECRET not in core.export_project_memory(project)


def test_deleting_the_project_deletes_the_sources(project, tmp_path):
    _add(project, tmp_path, "北岸.txt", "\n".join(STORY * 20).encode())
    (tmp_path / "北岸.txt").unlink()
    core.delete_project(project, confirm_name="小说")
    assert [p for p in tmp_path.rglob("*") if p.is_file() and SECRET.encode() in p.read_bytes()] == []


def test_damaged_index_is_never_overwritten(project, tmp_path):
    _add(project, tmp_path, "北岸.txt", "\n".join(STORY * 20).encode())
    index = core.OUTPUT_DIR / "projects" / project / store.DIRECTORY / "index.json"
    index.write_bytes(b"{broken")
    for action in (lambda: ops.view(project), lambda: ops.set_enabled(project, False)):
        with pytest.raises(store.StoreUnreadable):
            action()
    assert index.read_bytes() == b"{broken"


def test_failed_save_leaves_no_orphan_text(project, tmp_path, monkeypatch):
    path = tmp_path / "北岸.txt"
    path.write_bytes("\n".join(STORY * 20).encode())
    candidate = ops.inspect_file(project, str(path))
    monkeypatch.setattr(store, "save", lambda *_a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        ops.add_sources(project, [candidate])
    assert list((core.OUTPUT_DIR / "projects" / project / store.DIRECTORY).glob("*src-*")) == []


def test_new_statistics_version_recounts_from_saved_text(project, tmp_path, monkeypatch):
    _add(project, tmp_path, "北岸.txt", "\n".join(STORY * 20).encode())
    before = ops.view(project)["traits"]
    monkeypatch.setattr(measures, "VERSION", measures.VERSION + 1)
    assert ops.view(project)["traits"] == before


def test_genre_can_be_corrected(project, tmp_path):
    source = _add(project, tmp_path, "北岸.txt", "\n".join(STORY * 20).encode())
    ops.set_source_genre(project, source, measures.GENERAL)
    view = ops.view(project)
    assert view["sources"][0]["genre"] == measures.GENERAL
    assert not any(t["key"].startswith("zh.say") for t in view["traits"])


def test_project_needs_a_target_language_and_cannot_be_unsorted(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    bare = core.create_project("没有方向")["project_id"]
    with pytest.raises(ValueError, match="目标语言"):
        ops.inspect_file(bare, str(tmp_path / "x.txt"))
    with pytest.raises(ValueError, match="未分类"):
        ops.view(core.ensure_system_project()["project_id"])


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
