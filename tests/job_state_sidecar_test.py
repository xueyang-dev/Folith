"""Source layout must stay recoverable through migration, compaction and backup."""
import json
import zipfile
from copy import deepcopy

import pytest

import core
from epub_export_test import validate_package, visual_pdf_state
from folith import job_lock, snapshots
from folith.epub import build_translation_epub
from folith.storage import cold_state, job_repository, state_journal


JOB = "1a2b3c4d5e6f7788"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "live")
    job_repository.invalidate_cache()
    yield
    job_repository.invalidate_cache()


def legacy_job(state):
    path = job_repository.get_job_state_path(JOB)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = job_repository.encode_state_bytes(state)
    path.write_bytes(data)
    return path, data


def references(path):
    raw = json.loads(path.read_bytes())
    ref = cold_state.reference(raw)
    assert raw[cold_state.VERSION_KEY] == 2
    sidecar = path.with_name(cold_state.filename(ref))
    assert cold_state.describe(sidecar.read_bytes()) == ref
    return sidecar, raw


def test_idle_open_preserves_the_exact_original_and_replays_journal(monkeypatch):
    source, original = visual_pdf_state()
    path, old_bytes = legacy_job(original)
    pair = dict(original["pairs"][0], target="已提交的译文")
    state_journal.append_mutation(JOB, {
        "schema": state_journal.JOURNAL_SCHEMA_VERSION, "seq": 1,
        "mutation": state_journal.MUTATION_TRANSLATION_BATCH, "offset": 0, "pairs": [pair],
    })
    journal = state_journal.journal_path(JOB)
    journal_before = journal.read_bytes()
    assert core.load_job_state(JOB)["pairs"][0] == pair
    assert path.read_bytes() == old_bytes  # background/plain reads never migrate

    def forbidden(*_args):
        pytest.fail("opening and hot projections must not parse source layout")

    with monkeypatch.context() as patch:
        patch.setattr(cold_state, "read_bytes", forbidden)
        job_repository.migrate_source_layout(JOB)
        hot = job_repository.load_job_state_cached(JOB, include_layout=False)
        assert hot["pairs"][0] == pair and hot["journal_cursor"] == 1
        assert "document_ir" not in hot["extraction_report"]
        assert job_repository.load_job_state_view(JOB, keys=("filename",)) == {"filename": "scan.pdf"}
        with pytest.raises(cold_state.ColdStateError, match="不能保存"):
            core.save_job_state(JOB, hot)
    assert path.with_name(cold_state.PREVIOUS_STATE).read_bytes() == old_bytes
    assert path.with_name(cold_state.PREVIOUS_JOURNAL).read_bytes() == journal_before
    assert journal.read_bytes() == journal_before
    sidecar, _ = references(path)
    loaded = core.load_job_state(JOB)
    assert loaded["extraction_report"] == original["extraction_report"]
    assert loaded["segment_source_spans"] == original["segment_source_spans"]
    assert "state_cold" not in loaded
    encoded, report = build_translation_epub(loaded, source)
    validate_package(encoded)
    assert report["image_count"] == 1
    core.save_job_state(JOB, loaded)
    assert not journal.exists()
    assert core.load_job_state(JOB)["pairs"][0] == pair
    assert references(path)[0] == sidecar  # unchanged layout doesn't get re-encoded
    assert path.with_name(cold_state.PREVIOUS_STATE).read_bytes() == old_bytes


def test_active_legacy_job_defers_open_migration_until_owner_releases():
    _, original = visual_pdf_state()
    path, legacy = legacy_job(original)
    lock = job_lock.acquire(path.with_name(".worker.lock"))
    try:
        job_repository.migrate_source_layout(JOB)
        assert path.read_bytes() == legacy
        assert not path.with_name(cold_state.PREVIOUS_STATE).exists()
    finally:
        lock.close()
    job_repository.migrate_source_layout(JOB)
    references(path)


@pytest.mark.parametrize("fail_target", ["cold", "snapshot"])
def test_failed_migration_leaves_the_legacy_snapshot_readable(monkeypatch, fail_target):
    _, original = visual_pdf_state()
    path, legacy = legacy_job(original)
    replace = cold_state.replace_file

    def interrupted(source, destination):
        if ((fail_target == "cold" and cold_state.is_sidecar(destination.name))
                or (fail_target == "snapshot" and destination == path)):
            raise OSError("simulated interruption before rename")
        return replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(cold_state, "replace_file", interrupted)
        with pytest.raises(OSError, match="simulated interruption"):
            job_repository.migrate_source_layout(JOB)
    assert path.read_bytes() == legacy
    assert core.load_job_state(JOB)["extraction_report"] == original["extraction_report"]
    original["pairs"][0]["target"] = "上次迁移失败后保存的译文"
    latest = job_repository.encode_state_bytes(original)
    path.write_bytes(latest)
    job_repository.migrate_source_layout(JOB)
    assert path.with_name(cold_state.PREVIOUS_STATE).read_bytes() == latest
    references(path)


def test_changed_layout_write_failure_leaves_the_committed_reference(monkeypatch):
    _, original = visual_pdf_state()
    core.save_job_state(JOB, original)
    path = job_repository.get_job_state_path(JOB)
    sidecar, _ = references(path)
    previous = path.read_bytes()
    state = core.load_job_state(JOB)
    state["extraction_report"]["document_ir"]["modified"] = True
    replace = job_repository.replace_file

    def interrupted(source, destination):
        if destination == path:
            raise OSError("commit interrupted")
        return replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(job_repository, "replace_file", interrupted)
        with pytest.raises(OSError, match="commit interrupted"):
            core.save_job_state(JOB, state)
    assert path.read_bytes() == previous
    assert references(path)[0] == sidecar
    assert core.load_job_state(JOB)["extraction_report"] == original["extraction_report"]
    core.save_job_state(JOB, state)
    assert references(path)[0] != sidecar
    assert core.load_job_state(JOB)["extraction_report"]["document_ir"]["modified"] is True


@pytest.mark.parametrize("damage", ["missing", "same_size"])
def test_damaged_layout_is_reported_without_overwriting_files(damage):
    _, original = visual_pdf_state()
    path, legacy = legacy_job(original)
    job_repository.migrate_source_layout(JOB)
    sidecar, _ = references(path)
    snapshot = path.read_bytes()
    if damage == "missing":
        sidecar.unlink()
        with pytest.raises(cold_state.ColdStateError, match="边车缺失或校验失败"):
            job_repository.load_job_state_cached(JOB, include_layout=False)
    else:
        sidecar.write_bytes(sidecar.read_bytes().replace(b"scan.pdf", b"bad!.pdf"))
    with pytest.raises(cold_state.ColdStateError, match="边车缺失或校验失败"):
        core.load_job_state(JOB)
    with pytest.raises(cold_state.ColdStateError, match="边车缺失或校验失败"):
        job_repository.save_job_state_atomic(JOB, deepcopy(original))
    assert path.read_bytes() == snapshot
    assert path.with_name(cold_state.PREVIOUS_STATE).read_bytes() == legacy


def test_damaged_sidecar_marks_only_that_job_unreadable_in_library():
    from folith.application import read_models

    _, original = visual_pdf_state()
    healthy = "healthy-sibling-01"
    core.save_job_state(healthy, core.new_job_state("healthy.docx"))
    core.save_job_state(JOB, deepcopy(original))
    job_dir = core.job_dir(JOB)
    (job_dir / "summary.json").unlink(missing_ok=True)
    for sidecar in job_dir.glob("state-cold-*.json"):
        sidecar.unlink()
    job_repository.invalidate_cache()

    rows = {row.job_id: row for row in read_models.list_jobs()}
    assert healthy in rows and rows[healthy].status != read_models.UNREADABLE_STATUS
    assert JOB in rows and rows[JOB].status == read_models.UNREADABLE_STATUS
    assert read_models.get_job(JOB).status == read_models.UNREADABLE_STATUS
    assert [s["job_id"] for s in job_repository.list_job_summaries()] == [healthy]
    assert job_repository.read_runtime_view(JOB)["status"] == "idle"
    with pytest.raises(cold_state.ColdStateError, match="边车缺失或校验失败"):
        core.load_job_state(JOB)


def test_a_directory_sync_failure_keeps_the_applied_journal(monkeypatch):
    _, original = visual_pdf_state()
    core.save_job_state(JOB, original)
    pair = dict(original["pairs"][0], target="仍可恢复的译文")
    state_journal.append_mutation(JOB, {
        "schema": state_journal.JOURNAL_SCHEMA_VERSION, "seq": 1,
        "mutation": state_journal.MUTATION_TRANSLATION_BATCH, "offset": 0, "pairs": [pair],
    })
    state = core.load_job_state(JOB)
    with monkeypatch.context() as patch:
        patch.setattr(cold_state, "sync_after_commit", lambda _directory: False)
        core.save_job_state(JOB, state)
    assert state_journal.journal_path(JOB).exists()
    assert core.load_job_state(JOB)["pairs"][0] == pair
    core.save_job_state(JOB, state)
    assert not state_journal.journal_path(JOB).exists()


def test_clearing_layout_does_not_overwrite_the_pristine_upgrade_copy():
    _, original = visual_pdf_state()
    path, legacy = legacy_job(original)
    job_repository.migrate_source_layout(JOB)
    state = core.load_job_state(JOB)
    state.pop("extraction_report")
    state.pop("segment_source_spans")
    state.pop("segment_source_marks")
    core.save_job_state(JOB, state)
    manifest = json.loads(path.read_bytes())
    assert manifest[cold_state.VERSION_KEY] == 2 and cold_state.reference(manifest) is None

    state = core.load_job_state(JOB)
    state["extraction_report"] = original["extraction_report"]
    core.save_job_state(JOB, state)
    assert path.with_name(cold_state.PREVIOUS_STATE).read_bytes() == legacy
    references(path)


def test_a_projection_distinguishes_retired_layout_from_corruption():
    _, original = visual_pdf_state()
    core.save_job_state(JOB, original)
    path = job_repository.get_job_state_path(JOB)
    old_path, _ = references(path)
    view = job_repository.load_job_state_cached(JOB, include_layout=False)
    for i in range(2):
        state = core.load_job_state(JOB)
        state["extraction_report"]["document_ir"]["edit"] = i
        core.save_job_state(JOB, state)
    assert not old_path.exists()
    with pytest.raises(cold_state.ColdStateError, match="布局已更新"):
        job_repository.materialize_layout(JOB, view)
    assert core.load_job_state(JOB)["extraction_report"]["document_ir"]["edit"] == 1


def test_frozen_delivery_identity_survives_migration():
    from folith.engine.delivery_state import delivery_snapshot_status

    _, original = visual_pdf_state()
    original["delivery_status"] = "final"
    path, _ = legacy_job(original)
    before = core.load_job_state(JOB)
    snapshots.create_snapshot(path.parent, JOB, before, {"translation.txt": b"frozen"}, {}, None)
    assert delivery_snapshot_status(JOB, before)["current"]
    job_repository.migrate_source_layout(JOB)
    hot = job_repository.load_job_state_cached(JOB, include_layout=False)
    assert delivery_snapshot_status(JOB, hot)["current"]
    assert snapshots.state_identity(core.load_job_state(JOB)) == snapshots.state_identity(before)


def test_backup_restores_both_formats_and_rehashes_redacted_sidecar(tmp_path, monkeypatch):
    from folith.qt import support

    _, original = visual_pdf_state()
    secret = "synthetic-fixture-secret-012345"
    original["extraction_report"]["document_ir"]["audit_fixture"] = secret
    original["translator_config"] = {"base_url": f"https://example.invalid/v1?api_key={secret}"}
    path, legacy = legacy_job(original)
    monkeypatch.setattr(support, "_known_export_secrets", lambda: [secret])
    before_pairs = core.load_job_state(JOB)["pairs"]
    old_zip = support.export_all_data(tmp_path / "old.zip")
    job_repository.migrate_source_layout(JOB)
    sidecar, _ = references(path)
    new_zip = support.export_all_data(tmp_path / "new.zip")

    for name, report in (("old", old_zip), ("new", new_zip)):
        restored = tmp_path / name
        with zipfile.ZipFile(report["path"]) as archive:
            assert all(secret.encode() not in archive.read(member)
                       for member in archive.namelist())
            archive.extractall(restored)
        monkeypatch.setattr(core, "OUTPUT_DIR", restored / "Folith-data")
        job_repository.invalidate_cache()
        copy = core.load_job_state(JOB)
        assert copy["pairs"] == before_pairs
        assert copy["extraction_report"]["document_ir"]["audit_fixture"] != secret
        if name == "new":
            restored_path = job_repository.get_job_state_path(JOB)
            assert references(restored_path)[0].name != sidecar.name
            assert restored_path.with_name(cold_state.PREVIOUS_STATE).exists()
    assert path.with_name(cold_state.PREVIOUS_STATE).read_bytes() == legacy
    assert secret.encode() in sidecar.read_bytes()
