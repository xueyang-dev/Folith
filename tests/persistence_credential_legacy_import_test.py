"""#652 / CX-47 / CX-48: legacy adoption never copies credentials or their copies.

shutil.copy2 does not carry Windows ACLs, so a credential imported from an old
data directory would inherit the destination parent's (possibly permissive)
ACL and bypass the owner-only DACL applied by the shared writer.  Both
credential files are written here through that writer with synthetic values,
and their operator copies use the same synthetic values.  The real import
entry point must report all of them as excluded and copy none of them.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from folith.credential_files import (  # noqa: E402
    CREDENTIAL_FILE_NAMES,
    is_credential_name,
)
from folith.desktop import legacy_import  # noqa: E402
from folith.engine import credential_file  # noqa: E402

SYNTHETIC_KEY = "synthetic-key-not-real"


def _legacy_job(root: Path, job: str) -> None:
    path = root / job
    path.mkdir(parents=True, exist_ok=True)
    state = {"filename": f"{job}.docx", "pairs": [{"source": "src", "target": "旧译文"}]}
    (path / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def test_credential_name_list_covers_both_writers():
    assert set(CREDENTIAL_FILE_NAMES) == {
        "provider_config.json", "ocr_online_config.json"}
    assert legacy_import.CREDENTIAL_FILES is CREDENTIAL_FILE_NAMES


def test_credential_copy_rule_is_anchored_and_shared():
    """Backup and import use one anchored rule from the canonical list."""
    from folith.qt import support

    for name in ("provider_config.json.bak", "provider_config.json.old",
                 "ocr_online_config.json.bak", "ocr_online_config.json.old"):
        assert is_credential_name(name), name
        assert support._exported(name) is False, name
    for ordinary in ("notes.txt.bak", "provider_config.json2",
                     "my_ocr_online_config.json.old"):
        assert not is_credential_name(ordinary), ordinary


def test_import_excludes_both_credentials_written_by_shared_writer(tmp_path):
    source = tmp_path / "legacy"
    destination = tmp_path / "desktop"
    _legacy_job(source, "job-a")
    for name in CREDENTIAL_FILE_NAMES:
        credential_file.write_credential_json(
            source / name, {"provider": "synthetic", "api_key": SYNTHETIC_KEY})
    original = {name: (source / name).read_bytes() for name in CREDENTIAL_FILE_NAMES}

    plan = legacy_import.plan_import(source, destination)
    assert set(plan.excluded) >= set(CREDENTIAL_FILE_NAMES)
    assert not (set(plan.loose_files) & set(CREDENTIAL_FILE_NAMES))

    report = legacy_import.import_legacy_data(source, destination)

    assert report.ok is True and report.error is None
    assert report.copied_jobs == ["job-a"]
    for name in CREDENTIAL_FILE_NAMES:
        assert name in report.excluded, name
        assert not (destination / name).exists(), name
        assert name not in report.verified, name
        assert (source / name).read_bytes() == original[name], name
    assert not list(destination.parent.glob(f"{legacy_import.STAGING_PREFIX}*"))


def test_import_excludes_credential_copies_from_the_old_directory(tmp_path):
    source = tmp_path / "legacy"
    destination = tmp_path / "desktop"
    _legacy_job(source, "job-a")
    copies = (
        "provider_config.json.bak",
        "provider_config.json.old",
        "ocr_online_config.json.bak",
        "ocr_online_config.json.old",
    )
    for name in copies:
        # Synthetic values only; the originals are never touched.
        credential_file.write_credential_json(
            source / name, {"provider": "synthetic", "api_key": SYNTHETIC_KEY})
    (source / "notes.txt.bak").write_text("ordinary backup", encoding="utf-8")
    original = {name: (source / name).read_bytes() for name in copies}

    plan = legacy_import.plan_import(source, destination)
    assert set(copies) <= set(plan.excluded)
    assert "notes.txt.bak" in plan.loose_files

    report = legacy_import.import_legacy_data(source, destination)

    assert report.ok is True and report.error is None
    assert report.copied_jobs == ["job-a"]
    for name in copies:
        assert name in report.excluded, name
        assert not (destination / name).exists(), name
        assert name not in report.verified, name
        assert (source / name).read_bytes() == original[name], name
    # Anchored rule: an unrelated .bak is still an ordinary file.
    assert (destination / "notes.txt.bak").read_text(encoding="utf-8") == "ordinary backup"
    assert not list(destination.parent.glob(f"{legacy_import.STAGING_PREFIX}*"))
