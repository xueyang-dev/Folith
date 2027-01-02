"""交付页第三版：缩略图、按钮六态、底栏与用词。

钉住的是容易静默退化的几件事：

* 格式颜色是固定的，换强调色不跟着变；
* 双语缩略图全语言共用一张，换语言对、换界面语言、从右往左都是同一张图；
* 文件丢失或校验失败，在缩略图上就看得出来（不只靠颜色）；
* 「打开」「···」出现和消失时，页面上任何东西都不动；
* 只用键盘能走到每个文件，回车打开；
* 每个阶段最多一个实心按钮；界面文案里不再出现「冻结」。
"""
from __future__ import annotations

import ast
import hashlib
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QEnterEvent, QFont, QFontMetricsF, QImage, QPainter  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget  # noqa: E402

from folith.application.delivery_plan import planned_outputs  # noqa: E402
# 写成单行：CI 按「from folith.qt import … 模块名」反查改了哪个模块该跑哪些用例。
from folith.qt import button_style, delivery_model, delivery_panel, file_tiles  # noqa: E402
from folith.qt.layout_direction import set_layout_direction  # noqa: E402
from folith.qt import components, i18n, style, theme  # noqa: E402
from folith.qt.delivery_header import Book  # noqa: E402

ACCENTS = tuple(name for name, _label in theme.ACCENT_LABELS)
FORMATS = ("DOCX", "PDF", "EPUB", "XLSX", "JSON", "ZIP")
GATE = dict(frozen=False, diverged=False, status="可以交付", tone="active", detail="",
            deliver_label="生成交付 v1", can_deliver=True, show_fix=False, fix_label="",
            show_risk=False, note_enabled=True)


@pytest.fixture()
def app():
    instance = QApplication.instance() or QApplication([])
    language, name, accent = i18n.language(), style.current_theme(), theme.accent()
    i18n.set_language("zh-CN")
    style.apply_theme(instance, "light")
    yield instance
    i18n.set_language(language)
    theme.set_accent(accent)
    set_layout_direction(instance, Qt.LayoutDirection.LeftToRight)
    style.apply_theme(instance, name)


@pytest.fixture()
def panel(app):
    widget = delivery_panel.DeliveryWorkspace()
    widget.resize(1040, 900)
    widget.show()
    app.processEvents()
    yield widget
    widget.hide()
    widget.deleteLater()


def _deliver(folder: Path, names, *, approve: str = "") -> dict:
    assets = []
    for index, name in enumerate(names):
        data = f"{name}{index}".encode() * 40
        (folder / name).write_bytes(data)
        assets.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return {"snapshot_version": 1, "created_at": "2026-12-20T08:00:00+00:00", "assets": assets,
            "approval": {"note": approve}}


def _thumbnail(pattern: str, file_format: str, *, broken: bool = False) -> QImage:
    image = QImage(156, 196, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    file_tiles.paint_thumbnail(painter, QRectF(0, 0, 156, 196), pattern, file_format, broken=broken)
    painter.end()
    return image


def _band(image: QImage) -> str:
    return image.pixelColor(12, 150).name()


# ================= 颜色 =================
@pytest.mark.parametrize("name", theme.THEME_ORDER)
def test_format_colours_do_not_follow_the_accent(app, name):
    style.apply_theme(app, name)
    seen = set()
    for accent in ACCENTS:
        theme.set_accent(accent)
        style.apply_theme(app, name)
        seen.add(tuple(_band(_thumbnail("translation", item)) for item in FORMATS))
    assert len(ACCENTS) > 1 and len(seen) == 1, seen
    assert len(set(next(iter(seen)))) == len(FORMATS), "两种格式撞了颜色"


def test_the_light_format_colours_are_the_signed_off_ones(app):
    bands = {item: _band(_thumbnail("translation", item)) for item in FORMATS[:5]}
    assert bands == {"DOCX": "#2f68d3", "PDF": "#c93d32", "EPUB": "#7253cc",
                     "XLSX": "#22824c", "JSON": "#ab660d"}


# ================= 双语图案 =================
def test_every_language_pair_shares_one_bilingual_picture(app, panel, tmp_path):
    manifest = _deliver(tmp_path, ["translation.docx", "bilingual.docx"])

    def picture(source: str, target: str, language: str) -> QImage:
        i18n.set_language(language)
        direction = (Qt.LayoutDirection.RightToLeft if i18n.is_rtl()
                     else Qt.LayoutDirection.LeftToRight)
        set_layout_direction(app, direction)
        panel.set_book(Book("book-1", "Letters.docx", source, target, 12))
        panel.set_model(delivery_panel.build_model(manifest, resolve=lambda name: tmp_path / name))
        app.processEvents()
        tile = next(tile for tile in panel.grid.tiles if tile.pattern() == "bilingual")
        return tile.grab(tile.page_rect()).toImage()

    first = picture("English", "简体中文", "zh-CN")
    for pair in (("日本語", "العربية", "zh-CN"), ("Français", "Deutsch", "en"),
                 ("English", "简体中文", "ar")):
        assert picture(*pair) == first, pair


def test_the_picture_letters_are_not_interface_text():
    source = (ROOT / "folith/qt/file_tiles.py").read_text(encoding="utf-8")
    assert "tr('文')" not in source and 'tr("文")' not in source


def test_thumbnail_glyphs_stay_identical_across_scales_dpr_and_font_cache_eviction(app):
    """Scaled or high-DPI paints must not leave glyph-cache drift on later 1x tiles."""

    def render(width: int, height: int, *, pattern: str = "bilingual",
               file_format: str = "DOCX", dpr: float = 1.0) -> QImage:
        image = QImage(int(width * dpr), int(height * dpr),
                       QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        file_tiles.paint_thumbnail(painter, QRectF(0, 0, width, height), pattern, file_format)
        painter.end()
        return image

    def evict_font_cache() -> None:
        scratch = QImage(200, 80, QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(scratch)
        base = style.font_for(style.current_theme())
        for size in range(8, 120):
            font = QFont(base)
            font.setPixelSize(size)
            painter.setFont(font)
            painter.drawText(10, 50, "Hello العربية 中文")
        painter.end()

    evict_font_cache()
    baseline = render(78, 98)

    # 2x scaled paint first (mirrors _thumbnail), then 1x paint before and after cache eviction.
    evict_font_cache()
    render(156, 196, pattern="translation")
    after_2x = render(78, 98)
    assert after_2x == baseline

    # 0.5x scaled paint first, then 1x paint.
    evict_font_cache()
    render(39, 49)
    assert render(78, 98) == baseline

    # High-DPI (2x DPR) paint first, then 1x DPR paint.
    evict_font_cache()
    render(78, 98, dpr=2.0)
    assert render(78, 98, dpr=1.0) == baseline


# ================= 丢失与损坏 =================
def test_missing_and_damaged_files_show_on_the_picture(app, panel, tmp_path):
    names = ["translation.docx", "translation.epub", "terms.xlsx"]
    manifest = _deliver(tmp_path, names)
    (tmp_path / "terms.xlsx").unlink()
    (tmp_path / "translation.epub").write_bytes(b"changed on disk")
    panel.set_model(delivery_panel.build_model(
        manifest, resolve=lambda name: tmp_path / name, integrity=False))
    good, damaged, missing = panel.grid.tiles
    assert [tile.is_broken() for tile in (good, damaged, missing)] == [False, True, True]
    assert (damaged.caption(), missing.caption()) == ("未通过校验", "文件缺失")
    assert "未通过校验" in damaged.accessibleName() and "文件缺失" in missing.accessibleName()
    # 图上也看得出：中间多了一个叹号，格式色带变灰。
    whole, broken = _thumbnail("translation", "EPUB"), _thumbnail("translation", "EPUB", broken=True)
    danger = theme.qcolor(theme.tokens("light")["library-danger"]).name()
    assert broken.pixelColor(78, 48).name() == danger != whole.pixelColor(78, 48).name()
    assert _band(broken) != _band(whole)
    # 状态行也要说，不能还是绿色的「已交付」。
    panel.set_gate(**{**GATE, "frozen": True, "status": "已交付", "tone": "done"})
    assert panel.status_label.tone() == "attention"
    assert "2 个文件缺失或未通过校验" in panel.status_label.text()
    assert "清零" not in panel.status_label.text()
    # 提示条把两种问题都点名，和状态行的数字对得上。
    notice = panel.notice.text()
    assert "找不到：terms.xlsx" in notice and "未通过校验：translation.epub" in notice
    assert "translation.docx" not in notice
    # 丢失的文件打不开；损坏的还能打开看看。
    assert not missing.open_button.isEnabled() and damaged.open_button.isEnabled()


def test_the_notice_names_damaged_files_on_their_own_too(panel, tmp_path):
    names = ["translation.docx", "translation.epub", "bilingual.docx", "terms.xlsx"]
    manifest = _deliver(tmp_path, names)
    for name in names:
        (tmp_path / name).write_bytes(b"changed on disk")
    panel.set_model(delivery_panel.build_model(
        manifest, resolve=lambda name: tmp_path / name, integrity=False))
    notice = panel.notice.text()
    assert "4 个交付文件未通过校验" in notice and "等 4 个" in notice
    assert "找不到" not in notice


@pytest.mark.parametrize("name", theme.THEME_ORDER)
def test_the_band_label_stays_readable(app, name):
    """色带上的白字在每个主题里都达到 4.5:1。"""
    tokens = theme.tokens(name)
    ink = QColor("white")
    ratios = {key: round(button_style.contrast(theme.qcolor(value), ink), 2)
              for key, value in tokens.items()
              if key.startswith("format-") and key.endswith("-fill")}
    assert len(ratios) == 6
    assert min(ratios.values()) >= 4.5, ratios


# ================= 悬停 =================
def test_hover_moves_nothing(app, panel, tmp_path):
    manifest = _deliver(tmp_path, ["translation.docx", "bilingual.docx", "terms.xlsx"])
    panel.set_model(delivery_panel.build_model(manifest, resolve=lambda name: tmp_path / name))
    app.processEvents()
    tile = panel.grid.tiles[1]

    def places():
        return ([item.geometry() for item in panel.grid.tiles], panel.grid.geometry(),
                panel._column.geometry(), panel.export_button.geometry(),
                panel.technical.header.geometry())

    before = places()
    assert not tile.actions_visible()
    spot = QPointF(tile.rect().center())
    QApplication.sendEvent(tile, QEnterEvent(spot, spot, spot))
    app.processEvents()
    assert tile.actions_visible() and places() == before
    QApplication.sendEvent(tile, QEvent(QEvent.Type.Leave))
    app.processEvents()
    assert not tile.actions_visible() and places() == before


# ================= 键盘 =================
def test_the_grid_works_without_a_mouse(app, panel, tmp_path):
    names = ["translation.docx", "translation.pdf", "translation.epub", "bilingual.docx",
             "bilingual.epub", "terms.xlsx", "terms.tbx"]
    panel.set_model(delivery_panel.build_model(
        _deliver(tmp_path, names), resolve=lambda name: tmp_path / name))
    panel.activateWindow()
    app.processEvents()
    tiles, opened = panel.grid.tiles, []
    panel.openFileRequested.connect(opened.append)

    def stops():
        return [tile for tile in tiles if tile.focusPolicy() == Qt.FocusPolicy.StrongFocus]

    assert panel.grid.columns() == 5 and stops() == [tiles[0]], "整组只占一个 Tab 位"
    tiles[0].setFocus(Qt.FocusReason.TabFocusReason)
    app.processEvents()
    if QApplication.focusWidget() is not tiles[0]:
        pytest.skip("窗口没有拿到键盘焦点")
    assert tiles[0].actions_visible(), "键盘走到时也要给出操作"
    for key, target in ((Qt.Key.Key_Right, 1), (Qt.Key.Key_Down, 6), (Qt.Key.Key_Up, 1),
                        (Qt.Key.Key_End, 6), (Qt.Key.Key_Home, 0)):
        QTest.keyClick(QApplication.focusWidget(), key)
        assert QApplication.focusWidget() is tiles[target], key
    assert stops() == [tiles[0]]
    QTest.keyClick(tiles[0], Qt.Key.Key_Return)
    assert opened == ["translation.docx"]
    QTest.keyClick(tiles[0], Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is tiles[0].open_button
    assert tiles[0].actions_visible(), "走到「打开」上时它不能自己消失"
    QTest.keyClick(tiles[0].open_button, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is tiles[0].more_button


def test_arrow_keys_follow_the_reading_direction(app, panel, tmp_path):
    set_layout_direction(app, Qt.LayoutDirection.RightToLeft)
    panel.set_model(delivery_panel.build_model(
        _deliver(tmp_path, ["translation.docx", "bilingual.docx"]), resolve=lambda name: tmp_path / name))
    app.processEvents()
    first, second = panel.grid.tiles
    assert first.x() > second.x(), "从右往左排：第一个在最右边"
    moves = []
    first.moveRequested.connect(moves.append)
    QTest.keyClick(first, Qt.Key.Key_Left)
    assert moves == [1]


def test_double_click_opens_the_file(app, panel, tmp_path):
    panel.set_model(delivery_panel.build_model(
        _deliver(tmp_path, ["translation.docx"]), resolve=lambda name: tmp_path / name))
    opened = []
    panel.openFileRequested.connect(opened.append)
    QTest.mouseDClick(panel.grid.tiles[0], Qt.MouseButton.LeftButton)
    QTest.mouseRelease(panel.grid.tiles[0], Qt.MouseButton.LeftButton)   # QTest 双击后左键仍算按着
    assert opened == ["translation.docx"]


def _use_wider_font(monkeypatch, percent: int) -> None:
    """同样字号、更宽的字体：别的系统（或用户换过的系统字体）就是这样。"""
    original = style.font_for

    def wider(name):
        font = QFont(original(name))
        font.setStretch(percent)
        return font

    plain, wide = QFont(original("light")), wider("light")
    assert QFontMetricsF(wide).horizontalAdvance("Dokument") \
        > 1.05 * QFontMetricsF(plain).horizontalAdvance("Dokument")
    monkeypatch.setattr(style, "font_for", wider)


@pytest.mark.parametrize("stretch", [100, 112, 130])
@pytest.mark.parametrize("language", [code for code, _label in i18n.LANGUAGES])
def test_names_and_notes_fit_the_tile_in_every_language(app, monkeypatch, language, stretch):
    i18n.set_language(language)
    if stretch != 100:
        _use_wider_font(monkeypatch, stretch)
    names = [*delivery_model.ASSET_GROUPS, "delivery_manifest.json", "segment_evidence.jsonl",
             "docx_export_report.json", "epub_export_report.json",
             "bilingual_epub_export_report.json"]
    for name in names:
        group = delivery_model.asset_group(name)[0]
        tile = file_tiles.FileTile(delivery_model.FileEntry(
            name=name, group=group, icon="", format=delivery_model.format_label(name), planned=True))
        lines = tile.name_lines()
        assert not any("…" in line for line in lines), (language, name, lines)
        if language != "zh-CN":     # 中文可以在任意两个字之间换行，别的语言只在空格处换
            assert " ".join(lines).split() == tile.title().split(), (language, name, lines)
        font = tile.name_font()
        font.setPixelSize(theme.FONT_SIZES["label"])
        font.setWeight(QFont.Weight.Normal)
        if group != delivery_model.TECHNICAL_KEY:        # 技术附件只在交付后出现，写的是大小
            width = QFontMetricsF(font).horizontalAdvance(tile.caption())
            # 离屏字体比真机窄一点，留出余量。
            assert width <= 0.94 * (tile.width() - 2 * theme.SPACE["xs"]), (language, name, tile.caption())
        tile.deleteLater()


@pytest.mark.parametrize("language", ["zh-CN", "en"])
def test_a_wider_tile_is_only_for_text_that_needs_it(app, language):
    i18n.set_language(language)
    assert file_tiles.tile_width() == file_tiles.FileTile.MIN_WIDTH


def test_wide_text_widens_the_grid_and_keeps_the_heading_aligned(app, monkeypatch, tmp_path):
    """字宽的时候格子变宽、列数减少，标题仍和第一张缩略图对齐，什么都不出格。"""
    i18n.set_language("ru")
    _use_wider_font(monkeypatch, 130)
    assert file_tiles.tile_width() > file_tiles.FileTile.MIN_WIDTH
    panel = delivery_panel.DeliveryWorkspace()
    try:
        panel.resize(1040, 900)
        panel.set_model(delivery_panel.build_model(
            _deliver(tmp_path, ["translation.docx", "bilingual.docx", "terms.xlsx"]),
            resolve=lambda name: tmp_path / name))
        panel.show()
        app.processEvents()
        tiles = panel.grid.tiles
        assert all(panel.grid.rect().contains(tile.geometry()) for tile in tiles)
        assert all(tile.width() == file_tiles.tile_width() for tile in tiles)
        assert not tiles[0].geometry().intersects(tiles[1].geometry())
        assert tiles[0].mapTo(panel, tiles[0].page_rect().topLeft()).x() == \
            panel.title_label.mapTo(panel, panel.title_label.rect().topLeft()).x()
    finally:
        panel.close()
        panel.deleteLater()


def test_arabic_puts_the_title_on_the_right_and_keeps_sizes_readable(app, panel, tmp_path):
    i18n.set_language("ar")
    set_layout_direction(app, Qt.LayoutDirection.RightToLeft)
    panel.set_book(Book("book-1", "The Harbour Letters.docx", "English", "简体中文", 7))
    panel.set_model(delivery_panel.build_model(
        _deliver(tmp_path, ["translation.docx"]), resolve=lambda name: tmp_path / name))
    panel.set_gate(**{**GATE, "frozen": True})
    assert panel.title_label.alignment() & Qt.AlignmentFlag.AlignRight
    size = panel.grid.tiles[0].caption()
    assert size.startswith("\u2066") and size.endswith("\u2069"), "数字和单位要按从左到右排"
    assert size in panel.footer.hint.fullText()


# ================= 排布与名称 =================
def test_the_grid_drops_columns_instead_of_scrolling(app, panel, tmp_path):
    names = ["translation.docx", "translation.pdf", "translation.epub", "bilingual.docx",
             "bilingual.epub", "terms.xlsx"]
    panel.set_model(delivery_panel.build_model(
        _deliver(tmp_path, names), resolve=lambda name: tmp_path / name))
    seen = []
    for width in (1400, 1040, 760, 560):
        panel.resize(width, 900)
        app.processEvents()
        seen.append(panel.grid.columns())
        assert all(panel.grid.rect().contains(tile.geometry()) for tile in panel.grid.tiles), width
    assert seen[0] == 5 and seen == sorted(seen, reverse=True) and seen[-1] < 5, seen
    # 第一张缩略图和标题左对齐。
    tile = panel.grid.tiles[0]
    assert tile.mapTo(panel, tile.page_rect().topLeft()).x() == \
        panel.title_label.mapTo(panel, panel.title_label.rect().topLeft()).x()


def test_two_files_of_one_kind_and_format_can_be_told_apart():
    titles = file_tiles.distinct_titles
    assert titles(["translation.docx", "original_format.docx"]) == ["译文", "译文 · 原格式"]
    assert titles(["terms.xlsx", "auto_terms.xlsx"]) == ["terms.xlsx", "auto_terms.xlsx"]


# ================= 交付前的预告 =================
def test_planned_files_follow_the_saved_choices(app, panel):
    state = {"filename": "Letters.docx", "p2_done": True, "delivery_config": {
        "deliver_plain_docx": True, "deliver_epub": True, "deliver_bilingual_docx": True,
        "deliver_tbx": True, "deliver_tmx": True, "deliver_terms_xlsx": False, "deliver_pdf": False,
        "deliver_original_pdf": True}}
    names = planned_outputs(state)
    assert names == ["translation.docx", "translation.epub", "bilingual.docx", "memory.tmx", "terms.tbx"]
    assert "original_layout.pdf" not in names, "原文不是 PDF，不预告生成不了的文件"
    panel.set_planned(names)
    panel.set_gate(**GATE)
    assert panel.files_label.text() == "将生成 5 个文件"
    assert all(tile.open_button is None for tile in panel.grid.tiles), "还不存在的文件没有操作"
    assert panel.file_rows() == [] and panel.row_for("translation.docx") is None


def test_a_promised_file_that_was_skipped_is_reported(app, panel, tmp_path):
    manifest = _deliver(tmp_path, ["translation.docx"])
    manifest["skipped_assets"] = {"translation.epub": "EPUB 缺少图文来源关联"}
    panel.set_model(delivery_panel.build_model(manifest, resolve=lambda name: tmp_path / name))
    assert "translation.epub" in panel.original_layout_notice.text()
    assert panel.original_layout_notice.isVisibleTo(panel)
    panel.set_model(delivery_panel.build_model(
        _deliver(tmp_path, ["translation.docx"]), resolve=lambda name: tmp_path / name))
    assert not panel.original_layout_notice.isVisibleTo(panel)


def test_each_stage_has_at_most_one_solid_button(app, panel, tmp_path):
    def solid():
        footer = panel.footer
        return [button.text() for button in (footer.risk_button, footer.open_folder_button,
                                             footer.split.main, footer.fix_button, footer.deliver_button)
                if button.isVisibleTo(footer) and button.property("kind") == "primary"]

    panel.set_planned(["translation.docx"])
    panel.set_gate(**GATE)
    assert solid() == ["生成交付 v1"]
    assert "v2" in panel.footer.hint.fullText() and "不再改动" in panel.footer.hint.fullText()
    panel.set_gate(**{**GATE, "can_deliver": False, "show_fix": True, "show_risk": True,
                      "fix_label": "去处理 2 个必须处理的问题"})
    assert solid() == ["去处理 2 个必须处理的问题"]
    assert panel.risk_button.isVisibleTo(panel.footer), "「接受风险」不能因为改版藏起来"
    manifest = _deliver(tmp_path, ["translation.docx"], approve="已完成人工审校")
    panel.set_model(delivery_panel.build_model(manifest, resolve=lambda name: tmp_path / name))
    panel.set_gate(**{**GATE, "frozen": True})
    assert solid() == ["下载全部"]
    assert panel.status_label.text().startswith("已交付 v1") and "已完成人工审校" in panel.status_label.text()
    panel.set_gate(**{**GATE, "frozen": True, "diverged": True, "deliver_label": "生成交付 v2"})
    assert solid() == ["生成交付 v2"]


# ================= 按钮 =================
@pytest.mark.parametrize("name", theme.THEME_ORDER)
def test_primary_label_stays_readable_with_every_accent(app, name):
    for accent in ACCENTS:
        theme.set_accent(accent)
        tokens = theme.tokens(name)
        for state, stops in button_style.primary_stops(tokens).items():
            for stop in stops:
                ratio = button_style.contrast(QColor(stop), theme.qcolor(tokens["text-on-accent"]))
                assert ratio >= 4.5, (name, accent, state, stop, ratio)


def test_a_busy_button_is_neither_ready_nor_disabled(app):
    host = QWidget()
    layout = QVBoxLayout(host)
    looks = {}
    buttons = {}
    for key in ("ready", "disabled", "busy"):
        button = buttons[key] = QPushButton("导入")
        layout.addWidget(button)
        style.set_button(button, "primary")
    buttons["disabled"].setEnabled(False)
    host.show()
    activity = components.ButtonActivity([buttons["busy"]], "正在导入…", host)
    app.processEvents()
    for key, button in buttons.items():
        image = button.grab().toImage()
        looks[key] = image.pixelColor(6, image.height() // 2).name()
    assert looks["busy"] == looks["ready"] != looks["disabled"], looks
    assert not buttons["busy"].isEnabled() and buttons["busy"].text() == "正在导入…"
    activity.close()
    assert buttons["busy"].isEnabled() and not buttons["busy"].property("busy")
    host.close()
    host.deleteLater()


def test_the_focus_ring_follows_the_keyboard_and_changes_no_size(app):
    host = QWidget()
    layout = QVBoxLayout(host)
    first, second = QPushButton("一"), QPushButton("二")
    for button in (first, second):
        layout.addWidget(button)
        style.set_button(button, "secondary")
    host.show()
    host.activateWindow()
    app.processEvents()
    size = first.size()
    first.setFocus(Qt.FocusReason.TabFocusReason)
    app.processEvents()
    if QApplication.focusWidget() is not first:
        pytest.skip("窗口没有拿到键盘焦点")
    assert first.findChildren(button_style.FocusRing) and first.size() == size
    second.setFocus(Qt.FocusReason.TabFocusReason)
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert second.findChildren(button_style.FocusRing)
    assert not first.findChildren(button_style.FocusRing)
    host.close()
    host.deleteLater()


# ================= 用词 =================
def test_the_interface_no_longer_says_freeze():
    offenders = []
    for path in sorted((ROOT / "folith/qt").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and getattr(node.func, "attr", "") in {"tr", "tr_n"}
                    and node.args and isinstance(node.args[0], ast.Constant)
                    and "冻结" in str(node.args[0].value)):
                offenders.append(f"{path.name}:{node.lineno} {node.args[0].value}")
    assert not offenders, offenders


def test_core_status_values_are_reworded_only_when_shown(app):
    assert i18n.tr_dynamic("可以冻结交付") == "可以交付"
    assert i18n.tr_dynamic("已冻结交付 v3") == "已交付 v3"
    assert i18n.tr_dynamic("工作版本已偏离冻结交付 v3") == "交付 v3 之后又有修改"
    # 目录里别的「值和键不同」的条目不受影响，照旧显示核心原文。
    coverage = "3 段未送审（只把有风险信号的批次送独立审校）"
    assert i18n.tr_dynamic(coverage) == coverage
    assert i18n.tr_dynamic("我的书：冻结交付说明.docx") == "我的书：冻结交付说明.docx", "文件名不能被改写"
