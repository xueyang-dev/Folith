"""Gate 4 guards for pause recovery, binary exports, and concurrent editing."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
import json
import os
import re
import subprocess
import sys
from threading import Barrier, Event
import time
from types import SimpleNamespace
import zipfile

import pytest
from docx import Document
from lxml import etree

import core
from folith import assets, epub
from folith.qt import adapter
from folith.storage import job_repository as repo
from folith.storage import json_codec, state_journal as journal
from folith.store_lock import StoreLockTimeout


JOB = "gate-4"
JOB_SOURCE = ("CAT sleeps.", "CAT wakes.")
ORIGINAL = ("旧译在睡觉。", "旧译醒来了。")
EDIT = "这是人工保留的译文。"


@pytest.fixture
def job_output(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    yield tmp_path
    repo.invalidate_cache(JOB)
    journal.reset_dir_cache()


def _seed(**fields):
    state = core.new_job_state("gate-4.docx")
    state.update(
        p1_done=True, p2_done=True, report_enabled=False,
        target_lang="简体中文", paras=list(JOB_SOURCE),
        pairs=[{"source": source, "target": target, "reviewed": True}
               for source, target in zip(JOB_SOURCE, ORIGINAL, strict=True)],
        **fields,
    )
    core.save_job_state(JOB, state)
    return state


def _journal_target(state, index, target):
    pair = {**state["pairs"][index], "target": target}
    record = core.build_batch_journal_record(
        state, core.journal_baseline(state), {}, batch=1, offset=index,
        segment_ids=[index], pairs=[pair],
    )
    journal.append_mutation(JOB, {**record, "seq": 1})


def _disk_snapshot():
    return json_codec.loads(repo.get_job_state_path(JOB).read_bytes())


def test_l5_paused_checkpoint_survives_process_restart(job_output):
    state = _seed()
    _journal_target(state, 1, "已写入日志的译文。")
    worker_code = """
import os
import sys
import time
import core

job_id = sys.argv[1]
with core._job_lock.acquire(core.job_dir(job_id) / ".worker.lock", blocking=False):
    core.update_runtime_state(job_id, status="running", phase="translation",
                              worker={"owner_pid": os.getpid(), "worker_id": "pause-test"})
    while not core.load_runtime_state(job_id)["pause_requested"]:
        time.sleep(0.02)
    core._runtime_pause_checkpoint(job_id)
"""
    worker = subprocess.Popen(
        [sys.executable, "-c", worker_code, JOB],
        env={**os.environ, "FOLITH_OUTPUT_DIR": str(job_output)},
    )
    runtime_path = core.runtime_state_path(JOB)
    try:
        deadline = time.monotonic() + 20
        for status in ("running", "paused"):
            while core.load_runtime_state(JOB)["status"] != status:
                assert worker.poll() is None, f"worker exited before {status}"
                assert time.monotonic() < deadline, f"worker did not reach {status}"
                time.sleep(0.02)
            if status == "running":
                assert core.request_job_pause(JOB)
        assert adapter.runtime_view(JOB)["status"] == "paused"
        assert adapter.job_is_alive(JOB)
    finally:
        if worker.poll() is None:
            worker.kill()
        worker.wait(timeout=10)

    snapshot, log, runtime = [
        path.read_bytes() for path in
        (repo.get_job_state_path(JOB), journal.journal_path(JOB), runtime_path)
    ]
    saved = json.loads(runtime)
    assert saved["status"] == "paused" and saved["pause_requested"] is True
    assert saved["worker"]["owner_pid"] == worker.pid
    assert _disk_snapshot()["pairs"][1]["target"] == ORIGINAL[1]
    assert json.loads(log)["seq"] == 1

    repo.invalidate_cache(JOB)
    journal.reset_dir_cache()
    reopened = adapter.load_state(JOB)
    assert reopened["pairs"][1]["target"] == "已写入日志的译文。"
    assert journal.cursor(reopened) == 1
    assert not adapter.job_is_alive(JOB)
    assert not adapter.job_is_active(JOB)
    assert not core._worker_lock_held(JOB)
    assert core.load_runtime_state(JOB)["status"] == "paused"
    assert core.read_runtime_view(JOB)["status"] == "paused"
    view = adapter.runtime_view(JOB, reopened)
    assert view["status"] == "paused"
    assert "resume" in view["available_actions"]
    assert "continue" not in view["available_actions"]
    assert core.continue_job(JOB) is False
    assert repo.get_job_state_path(JOB).read_bytes() == snapshot
    assert journal.journal_path(JOB).read_bytes() == log
    assert runtime_path.read_bytes() == runtime


DCTERMS = "{http://purl.org/dc/terms/}"
OPF = "{http://www.idpf.org/2007/opf}"
DC = "{http://purl.org/dc/elements/1.1/}"
NCX = "{http://www.daisy.org/z3986/2005/ncx/}"
UUID = re.compile(
    r"(?:urn:uuid:)?[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE,
)


def _normalized_xml_archive(payload, normalize):
    """Compare every member, retaining non-XML bytes and all content whitespace."""
    with zipfile.ZipFile(BytesIO(payload)) as archive:
        names = archive.namelist()
        assert len(set(names)) == len(names), "duplicate archive entry"
        result = {}
        for name in names:
            data = archive.read(name)
            if name.endswith((".xml", ".rels", ".xhtml", ".opf", ".ncx", ".svg")):
                root = etree.fromstring(data)
                normalize(name, root)
                data = etree.tostring(root, method="c14n", with_comments=True).decode("utf-8")
            result[name] = data
        return result


def _normalize_docx_part(name, root):
    if name == "docProps/core.xml":
        for tag in ("created", "modified"):
            for node in root.findall(DCTERMS + tag):
                node.text = "[timestamp]"


def _normalize_epub_part(name, root):
    if name.endswith(".opf"):
        for node in root.findall(f"{OPF}metadata/{OPF}meta[@property='dcterms:modified']"):
            node.text = "[timestamp]"
        for node in root.findall(f"{OPF}metadata/{DC}identifier"):
            if UUID.fullmatch(node.text or ""):
                node.text = "[uuid]"
    elif name.endswith(".ncx"):
        for node in root.findall(f"{NCX}head/{NCX}meta[@name='dtb:uid']"):
            if UUID.fullmatch(node.get("content", "")):
                node.set("content", "[uuid]")


def _pdf_pages(payload):
    import fitz

    with fitz.open(stream=payload, filetype="pdf") as pdf:
        return tuple(page.get_text() for page in pdf)


@pytest.mark.parametrize(("setting", "filename", "body_part"), [
    ("deliver_plain_docx", "translation.docx", "word/document.xml"),
    ("deliver_bilingual_docx", "bilingual.docx", "word/document.xml"),
    ("deliver_epub", "translation.epub", "EPUB/chapter-0001.xhtml"),
    ("deliver_pdf", "translation.pdf", None),
])
def test_e6_rebuilt_binary_delivery_has_equivalent_content(
        job_output, monkeypatch, setting, filename, body_part):
    if filename.endswith(".pdf"):
        pytest.importorskip("fitz")

    source = Document()
    for paragraph in JOB_SOURCE:
        source.add_paragraph(paragraph)
    buffer = BytesIO()
    source.save(buffer)
    core.save_source(JOB, buffer.getvalue())
    _seed(delivery_config={key: key == setting for key in core.DELIVERY_CONFIG_DEFAULTS})

    def rebuild(year):
        class DeliveryClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(year, 1, 1, tzinfo=tz)

        # Move the clocks only. The production writers rebuild every byte.
        with monkeypatch.context() as clock:
            clock.setattr(epub, "datetime", DeliveryClock)
            clock.setattr(assets, "_now_iso", DeliveryClock.now().isoformat)
            clock.setattr(zipfile, "time", SimpleNamespace(
                time=time.time, localtime=lambda _seconds=None: DeliveryClock.now().timetuple(),
            ))
            bundle = core.build_delivery_assets(JOB)
        assert json.loads(bundle["delivery_manifest.json"])["created_at"].startswith(str(year))
        return bundle[filename]

    first, second = rebuild(2026), rebuild(2030)
    if body_part:
        for year, payload in ((2026, first), (2030, second)):
            with zipfile.ZipFile(BytesIO(payload)) as archive:
                assert archive.getinfo(body_part).date_time[0] == year
                if setting == "deliver_epub":
                    opf = archive.read("EPUB/content.opf")
                    assert f"{year}-01-01T00:00:00Z".encode() in opf
        normalize = _normalize_epub_part if setting == "deliver_epub" else _normalize_docx_part
        before = _normalized_xml_archive(first, normalize)
        assert ORIGINAL[0] in before[body_part]
        assert before == _normalized_xml_archive(second, normalize)
        core.save_translation_edit(JOB, 0, EDIT)
        changed = _normalized_xml_archive(rebuild(2030), normalize)
        assert EDIT in changed[body_part]
    else:
        before = _pdf_pages(first)
        assert any(ORIGINAL[0] in text for text in before)
        assert before == _pdf_pages(second)
        core.save_translation_edit(JOB, 0, EDIT)
        changed = _pdf_pages(rebuild(2030))
        assert any(EDIT in text for text in changed)
    assert before != changed


@pytest.mark.parametrize("order", ["human-first", "batch-first", "simultaneous"])
def test_concurrent_human_edit_and_term_replacement_serialize(job_output, order):
    term = core.normalize_glossary([
        {"source": "CAT", "target": "猫", "preferred": "猫", "status": "locked"},
    ])[0]
    state = _seed(glossary=[term])
    _journal_target(state, 1, "日志中的另一段。")
    preview = core.preview_terminology_replacement(core.load_job_state(JOB), term["id"], "旧译")
    assert [change["index"] for change in preview["changes"]] == [0]

    def edit():
        core.save_translation_edit(JOB, 0, EDIT)

    def replace():
        try:
            return core.apply_terminology_replacement(JOB, preview)
        except ValueError as exc:
            assert "已变化" in str(exc)
            return 0

    holding, contended = Event(), Event()
    simultaneous = Barrier(2, timeout=10)

    def lock_and_write(write):
        with core.job_state_mutation_lock(JOB):
            holding.set()
            assert contended.wait(10)
            return write()

    def contend_and_write(write):
        assert holding.wait(10)
        try:
            with pytest.raises(StoreLockTimeout):
                with core.job_state_mutation_lock(JOB, timeout=0):
                    pytest.fail("another writer acquired the held state lock")
        finally:
            contended.set()
        return write()

    def race(write):
        simultaneous.wait()
        return write()

    with ThreadPoolExecutor(max_workers=2) as writers:
        if order == "simultaneous":
            human = writers.submit(race, edit)
            batch = writers.submit(race, replace)
        else:
            human_first = order == "human-first"
            first, second = (edit, replace) if human_first else (replace, edit)
            initial = writers.submit(lock_and_write, first)
            concurrent = writers.submit(contend_and_write, second)
            human, batch = (initial, concurrent) if human_first else (concurrent, initial)
        human.result(timeout=15)
        replaced = batch.result(timeout=15)

    assert replaced in {"human-first": (0,), "batch-first": (1,), "simultaneous": (0, 1)}[order]
    persisted = _disk_snapshot()
    assert [pair["target"] for pair in persisted["pairs"]] == [EDIT, "日志中的另一段。"]
    assert persisted["pairs"][0]["human_edited"] is True
    assert len(persisted.get("terminology_replacement_history", [])) == replaced
    assert persisted["snapshot_revision"] == state["snapshot_revision"] + 1 + replaced
    assert journal.cursor(persisted) == 1
    assert not journal.journal_path(JOB).exists(), "the applied record must be compacted"
    repo.invalidate_cache(JOB)
    assert [pair["target"] for pair in core.load_job_state(JOB)["pairs"]] == [
        EDIT, "日志中的另一段。",
    ]
