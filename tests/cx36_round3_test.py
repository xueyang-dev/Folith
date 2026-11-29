"""CX-36: #645 round three — runtime identity untouched, export-only redaction.

The previous round (``fb424d9b``) changed the *runtime* OCR endpoint identity,
which broke credential lookup: a saved connection whose URL carries its own
credential stopped resolving (``unavailable_reason()`` reported the credential as
belonging to another connection and settings showed it unconfigured).  CX-36's
principle is the one implemented here: **redact the exported copy, never the
live identity**.  The OCR identity is back to the full ``provider|base_url``;
only the backup copy strips it.

Two further round-three items:

* a frozen 0.8.3 delivery snapshot is shipped byte-for-byte (its sibling
  ``snapshot_manifest.json`` records the digests), so restoring a backup still
  lets the frozen delivery export validate — the README discloses the residual
  URL instead of rewriting the asset;
* a persisted ``request_id=…`` also lives in ``knowledge_events[].reason`` and in
  ``category="progress"`` event copies, which the earlier fix missed.
"""
import json
import shutil
import zipfile

import pytest

import core
from folith import model_roles
from folith.engine import ocr_config as ocr_engine
from folith.qt import support as qt_support


CREDENTIAL_OCR_URL = "https://ouser:opass@vision.example/v1?api_key=okxxx"
CREDENTIAL_OCR_CLEAN = "https://vision.example/v1"

#: The real persisted shape: a fixed prefix, the classified fields and the tail.
PROFILE_SUMMARY = (
    "class=bad_request; http=400; code=invalid_request_error; "
    "request_id=okxxx; error=BadRequest"
)


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", root, raising=False)
    monkeypatch.setattr(qt_support.adapter.core, "OUTPUT_DIR", root, raising=False)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(root))
    return root


OCR_PROFILE = {"provider": "Custom", "base_url": CREDENTIAL_OCR_URL,
               "api_key": "okxxx", "model": "vision-model"}


def _ocr_profile(monkeypatch):
    # ``ocr_engine._c`` is a forwarding handle; patch the real module it forwards to.
    monkeypatch.setattr(core, "load_ocr_online_config", lambda: dict(OCR_PROFILE))
    monkeypatch.setattr(core, "load_provider_config", lambda: {})


def test_saved_ocr_connection_with_url_credentials_is_still_available(
        data_root, monkeypatch):
    """The revert's point: the live identity is the FULL one, so a credential-
    carrying saved connection is available and settings do not show it unset."""
    _ocr_profile(monkeypatch)
    config, error = ocr_engine.resolve_ocr_online_config(None)
    assert error is None, error
    assert config is not None
    # The regression was here: a cleaned identity made credential_owner and
    # endpoint_id() disagree, so the connection reported itself unusable.
    assert config.unavailable_reason() == "", config.unavailable_reason()
    assert config.endpoint_id() == f"Custom|{CREDENTIAL_OCR_URL}"
    assert config.credential_owner == config.endpoint_id()


def test_explicitly_bound_connection_with_url_credentials_is_found(
        data_root, monkeypatch):
    """A pinned task snapshot resolves through credential_for_endpoint."""
    _ocr_profile(monkeypatch)
    monkeypatch.setattr(ocr_engine, "saved_credentials", lambda: [
        ("ocr_profile", "Custom", "vision-model",
         f"Custom|{CREDENTIAL_OCR_URL}", "okxxx"),
    ])
    bound = {"provider": "Custom", "base_url": CREDENTIAL_OCR_URL,
             "model": "vision-model"}
    config, error = ocr_engine.resolve_ocr_online_config(bound)
    assert error is None, error
    assert config is not None
    assert config.unavailable_reason() == "", config.unavailable_reason()
    assert config.api_key == "okxxx"


def test_backup_redacts_the_ocr_choice_but_not_the_runtime_identity(data_root):
    """Only the exported copy loses the URL; the live id keeps its full form."""
    job = data_root / "job-ocr"
    job.mkdir()
    identity = f"Custom|{CREDENTIAL_OCR_URL}"
    (job / "state.json").write_text(json.dumps({
        "pipeline_config": {
            "ocr_online_choice": {"choice": "current",
                                  "pinned": identity, "current": identity},
        },
    }), encoding="utf-8")

    cleaned = json.loads(qt_support._clean_export_member(
        "state.json", (job / "state.json").read_bytes()).decode("utf-8"))
    choice = cleaned["pipeline_config"]["ocr_online_choice"]
    assert choice["current"] == f"Custom|{CREDENTIAL_OCR_CLEAN}"
    assert choice["pinned"] == f"Custom|{CREDENTIAL_OCR_CLEAN}"
    assert "okxxx" not in json.dumps(cleaned) and "opass" not in json.dumps(cleaned)


def _write_frozen_snapshot(job, assets):
    snapshot = job / "delivery_snapshots" / "v1"
    snapshot.mkdir(parents=True)
    manifest_assets = []
    for name, payload in assets.items():
        (snapshot / name).write_bytes(payload)
        import hashlib
        manifest_assets.append({"name": name, "size": len(payload),
                                "sha256": hashlib.sha256(payload).hexdigest()})
    (snapshot / "snapshot_manifest.json").write_text(json.dumps({
        "version": 1, "assets": manifest_assets,
        "artifact_hashes": {a["name"]: a["sha256"] for a in manifest_assets},
    }), encoding="utf-8")
    return snapshot


def test_backup_keeps_a_frozen_snapshot_restorable(data_root, tmp_path):
    """Backup -> restore -> the frozen snapshot still validates as a whole."""
    job = data_root / "job-snap"
    job.mkdir()
    # A 0.8.3 frozen manifest that carries the endpoint URL it was frozen with.
    manifest = json.dumps({
        "model": "m", "provider": "Custom",
        "translator": {"provider": "Custom", "model": "m",
                       "base_url": CREDENTIAL_OCR_URL, "configured": True},
    }).encode("utf-8")
    _write_frozen_snapshot(job, {"delivery_manifest.json": manifest})
    (job / "state.json").write_text(json.dumps({"filename": "b.txt"}), encoding="utf-8")

    backup = qt_support.export_all_data(str(tmp_path / "backup.zip"))

    # Restore exactly as the README says: unpack Folith-data/ into a fresh tree.
    restored = tmp_path / "restored"
    with zipfile.ZipFile(backup["path"]) as archive:
        archive.extractall(restored / "unpacked")
    source = restored / "unpacked" / "Folith-data"
    target = restored / "data"
    shutil.copytree(source, target)

    restored_snapshot = target / "job-snap" / "delivery_snapshots" / "v1"
    snapshot_manifest = json.loads(
        (restored_snapshot / "snapshot_manifest.json").read_text(encoding="utf-8"))
    import hashlib
    for asset in snapshot_manifest["assets"]:
        payload = (restored_snapshot / asset["name"]).read_bytes()
        assert len(payload) == asset["size"], asset["name"]
        assert hashlib.sha256(payload).hexdigest() == asset["sha256"], asset["name"]
    # The asset is byte-identical, so the restored frozen delivery exports.
    assert (restored_snapshot / "delivery_manifest.json").read_bytes() == manifest


def test_legacy_request_id_is_disclosed_not_rewritten(data_root, tmp_path):
    job = data_root / "job-reqid"
    job.mkdir()
    (job / "state.json").write_text(json.dumps({
        "profile_warnings": [f"文档画像失败（{PROFILE_SUMMARY}），已跳过"],
        "warnings": [f"文档画像失败（{PROFILE_SUMMARY}），已跳过"],
        "knowledge_events": [{"type": "extract_failed",
                              "reason": f"知识反馈失败（{PROFILE_SUMMARY}）"}],
    }), encoding="utf-8")
    (job / "runtime_state.json").write_text(json.dumps({
        "status": "running",
        "events": [{"category": "progress", "message": f"画像提示（{PROFILE_SUMMARY}）"}],
    }), encoding="utf-8")
    (job / "runtime_events.jsonl").write_text(
        json.dumps({"category": "progress",
                    "message": f"画像提示（{PROFILE_SUMMARY}）"}, ensure_ascii=False) + "\n",
        encoding="utf-8")

    result = qt_support.export_all_data(str(tmp_path / "backup.zip"))
    with zipfile.ZipFile(result["path"]) as archive:
        state = json.loads(archive.read("Folith-data/job-reqid/state.json").decode())
        readme = archive.read("Folith-data/README.txt").decode("utf-8")
    # A-108 §5 (三轮熔断后的收窄): the export no longer edits warning prose.  A
    # regex here removed the separator along with the field and could drop the
    # classification, so the legacy request id stays and the README discloses it.
    warning = state["profile_warnings"][0]
    assert "request_id=okxxx" in warning, warning
    assert "class=bad_request" in warning and "已跳过" in warning
    assert "请求 ID" in readme and "0.8.5" in readme


def test_credential_free_endpoint_identity_is_not_rewritten(data_root):
    """CX-38 §1: an address without credentials must survive the export verbatim.

    ``public_base_url`` normalizes an upper-case scheme and drops a trailing
    empty ``?``; doing that to an ordinary identity would break the recorded OCR
    choice it is compared against after a restore.
    """
    assert (model_roles.scrub_endpoint_identity("Custom|HTTPS://vision.example/v1")
            == "Custom|HTTPS://vision.example/v1")
    assert (model_roles.scrub_endpoint_identity("Custom|https://vision.example/v1?")
            == "Custom|https://vision.example/v1?")
    # A credential-carrying identity is still cleaned.
    assert (model_roles.scrub_endpoint_identity(f"Custom|{CREDENTIAL_OCR_URL}")
            == f"Custom|{CREDENTIAL_OCR_CLEAN}")


def test_frozen_version_with_a_live_secret_is_dropped_whole(data_root, tmp_path,
                                                            monkeypatch):
    """CX-38 §2: one hit drops the whole version; a clean version still ships."""
    live_key = "relay-live-credential-value-0123456789"
    dirty_job = data_root / "job-dirty"
    clean_job = data_root / "job-clean"
    for job in (dirty_job, clean_job):
        job.mkdir()
        (job / "state.json").write_text(json.dumps({"filename": "b.txt"}),
                                       encoding="utf-8")
    # A frozen asset whose body happens to contain the currently configured key.
    _write_frozen_snapshot(dirty_job, {
        "bilingual.jsonl": ('{"src":"a","tgt":"b","note":"%s"}\n' % live_key).encode(),
    })
    clean_asset = b'{"src":"a","tgt":"b"}\n'
    _write_frozen_snapshot(clean_job, {"bilingual.jsonl": clean_asset})
    monkeypatch.setattr(qt_support, "_known_export_secrets", lambda: [live_key])

    result = qt_support.export_all_data(str(tmp_path / "backup.zip"))
    assert result["skipped_snapshot_versions"], result
    with zipfile.ZipFile(result["path"]) as archive:
        names = archive.namelist()
        readme = archive.read("Folith-data/README.txt").decode("utf-8")
        # The dirty version is absent, as a whole.
        assert not any("job-dirty/delivery_snapshots" in name for name in names), names
        # The clean version is present, byte-identical, digests intact.
        shipped = archive.read(
            "Folith-data/job-clean/delivery_snapshots/v1/bilingual.jsonl")
        assert shipped == clean_asset
    import hashlib
    manifest = json.loads((clean_job / "delivery_snapshots" / "v1" /
                           "snapshot_manifest.json").read_text(encoding="utf-8"))
    assert hashlib.sha256(shipped).hexdigest() == manifest["assets"][0]["sha256"]
    assert "未打包" in readme and "job-dirty" in readme


def test_a_version_frozen_after_the_scan_stays_out(data_root, tmp_path, monkeypatch):
    """CX-39 §2: the archive reuses the scan's member list, not a fresh walk.

    The settings window is modeless, so a version can be published (directory
    rename) between the check and the archive; archiving it unchecked would ship
    uninspected bytes.
    """
    job = data_root / "job-race"
    job.mkdir()
    (job / "state.json").write_text(json.dumps({"filename": "b.txt"}), encoding="utf-8")
    _write_frozen_snapshot(job, {"bilingual.jsonl": b'{"src":"a"}\n'})

    real_check = qt_support._version_carries_a_live_secret
    created = {"done": False}

    def check_then_publish(paths, secrets):
        result = real_check(paths, secrets)
        if not created["done"]:
            created["done"] = True
            # Published by a directory rename while the backup is still running.
            _write_frozen_snapshot(job / "late", {"bilingual.jsonl": b'{"src":"late"}\n'})
            import shutil as _shutil
            _shutil.move(str(job / "late" / "delivery_snapshots" / "v1"),
                         str(job / "delivery_snapshots" / "v9"))
        return result
    monkeypatch.setattr(qt_support, "_version_carries_a_live_secret", check_then_publish)

    result = qt_support.export_all_data(str(tmp_path / "backup.zip"))
    with zipfile.ZipFile(result["path"]) as archive:
        names = archive.namelist()
    assert created["done"] is True
    assert not any("delivery_snapshots/v9" in name for name in names), names
    assert any("delivery_snapshots/v1" in name for name in names), names
