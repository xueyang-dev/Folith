"""Shared feedback surfaces. Floating messages stay legible over either workspace."""
from . import theme

# name, ink and soft fill for persistent in-page messages and confirmations
TONES = {
    "info": ("info", "accent", "accent-soft"),
    "warn": ("alert", "warning", "warning-soft"),
    "danger": ("alert-circle", "danger", "danger-soft"),
    "ok": ("check-circle", "success", "success-soft"),
}


STRIPS = {"info": "noticeStrip", "warn": "warnStrip",
          "danger": "dangerStrip", "ok": "successStrip"}


def rules(t: dict) -> str:
    f, r, sp = theme.FONT_SIZES, theme.RADIUS, theme.SPACE
    dark = theme.tokens("dark")
    strips = []
    for tone, name in STRIPS.items():
        _, _, fill = TONES[tone]
        # The small symbol carries the tone. Reserve a tinted surface for errors.
        surface = t[fill] if tone == "danger" else t["bg-surface"]
        strips.append(f"""
QFrame#{name} {{ background: {surface}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px; }}
QFrame#{name} QLabel {{ background: transparent; color: {t['text-primary']}; }}
""")
    return "".join(strips) + f"""
QToolTip {{
    background: {dark['bg-surface-raised']}; color: {dark['text-primary']};
    border: 1px solid {dark['border-strong']}; border-radius: {r['sm']}px;
    font-size: {f['label']}px; font-weight: 400; padding: 2px 5px;
}}
QFrame#noticeToast {{
    background: {dark['bg-surface-raised']}; border: 1px solid {dark['border-strong']};
    border-radius: {r['md']}px;
}}
QFrame#noticeToast QLabel {{
    background: transparent; color: {dark['text-primary']};
    font-size: {f['body']}px; font-weight: 400;
}}
QFrame#noticeToast QPushButton {{
    background: transparent; border: 1px solid transparent;
    color: {dark['accent']}; padding: 0 {sp['sm']}px;
    min-height: 26px; border-radius: {r['sm']}px; font-size: {f['body']}px; font-weight: 500;
}}
QFrame#noticeToast QToolButton#iconButton {{
    background: transparent; border: 1px solid transparent; padding: 0;
    min-width: 26px; min-height: 26px; border-radius: {r['sm']}px;
}}
QFrame#noticeToast QToolButton#iconButton:hover, QFrame#noticeToast QPushButton:hover {{ background: {dark['bg-hover']}; }}
QFrame#noticeToast QToolButton#iconButton:focus, QFrame#noticeToast QPushButton:focus {{ border-color: {dark['accent']}; }}
QFrame#noticeBanner, QFrame#usageCapBanner, QFrame#approvalBanner {{
    background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
}}
QFrame#noticeBanner[error="true"] {{ background: {t['danger-soft']}; }}
QFrame#noticeBanner QLabel, QFrame#approvalBanner QLabel, QFrame#usageCapBanner QLabel {{
    background: transparent; color: {t['text-primary']}; font-weight: 400;
}}
QLineEdit[invalid="true"], QLineEdit[invalid="true"]:focus {{
    border: 1px solid {t['danger']}; background: {t['danger-soft']};
}}
QLabel#fieldError {{ color: {t['danger']}; font-weight: 400; font-size: {f['label']}px; }}
QDialog#promptDialog QPushButton[large="true"], QDialog#connectionEditor QPushButton[large="true"] {{
    min-width: 68px; padding: {sp['xs']}px {sp['lg'] + 2}px;
}}
QDialog#promptDialog QPushButton[kind="danger"] {{ font-weight: 600; }}
QDialog#promptDialog QPushButton[kind="plain"] {{ padding: {sp['xxs']}px {sp['xs']}px; }}
"""
