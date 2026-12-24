"""Immutable, versioned final-delivery snapshots."""
from __future__ import annotations

import hashlib
import io
import json
import re
import tempfile
from .job_lock import exclusive
import zipfile
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple


SNAPSHOT_DIR = "delivery_snapshots"
MANIFEST_FILE = "snapshot_manifest.json"
MANIFEST_INDENT = 2
_VERSION_RE = re.compile(r"^v(\d+)$")


def manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    """Canonical bytes of a snapshot manifest — one serializer, every writer.

    RC3 S4-05: the frozen ``snapshot_manifest.json`` in the snapshot folder and
    the copy inside the delivery ZIP parsed equal but were not the same bytes.
    ``write_text(..., encoding="utf-8")`` opens the file in text mode, so on
    Windows every ``\\n`` became ``\\r\\n``, while ``ZipFile.writestr`` stored the
    string as-is.  The fix is to serialize once and always write *bytes*:
    UTF-8, sorted keys, two-space indent, exactly one trailing newline.  Sorted
    keys also make the bytes independent of the insertion order of the state
    dicts the manifest is copied from.
    """
    text = json.dumps(dict(manifest), ensure_ascii=False, indent=MANIFEST_INDENT,
                      sort_keys=True)
    return (text + "\n").encode("utf-8")


def stored_manifest_bytes(job_root: Path, version: int,
                          manifest: Mapping[str, Any] | None = None) -> bytes:
    """Manifest bytes exactly as frozen on disk, or its canonical form.

    A snapshot frozen before :func:`manifest_bytes` existed can still carry CRLF
    line endings.  A delivery ZIP must reproduce the frozen folder byte for byte,
    so the stored file wins whenever it is readable; only a missing manifest
    falls back to the canonical serializer.
    """
    path = snapshot_root(job_root) / f"v{int(version)}" / MANIFEST_FILE
    try:
        return path.read_bytes()
    except OSError:
        pass
    if manifest is None:
        manifest = next((item for item in list_snapshots(job_root)
                         if item.get("snapshot_version") == int(version)), None)
    return manifest_bytes(manifest or {})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


#: Frozen delivery assets are immutable, but their integrity is re-checked on
#: every task-list refresh (the frozen-delivery status is part of every task's
#: label).  Hashing the same megabytes again and again cost more than reading
#: them, so the digest is remembered per (path, mtime, size).
_ASSET_HASH_CACHE: "OrderedDict[Tuple[str, int, int], str]" = OrderedDict()
_ASSET_HASH_CACHE_MAX = 64


def _sha256_cached(path: Path, data: bytes) -> str:
    """The SHA-256 of a file, remembered while the file stays unchanged."""
    try:
        stat = path.stat()
    except OSError:
        return _sha256(data)
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _ASSET_HASH_CACHE.get(key)
    if cached is not None:
        return cached
    digest = _sha256(data)
    if len(_ASSET_HASH_CACHE) >= _ASSET_HASH_CACHE_MAX:
        _ASSET_HASH_CACHE.popitem(last=False)
    _ASSET_HASH_CACHE[key] = digest
    return digest


def translation_truth_hash(state: Mapping[str, Any]) -> str:
    """Hash only the persisted source/initial/current translation triples."""
    pairs = state.get("pairs") or []
    payload = {
        "pairs": [
            {key: pair.get(key) for key in ("source", "initial_target", "target")}
            for pair in pairs if isinstance(pair, Mapping)
        ],
    }
    return _sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")).encode("utf-8"))


def _artifact_payload(job_root: Path, record: Mapping[str, Any]) -> Dict[str, Any]:
    filename = str(record.get("file") or "")
    if not filename:
        return {}
    try:
        value = json.loads((Path(job_root) / filename).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def state_identity(state: Dict[str, Any]) -> str:
    """Hash the approved translation state without snapshot bookkeeping."""
    # The keys below are the only ones that are dropped from the hash, so the
    # copy only has to be shallow.  A full ``deepcopy`` of a book-length state
    # cost ~100 ms and was paid on every task-list refresh (the frozen
    # delivery status is part of every task's label).
    # QA confirmations, impact explanations and artifact bookkeeping are
    # review metadata, not the frozen document bytes.  They must not make an
    # otherwise identical frozen snapshot appear divergent after a reviewer
    # records a visual/Word check.
    value = {key: item for key, item in (state or {}).items()
             if key not in ("_source_bin", "delivery_snapshots",
                            "latest_delivery_snapshot_version", "final_qa",
                            "dependency_impact", "snapshot_revision",
                            "translation_state_identity",
                            "delivery_validation_cache")}
    academic = value.get("academic_state")
    if isinstance(academic, dict):
        value["academic_state"] = {key: item for key, item in academic.items()
                                   if key != "artifact_status"}
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return _sha256(payload.encode("utf-8"))


def state_matches_identity(state: Dict[str, Any], expected: Optional[str]) -> bool:
    if not expected:
        return False
    if state_identity(state) == expected:
        return True

    # Loading 0.8.0 tasks adds these 0.8.1 QA defaults in memory. They do
    # not change the approved state. Preserve the full identity comparison
    # whenever a switch or any QA record actually differs.
    defaults = {
        "qa_triage_enabled": False,
        "finding_triage": {},
        "qa_escalation_enabled": False,
        "qa_escalation": {},
        "book_bible_approval": None,
    }
    # 0.8.0 snapshots lack all four QA defaults; snapshots produced after
    # book_bible_approval was introduced may already carry its default None
    # while still predating the QA defaults.  Compare both legacy shapes,
    # without ever ignoring a non-default switch or approval payload.
    for ignored in (defaults,
                    {key: value for key, value in defaults.items()
                     if key != "book_bible_approval"},
                    {"book_bible_approval": defaults["book_bible_approval"]}):
        if not ignored or not all(state.get(key) == value
                                 for key, value in ignored.items()):
            continue
        legacy_state = {key: value for key, value in state.items()
                        if key not in ignored}
        if state_identity(legacy_state) == expected:
            return True
    return False


def snapshot_root(job_root: Path) -> Path:
    return Path(job_root) / SNAPSHOT_DIR


def _next_version(root: Path) -> int:
    versions = []
    if root.is_dir():
        for child in root.iterdir():
            match = _VERSION_RE.match(child.name)
            if match:
                versions.append(int(match.group(1)))
    return max(versions, default=0) + 1


def create_snapshot(
    job_root: Path,
    job_id: str,
    state: Dict[str, Any],
    assets: Mapping[str, bytes],
    source_identity: Dict[str, Any],
    active_terminology_version: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Write a new snapshot atomically; never replace an existing version."""
    root = snapshot_root(job_root)
    root.mkdir(parents=True, exist_ok=True)
    with exclusive(root / ".snapshot-write.lock"):
        return _create_snapshot_locked(root, job_root, job_id, state, assets,
                                       source_identity, active_terminology_version)


def _create_snapshot_locked(root, job_root, job_id, state, assets,
                            source_identity, active_terminology_version):
    version = _next_version(root)
    final_dir = root / f"v{version}"
    temp_dir = Path(tempfile.mkdtemp(prefix=f".v{version}.", suffix=".tmp", dir=root))
    try:
        asset_records = []
        for name, data in assets.items():
            if not isinstance(name, str) or not name or Path(name).name != name:
                raise ValueError(f"非法快照资产名称：{name!r}")
            if not isinstance(data, bytes):
                raise TypeError(f"快照资产必须是 bytes：{name}")
            (temp_dir / name).write_bytes(data)
            asset_records.append({
                "name": name,
                "size": len(data),
                "sha256": _sha256(data),
            })
        approval = dict(state.get("delivery_approval") or {})
        approval.setdefault("timestamp", _now_iso())
        accepted_risks = [
            dict(action) for action in state.get("human_actions") or []
            if action.get("action") == "accepted_risk"
        ]
        artifact_records = deepcopy((state.get("academic_state") or {}).get(
            "artifacts") or {})
        final_docx_record = artifact_records.get("final_docx_validation") or {}
        render_record = artifact_records.get("libreoffice_render") or {}
        report_qa_record = artifact_records.get("report_qa") or {}
        compliance_record = artifact_records.get("compliance") or {}
        final_docx_payload = _artifact_payload(job_root, final_docx_record)
        render_payload = _artifact_payload(job_root, render_record)
        truth_hash = translation_truth_hash(state)
        from folith import privacy_mode as _privacy_mode
        privacy_record = _privacy_mode.delivery_privacy_record(state)
        # The delivery page reads status fields from the snapshot manifest, not
        # from the delivery_manifest.json asset every time it opens (#884).
        delivery_manifest = {}
        delivery_bytes = assets.get("delivery_manifest.json")
        if isinstance(delivery_bytes, bytes):
            try:
                parsed = json.loads(delivery_bytes.decode("utf-8"))
            except (TypeError, UnicodeDecodeError, ValueError):
                parsed = {}
            if isinstance(parsed, dict):
                delivery_manifest = parsed
        manifest = {
            "snapshot_version": version,
            "created_at": approval.get("timestamp") or _now_iso(),
            "job_identity": {"job_id": job_id},
            "privacy_mode": privacy_record["label"],
            "fully_local": bool(privacy_record["fully_local"]),
            "approval": approval,
            "accepted_risks": accepted_risks,
            "source_identity": dict(source_identity or {}),
            "translation_state_identity": state_identity(state),
            "active_terminology_version": dict(active_terminology_version or {}),
            "delivery_status": "final",
            "case_reviews": deepcopy(state.get("case_reviews") or {}),
            "case_review_overrides": deepcopy(state.get("case_review_overrides") or {}),
            "compliance_state": deepcopy(state.get("compliance_record") or {}),
            "qa_state": deepcopy(state.get("final_qa") or {}),
            "translation_truth_hash": truth_hash,
            "translation_truth": deepcopy(state.get("translation_truth") or {}),
            "artifact_records": artifact_records,
            "finalization_bindings": {
                "translation_truth_hash": truth_hash,
                "compliance_hash": compliance_record.get("content_hash"),
                "qa_hash": report_qa_record.get("content_hash") or _sha256(
                    json.dumps(state.get("final_qa") or {}, ensure_ascii=False,
                               sort_keys=True, separators=(",", ":")).encode("utf-8")),
                "report_docx_hash": final_docx_payload.get("source_docx_hash") or
                final_docx_record.get("source_docx_hash"),
                "rendered_pdf_hash": render_payload.get("rendered_pdf_hash") or
                render_record.get("rendered_pdf_hash"),
                "report_qa_hash": report_qa_record.get("content_hash"),
            },
            "assets": sorted(asset_records, key=lambda item: item["name"]),
            "artifact_hashes": {
                item["name"]: item["sha256"] for item in asset_records
            },
        }
        for key in ("skipped_assets", "renderer_notes", "original_layout",
                    "page_range", "source_total_pages", "omitted_page_ranges",
                    "partial_page_range", "page_scope"):
            if key in delivery_manifest:
                manifest[key] = deepcopy(delivery_manifest[key])
        (temp_dir / MANIFEST_FILE).write_bytes(manifest_bytes(manifest))
        temp_dir.rename(final_dir)
        return manifest
    except Exception:
        if temp_dir.exists():
            for child in temp_dir.iterdir():
                child.unlink()
            temp_dir.rmdir()
        raise


def list_snapshots(job_root: Path):
    root = snapshot_root(job_root)
    if not root.is_dir():
        return []
    found = []
    for child in root.iterdir():
        match = _VERSION_RE.match(child.name)
        if not match or not child.is_dir():
            continue
        try:
            manifest = json.loads((child / MANIFEST_FILE).read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            continue
        if isinstance(manifest, dict) and manifest.get("snapshot_version") == int(match.group(1)):
            found.append(manifest)
    return sorted(found, key=lambda item: int(item["snapshot_version"]))


def latest_snapshot(job_root: Path):
    snapshots = list_snapshots(job_root)
    return snapshots[-1] if snapshots else None


def asset_path(job_root: Path, version: int, name: str) -> Path:
    """On-disk path of one snapshot asset (the only place the layout lives)."""
    return snapshot_root(job_root) / f"v{int(version)}" / str(name)


def load_asset(job_root: Path, version: int, name: str) -> Optional[bytes]:
    manifest = next((item for item in list_snapshots(job_root)
                     if item.get("snapshot_version") == int(version)), None)
    if manifest is None or name not in {
            item.get("name") for item in manifest.get("assets") or []}:
        return None
    path = snapshot_root(job_root) / f"v{int(version)}" / name
    try:
        data = path.read_bytes()
    except OSError:
        return None
    expected = manifest.get("artifact_hashes", {}).get(name)
    # Export/read-back must re-hash the bytes it just read.  The status cache
    # is only for the task-list integrity probe; using it here would accept a
    # same-size rewrite with a restored mtime.
    return data if expected == _sha256(data) else None


def asset_intact(job_root: Path, version: int, name: str,
                 manifest: Optional[Mapping[str, Any]] = None) -> bool:
    """Is the frozen asset still byte-identical to what the manifest records?

    The digest is remembered per (path, mtime, size), so an unchanged asset is
    neither read nor hashed again on every task-list refresh.
    """
    if manifest is None:
        manifest = next((item for item in list_snapshots(job_root)
                         if item.get("snapshot_version") == int(version)), None)
    if manifest is None:
        return False
    expected = (manifest.get("artifact_hashes") or {}).get(name)
    if not expected:
        return False
    return file_matches(snapshot_root(job_root) / f"v{int(version)}" / name, expected)


def file_matches(path: Path, expected: str) -> bool:
    """Is one frozen file still the bytes whose SHA-256 is ``expected``?"""
    try:
        stat = path.stat()
    except OSError:
        return False
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _ASSET_HASH_CACHE.get(key)
    if cached is not None:
        return cached == expected
    try:
        data = path.read_bytes()
    except OSError:
        return False
    return _sha256_cached(path, data) == expected


def archive(job_root: Path, version: int) -> Optional[bytes]:
    manifest = next((item for item in list_snapshots(job_root)
                     if item.get("snapshot_version") == int(version)), None)
    if manifest is None:
        return None
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for item in manifest.get("assets") or []:
            data = load_asset(job_root, version, item["name"])
            if data is None:
                return None
            bundle.writestr(item["name"], data)
        bundle.writestr(MANIFEST_FILE, stored_manifest_bytes(job_root, version, manifest))
    return output.getvalue()
