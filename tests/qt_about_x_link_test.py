"""#519: the About page exposes the project's X account."""
import os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
from PySide6.QtWidgets import QApplication  # noqa: E402
from folith.qt import settings_pages, support  # noqa: E402


def test_about_has_x_link():
    QApplication.instance() or QApplication([])
    page = settings_pages.AboutPage(None)
    assert support.X_URL == "https://x.com/xueyang2216"
    assert "xueyang2216" in page.x_link.toolTip()


def test_clicking_x_link_opens_the_reviewed_url(monkeypatch):
    """The About link is a real user click, not a model-generated citation."""
    from PySide6.QtWidgets import QApplication
    from folith.qt import settings_pages

    QApplication.instance() or QApplication([])
    opened = []
    monkeypatch.setattr(settings_pages, "_open_url", lambda url: opened.append(url))
    page = settings_pages.AboutPage(None)
    page.x_link.click()
    assert opened == [support.X_URL]


# --- #783: About page redesign ------------------------------------------------

def _qt_app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_the_five_brand_tiles_open_their_own_urls(monkeypatch):
    """Each tile must open its own URL, and the issue tile keeps the template."""
    _qt_app()
    from folith.qt import settings_pages, support

    opened = []
    monkeypatch.setattr(settings_pages, "_open_url", lambda url: opened.append(url) or True)
    page = settings_pages.AboutPage(None)
    for tile in (page.website_link, page.project_link, page.x_link,
                 page.email_link, page.issue_link):
        tile.click()
    assert opened[0] == support.WEBSITE_URL
    assert opened[1] == support.PROJECT_URL
    assert opened[2] == support.X_URL
    assert opened[3].startswith("mailto:")
    assert opened[4].startswith(support.ISSUES_URL)
    # the author and the license footer links
    opened.clear()
    page.author_link.linkActivated.emit("")
    page.license_link.linkActivated.emit("")
    assert opened[0] == support.AUTHOR_URL
    assert opened[1] == support.LICENSE_URL
    page.close()


def test_copy_version_writes_the_expected_line_and_restores_feedback():
    _qt_app()
    from folith.qt import settings_pages

    page = settings_pages.AboutPage(None)
    page._copy_version()
    clip = QApplication.clipboard().text()
    assert clip.startswith("Folith ")
    assert f"({page._view['build'] or '—'})" in clip or "(" in clip
    # the icon flips to a check, then comes back on its own
    assert "copy" not in page.copy_version_button.toolTip().lower()
    page._restore_copy()
    assert page.copy_version_button.toolTip() == "复制版本信息"
    page.close()


def test_the_update_drawer_is_zero_height_when_idle_and_opens_on_a_new_version():
    _qt_app()
    from folith.qt import settings_pages

    page = settings_pages.AboutPage(None)
    page._render_update()
    assert page.update_drawer.isHidden(), "an idle page must not reserve drawer space"
    assert page.update_badge.isHidden()

    class FakeUpdater:
        state = "newer"
        message = "新版本可用"
        detail = ""
        url = "https://example.invalid/dl"
        latest = "99.0.0"          # 永远比当前版本新：升版本号时不用跟着改
        notes = "notes"
        received = 0
        total = 0
        manifest = None
        restartRequested = None

        def check(self):
            return None

        def download(self):
            return None

        def cancel(self):
            return None

    page.updater = FakeUpdater()
    page._render_update()
    assert not page.update_drawer.isHidden()
    assert not page.update_badge.isHidden()
    assert "99.0.0" in page.update_badge.text()
    page.close()


def test_every_about_control_has_an_accessible_name_and_an_icon():
    _qt_app()
    from folith.qt import settings_pages

    page = settings_pages.AboutPage(None)
    for tile in (page.website_link, page.project_link, page.x_link,
                 page.email_link, page.issue_link):
        assert tile.accessibleName().strip(), tile.text()
        assert not tile.icon().isNull(), tile.text()
    assert page.copy_version_button.accessibleName().strip()
    assert not page.copy_version_button.icon().isNull()
    assert page.license_link.accessibleName().strip()
    page.close()
