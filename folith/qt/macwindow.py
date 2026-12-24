"""macOS 原生窗口的几处小调整（Qt 没有对应的 API）。

只用 ``ctypes`` 调 Objective-C 运行时（打包里没有 pyobjc，见 :mod:`folith.qt.motion`）。
任何一步失败都静默放弃：窗口照常可用，只是少了这点行为。
"""
from __future__ import annotations

import ctypes
import ctypes.util
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget


def _objc():
    objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    return objc


def _send(objc, receiver, selector: bytes, restype=ctypes.c_void_p, *args, argtypes=()):
    function = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(
        ("objc_msgSend", objc))
    return function(receiver, objc.sel_registerName(selector), *args)


def ns_window(widget: QWidget):
    """``widget`` 所在顶层窗口的 NSWindow 指针；不是 cocoa 平台或还没有原生窗口时为 None。"""
    if sys.platform != "darwin" or QApplication.platformName() != "cocoa":
        return None
    try:
        view = int(widget.window().winId())
        objc = _objc()
        window = _send(objc, view, b"window")
        return (objc, window) if window else None
    except Exception:  # noqa: BLE001 - 取不到就不调整
        return None


def hide_when_app_inactive(widget: QWidget) -> bool:
    """应用切到后台时把这个窗口一起藏起来、回到前台再出现（NSPanel 的默认行为）。

    设置窗口用 ``WindowStaysOnTopHint`` 浮在主窗口上面；有了这一条，它只在 Folith
    自己的窗口之上，不会盖住别的应用。
    """
    handle = ns_window(widget)
    if handle is None:
        return False
    objc, window = handle
    try:
        _send(objc, window, b"setHidesOnDeactivate:", None, True, argtypes=(ctypes.c_bool,))
        return bool(_send(objc, window, b"hidesOnDeactivate", ctypes.c_bool))
    except Exception:  # noqa: BLE001
        return False


def window_level(widget: QWidget) -> int | None:
    handle = ns_window(widget)
    if handle is None:
        return None
    objc, window = handle
    return int(_send(objc, window, b"level", ctypes.c_long))


def use_normal_level(widget: QWidget) -> bool:
    """设置窗口平时浮在最前；Sparkle 的更新窗口是普通层级，会被它挡住，所以先放下来。"""
    handle = ns_window(widget)
    if handle is None:
        return False
    objc, window = handle
    _send(objc, window, b"setLevel:", None, 0, argtypes=(ctypes.c_long,))
    return True


def hide_window_title(widget: QWidget) -> bool:
    """标题栏里不画窗口标题。标题本身不变：窗口菜单、调度中心和读屏仍然读得到。"""
    handle = ns_window(widget)
    if handle is None:
        return False
    objc, window = handle
    try:
        _send(objc, window, b"setTitleVisibility:", None, 1,
              argtypes=(ctypes.c_long,))
        return True
    except Exception:  # noqa: BLE001
        return False


def configure_title_bar(window, sync_safe_area) -> None:
    if QApplication.platformName() != "cocoa":
        return
    import warnings

    expanded = getattr(Qt.WindowType, "ExpandedClientAreaHint", None)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        if expanded is None:
            expanded = Qt.WindowType.MaximizeUsingFullscreenGeometryHint
        window.setWindowFlag(expanded, True)
        window.setWindowFlag(Qt.WindowType.NoTitleBarBackgroundHint, True)
    window.setAttribute(Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea, False)
    handle = window.windowHandle()
    if handle is None:
        window.winId()
        handle = window.windowHandle()
    if handle is not None:
        handle.safeAreaMarginsChanged.connect(lambda *_: sync_safe_area())
    sync_safe_area()


#: 红绿灯右边留到内容的距离，和它们之间的间隔差不多宽。
_BUTTONS_END_GAP = 16
#: 系统原来的标题栏高度（NSWindow 指针 → 高度）：离开工作台时放回去。
_BUTTON_HOME: dict[int, float] = {}


class _Rect(ctypes.Structure):
    _fields_ = [(name, ctypes.c_double) for name in ("x", "y", "width", "height")]


class _Point(ctypes.Structure):
    _fields_ = [(name, ctypes.c_double) for name in ("x", "y")]


def align_window_buttons(widget: QWidget, height: int) -> int:
    """红绿灯在高 ``height`` 的一行里垂直居中；返回它们占到的宽度（没有时为 0）。

    只移动系统按钮和装着它们的标题栏容器，不换、不重画。系统在改变窗口大小、换标题、
    切换前后台时会把它们放回原处，所以这些时候要再调一次。``height`` 为 0 表示放回原处。
    全屏时按钮不在窗口里，不动。
    """
    handle = ns_window(widget)
    if handle is None or widget.window().isFullScreen():
        return 0
    objc, window = handle

    def frame(view) -> _Rect:
        return _send(objc, view, b"frame", _Rect)

    try:
        buttons = [_send(objc, window, b"standardWindowButton:", ctypes.c_void_p, kind,
                         argtypes=(ctypes.c_ulong,)) for kind in range(3)]
        if not all(buttons):
            return 0
        container = _send(objc, _send(objc, buttons[0], b"superview"), b"superview")
        outer = _send(objc, container, b"superview") if container else None
        if not outer:
            return 0
        bar, button = frame(container), frame(buttons[0])
        if window not in _BUTTON_HOME:
            if not height:
                return 0
            _BUTTON_HOME[window] = bar.height
        target = float(height) if height else _BUTTON_HOME.pop(window)
        if bar.height != target:
            top = frame(outer).height - target
            _send(objc, container, b"setFrame:", None, _Rect(bar.x, top, bar.width, target),
                  argtypes=(_Rect,))
        y = round((target - button.height) / 2)
        for item in buttons:
            place = frame(item)
            if place.y != y:
                _send(objc, item, b"setFrameOrigin:", None, _Point(place.x, y),
                      argtypes=(_Point,))
        last = frame(buttons[-1])
        return round(last.x + last.width) + _BUTTONS_END_GAP
    except Exception:  # noqa: BLE001 - 摆不动就留在系统原来的位置
        return 0
