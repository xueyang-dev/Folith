"""OC-461: preparation cards on real imported TXT/DOCX/EPUB tasks."""
from __future__ import annotations

import io
import os
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from folith import project_precedents as precedents_mod  # noqa: E402
from folith.application import precedents  # noqa: E402

LINES = ("The post arrived in the morning.", "A second post came later.")
WORDS = ("harbour", "morning", "letter", "keeper", "signal", "quay")


@pytest.fixture(scope="module")
def app():
    from folith.qt import style

    instance = QApplication.instance() or QApplication([])
    style.apply_theme(instance, "light")
    return instance


@pytest.fixture()
def env(tmp_path, monkeypatch):
    data = tmp_path / "out"
    data.mkdir()
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    import core
    from folith.qt import adapter

    monkeypatch.setattr(core, "OUTPUT_DIR", data, raising=False)
    # The old implementation has no cache cleaner; let the e2e tests fail on
    # the missing card instead of on this fixture bookkeeping.
    cleaner = getattr(precedents, "_clear_source_text_cache", None)
    if callable(cleaner):
        cleaner()
    return {"core": core, "adapter": adapter, "tmp": tmp_path}


def _entry(word="post", target="邮件", *, job_id="old-book",
           book="海港来信", source_lang="English", target_lang="简体中文"):
    return {
        "member_keys": [word], "preferred_target": target,
        "keep_variants": False, "note": "固定译名", "status": "confirmed",
        "source_job_id": job_id, "source_title": book,
        "confirmed_at": "2026-12-03T10:00:00",
        "source_lang": source_lang, "target_lang": target_lang,
    }


def _project(env, entries, *, name="海岸三部曲"):
    core = env["core"]
    created = core.create_project(name, source_lang="English",
                                  target_lang="简体中文")
    pid = created["project_id"]
    record = core.load_project(pid)
    record[precedents_mod.KEY] = list(entries)
    core.save_project(record)
    return pid


def _txt_bytes(lines=LINES):
    return ("\n\n".join(lines) + "\n").encode("utf-8")


def _docx_bytes(lines=LINES):
    from docx import Document

    buffer = io.BytesIO()
    document = Document()
    for line in lines:
        document.add_paragraph(line)
    document.save(buffer)
    return buffer.getvalue()


def _epub_bytes(paragraphs=LINES, *, pages=None):
    if pages is not None:
        body = "".join(
            f"<section><h2>Page {index + 1}</h2>{''.join(paragraphs)}</section>"
            for index in range(pages))
    else:
        body = "".join(f"<p>{line}</p>" for line in paragraphs)
    xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head>'
        f"<body>{body}</body></html>")
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:title>t</dc:title><dc:language>en</dc:language></metadata>"
        '<manifest><item id="c" href="c.xhtml" '
        'media-type="application/xhtml+xml"/></manifest>'
        '<spine><itemref idref="c"/></spine></package>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="EPUB/content.opf"/></rootfiles>'
            "</container>")
        archive.writestr("EPUB/content.opf", opf)
        archive.writestr("EPUB/c.xhtml", xhtml)
    return buffer.getvalue()


def _import(env, filename: str, data: bytes, pid: str, *, target="简体中文"):
    adapter = env["adapter"]
    path = env["tmp"] / filename
    path.write_bytes(data)
    config = adapter.EngineConfig(target_lang=target)
    imported = adapter.import_documents([path], config, project_id=pid)
    assert len(imported) == 1
    return imported[0].job_id, config


def _wait(app, predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _panel(app, env, job_id, config):
    from folith.qt.setup_panel import TaskSetupPanel

    adapter = env["adapter"]
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.resize(1100, 1100)
    panel.load(adapter.task_setup_view(config, job_id))
    panel.show()
    app.processEvents()
    return panel


def _wait_cards(app, panel, count=None):
    cards = panel.precedent_cards
    assert _wait(app, lambda: not cards._loading and cards._loaded
                 and (count is None or len(cards.card_widgets) == count)), (
        cards._loading, cards._loaded, len(cards.card_widgets), len(cards.matches()))
    return cards


def _fake_window(panel, config, job_id, monkeypatch):
    from folith.qt import setup_launch, window as window_module

    state = {"failures": [], "submitted": []}

    def failure(*args, **_kwargs):
        state["failures"].append(args)

    fake = window_module.MainWindow.__new__(window_module.MainWindow)
    fake.config = config
    fake.stored_task_defaults = {}
    fake.workbench = SimpleNamespace(
        setup_panel=panel, _state={}, job_id=job_id,
        start_button=QPushButton())
    fake._coach = None
    fake._current_job_id = job_id
    fake._starting_jobs = set()
    fake._failure = failure
    fake._notice = lambda *a, **k: None
    fake.refresh_workbench = lambda **_kwargs: None
    fake._choose_vision_connection = lambda _job: True
    fake._persist_pending_setup = lambda target: setup_launch.persist_pending_setup(
        fake, target)
    fake.runner = SimpleNamespace(
        submit=lambda _fn, **kwargs: state["submitted"].append(kwargs.get("label")))
    monkeypatch.setattr(window_module.adapter, "job_is_alive", lambda _job: False)
    monkeypatch.setattr(window_module.components, "ButtonActivity",
                        lambda *a, **k: SimpleNamespace(close=lambda: None))
    return fake, state


@pytest.mark.parametrize("kind", ["txt", "docx", "epub"])
def test_imported_document_shows_cards_and_start_adopts_judgment(env, app, monkeypatch, kind):
    from folith.qt import window as window_module

    pid = _project(env, [_entry("post", target="邮件", source_lang="English",
                                target_lang="简体中文")])
    if kind == "txt":
        filename, data = "post.txt", _txt_bytes()
    elif kind == "docx":
        filename, data = "post.docx", _docx_bytes()
    else:
        filename, data = "post.epub", _epub_bytes()
    job_id, config = _import(env, filename, data, pid)
    state = env["core"].load_job_state(job_id)
    # The import is genuinely before segmentation: no hand-written pairs.
    assert not state.get("pairs")
    assert not state.get("paras")
    assert not state.get("source_paras")

    panel = _panel(app, env, job_id, config)
    try:
        cards = _wait_cards(app, panel, 1)
        after_lookup = env["core"].load_job_state(job_id)
        assert after_lookup.get("pairs") == state.get("pairs")
        assert after_lookup.get("source_paras") == state.get("source_paras")
        assert after_lookup.get("paras") == state.get("paras")
        card = cards.card_widgets[0]
        assert card.word_label == "post"
        assert card.count_label.text() == "本书 2 段"
        assert card.mode_label.text() == "统一"
        card.checkbox.click()
        app.processEvents()
        assert cards.selected_count() == 1

        fake, fake_state = _fake_window(panel, config, job_id, monkeypatch)
        window_module.MainWindow.start_from_setup(fake, panel.payload())
        assert fake_state["failures"] == []
        assert fake_state["submitted"] == ["start-job"]
        saved = env["core"].load_job_state(job_id)
        decisions = saved.get("concept_decisions") or {}
        cards_saved = decisions.get("cards") or {}
        assert len(cards_saved) == 1
        decision = next(iter(cards_saved.values()))
        assert decision["preferred_target"] == "邮件"
        assert decision["member_keys"] == ["post"]
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_adopt_many_does_not_extract_source_text(env, monkeypatch):
    pid = _project(env, [_entry("post", target="邮件")])
    job_id, _config = _import(env, "post.txt", _txt_bytes(), pid)
    state = env["core"].load_job_state(job_id)
    assert not state.get("pairs") and not state.get("source_paras")
    entry = env["core"].load_project(pid)[precedents_mod.KEY][0]
    key = precedents.precedent_key(entry)
    calls = []

    def boom(*_args, **_kwargs):
        calls.append(1)
        raise AssertionError("adopt_many must not extract source text")

    monkeypatch.setattr(env["core"], "extract_document_paragraphs_with_report", boom)
    adopted = precedents.adopt_many(job_id, [key], target_lang="简体中文",
                                    source_lang="English")
    assert adopted == [key]
    assert calls == []
    saved = env["core"].load_job_state(job_id)
    decision = next(iter((saved.get("concept_decisions") or {}).get("cards", {}).values()))
    assert decision["preferred_target"] == "邮件"


def test_single_adopt_does_not_extract_source_text(env, monkeypatch):
    pid = _project(env, [_entry("post", target="邮件")])
    job_id, _config = _import(env, "post.txt", _txt_bytes(), pid)
    entry = env["core"].load_project(pid)[precedents_mod.KEY][0]
    key = precedents.precedent_key(entry)

    def boom(*_args, **_kwargs):
        raise AssertionError("adopt must not extract source text")

    monkeypatch.setattr(env["core"], "extract_document_paragraphs_with_report", boom)
    assert precedents.adopt(job_id, key, target_lang="简体中文",
                            source_lang="English")
    saved = env["core"].load_job_state(job_id)
    assert (saved.get("concept_decisions") or {}).get("cards")


def test_source_extraction_is_cached_across_language_and_project_switches(env, app, monkeypatch):
    pid_a = _project(env, [_entry("post", target="邮件")], name="甲")
    created = env["core"].create_project("乙", source_lang="English",
                                         target_lang="简体中文")
    pid_b = created["project_id"]
    record = env["core"].load_project(pid_b)
    record[precedents_mod.KEY] = [_entry("post", target="邮局", job_id="old-b")]
    env["core"].save_project(record)
    job_id, config = _import(env, "post.txt", _txt_bytes(), pid_a)
    calls = []
    original = env["core"].extract_document_paragraphs_with_report

    def spy(filename, data, **kwargs):
        calls.append((filename, threading.get_ident(), kwargs.get("ocr_mode")))
        return original(filename, data, **kwargs)

    monkeypatch.setattr(env["core"], "extract_document_paragraphs_with_report", spy)
    panel = _panel(app, env, job_id, config)
    try:
        cards = _wait_cards(app, panel, 1)
        from PySide6.QtWidgets import QLabel

        initial = len(calls)
        assert initial >= 1
        assert all(call[1] != threading.get_ident() for call in calls)
        assert all(call[2] == "off" for call in calls)
        assert any("邮件" in label.text() for label in cards.card_widgets[0].findChildren(QLabel))

        jp_index = panel.target_box.findText("日本語")
        zh_index = panel.target_box.findText("简体中文")
        assert jp_index >= 0 and zh_index >= 0
        panel.target_box.setCurrentIndex(jp_index)
        _wait_cards(app, panel, 0)
        assert len(calls) == initial, "language switch must reuse the extracted text"
        panel.target_box.setCurrentIndex(zh_index)
        _wait_cards(app, panel, 1)

        index_b = panel.project_box.findData(pid_b)
        assert index_b >= 0
        panel.project_box.setCurrentIndex(index_b)
        cards = _wait_cards(app, panel, 1)
        assert len(calls) == initial, "project switch must reuse the extracted text"
        assert cards.card_widgets[0].word_label == "post"
        labels = [label.text() for label in cards.card_widgets[0].findChildren(QLabel)]
        assert any("邮局" in item for item in labels)
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_300_page_epub_extracts_in_background_without_blocking_ui(env, app, monkeypatch):
    pid = _project(env, [_entry("post", target="邮件")])
    filler = " ".join(WORDS * 25)
    body = [f"<p>{filler} post number {i}.</p><p>{filler}</p>"
            for i in range(3)]
    book = _epub_bytes(tuple(body), pages=100)  # 100 sections x 3 pages ≈ 300 pages
    job_id, config = _import(env, "long-book.epub", book, pid)
    state = env["core"].load_job_state(job_id)
    assert not state.get("pairs")
    real = env["core"].extract_document_paragraphs_with_report
    entered = threading.Event()
    release = threading.Event()
    timing = {}

    def gated(filename, data, **kwargs):
        entered.set()
        assert release.wait(10), "test did not release background extraction"
        started = time.perf_counter()
        result = real(filename, data, **kwargs)
        timing["seconds"] = time.perf_counter() - started
        timing["thread"] = threading.get_ident()
        return result

    monkeypatch.setattr(env["core"], "extract_document_paragraphs_with_report", gated)
    started_load = time.perf_counter()
    panel = _panel(app, env, job_id, config)
    ui_load_seconds = time.perf_counter() - started_load
    try:
        cards = panel.precedent_cards
        assert _wait(app, entered.is_set, timeout=5.0)
        assert cards._loading is True, "UI load must return while extraction runs"
        ticks = []
        QTimer.singleShot(0, lambda: ticks.append(time.perf_counter()))
        app.processEvents()
        assert ticks, "the UI event loop must stay responsive during extraction"
        release.set()
        cards = _wait_cards(app, panel, 1)
        assert timing["seconds"] > 0
        assert timing["thread"] != threading.get_ident()
        # The gate above already proves the extraction is off the UI thread; this
        # only catches a visible freeze, not a slow CI runner.
        assert ui_load_seconds < 1.0
        assert cards.card_widgets[0].word_label == "post"
        print(f"\nC4 300-page EPUB background extraction: "
              f"{timing['seconds'] * 1000:.1f} ms (ui_load={ui_load_seconds * 1000:.1f} ms)")
    finally:
        release.set()
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_source_paras_are_matched_before_extracting_the_file(env, app, monkeypatch):
    pid = _project(env, [_entry("post", target="邮件")])
    job_id, config = _import(env, "post.txt", _txt_bytes(), pid)
    state = env["core"].load_job_state(job_id)
    state.pop("pairs", None)
    state["source_paras"] = list(LINES)
    env["core"].save_job_state(job_id, state)

    def boom(*_args, **_kwargs):
        raise AssertionError("source_paras should win over file extraction")

    monkeypatch.setattr(env["core"], "extract_document_paragraphs_with_report", boom)
    found = precedents.matches_for_task(
        job_id, target_lang="简体中文", source_lang="English")
    assert len(found) == 1
    assert found[0]["precedent"]["preferred_target"] == "邮件"
    assert found[0]["segments"] == [0, 1]
    _ = (app, config)


def test_scanned_pdf_without_text_layer_shows_no_cards_without_error(env, app):
    try:
        import fitz
    except Exception:  # noqa: BLE001 - optional in minimal environments
        pytest.skip("fitz unavailable")
    document = fitz.open()
    document.new_page()
    blank_pdf = document.tobytes()
    document.close()
    pid = _project(env, [_entry("post", target="邮件")])
    job_id, config = _import(env, "scan.pdf", blank_pdf, pid)
    panel = _panel(app, env, job_id, config)
    try:
        cards = _wait_cards(app, panel, 0)
        assert cards.matches() == []
        assert cards.isHidden()
        state = env["core"].load_job_state(job_id)
        assert not state.get("pairs")
        assert not state.get("source_paras")
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_late_matching_result_after_task_switch_is_dropped(env, app, monkeypatch):
    pid = _project(env, [_entry("post", target="邮件")])
    job_a, config = _import(env, "post.txt", _txt_bytes(), pid)
    job_b, _config_b = _import(env, "other.txt", b"Nothing relevant here.\n", pid)
    real = env["core"].extract_document_paragraphs_with_report
    entered = threading.Event()
    release = threading.Event()

    def gated(filename, data, **kwargs):
        if filename == "post.txt":
            entered.set()
            assert release.wait(10), "test did not release background extraction"
        return real(filename, data, **kwargs)

    monkeypatch.setattr(env["core"], "extract_document_paragraphs_with_report", gated)
    panel = _panel(app, env, job_a, config)
    try:
        assert _wait(app, entered.is_set, timeout=5.0)
        panel.load(env["adapter"].task_setup_view(config, job_b))
        cards = _wait_cards(app, panel, 0)
        assert cards._job_id == job_b
        release.set()
        time.sleep(0.1)
        app.processEvents()
        assert cards._job_id == job_b
        assert cards.matches() == []
        assert cards.isHidden()
    finally:
        release.set()
        panel.close()
        panel.deleteLater()
        app.processEvents()
