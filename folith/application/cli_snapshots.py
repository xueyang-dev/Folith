"""Read-only CLI projections for frozen delivery snapshots (#1061).

``folith snapshots JOB`` lists every readable frozen version with its time,
files, integrity and divergence from the current draft.  A version detail is
returned when a version is requested (``--version N`` or positional ``N``).
Nothing here mutates the task, its assets or any snapshot.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from folith.application.cli_run import CliCommandError
from folith.application.commands import JobNotFoundError
from folith.application.inspection import _load_state, pin_data_dir
from folith.application.read_models import get_job
from folith.job_ids import require_job_id


def _fail(code: str, message: str, **kw: Any) -> CliCommandError:
    return CliCommandError(code, message, **kw)


def _core():
    import core  # noqa: PLC0415

    return core


def _snapshots():
    from folith import snapshots  # noqa: PLC0415

    return snapshots


def _verify_files(root: Path, version: int,
                  manifest: Mapping[str, Any]) -> List[Dict[str, Any]]:
    snapshots = _snapshots()
    hashes = manifest.get("artifact_hashes")
    hashes = hashes if isinstance(hashes, Mapping) else {}
    rows: List[Dict[str, Any]] = []
    for item in manifest.get("assets") or []:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        expected = str(item.get("sha256") or hashes.get(name) or "")
        path = snapshots.asset_path(root, version, name)
        exists = path.is_file()
        data: Optional[bytes] = None
        if exists:
            try:
                data = path.read_bytes()
            except OSError:
                data = None
        actual_hash = hashlib.sha256(data).hexdigest() if data is not None else ""
        actual_size = len(data) if data is not None else None
        declared_size = item.get("size")
        rows.append({
            "name": name,
            "path": str(path),
            "size": int(declared_size) if isinstance(declared_size, int) and not isinstance(declared_size, bool) else actual_size,
            "actual_size": actual_size,
            "sha256": expected,
            "exists": bool(exists and data is not None),
            "intact": bool(expected and data is not None and actual_hash == expected),
        })
    return rows


def _snapshot_row(root: Path, manifest: Mapping[str, Any], *,
                  state: Mapping[str, Any], latest_version: Optional[int],
                  detail: bool = False) -> Dict[str, Any]:
    version = int(manifest.get("snapshot_version") or 0)
    files = _verify_files(root, version, manifest)
    integrity = bool(files) and all(item["intact"] for item in files)
    matches = _matches_current(state, manifest)
    row: Dict[str, Any] = {
        "snapshot_version": version,
        "created_at": str(manifest.get("created_at") or ""),
        "delivery_status": str(manifest.get("delivery_status") or ""),
        "files": files,
        "integrity": integrity,
        "matches_current": matches,
        "current": bool(matches and integrity),
        "diverged": not matches,
        "latest": bool(latest_version is not None and version == latest_version),
    }
    if detail:
        row.update({
            "approval": dict(manifest.get("approval") or {})
            if isinstance(manifest.get("approval"), Mapping) else {},
            "source_identity": dict(manifest.get("source_identity") or {})
            if isinstance(manifest.get("source_identity"), Mapping) else {},
            "skipped_assets": dict(manifest.get("skipped_assets") or {})
            if isinstance(manifest.get("skipped_assets"), Mapping) else {},
            "renderer_notes": list(manifest.get("renderer_notes") or []),
            "privacy_mode": str(manifest.get("privacy_mode") or ""),
            "active_terminology_version": dict(
                manifest.get("active_terminology_version") or {})
            if isinstance(manifest.get("active_terminology_version"), Mapping) else {},
            "translation_state_identity": str(
                manifest.get("translation_state_identity") or ""),
            "translation_truth_hash": str(
                manifest.get("translation_truth_hash") or ""),
        })
    return row


def _matches_current(state: Mapping[str, Any],
                     manifest: Mapping[str, Any]) -> bool:
    if not state:
        return False
    snapshots = _snapshots()
    identity = manifest.get("translation_state_identity")
    if snapshots.state_matches_identity(dict(state), identity):
        return True
    # A snapshot can be created before its validation report was persisted
    # (the same trust decision is saved later by the approval flow).  That
    # derived validation metadata is not a draft difference, so compare the
    # reconciled copy before declaring the current draft diverged.
    try:
        from folith.engine import delivery_state  # noqa: PLC0415
        copy_state = copy.deepcopy(dict(state))
        validation = delivery_state.validate_delivery_translation_state(copy_state)
        delivery_state._record_delivery_validation_findings(copy_state, validation)
        return snapshots.state_matches_identity(copy_state, identity)
    except Exception:  # noqa: BLE001 - unreadable state cannot be called current
        return False


def _manifest_for_version(root: Path, job_id: str, version: Any
                          ) -> Dict[str, Any]:
    try:
        wanted = int(version)
    except (TypeError, ValueError) as exc:
        raise _fail(
            "invalid_arguments", f"快照版本必须是整数：{version!r}。",
            hint="例如 folith snapshots <job> --version 1 --json",
            next_command=f"folith snapshots {job_id} --json") from exc
    snapshots = _snapshots()
    path = snapshots.snapshot_root(root) / f"v{wanted}" / snapshots.MANIFEST_FILE
    if not path.parent.is_dir():
        raise _fail(
            "export_not_ready", f"找不到 v{wanted} 的冻结交付快照。",
            hint="先查看已有版本，或先在桌面端生成交付。",
            next_command=f"folith snapshots {job_id} --json")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError) as exc:
        raise _fail(
            "export_not_ready", f"冻结快照 v{wanted} 的清单缺失或损坏。",
            hint="不要使用损坏的快照；需要时在桌面端重新生成交付。",
            next_command=f"folith snapshots {job_id} --json") from exc
    if not isinstance(manifest, dict):
        raise _fail(
            "export_not_ready", f"冻结快照 v{wanted} 的清单缺失或损坏。",
            hint="不要使用损坏的快照；需要时在桌面端重新生成交付。",
            next_command=f"folith snapshots {job_id} --json")
    try:
        stored_version = int(manifest.get("snapshot_version") or 0)
    except (TypeError, ValueError):
        stored_version = 0
    if stored_version != wanted:
        raise _fail(
            "export_not_ready", f"冻结快照 v{wanted} 的清单版本不一致。",
            hint="不要使用损坏的快照；需要时在桌面端重新生成交付。",
            next_command=f"folith snapshots {job_id} --json")
    return manifest


def snapshots_view(job_id: str, data_dir: Path, *,
                   version: Optional[int] = None) -> Dict[str, Any]:
    """List frozen delivery snapshots for one task, or project one version."""
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    if get_job(job_id, output_dir=resolved) is None:
        raise JobNotFoundError(f"任务 {job_id} 不存在。")
    core = _core()
    root = core.job_dir(job_id)
    raw_state = _load_state(job_id, resolved)
    state: Mapping[str, Any] = raw_state if isinstance(raw_state, Mapping) else {}
    snapshots = _snapshots()
    manifests = snapshots.list_snapshots(root)
    latest_version = (int(manifests[-1]["snapshot_version"])
                      if manifests else None)
    if version is None:
        rows = [_snapshot_row(root, manifest, state=state,
                              latest_version=latest_version)
                for manifest in manifests]
        return {
            "job_id": job_id,
            "count": len(rows),
            "latest_version": latest_version,
            "snapshots": rows,
        }
    manifest = _manifest_for_version(root, job_id, version)
    entry = _snapshot_row(root, manifest, state=state,
                          latest_version=latest_version, detail=True)
    return {
        "job_id": job_id,
        "count": 1,
        "latest_version": latest_version,
        "snapshots": [entry],
        "snapshot": entry,
        **entry,
    }
