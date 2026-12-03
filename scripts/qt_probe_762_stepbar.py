"""B-134 / #762 步骤条与运行进度卡的审计截图（离屏、确定性）。

只渲染两样东西，正好是 #762 说的两处：

* 步骤条（``StageBar``，内含 ``StepButton``）——验证窄窗下高亮胶囊贴合文字；
* 运行进度卡（``RunStatusGroup``）——它的标题与百分比来自 ``stage.stage_headline``，
  与步骤条、底栏同源。

矩阵：中 / 英 / 阿（RTL）× 日 / 夜间 × 980 / 1280 / 1440 逻辑 px。

    venv/bin/python scripts/qt_probe_762_stepbar.py --out docs/ui-audit/762

不碰真实数据目录、不读真实密钥：这里是纯控件渲染，没有任务数据。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QVBoxLayout,  # noqa: E402
                               QWidget, QFrame)

from folith.qt import i18n, stage as stage_model, style as style_module  # noqa: E402
from folith.qt.stagebar import StageBar  # noqa: E402
from folith.qt.status_widgets import RunStatusGroup  # noqa: E402

#: 模拟「已译 100%、正在检查第 111 批译文」——#762 里三处口径冲突的那一幕。
QA_STATE = {"p2_done": True, "pairs": [{"target": "t"}] * 200}
QA_RUNTIME = {"status": "running", "operation_id": "translation_qa",
              "stage_progress": {"completed": 111, "total": 111, "unit": "批次"},
              "last_event": "正在检查第 111 批译文"}


def _stage_view() -> dict:
    return stage_model.stage_view(
        started=True, runtime=QA_RUNTIME, state=QA_STATE,
        review={"readiness": {"required": True, "ready": False, "status": "current"},
                "progress": {"failed": 0, "stale": 0, "missing": 0, "blocking": 0,
                             "skipped": 0}},
        delivery={"can_deliver": False})


def _build(width: int) -> QWidget:
    from folith.qt import theme as theme_module

    frame = QFrame()
    frame.setObjectName("toolbar")
    bg = theme_module.tokens(style_module.current_theme()).get("bg-canvas") \
        or theme_module.tokens(style_module.current_theme()).get("bg-surface")
    frame.setStyleSheet(f"QFrame#toolbar {{ background: {bg}; }}")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(8, 8, 8, 8)
    layout.setSpacing(10)

    top = QHBoxLayout()
    bar = StageBar()
    bar.set_stages(_stage_view())
    # 模拟用户此刻停在「翻译」页——这正是 #762 里高亮该跟阶段走到「审校」的场景。
    bar.set_active_page("translate")
    top.addStretch(1)
    top.addWidget(bar)
    top.addStretch(1)
    layout.addLayout(top)

    headline = _stage_view()["headline"]
    card = RunStatusGroup()
    card.setMinimumWidth(240)
    card.setMaximumWidth(360)
    total = QA_RUNTIME["stage_progress"]["total"]
    done = QA_RUNTIME["stage_progress"]["completed"]
    card.track.setRange(0, total)
    card.track.setValue(done)
    card.set_state(tone="running",
                   line=f"{headline['label_key']} · {headline['percent']}%")
    layout.addWidget(card, 0, Qt.AlignmentFlag.AlignLeft)

    frame.resize(width, 120)
    return frame, bar, card


def _render(app, lang: str, theme: str, width: int, out: Path) -> Path:
    i18n.set_language(lang)
    style_module.set_current_theme(theme)
    frame, _bar, _card = _build(width)
    # 阿语：整窗从右到左（共享视图按语言镜像，不分系统）。
    frame.setLayoutDirection(
        Qt.LayoutDirection.RightToLeft if lang == "ar" else Qt.LayoutDirection.LeftToRight)
    frame.show()
    app.processEvents()
    name = f"stepbar_{lang}_{'dark' if theme == 'dark' else 'light'}_{width}.png"
    frame.grab().save(str(out / name))
    frame.close()
    return out / name


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/ui-audit/762")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    made = []
    for lang in ("zh-CN", "en", "ar"):
        for theme in ("light", "dark"):
            for width in (980, 1280, 1440):
                made.append(_render(app, lang, theme, width, out))
    for path in made:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
