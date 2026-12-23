"""「交付」页的补生成：翻译完成后补出当初没选的文件（例如电子书）。

用户翻译完一本书时没选电子书，后来又需要：不应该重新翻译。补生成只打开这个
文件的交付开关，再走同一道交付门禁冻结一个新版本；旧版本不变。
"""
from __future__ import annotations

import io
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402


def _make_docx(texts: list[str]) -> bytes:
    from docx import Document

    buf = io.BytesIO()
    doc = Document()
    for text in texts:
        doc.add_paragraph(text)
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    from folith.qt import adapter

    return {"core": core, "adapter": adapter, "tmp": tmp_path}


def _finished(env, *, translated: bool = True) -> tuple[str, object]:
    adapter, core = env["adapter"], env["core"]
    source = env["tmp"] / "book.docx"
    source.write_bytes(_make_docx(["第一段。", "第二段。"]))
    config = adapter.EngineConfig(target_lang="English", deliver_epub=False)
    job_id = adapter.import_documents([source], config)[0].job_id
    state = core.load_job_state(job_id) or {}
    state["paras"] = ["第一段。", "第二段。"]
    state["pairs"] = [
        {"source": "第一段。", "target": "First paragraph.", "reviewed": True,
         "segment_uid": "s0"},
        {"source": "第二段。", "target": "Second paragraph.", "reviewed": True,
         "segment_uid": "s1"},
    ]
    state["p1_done"] = True
    state["p2_done"] = translated
    core.save_job_state(job_id, state)
    return job_id, config


def _asset_names(core, job_id: str, version: int) -> set[str]:
    manifest = next(item for item in core.list_delivery_snapshots(job_id)
                    if item.get("snapshot_version") == version)
    return {item["name"] for item in manifest.get("assets") or []}


def test_offers_only_files_that_can_be_added_without_retranslating(env):
    adapter = env["adapter"]
    job_id, config = _finished(env)
    adapter.deliver(job_id, config)
    keys = {item["key"] for item in adapter.supplementable_outputs(job_id)}
    assert "deliver_epub" in keys
    # 原排版 PDF 只适用于 PDF 原文；标注版跟随任务开关；研究产物需要整次运行。
    assert "deliver_original_pdf" not in keys
    assert "enable_annotate" not in keys
    assert "enable_report" not in keys
    # 已经交付的文件不再列出。
    assert "deliver_bilingual_docx" not in keys


def test_adding_the_ebook_freezes_a_new_version_and_keeps_the_old_one(env):
    adapter, core = env["adapter"], env["core"]
    job_id, config = _finished(env)
    first = adapter.deliver(job_id, config)
    assert "translation.epub" not in _asset_names(core, job_id, first["version"])

    result = adapter.add_delivery_outputs(job_id, ["deliver_epub"], config)

    assert result["version"] == first["version"] + 1
    names = _asset_names(core, job_id, result["version"])
    assert "translation.epub" in names
    assert _asset_names(core, job_id, first["version"]) <= names
    assert "translation.epub" not in _asset_names(core, job_id, first["version"])
    assert adapter.delivery_preview(job_id, config)["snapshot"]["current"]
    assert "deliver_epub" not in {
        item["key"] for item in adapter.supplementable_outputs(job_id)}


def test_refused_before_the_translation_is_finished(env):
    adapter = env["adapter"]
    from folith.application import commands

    job_id, config = _finished(env, translated=False)
    assert adapter.supplementable_outputs(job_id) == []
    with pytest.raises(commands.CommandRejected):
        commands.enable_delivery_outputs(job_id, ["deliver_epub"])
    with pytest.raises(adapter.AdapterError):
        adapter.add_delivery_outputs(job_id, ["deliver_epub"], config)


def test_research_items_cannot_be_added_afterwards(env):
    from folith.application import commands

    job_id, _config = _finished(env)
    with pytest.raises(commands.CommandRejected):
        commands.enable_delivery_outputs(job_id, ["enable_report"])


def test_a_failed_delivery_puts_the_choice_back(env, monkeypatch):
    adapter, core = env["adapter"], env["core"]
    job_id, config = _finished(env)
    adapter.deliver(job_id, config)
    before = dict(core.load_job_state(job_id)["delivery_config"])

    def refuse(*_args, **_kwargs):
        raise adapter.AdapterError("门禁拒绝")

    from folith.application import workspace as _workspace
    monkeypatch.setattr(_workspace, "deliver", refuse)
    with pytest.raises(adapter.AdapterError):
        adapter.add_delivery_outputs(job_id, ["deliver_epub"], config)
    assert core.load_job_state(job_id)["delivery_config"] == before
    assert adapter.delivery_preview(job_id, config)["snapshot"]["current"]


def test_delivery_page_sends_chip_selection_through_the_supplement_flow(env):
    app = QApplication.instance() or QApplication([])
    from folith.qt import delivery_panel, views
    from folith.qt.delivery_selector import DeliverySelector

    adapter, core = env["adapter"], env["core"]
    job, config = _finished(env)
    first = adapter.deliver(job, config)
    state = core.load_job_state(job)
    view = adapter.delivery_supplement_view(job, state)
    bench = views.WorkbenchView()
    emitted: list[list[str]] = []
    bench.supplementRequested.connect(emitted.append)
    pane = bench.delivery
    # 还没有交付时不给这个入口：要什么格式在「准备」页选。
    pane.set_supplements(job, view)
    assert pane.supplement_header.isHidden()
    manifest = core.list_delivery_snapshots(job)[-1]
    pane.set_model(delivery_panel.build_model(manifest))
    pane.set_supplements(job, view)
    pane.supplement_header.click()

    assert isinstance(pane.delivery_selector, DeliverySelector)
    assert type(pane.delivery_selector) is type(bench.setup_panel.delivery_selector)
    assert not pane.supplement_header.isHidden()
    assert not pane.supplement_body.isHidden()
    selector = pane.delivery_selector
    already_delivered = selector.buttons["deliver_bilingual_docx"]
    assert already_delivered.isChecked() and not already_delivered.isEnabled()
    delivered_cell = selector.cells[("bilingual", "DOCX")]
    assert delivered_cell.check is not None and not delivered_cell.check.isEnabled()
    assert delivered_cell.check.accessibleDescription()
    # #759: the offer is a matrix, so pick the extra outputs directly.
    selector.buttons["deliver_tmx"].click()
    selector.buttons["deliver_pdf"].click()
    assert selector.buttons["deliver_tmx"].isChecked()
    assert selector.buttons["deliver_pdf"].isChecked()
    selector.buttons["deliver_epub"].click()
    assert "EPUB ×1" in selector.summary_row.detail.text()
    pane.set_supplements(job, view)
    assert selector.buttons["deliver_epub"].isChecked()
    assert pane.supplement_button.isEnabled()
    pane.supplement_button.click()

    assert len(emitted) == 1
    assert {"deliver_epub", "deliver_tmx", "deliver_pdf"} <= set(emitted[0])
    assert "deliver_bilingual_docx" not in emitted[0]
    result = adapter.add_delivery_outputs(job, emitted[0], config)
    assert result["version"] == first["version"] + 1
    new_files = _asset_names(core, job, result["version"])
    assert _asset_names(core, job, first["version"]) <= new_files
    assert {"translation.epub", "translation.pdf", "memory.tmx"} <= new_files
    pane.set_supplements(job, adapter.delivery_supplement_view(job, core.load_job_state(job)))
    assert not pane.supplement_button.isEnabled()

    pane.set_supplements("other-task", None)
    assert pane.supplement_header.isHidden()
    pane.set_supplements(job, view)
    assert pane.supplement_body.isHidden()
    assert not selector.buttons["deliver_epub"].isChecked()
    bench.deleteLater()
    app.processEvents()


def test_pause_button_stays_while_the_task_waits_on_the_model():
    """暂停按钮不能随着 running ⇄ waiting_external 来回切换而一闪一闪。"""
    app = QApplication.instance() or QApplication([])
    from folith.qt import views

    bench = views.WorkbenchView()
    for status in ("running", "waiting_external", "running"):
        bench._last_runtime = {"status": status, "available_actions": ["cancel"]}
        bench._render_runtime()
        assert not bench.pause_button.isHidden(), status
        assert bench.pause_button.isEnabled()
    bench._last_runtime = {"status": "pausing", "available_actions": ["cancel"]}
    bench._render_runtime()
    assert not bench.pause_button.isHidden()
    assert not bench.pause_button.isEnabled()
    assert bench.pause_button.text() == "正在暂停…"
    bench._last_runtime = {"status": "paused", "available_actions": ["resume", "cancel"]}
    bench._render_runtime()
    assert bench.pause_button.isHidden()
    bench.deleteLater()
    app.processEvents()


def test_progress_bar_is_busy_when_the_step_has_no_count():
    """读取原文、识别画像、等模型回应这些步骤没有可数的进度：显示忙碌条，不显示停在 0 的空条。"""
    app = QApplication.instance() or QApplication([])
    from folith.qt import views

    bench = views.WorkbenchView()
    bench._task_started = lambda: True
    bench._last_runtime = {"status": "running", "available_actions": ["cancel"]}
    bench._render_runtime()
    assert not bench.progress.isHidden()
    assert (bench.progress.minimum(), bench.progress.maximum()) == (0, 0)
    bench._last_runtime = {"status": "running", "available_actions": ["cancel"],
                           "stage_progress": {"completed": 3, "total": 10}}
    bench._render_runtime()
    assert (bench.progress.maximum(), bench.progress.value()) == (10, 3)
    bench.deleteLater()
    app.processEvents()


def test_accepting_remaining_risk_delivers_and_records_the_note(env):
    """仍有必须处理的问题：普通交付被拒，写下说明并接受风险后才能交付。"""
    adapter, core = env["adapter"], env["core"]
    job_id, config = _finished(env)
    state = core.load_job_state(job_id)
    state["findings"] = [{"segment_index": 0, "severity": "blocking", "type": "check",
                          "reason": "需要人工确认"}]
    core.save_job_state(job_id, state)

    preview = adapter.delivery_preview(job_id, config)
    assert preview["can_deliver"] is False
    assert preview["can_accept_risk"] is True
    assert preview["blocking_count"] == 1
    with pytest.raises(adapter.AdapterError):
        adapter.deliver(job_id, config)
    with pytest.raises(adapter.AdapterError):
        adapter.deliver(job_id, config, accept_risk=True)   # 没写说明

    result = adapter.deliver(job_id, config, note="客户确认可以交付", accept_risk=True)
    approval = result["manifest"].get("approval") or {}
    assert approval.get("note") == "客户确认可以交付"
    assert adapter.delivery_preview(job_id, config)["snapshot"]["current"]


def test_delivery_note_is_recorded_on_a_normal_delivery(env):
    adapter = env["adapter"]
    job_id, config = _finished(env)
    result = adapter.deliver(job_id, config, note="已完成人工审校")
    assert (result["manifest"].get("approval") or {}).get("note") == "已完成人工审校"
