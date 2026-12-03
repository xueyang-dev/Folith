#!/usr/bin/env python3
"""语料检索（#149）截图：中英 × 亮暗四张，合成数据、离屏渲染。

    venv/bin/python scripts/concordance_screenshots.py [--out docs/evidence/0.8.6-149]

不打开真实任务、不读用户数据：工作台直接吃一份内存里的合成状态，检索走同一
个引擎（同步模式），只在结束时 grab 一次。语言与主题都通过应用自己的入口设置，
所以截图就是用户会看到的那一版（含 7 语文案与夜间配色）。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

from PySide6.QtWidgets import QApplication  # noqa: E402

import core  # noqa: E402
from folith.qt import adapter, i18n, style as style_module  # noqa: E402
from folith.qt.views import WorkbenchView  # noqa: E402

#: 合成语料：同一本书里「量子纠错」出现过两次，TM 里也有两种来源的旧译。
PARAGRAPHS = [
    ("Quantum error correction keeps a computation alive when a qubit flips.",
     "量子纠错让计算在量子比特翻转时仍然存活。", True),
    ("Surface codes trade many physical qubits for one logical qubit.",
     "表面码用许多物理量子比特换一个逻辑量子比特。", True),
    ("Topological quantum computing relies on anyons.",
     "拓扑量子计算依赖任意子。", False),
    ("Classical algorithms cannot simulate quantum systems efficiently.",
     "经典算法无法高效模拟量子系统。", True),
    ("Error correction budgets dominate the hardware roadmap.",
     "纠错预算主导了硬件路线图。", False),
    ("A decoder must decide which errors to correct in real time.",
     "解码器必须实时决定纠正哪些错误。", True),
]

TM_ROWS = [
    ("Quantum error correction", "量子纠错", "2026-11-20T10:00:00", "tmx_import"),
    ("Quantum error correction codes", "量子纠错码", "2026-11-24T14:30:00", "reviewed"),
]


def _state() -> dict:
    state = core.new_job_state("量子力学教程.docx")
    state.update({
        "job_id": "concordance-shot-0001",
        "task_name": "量子力学教程",
        "target_lang": "简体中文",
        "project_id": "proj-concordance-shot",
        "p1_done": True,
        "p2_done": True,
        "pairs": [
            {"source": source, "target": target, "reviewed": reviewed,
             "review_status": "reviewed" if reviewed else "not_reviewed",
             "target_provenance": "generated", "from_tm": False,
             "updated_at": f"2026-11-2{index}T09:0{index}:00"}
            for index, (source, target, reviewed) in enumerate(PARAGRAPHS)
        ],
        "paras": [source for source, _target, _reviewed in PARAGRAPHS],
    })
    return state


def _tm() -> dict:
    tm: dict = {}
    for source, target, stamp, origin in TM_ROWS:
        key = core.tm_put(tm, source, target, "简体中文", origin=origin)
        tm[key]["updated_at"] = stamp
    return tm


def capture(out: Path, lang: str, theme: str) -> Path:
    app = QApplication.instance() or QApplication([])
    i18n.set_language(lang)
    style_module.set_current_theme(theme)
    style_module.apply_theme(app, theme)

    state = _state()
    workbench = WorkbenchView()
    rows = adapter.segment_rows(state["job_id"], state=state)
    workbench.load(state["job_id"], adapter.EngineConfig(target_lang="简体中文"),
                   state, rows, [])
    # 英文文案更长（版面的最小宽度 1623），窗口太窄顶部步骤条会省略成「Prep…」。
    workbench.resize(1440 if lang == "zh-CN" else 1623, 900)
    # 离屏窗口也要 show() 一次：不显示的话 Qt 不会真正跑布局，分割条停留在
    # 初始尺寸，截出来的左栏就永远是默认宽度。
    workbench.show()
    app.processEvents()
    # 截图里把左栏拉宽一点：检索结果卡片有原文/译文两行和来源徽标，默认 400 太窄
    # 会截断；同时收起浮在表格上的就地编辑框（它只在真正编辑时才该出现）。
    workbench.set_concordance_open(True)
    app.processEvents()
    # 截图只讲「左栏检索 + 右表格」：收起检查器，表格才有整幅宽度、长句不省略。
    workbench.right_panel.setVisible(False)
    workbench.translation_split.setSizes([470, workbench.width() - 470, 0])
    app.processEvents()
    panel = workbench.concordance_panel
    panel.set_context(state=state, project_id=state.get("project_id"), tm=_tm())
    panel.set_query("量子纠错", direction="target")
    panel.search(sync=True)
    app.processEvents()

    suffix = "" if theme == "light" else "-dark"
    lang_suffix = "" if lang == "zh-CN" else f".{lang}"
    # 浮在表格上的就地编辑框只在真正编辑时出现；打开面板会重新选中当前段，
    # 所以收起动作要放在最后。同时把当前行的选中状态也撤掉——表格行高与单元格
    # 的绘制会为「正在编辑的那一行」让位，截图里留着它反而会让原文列空白。
    from PySide6.QtCore import QModelIndex
    workbench.inline_editor.hide_all()
    workbench.segment_list.clearSelection()
    workbench.segment_list.setCurrentIndex(QModelIndex())
    app.processEvents()
    path = out / f"concordance{lang_suffix}{suffix}.png"
    workbench.grab().save(str(path))
    workbench.deleteLater()
    return path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/evidence/0.8.6-149")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for lang in ("zh-CN", "en"):
        for theme in ("light", "dark"):
            print(capture(out, lang, theme))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
