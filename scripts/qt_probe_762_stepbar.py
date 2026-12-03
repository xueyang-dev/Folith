"""B-134 / #762 审计截图：用**真实 WorkbenchView**（含步骤条 / 进度卡 / 底栏）。

CX-85 指出旧脚本自己拼卡片、没有底栏，证明不了三处联动，且暗色图卡片对比度低
（设了主题 token 却没应用全局 Qt 样式）。这里改为：

* 构造真实 ``WorkbenchView``，用 ``load()`` 喂一份「已译 100%、正在检查第 111 批
  译文」的合成状态与运行视图——步骤条、进度卡、底栏都由同一个投影刷新；
* ``style.apply_theme(app, theme)`` 应用**全局** Qt 样式，暗色才有正确对比度；
* 按语言设置窗口方向（阿语 RTL），截**整窗**（含底栏）。

矩阵：中 / 英 / 阿（RTL）× 日 / 夜 × 980 / 1280 / 1440 逻辑 px。

    venv/bin/python scripts/qt_probe_762_stepbar.py --out docs/ui-audit/762

临时数据目录 + 合成任务，不碰真实数据目录与真实密钥。
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="probe762-"))
os.environ["FOLITH_OUTPUT_DIR"] = str(_TMP / "data")
os.environ["FOLITH_DESKTOP_DATA_DIR"] = str(_TMP / "data")
os.environ["FOLITH_DESKTOP_LOG_DIR"] = str(_TMP / "logs")
(_TMP / "data").mkdir(parents=True, exist_ok=True)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import adapter, i18n, style as style_module, views  # noqa: E402

#: 「已译 100%、正在检查第 111 批译文」——#762 里三处口径冲突的那一幕。
_STATE = {"job_id": "fixture762", "filename": "sample.docx", "p1_done": True,
          "p2_done": True,
          "pairs": [{"source": "A synthetic sentence for the audit.",
                     "target": "合成译文。"}] * 40}
_QA_RUNTIME = {
    "status": "running", "operation_id": "translation_qa",
    "stage_progress": {"completed": 111, "total": 111, "unit": "批次"},
    "runtime": {"stage": "translation", "operation_id": "translation_qa",
                "last_event": "正在检查第 111 批译文"},
}


def _render(app, lang: str, theme: str, width: int, out: Path) -> Path:
    i18n.set_language(lang)
    style_module.apply_theme(app, theme)
    bench = views.WorkbenchView()
    bench.resize(width, 760)
    bench.setLayoutDirection(
        Qt.LayoutDirection.RightToLeft if lang == "ar" else Qt.LayoutDirection.LeftToRight)
    rows = adapter.segment_rows("fixture762", _STATE)
    bench.load("fixture762", adapter.EngineConfig(), dict(_STATE), rows, [],
               prepared={"runtime": _QA_RUNTIME})
    bench.show()
    app.processEvents()
    app.processEvents()
    suffix = "dark" if theme == "dark" else "light"
    name = f"workbench_{lang}_{suffix}_{width}.png"
    bench.grab().save(str(out / name))
    bench.close()
    bench.deleteLater()
    app.processEvents()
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
