"""按钮的唯一样子：五种 × 三种尺寸 × 六种状态（由 :func:`folith.qt.style.build_qss` 接入）。

页面只用 :func:`folith.qt.style.set_button` 说「这是哪一种」，不自己写按钮样式：

* ``primary``：实心强调色，一屏最多一个；
* ``secondary``（默认，不设 kind 也是它）：浅灰底，常带图标；
* ``quiet``：没有底，次要文字色，悬停才浮出底色——一行里并排几个低频操作；
* ``plain``：没有底，强调色文字；
* ``danger``：浅灰底 + 危险色文字。

六种状态：普通、悬停、按下、键盘焦点（:class:`FocusRing`）、停用、忙（``busy`` 属性，
由 :class:`folith.qt.components.ButtonActivity` 设置）。

⚠️ QSS 里属性选择器与伪类同权重，平手时取后出现的那条，所以每一种的
``:hover`` / ``:pressed`` / ``:disabled`` 都要显式写，并且停用、忙放在最后。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QWidget

from . import theme as theme_module

KINDS = ("primary", "secondary", "quiet", "plain", "danger")
#: 主按钮上的白字至少要有的对比度（WCAG AA 小字）。
_MIN_CONTRAST = 4.5


# ---------------------------------------------------------------------------
# 主按钮的上下渐变：从强调色算出来，换强调色时不用另配一套
# ---------------------------------------------------------------------------
def _luminance(colour: QColor) -> float:
    def channel(value: float) -> float:
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    return (0.2126 * channel(colour.redF()) + 0.7152 * channel(colour.greenF())
            + 0.0722 * channel(colour.blueF()))


def contrast(first: QColor, second: QColor) -> float:
    """两个不透明颜色的 WCAG 对比度。"""
    low, high = sorted((_luminance(first), _luminance(second)))
    return (high + 0.05) / (low + 0.05)


def mix(first: QColor, second: QColor, amount: float) -> QColor:
    """``first`` 里掺进 ``amount`` 份 ``second``。"""
    keep = 1.0 - amount
    return QColor.fromRgbF(first.redF() * keep + second.redF() * amount,
                           first.greenF() * keep + second.greenF() * amount,
                           first.blueF() * keep + second.blueF() * amount)


def _solid_readable(colour: QColor, ink: QColor) -> QColor:
    """保证实心按钮底色与文字满足 WCAG AA 对比度（>= 4.5）。"""
    if contrast(colour, ink) >= _MIN_CONTRAST:
        return QColor(colour)
    black = QColor(Qt.GlobalColor.black)
    amount = 0.02
    while amount <= 0.5:
        candidate = mix(colour, black, amount)
        if contrast(candidate, ink) >= _MIN_CONTRAST:
            return candidate
        amount += 0.02
    return QColor(colour)


def _lifted(fill: QColor, ink: QColor, amount: float) -> QColor:
    """把 ``fill`` 提亮；提到白字读不清之前就停。"""
    white = QColor(Qt.GlobalColor.white)
    while amount > 0.005:
        colour = mix(fill, white, amount)
        if contrast(colour, ink) >= _MIN_CONTRAST:
            return colour
        amount -= 0.01
    return QColor(fill)


def primary_stops(t: dict) -> dict[str, tuple[str, str]]:
    """主按钮三种纯色状态（保留二元组接口供对比度测试复用）。"""
    fill = _solid_readable(theme_module.qcolor(t["accent-fill"]),
                           theme_module.qcolor(t["text-on-accent"]))
    ink = theme_module.qcolor(t["text-on-accent"])
    black = QColor(Qt.GlobalColor.black)
    hover_candidate = theme_module.qcolor(t["accent-hover"])
    if contrast(hover_candidate, ink) >= _MIN_CONTRAST and hover_candidate.name() != fill.name():
        hover = hover_candidate
    else:
        hover = mix(fill, black, 0.09)
    pressed = mix(fill, black, 0.18)
    return {
        "rest": (fill.name(), fill.name()),
        "hover": (hover.name(), hover.name()),
        "pressed": (pressed.name(), pressed.name()),
    }


# ---------------------------------------------------------------------------
# QSS
# ---------------------------------------------------------------------------
def rules(t: dict, *, control_box) -> str:
    r, f, sp = theme_module.RADIUS, theme_module.FONT_SIZES, theme_module.SPACE
    stops = primary_stops(t)
    btn_radius = r["md"] - 2  # 8px: restrained, proportional to 32-36px buttons
    small_radius = r["sm"]    # 6px: matches 26px compact buttons
    danger_pressed = mix(theme_module.qcolor(t["danger-soft"]),
                         theme_module.qcolor(t["danger"]), 0.18).name()

    def fill(state: str) -> str:
        return stops[state][0]

    return f"""
QPushButton {{
    background: {t['control-fill']};
    color: {t['library-ink']};
    border: 1px solid {t['control-rim']};
    border-radius: {btn_radius}px;
    padding: {sp['xs']}px {sp['lg']}px;
    min-height: {control_box('md', pad_y=sp['xs'])}px;
    font-weight: 500;
}}
QPushButton:hover {{
    background: {t['control-fill-hover']};
    border-color: {t['border-strong']};
}}
QPushButton:pressed {{
    background: {t['control-fill-active']};
    border-color: {t['border-strong']};
}}
QPushButton:focus {{ border-color: {t['accent']}; }}
/* 禁用态**没有填充**：可以点的按钮才有一块"面"，不可点的只剩灰字与一道极淡的轮廓。
   次按钮本身就是浅灰底，停用再用灰底就只剩文字深浅能分辨（F7，2026-11-04 审查）。 */
QPushButton:disabled {{
    background: transparent; color: {t['disabled-ink']};
    border-color: {t['border-faint']};
}}
QPushButton[kind="primary"] {{
    background: {fill('rest')}; color: {t['text-on-accent']};
    border: 1px solid {fill('rest')}; font-weight: 600;
}}
QPushButton[kind="primary"]:hover {{
    background: {fill('hover')}; border-color: {fill('hover')};
}}
QPushButton[kind="primary"]:pressed {{
    background: {fill('pressed')}; border-color: {fill('pressed')};
}}
QPushButton[kind="primary"]:focus {{ border-color: {t['accent']}; }}
QPushButton[kind="primary"]:disabled {{
    background: transparent; color: {t['disabled-ink']}; border-color: {t['border-faint']};
}}
QPushButton[kind="quiet"] {{
    background: transparent; border-color: transparent; color: {t['library-ink-2']};
    padding: {sp['xs']}px {sp['md']}px; font-weight: 500;
}}
QPushButton[kind="quiet"]:hover {{
    background: {t['library-hover']}; border-color: transparent; color: {t['library-ink']};
}}
QPushButton[kind="quiet"]:pressed {{
    background: {t['control-fill-active']}; border-color: transparent; color: {t['library-ink']};
}}
QPushButton[kind="quiet"]:checked {{
    background: {t['library-field']}; border-color: transparent; color: {t['library-ink']};
}}
QPushButton[kind="quiet"]:focus {{ border-color: {t['accent']}; }}
QPushButton[kind="quiet"]:disabled {{
    background: transparent; border-color: transparent; color: {t['disabled-ink']};
}}
QPushButton[kind="plain"] {{
    background: transparent; border-color: transparent; color: {t['accent']};
    padding: {sp['xs']}px {sp['sm']}px; font-weight: 500;
}}
QPushButton[kind="plain"]:hover {{ background: {t['bg-hover']}; border-color: transparent; color: {t['accent-hover']}; }}
QPushButton[kind="plain"]:pressed {{ background: {t['bg-selected']}; border-color: transparent; }}
QPushButton[kind="plain"]:focus {{ border-color: {t['accent']}; }}
QPushButton[kind="plain"]:checked {{ color: {t['text-muted']}; }}
QPushButton[kind="plain"]:disabled {{ background: transparent; border-color: transparent; color: {t['disabled-ink']}; }}
QToolButton[kind="plain"] {{
  background: transparent; border: 1px solid transparent; border-radius: {small_radius}px;
  color: {t['accent']}; font-weight: 500; padding: 0 {sp['sm']}px;
}}
QToolButton[kind="plain"]:hover {{ background: {t['bg-hover']}; color: {t['accent-hover']}; }}
QToolButton[kind="plain"]:pressed, QToolButton[kind="plain"]:open {{ background: {t['bg-selected']}; }}
QToolButton[kind="plain"]:disabled {{ color: {t['disabled-ink']}; }}
QToolButton[kind="plain"]::menu-indicator {{ image: none; width: 0; }}
QPushButton[kind="danger"] {{
    background: {t['danger-soft']}; color: {t['library-danger']};
    border: 1px solid {t['danger-soft']}; font-weight: 500;
}}
QPushButton[kind="danger"]:hover {{ background: {t['danger-soft']}; border-color: {t['danger']}; }}
QPushButton[kind="danger"]:pressed {{ background: {danger_pressed}; border-color: {t['danger']}; }}
QPushButton[kind="danger"]:focus {{ border-color: {t['danger']}; }}
QPushButton[kind="danger"]:disabled {{
    background: transparent; color: {t['disabled-ink']}; border-color: {t['border-faint']};
}}
/* 忙：按钮点不了，但它不是"不能用"——底色留着，转圈画在按钮里。 */
QPushButton[busy="true"]:disabled {{
    background: {t['control-fill']}; color: {t['library-ink-2']}; border-color: {t['control-rim']};
}}
QPushButton[kind="primary"][busy="true"]:disabled {{
    background: {fill('rest')}; color: {t['text-on-accent']}; border-color: {fill('rest')};
}}
QPushButton[small="true"] {{
    border-radius: {small_radius}px;
    padding: {sp['xxs']}px {sp['sm'] + 2}px;
    min-height: {control_box('sm', pad_y=sp['xxs'])}px;
    font-size: {f['label']}px;
}}
QPushButton[small="true"]::menu-indicator {{ image: none; width: 0px; }}
QPushButton[large="true"] {{
    padding: {sp['xs']}px {sp['lg'] + 2}px;
    min-height: {control_box('lg', pad_y=sp['xs'])}px;
}}
/* 分体按钮：左边做事，右边的箭头打开菜单；两半拼成一个形状（split_button.SplitButton）。 */
QPushButton[split="main"] {{ border-top-right-radius: 0; border-bottom-right-radius: 0; }}
QPushButton[split="menu"] {{
    border-top-left-radius: 0; border-bottom-left-radius: 0;
    padding-left: {sp['sm']}px; padding-right: {sp['sm']}px;
}}
QPushButton[split="main"][mirrored="true"] {{
    border-radius: {btn_radius}px; border-top-left-radius: 0; border-bottom-left-radius: 0;
}}
QPushButton[split="menu"][mirrored="true"] {{
    border-radius: {btn_radius}px; border-top-right-radius: 0; border-bottom-right-radius: 0;
}}
QPushButton[split="menu"]::menu-indicator {{ image: none; width: 0px; }}
"""


def set_icon(button, name: str, size: int = 16) -> None:
    """给按钮放图标：颜色跟着按钮的种类走，和文字之间多留一点空。

    Qt 样式表改不了图标与文字的间距（固定 4px），所以让图标的画框比图形宽几像素。
    """
    from . import icons

    kind = button.property("kind")
    token = {"primary": "text-on-accent", "plain": "accent", "danger": "library-danger"}.get(
        kind, "library-ink-2")
    button.setIcon(icons.icon(name, size, token))
    button.setIconSize(QSize(size + (4 if button.text() else 0), size))


# ---------------------------------------------------------------------------
# 键盘焦点环
# ---------------------------------------------------------------------------
class FocusRing(QWidget):
    """按钮得到键盘焦点时，在按钮里面画的一圈。

    Qt 样式表只有 1px 边框可换色，加粗边框会让按钮变大、整排跟着动。这里用按钮的一个
    不接鼠标的子控件来画：不占布局、不会被父容器裁掉，按钮移动或滚动时跟着走。
    """

    WIDTH = 2.0

    def __init__(self, button: QAbstractButton) -> None:
        super().__init__(button)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setGeometry(button.rect())
        button.installEventFilter(self)
        self.show()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if event.type() == QEvent.Type.Resize and watched is self.parent():
            self.setGeometry(watched.rect())
        return False

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        from . import style as style_module

        t = theme_module.tokens(style_module.current_theme())
        primary = self.parent().property("kind") == "primary" and self.parent().isEnabled()
        small = self.parent().property("small") == "true"
        base_radius = theme_module.RADIUS["sm"] if small else theme_module.RADIUS["md"] - 2
        # 实心按钮上强调色看不见，换成按钮文字的颜色，再往里收一点。
        inset = self.WIDTH / 2 + (2.0 if primary else 0.0)
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        radius = max(2.0, min(base_radius, self.height() / 2) - inset)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(theme_module.qcolor(t["text-on-accent" if primary else "accent"]),
                            1.5 if primary else self.WIDTH))
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()


class _FocusWatcher(QObject):
    """整个应用一个：焦点换到哪个按钮，环就画在哪个按钮上。"""

    def __init__(self, app) -> None:
        super().__init__(app)
        self._ring: FocusRing | None = None
        app.focusChanged.connect(self._moved)

    def _moved(self, _old, new) -> None:
        from shiboken6 import isValid

        ring, self._ring = self._ring, None
        if ring is not None and isValid(ring):
            ring.hide()
            ring.deleteLater()
        # 用鼠标点出来的焦点不画环：手已经在按钮上了。
        if (isinstance(new, QAbstractButton) and new.property("kind") in KINDS
                and QGuiApplication.mouseButtons() == Qt.MouseButton.NoButton):
            self._ring = FocusRing(new)


def install_focus_ring(app) -> None:
    """每个应用只装一次（``style.apply_theme`` 每次换主题都会调用）。"""
    if getattr(app, "_folith_focus_watcher", None) is None:
        app._folith_focus_watcher = _FocusWatcher(app)  # noqa: SLF001 - 让它和应用同寿命
