"""窗口外壳：共用侧栏、底栏自动收起，以及首页卡片的真实页面预览。

钉住三件用户提出的事：

* 任务库、项目、术语与翻译记忆三页**都**在左侧显示同一个侧栏（「任务库」就是返回入口），
  当前页对应的侧栏项点亮；进入工作台时侧栏收起；
* 窗口最下端不再常驻数据目录路径：没有消息时整条状态栏收起，有消息时才出现；
* 任务卡上的"纸"换成真实预览：PDF 第一页、EPUB 封面、其余格式的正文第一页；
  加密 PDF 与读不出来的文件保持示意纸，不报错。
"""
from __future__ import annotations

import io
import os
import sys
import time
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from folith.qt.selftest import open_job_and_wait  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
os.environ["FOLITH_EXIT_FORCE_PROMPT"] = "0"

pytest.importorskip("PySide6")

from PySide6.QtCore import QBuffer, QByteArray, QIODevice  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


def _png(color: str, width: int = 40, height: int = 60) -> bytes:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def _epub(*, cover: bool, epub3: bool = True) -> bytes:
    if epub3:
        meta = ""
        item = '<item id="cv" href="img/c.png" media-type="image/png" properties="cover-image"/>'
    else:
        meta = '<meta name="cover" content="cv"/>'
        item = '<item id="cv" href="img/c.png" media-type="image/png"/>'
    if not cover:
        meta, item = "", ""
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as book:
        book.writestr("mimetype", "application/epub+zip")
        book.writestr("META-INF/container.xml",
                      '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                      '<rootfiles><rootfile full-path="OEBPS/c.opf"/></rootfiles></container>')
        book.writestr("OEBPS/c.opf",
                      '<package xmlns="http://www.idpf.org/2007/opf"><metadata>' + meta +
                      '</metadata><manifest>' + item +
                      '<item id="ch" href="ch.xhtml" media-type="application/xhtml+xml"/>'
                      '</manifest><spine><itemref idref="ch"/></spine></package>')
        if cover:
            book.writestr("OEBPS/img/c.png", _png("#c03030"))
        book.writestr("OEBPS/ch.xhtml",
                      '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                      '<p>Chapter one</p><p>Body text</p></body></html>')
    return payload.getvalue()


# ---------------------------------------------------------------- previews
def test_pdf_preview_is_the_first_page(app, tmp_path):
    import fitz

    from folith.qt import thumbnails

    document = fitz.open()
    first = document.new_page()
    first.draw_rect(first.rect, color=(0, 0, 1), fill=(0, 0, 1))
    document.new_page()  # a white second page must not be the preview
    source = tmp_path / "source.bin"
    source.write_bytes(document.tobytes())
    image = thumbnails.render_preview(source, "paper.pdf")
    assert image is not None and image.width() == thumbnails.PAGE_WIDTH
    assert image.pixelColor(image.width() // 2, image.height() // 2).blue() > 200
    assert image.pixelColor(image.width() // 2, image.height() // 2).red() < 60


def test_encrypted_pdf_keeps_the_placeholder(app, tmp_path):
    import fitz

    from folith.qt import thumbnails

    document = fitz.open()
    document.new_page()
    data = document.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256,
                            owner_pw="owner", user_pw="secret")
    source = tmp_path / "source.bin"
    source.write_bytes(data)
    assert thumbnails.render_preview(source, "locked.pdf") is None


@pytest.mark.parametrize("epub3", [True, False])
def test_epub_preview_is_the_cover(app, tmp_path, epub3):
    from folith.qt import thumbnails

    source = tmp_path / "source.bin"
    source.write_bytes(_epub(cover=True, epub3=epub3))
    image = thumbnails.render_preview(source, "book.epub")
    assert image is not None and (image.width(), image.height()) == (40, 60)
    assert image.pixelColor(10, 10).name() == "#c03030"


def test_epub_without_cover_falls_back_to_the_text_page(app, tmp_path):
    from folith.qt import thumbnails

    source = tmp_path / "source.bin"
    source.write_bytes(_epub(cover=False))
    image = thumbnails.render_preview(source, "book.epub")
    assert image is not None and image.width() == thumbnails.PAGE_WIDTH


@pytest.mark.parametrize("name", ["notes.docx", "notes.txt", "notes.md"])
def test_text_formats_render_their_opening_text(app, tmp_path, name):
    import docx

    from folith.qt import thumbnails

    source = tmp_path / "source.bin"
    if name.endswith(".docx"):
        document = docx.Document()
        document.add_heading("标题", 0)
        for _ in range(5):
            document.add_paragraph("正文段落，用于测试第一页预览。" * 4)
        document.save(source)
    else:
        source.write_text("# 标题\n\n" + ("正文段落，用于测试第一页预览。" * 4 + "\n\n") * 5,
                          encoding="utf-8")
    image = thumbnails.render_preview(source, name)
    assert image is not None
    # 白纸上确实排了字：不是一张空白页。
    inked = sum(1 for y in range(0, image.height(), 4) for x in range(0, image.width(), 4)
                if image.pixelColor(x, y).lightness() < 160)
    assert inked > 20


def test_unreadable_or_empty_sources_have_no_preview(app, tmp_path):
    from folith.qt import thumbnails

    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    garbage = tmp_path / "garbage.bin"
    garbage.write_bytes(b"not a zip")
    assert thumbnails.render_preview(empty, "a.pdf") is None
    assert thumbnails.render_preview(garbage, "b.png") is None
    loader = thumbnails.PreviewLoader()
    assert loader.request("job", garbage, "c.docx") is None
    assert loader.wait(5000)
    app.processEvents()
    # 失败也记一次：再问不会重新排队，返回的仍是"没有预览"。
    assert loader.request("job", garbage, "c.docx") is None
    assert not loader._pending


def test_loader_caches_by_source_identity_and_announces_ready(app, tmp_path):
    from folith.qt import thumbnails

    source = tmp_path / "source.bin"
    source.write_bytes(_epub(cover=True))
    loader = thumbnails.PreviewLoader()
    ready: list[str] = []
    loader.ready.connect(ready.append)
    assert loader.request("job1", source, "book.epub") is None, "第一次只排队"
    assert loader.wait(5000)
    deadline = time.time() + 5
    while not ready and time.time() < deadline:
        app.processEvents()
    assert ready == ["job1"]
    cached = loader.request("job1", source, "book.epub")
    assert cached is not None and cached.pixelColor(5, 5).name() == "#c03030"
    # 源文件被替换（大小变化）：旧预览作废，重新生成。
    source.write_bytes(_epub(cover=False))
    assert loader.request("job1", source, "book.epub") is None


def test_running_loader_is_destroyed_on_the_main_thread(app, tmp_path):
    """Dropping a loader while its job runs must wait and destroy on the GUI thread.

    The job must not keep the loader alive just to release it from the worker:
    destroying a QObject (and its child QThreadPool) there crashes Qt.
    """
    import threading

    from folith.qt import thumbnails

    started = threading.Event()
    release = threading.Event()
    first_done = threading.Event()
    second_done = threading.Event()
    main_thread = threading.current_thread().ident
    destroyed_threads: list[int] = []

    class _TrackedLoader(thumbnails.PreviewLoader):
        def __del__(self):
            destroyed_threads.append(threading.current_thread().ident)

    def render(_source, filename):
        if filename == "first.txt":
            started.set()
            assert release.wait(5)
            first_done.set()
        else:
            second_done.set()
        return None

    first = tmp_path / "first.bin"
    second = tmp_path / "second.bin"
    first.write_bytes(b"first preview source")
    second.write_bytes(b"second preview source")
    loader = _TrackedLoader(render=render)
    assert loader.request("job-running", first, "first.txt") is None
    assert started.wait(5)
    assert loader.request("job-queued", second, "second.txt") is None

    timer = threading.Timer(0.05, release.set)
    timer.start()
    try:
        del loader
        assert first_done.is_set(), "destruction must wait for the running job"
        assert second_done.is_set(), "destruction must drain the queued job too"
        assert destroyed_threads == [main_thread]
        app.processEvents()
    finally:
        release.set()
        timer.join(5)


def test_job_signals_are_destroyed_on_the_main_thread(app, tmp_path, monkeypatch):
    """Processing done before run() returns must not let the worker delete the QObject.

    The worker stays blocked after emitting done while the main thread runs
    _store; when the runnable wrapper finally releases the job, the job's
    signal object must still belong to the loader (main thread).
    """
    import gc
    import threading

    from folith.qt import thumbnails

    emitted = threading.Event()
    release_worker = threading.Event()
    ready: list[str] = []
    main_thread = threading.current_thread().ident
    destroyed_threads: list[int] = []

    class _TrackedSignals(thumbnails._JobSignals):
        def __del__(self):
            destroyed_threads.append(threading.current_thread().ident)

    original_run = thumbnails._Job.run

    def blocked_run(self):
        original_run(self)
        emitted.set()
        assert release_worker.wait(5)

    monkeypatch.setattr(thumbnails, "_JobSignals", _TrackedSignals)
    monkeypatch.setattr(thumbnails._Job, "run", blocked_run)

    source = tmp_path / "source.bin"
    source.write_bytes(b"preview source")
    loader = thumbnails.PreviewLoader(render=lambda _source, _filename: None)
    loader.ready.connect(ready.append)
    assert loader.request("job-signals", source, "note.txt") is None
    assert emitted.wait(5), "the worker must emit done"

    deadline = time.time() + 5
    while not ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert ready == ["job-signals"]
    assert not release_worker.is_set()

    try:
        release_worker.set()
        assert loader.wait(5000)
        assert destroyed_threads == [], "the worker must not destroy the job QObject"
        del loader
        gc.collect()
        assert destroyed_threads == [main_thread]
    finally:
        release_worker.set()


def test_doc_thumb_paints_the_preview(app):
    from folith.qt import components

    paper = components.DocThumb(66, 86)
    paper.resize(paper.sizeHint())
    assert not paper.has_image()
    image = QImage(60, 90, QImage.Format.Format_RGB32)
    image.fill(QColor("#123456"))
    paper.set_image(image)
    assert paper.has_image()
    shot = paper.grab().toImage()
    assert shot.pixelColor(shot.width() // 2, shot.height() // 2).name() == "#123456"
    paper.set_image(None)
    assert not paper.has_image()


# ---------------------------------------------------------------- window shell
@pytest.fixture()
def window(tmp_path, monkeypatch, app):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))

    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    from PySide6.QtCore import QSettings

    from folith.desktop import paths as desktop_paths
    from folith.qt import adapter, i18n, preferences, window as window_module

    settings_file = str(tmp_path / "settings.ini")
    monkeypatch.setattr(preferences, "settings",
                        lambda: QSettings(settings_file, QSettings.Format.IniFormat))
    i18n.set_language("zh-CN")
    config = adapter.EngineConfig(provider="自定义中转站", model="stub-model",
                                  api_key="stub-key", target_lang="简体中文")
    main = window_module.MainWindow(config, desktop_paths.resolve_paths(), None)
    main.show()
    app.processEvents()
    yield {"window": main, "adapter": adapter, "config": config, "tmp": tmp_path,
           "core": core}
    from qt_workers import drain_job_workers

    drain_job_workers(core)
    # 与 qt_client_window_test 的 client 夹具同一套收尾：窗口把自己装成应用级的
    # Quit 过滤器，用例结束必须交还，否则会吞掉后面用例的事件。
    from PySide6.QtCore import QCoreApplication, QEvent

    main.timer.stop()
    main._closing_accepted = True
    main.close()
    app.removeEventFilter(main)
    main.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_sidebar_stays_on_the_left_for_tasks_and_projects(window, app):
    main = window["window"]
    home = main.home
    assert main.sidebar.parent() is not home, "侧栏属于窗口，不只属于任务库"
    assert main.sidebar.isVisible() and home.tasks_button.isChecked()

    home.manage_projects_button.click()
    app.processEvents()
    assert main.stack.currentWidget() is main.projects
    assert main.sidebar.isVisible()
    assert home.manage_projects_button.isChecked() and not home.tasks_button.isChecked()

    # 再点一次当前页：仍是当前页，侧栏项不会被切成未选中。
    home.manage_projects_button.click()
    app.processEvents()
    assert home.manage_projects_button.isChecked()

    assert not hasattr(home, "library_button"), "术语与翻译记忆已并入项目，侧栏不再有单独入口"

    home.tasks_button.click()
    app.processEvents()
    assert main.stack.currentWidget() is home and home.tasks_button.isChecked()


def test_sidebar_hides_in_the_workbench_and_returns_after(window, app):
    main, adapter, config, tmp = (window["window"], window["adapter"],
                                  window["config"], window["tmp"])
    source = tmp / "note.txt"
    source.write_text("Hello.\n\nWorld.", encoding="utf-8")
    job_id = adapter.import_documents([source], config)[0].job_id
    open_job_and_wait(main, job_id)
    app.processEvents()
    assert main.stack.currentWidget() is main.workbench
    assert not main.sidebar.isVisible()
    main.show_home()
    app.processEvents()
    assert main.sidebar.isVisible() and main.home.tasks_button.isChecked()


def test_projects_page_changes_refresh_the_task_library(window, app, monkeypatch):
    main = window["window"]
    main.manage_projects()
    refreshed: list[int] = []
    monkeypatch.setattr(main, "refresh_home", lambda: refreshed.append(1))
    main.projects._mark_changed()
    assert refreshed == [1]
    assert main.projects.changed


def test_notifications_use_bottom_centre_toast_without_bottom_bar(window, app):
    main = window["window"]
    from PySide6.QtWidgets import QStatusBar

    assert not main.findChildren(QStatusBar)
    main._notice("已保存", task=False)
    app.processEvents()
    assert main.toast.isVisible() and main.last_notice() == "已保存"
    # U-5：通知贴内容区底部，并按内容区（侧边栏右侧）居中。
    assert main.toast.y() > main.height() // 2
    sidebar = main.sidebar_clip
    left = sidebar.width() if sidebar.isVisibleTo(main) else 0
    content_center = left + (main.width() - left) // 2
    assert abs((main.toast.x() + main.toast.width() // 2) - content_center) <= 2
    main.toast.close_button.click()
    assert not main.toast.isVisible()


def _wait_for_art(app, cover, seconds=5.0):
    from folith.qt import source_covers

    deadline = time.time() + seconds
    while not cover.has_art() and time.time() < deadline:
        cover.grab()
        source_covers.loader().wait(1000)
        app.processEvents()
    return cover.has_art()


def test_library_cards_show_the_books_own_cover(window, app):
    """EPUB 用书里的封面，PDF 用第一页，没有封面的书仍是书名封面。"""
    import fitz

    main, adapter, config, tmp = (window["window"], window["adapter"],
                                  window["config"], window["tmp"])
    document = fitz.open()
    page = document.new_page()
    page.draw_rect(page.rect, color=(0, 0, 1), fill=(0, 0, 1))
    page.insert_text((72, 90), "First page", fontsize=20)
    files = {"paper.pdf": document.tobytes(), "book.epub": _epub(cover=True),
             "plain.epub": _epub(cover=False)}
    for name, data in files.items():
        (tmp / name).write_bytes(data)
    jobs = {name: adapter.import_documents([tmp / name], config)[0].job_id for name in files}
    main.home.set_view_mode("cards")
    main.refresh_home()
    app.processEvents()
    covers = {name: main.home._cards[job_id].paper for name, job_id in jobs.items()}

    def middle(cover):
        cover._motion.finish("art")
        return cover.grab().toImage().pixelColor(cover.width() // 2, cover.height() // 2)

    assert _wait_for_art(app, covers["paper.pdf"]) and middle(covers["paper.pdf"]).blue() > 200
    assert _wait_for_art(app, covers["book.epub"]) and middle(covers["book.epub"]).name() == "#c03030"
    covers["plain.epub"].grab()
    from folith.qt import source_covers
    assert source_covers.loader().wait(5000)
    app.processEvents()
    covers["plain.epub"].grab()
    assert not covers["plain.epub"].has_art() and covers["plain.epub"].title() == "plain"
    # 原书封面上不写格式和方向，指上去仍然看得到。
    assert "EPUB" in main.home._cards[jobs["book.epub"]].toolTip()


def test_a_cover_never_shows_another_books_art(app, tmp_path, monkeypatch):
    from folith.qt import adapter, library_cover, source_covers

    first, second = tmp_path / "a.bin", tmp_path / "b.bin"
    first.write_bytes(_epub(cover=True))
    second.write_bytes(b"not a zip")
    monkeypatch.setattr(adapter, "source_path", lambda job: {"a": first, "b": second}.get(job))
    monkeypatch.setattr(source_covers, "_LOADER", None)
    cover = library_cover.BookCover()
    cover.resize(150, 202)
    cover.set_book("a", "A", "EPUB", "")
    assert _wait_for_art(app, cover)
    cover.set_book("b", "B", "EPUB", "")
    assert not cover.has_art()
    cover.grab()
    source_covers.loader().wait(5000)
    app.processEvents()
    cover.grab()
    assert not cover.has_art()
    cover.set_book("missing", "C", "PDF", "")       # 原文不在了：安静地用书名封面
    cover.grab()
    assert not cover.has_art()
    cover.set_book("a", "A", "EPUB", "")            # 同一本书回来：直接用缓存
    cover.grab()
    assert cover.has_art()


@pytest.mark.parametrize("size", [(60, 90), (90, 60), (40, 200), (2, 2)])
def test_unusual_cover_shapes_stay_inside_the_book(app, size):
    from PySide6.QtGui import QColor, QImage

    from folith.qt import library_cover

    art = QImage(*size, QImage.Format.Format_RGB32)
    art.fill(QColor("#c03030"))
    cover = library_cover.BookCover()
    cover.resize(150, 202)
    cover.set_book("job", "Title", "EPUB", "")
    cover._asked = True
    cover._set_art(art)
    shown = cover.grab().toImage()
    ratio = shown.devicePixelRatio()
    assert shown.pixelColor(int(75 * ratio), int(101 * ratio)).name() == "#c03030"
