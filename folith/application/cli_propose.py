"""CLI changeset import as translation candidates (#941).

Primary scope implemented here (submitted through the typed #484 operation
layer, ``folith.application.operations.submit_changeset``):

* ``folith propose JOB --changes changes.jsonl [--dry-run] --json`` verifies
  each change against the authoritative task state (segment identity, target
  base hash, source-change markers, locks and exclusions), stages valid changes
  through the existing candidate protection path, records author/source/
  rationale/base hash on every candidate and appends one minimal operation-log
  entry in the same state snapshot (dry-run/rejected/duplicate paths write
  nothing);
* ``folith candidates JOB --json`` is a read-only projection of those candidates.

Proposing never writes a confirmed translation.  Adoption, work-order approval
and freezing remain in the GUI: the result reports ``needs_human`` with a GUI
target.  Re-submitting the identical changeset returns the existing candidate
instead of adding a duplicate, and ``--dry-run`` builds previews on an
unmodified read-only state.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from folith.application.cli_review import _state_or_raise, validate_view
from folith.application.cli_run import CliCommandError
from folith.application.commands import JobNotFoundError
from folith.application.inspection import pin_data_dir
from folith.application import operations as _operations
from folith.command_line import propose_command, schema_command, status_command
from folith.job_ids import require_job_id

CHANGESET_SOURCE = "changeset"
GUI_TARGET_SUFFIX = "workbench"


def _fail(code: str, message: str, **kw: Any) -> CliCommandError:
    return CliCommandError(code, message, **kw)


def _core():
    import core  # noqa: PLC0415

    return core


def _target_hash(target: Any) -> str:
    return hashlib.sha256(str(target or "").encode("utf-8")).hexdigest()


def _source_hash(source: Any) -> str:
    return hashlib.sha256(str(source or "").encode("utf-8")).hexdigest()


def _segment_id(job_id: str, index: int, pair: Mapping[str, Any]) -> str:
    from folith import finalization  # noqa: PLC0415

    return str(finalization.segment_id(job_id, index, pair))


def _pair_source(pair: Mapping[str, Any]) -> str:
    return str(pair.get("source") or "")


def _segment_uid(pair: Mapping[str, Any]) -> str:
    return str(pair.get("segment_uid") or "")


def _pair_locked(pair: Mapping[str, Any]) -> bool:
    from folith import segment_locks  # noqa: PLC0415

    return bool(segment_locks.is_locked(pair) or pair.get("locked")
                or pair.get("user_locked") or pair.get("readonly"))


def _change_hash(change: Mapping[str, str]) -> str:
    payload = json.dumps(change, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def parse_changes_file(path_value: str,
                       data_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Parse JSON Lines changes without touching task state."""
    recovery = (schema_command("propose", data_dir) if data_dir is not None
                else "folith schema propose --json")
    raw_path = str(path_value or "").strip()
    if not raw_path:
        raise _fail(
            "invalid_arguments", "缺少 --changes 变更集文件。",
            hint="用 --changes changes.jsonl 指定每行一个 JSON 变更的文件。",
            next_command=recovery)
    path = Path(raw_path).expanduser()
    try:
        if not path.is_file():
            raise _fail(
                "invalid_arguments", f"找不到变更集文件：{path}",
                hint="检查路径；每行一个 JSON 对象。",
                next_command=recovery)
        text = path.read_text(encoding="utf-8-sig")
    except CliCommandError:
        raise
    except (OSError, UnicodeError) as exc:
        raise _fail(
            "invalid_arguments", f"无法读取变更集文件：{path}（{type(exc).__name__}）",
            hint="确认文件是 UTF-8 JSON Lines 且可读。",
            next_command=recovery) from exc
    entries: List[Dict[str, Any]] = []
    for line_number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            value = json.loads(raw)
        except ValueError as exc:
            entries.append({
                "line": line_number, "error": "invalid_json",
                "message": f"invalid JSON: {getattr(exc, 'msg', str(exc))}",
            })
            continue
        if not isinstance(value, dict):
            entries.append({
                "line": line_number, "error": "invalid_change",
                "message": "each changeset line must be a JSON object",
            })
            continue
        entries.append({"line": line_number, "change": value})
    if not entries:
        raise _fail(
            "invalid_arguments", "变更集文件为空。",
            hint="每行写一个 {segment_id, base_hash, target, rationale, author} 对象。",
            next_command=recovery)
    return entries


def _content_entries(text: str, *, recovery: str) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for line_number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            value = json.loads(raw)
        except ValueError as exc:
            entries.append({
                "line": line_number, "error": "invalid_json",
                "message": f"invalid JSON: {getattr(exc, 'msg', str(exc))}",
            })
            continue
        if not isinstance(value, dict):
            entries.append({
                "line": line_number, "error": "invalid_change",
                "message": "each changeset line must be a JSON object",
            })
            continue
        entries.append({"line": line_number, "change": value})
    if not entries:
        raise _fail(
            "invalid_arguments", "变更集内容为空。",
            hint="每条建议提供 segment_id、base_hash、target、author，"
                 "可选 rationale、source、base_source_hash。",
            next_command=recovery)
    return entries


def parse_changes_content(content: Any,
                          data_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Parse directly supplied changes (no filesystem path required).

    Accepted forms are a list of change objects, one change object, a JSON
    array/object string, or JSON Lines text.  Parsing never touches task
    state; validation/protection run through the same changeset pipeline.
    """
    recovery = (schema_command("propose", data_dir) if data_dir is not None
                else "folith schema propose --json")
    if isinstance(content, Mapping):
        wrapper_key = next((key for key in ("suggestions", "changes", "content")
                            if key in content and "segment_id" not in content),
                           None)
        if wrapper_key is not None:
            return parse_changes_content(content.get(wrapper_key), data_dir)
        return parse_changes_content([dict(content)], data_dir)
    if isinstance(content, (list, tuple)):
        entries: List[Dict[str, Any]] = []
        for index, item in enumerate(content, 1):
            if isinstance(item, Mapping):
                entries.append({"line": index, "change": dict(item)})
            elif isinstance(item, str):
                try:
                    value = json.loads(item)
                except ValueError as exc:
                    entries.append({
                        "line": index, "error": "invalid_json",
                        "message": f"invalid JSON: {getattr(exc, 'msg', str(exc))}",
                    })
                    continue
                if isinstance(value, dict):
                    entries.append({"line": index, "change": value})
                else:
                    entries.append({
                        "line": index, "error": "invalid_change",
                        "message": "each changeset line must be a JSON object",
                    })
            else:
                entries.append({
                    "line": index, "error": "invalid_change",
                    "message": "each changeset line must be a JSON object",
                })
        if not entries:
            raise _fail(
                "invalid_arguments", "变更集内容为空。",
                hint="每条建议提供 segment_id、base_hash、target、author，"
                     "可选 rationale、source、base_source_hash。",
                next_command=recovery)
        return entries
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise _fail(
                "invalid_arguments", "变更集内容不是有效的 UTF-8 文本。",
                hint="用 UTF-8 编码提交 JSON 数组或 JSON Lines 内容。",
                next_command=recovery) from exc
    if isinstance(content, str):
        text = content.lstrip("\ufeff")
        stripped = text.strip()
        if not stripped:
            raise _fail(
                "invalid_arguments", "变更集内容为空。",
                hint="每条建议提供 segment_id、base_hash、target、author，"
                     "可选 rationale、source、base_source_hash。",
                next_command=recovery)
        try:
            parsed = json.loads(stripped)
        except ValueError:
            return _content_entries(text, recovery=recovery)
        return parse_changes_content(parsed, data_dir)
    if content is None:
        raise _fail(
            "invalid_arguments", "缺少变更内容。",
            hint="每条建议提供 segment_id、base_hash、target、author。",
            next_command=recovery)
    raise _fail(
        "invalid_arguments", "变更集内容格式无效。",
        hint="用 JSON 数组、单个 JSON 对象或 JSON Lines 文本提交建议。",
        next_command=recovery)


def _rejected(line: int, segment_id: str, base_hash: str, code: str,
              reason: str, *, stale: bool) -> Dict[str, Any]:
    return {
        "line": line,
        "segment_id": segment_id,
        "base_hash": base_hash,
        "code": code,
        "stale": bool(stale),
        "reason": reason,
    }


def _duplicate(line: int, segment_id: str, candidate_id: str,
               status: str, *, of_line: Optional[int] = None) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "line": line,
        "segment_id": segment_id,
        "candidate_id": candidate_id,
        "status": status,
        "reason": "duplicate_changeset",
    }
    if of_line is not None:
        entry["of_line"] = int(of_line)
    return entry


def _candidate_row(view: Mapping[str, Any], *, line: Optional[int],
                   segment_id: str, pair: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    row = dict(view)
    if not row.get("base_hash"):
        row["base_hash"] = _target_hash(row.get("baseline_target"))
    row.update({
        "line": line,
        "segment_id": segment_id,
        "target": str(row.get("candidate_target") or ""),
        "target_hash": (_target_hash(pair.get("target"))
                        if pair is not None else None),
        "change_source": str(row.get("candidate_source") or ""),
    })
    return row


def _change_fields(entry: Mapping[str, Any]) -> Tuple[Optional[Dict[str, str]], Dict[str, Any]]:
    """Validate one parsed line; return ``(normalized_change, rejection)``."""
    line = int(entry.get("line") or 0)
    if "change" not in entry:
        return None, _rejected(
            line, "", "", "invalid_change",
            f"invalid_change: {entry.get('message') or 'malformed line'}",
            stale=False)
    raw = entry.get("change")
    if not isinstance(raw, Mapping):
        return None, _rejected(line, "", "", "invalid_change",
                               "invalid_change: change must be a JSON object",
                               stale=False)
    raw_sid = raw.get("segment_id")
    raw_hash = raw.get("base_hash")
    segment_id = raw_sid.strip() if isinstance(raw_sid, str) else ""
    raw_base_text = raw_hash.strip() if isinstance(raw_hash, str) else ""
    target = raw.get("target")
    rationale = raw.get("rationale", "")
    author = raw.get("author")
    source = raw.get("source", "")
    if source is None or (isinstance(source, str) and not source.strip()):
        source = CHANGESET_SOURCE
    problems: List[str] = []
    if not segment_id:
        problems.append("segment_id")
    if not raw_base_text:
        problems.append("base_hash")
    if not isinstance(target, str) or not target.strip():
        problems.append("target")
    if not isinstance(author, str) or not author.strip():
        problems.append("author")
    if rationale is None:
        rationale = ""
    if not isinstance(rationale, str):
        problems.append("rationale")
    if not isinstance(source, str) or not source.strip():
        problems.append("source")
    raw_source_hash = raw.get("base_source_hash")
    if raw_source_hash is not None and not isinstance(raw_source_hash, str):
        problems.append("base_source_hash")
    if problems:
        return None, _rejected(
            line, segment_id, raw_base_text, "invalid_change",
            "invalid_change: missing or invalid " + ", ".join(problems),
            stale=False)
    normalized = {
        "segment_id": segment_id,
        "base_hash": raw_base_text,
        "target": str(target),
        "rationale": rationale,
        "author": author.strip(),
        "source": source.strip(),
        "base_source_hash": (raw_source_hash.strip()
                             if isinstance(raw_source_hash, str) else ""),
    }
    normalized["change_hash"] = _change_hash({
        key: normalized[key]
        for key in ("segment_id", "base_hash", "target", "rationale",
                    "author", "source", "base_source_hash")
    })
    return normalized, {}


def _segments_by_id(job_id: str, state: Mapping[str, Any]
                    ) -> Tuple[List[Mapping[str, Any]], Dict[str, int]]:
    pairs = [pair if isinstance(pair, Mapping) else {}
             for pair in state.get("pairs") or []]
    mapping: Dict[str, int] = {}
    for index, pair in enumerate(pairs):
        mapping.setdefault(_segment_id(job_id, index, pair), index)
    return pairs, mapping


def _existing_duplicate(state: Mapping[str, Any],
                        change: Mapping[str, str]) -> Optional[Mapping[str, Any]]:
    from folith import translation_candidates as _candidates  # noqa: PLC0415

    for record in reversed(_candidates.candidate_records(state)):
        if str(record.get("change_hash") or "") == change["change_hash"]:
            return record
    return None


def _process_entries(job_id: str, state: Mapping[str, Any],
                     entries: List[Dict[str, Any]], *,
                     build_drafts: bool) -> Dict[str, Any]:
    pairs, segment_map = _segments_by_id(job_id, state)
    accepted: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    duplicates: List[Dict[str, Any]] = []
    seen_hashes: Dict[str, int] = {}
    for entry in entries:
        change, failure = _change_fields(entry)
        if change is None:
            rejected.append(failure)
            continue
        line = int(entry.get("line") or 0)
        segment_id = change["segment_id"]
        base_hash = change["base_hash"]
        index = segment_map.get(segment_id)
        if index is None:
            rejected.append(_rejected(
                line, segment_id, base_hash, "segment_missing",
                "stale: segment not found", stale=True))
            continue
        pair = pairs[index]
        if pair.get("excluded"):
            rejected.append(_rejected(
                line, segment_id, base_hash, "segment_excluded",
                "stale: segment is excluded", stale=True))
            continue
        if _pair_locked(pair):
            rejected.append(_rejected(
                line, segment_id, base_hash, "locked",
                "stale: segment is locked", stale=True))
            continue
        source_hash = _source_hash(_pair_source(pair))
        source_changed = bool(pair.get("retranslation_required")) \
            or bool(pair.get("source_human_edited")) \
            or str(pair.get("source_provenance") or "") == "human_edit" \
            or str(pair.get("review_status") or "") == "needs_retranslation"
        if change["base_source_hash"]:
            source_changed = (source_changed
                              or change["base_source_hash"].lower() != source_hash)
        if source_changed:
            rejected.append(_rejected(
                line, segment_id, base_hash, "source_changed",
                "stale: source changed since the author read the segment",
                stale=True))
            continue
        current_hash = _target_hash(pair.get("target"))
        if base_hash.lower() != current_hash:
            rejected.append(_rejected(
                line, segment_id, base_hash, "target_changed",
                "stale: target changed since base_hash", stale=True))
            continue
        duplicate = _existing_duplicate(state, change)
        if duplicate is not None:
            duplicates.append(_duplicate(
                line, segment_id,
                str(duplicate.get("candidate_id") or ""),
                str(duplicate.get("status") or "")))
            continue
        if change["change_hash"] in seen_hashes:
            duplicates.append(_duplicate(
                line, segment_id, "", "pending",
                of_line=seen_hashes[change["change_hash"]]))
            continue
        seen_hashes[change["change_hash"]] = line
        accepted.append({
            "line": line,
            "index": index,
            "pair": pair,
            "change": change,
            "segment_id": segment_id,
            "target_hash": current_hash,
        })

    drafts: List[Dict[str, Any]] = []
    if build_drafts:
        from folith import translation_candidates as _candidates  # noqa: PLC0415

        for spec in accepted:
            change = spec["change"]
            pair = spec["pair"]
            drafts.append({
                "segment_index": spec["index"],
                "segment_uid": _segment_uid(pair),
                # Existing resolver fallback uses draft["source"] as source text.
                "source": _pair_source(pair),
                "baseline": _candidates.pair_signature(pair),
                "candidate_target": change["target"],
                "origin": _candidates.ORIGIN_CHANGESET,
                "instruction": change["rationale"],
                "author": change["author"],
                "candidate_source": change["source"],
                "rationale": change["rationale"],
                "base_hash": change["base_hash"],
                "change_hash": change["change_hash"],
                "finding_ids": [],
            })
    return {
        "accepted": accepted,
        "rejected": rejected,
        "duplicates": duplicates,
        "drafts": drafts,
        "created": [],
        "segment_map": segment_map,
        "pairs": pairs,
    }


def _preview_created(job_id: str, state: Mapping[str, Any],
                     processed: Mapping[str, Any]) -> List[Dict[str, Any]]:
    from folith import translation_candidates as _candidates  # noqa: PLC0415

    sequence = int(state.get(_candidates.CANDIDATE_SEQ_KEY) or 0)
    line_to_id: Dict[int, str] = {}
    created: List[Dict[str, Any]] = []
    for spec in processed["accepted"]:
        sequence += 1
        candidate_id = f"cand-{job_id}-{sequence:05d}"
        change = spec["change"]
        pair = spec["pair"]
        record = _candidates.make_record(
            candidate_id=candidate_id,
            segment_uid=_segment_uid(pair),
            segment_index=spec["index"],
            pair=pair,
            baseline=_candidates.pair_signature(pair),
            candidate_target=change["target"],
            origin=_candidates.ORIGIN_CHANGESET,
            instruction=change["rationale"],
            author=change["author"],
            candidate_source=change["source"],
            rationale=change["rationale"],
            base_hash=change["base_hash"],
            change_hash=change["change_hash"],
            finding_ids=[],
        )
        view = _candidates.public_view(record, pair=pair)
        created.append(_candidate_row(
            view, line=spec["line"], segment_id=spec["segment_id"], pair=pair))
        line_to_id[spec["line"]] = candidate_id
    for duplicate in processed["duplicates"]:
        if not duplicate.get("candidate_id") and duplicate.get("of_line"):
            duplicate["candidate_id"] = line_to_id.get(int(duplicate["of_line"]), "")
    return created


def _bind_created(processed: Dict[str, Any],
                  commit: Mapping[str, Any]) -> List[Dict[str, Any]]:
    by_hash = {
        str(view.get("change_hash") or ""): view
        for view in commit.get("created") or []
        if isinstance(view, Mapping)
    }
    line_to_id: Dict[int, str] = {}
    created: List[Dict[str, Any]] = []
    for spec in processed["accepted"]:
        change = spec["change"]
        view = by_hash.get(str(change["change_hash"]))
        if view is None:
            processed["rejected"].append(_rejected(
                spec["line"], spec["segment_id"], change["base_hash"],
                "candidate_rejected",
                "candidate staging rejected this change", stale=False))
            continue
        row = _candidate_row(
            view, line=spec["line"], segment_id=spec["segment_id"],
            pair=spec["pair"])
        created.append(row)
        line_to_id[spec["line"]] = str(row.get("candidate_id") or "")
    for duplicate in processed["duplicates"]:
        if not duplicate.get("candidate_id") and duplicate.get("of_line"):
            duplicate["candidate_id"] = line_to_id.get(int(duplicate["of_line"]), "")
    return created


def _validation_report(job_id: str, resolved: Path) -> Dict[str, Any]:
    view = validate_view(job_id, resolved)
    return {
        "schema_version": 1,
        "command": "validate",
        "data_dir": str(resolved),
        **view,
    }


def _result(job_id: str, resolved: Path, processed: Mapping[str, Any], *,
            dry_run: bool) -> Dict[str, Any]:
    validation = _validation_report(job_id, resolved)
    created = [dict(row) for row in processed.get("created") or []]
    rejected = [dict(row) for row in processed.get("rejected") or []]
    duplicates = [dict(row) for row in processed.get("duplicates") or []]
    target = f"gui:{job_id}/{GUI_TARGET_SUFFIX}"
    return {
        "job_id": job_id,
        "dry_run": bool(dry_run),
        "needs_human": True,
        "status": "dry_run" if dry_run else "needs_human",
        "next_action": target,
        "gui_target": target,
        "created_count": len(created),
        "accepted_count": len(created),
        "rejected_count": len(rejected),
        "duplicate_count": len(duplicates),
        "created": created,
        "accepted": created,
        "would_create": created if dry_run else [],
        "rejected": rejected,
        "duplicates": duplicates,
        "validation": validation,
        "validation_status": str(validation.get("status") or ""),
        "blocking_count": int(validation.get("blocking_count") or 0),
        "can_deliver": bool(validation.get("can_deliver")),
        "issues": list(validation.get("issues") or []),
    }


def propose_changes(job_id: str, data_dir: Path, changes_path: Any = None, *,
                    dry_run: bool = False, content: Any = None,
                    changes: Any = None) -> Dict[str, Any]:
    """Validate a changeset and import valid changes as pending candidates."""
    if content is None and changes is not None:
        content = changes
    kwargs: Dict[str, Any] = {"dry_run": dry_run,
                              "source": _operations.SOURCE_CLI}
    if content is not None:
        kwargs["content"] = content
    return _operations.submit_changeset(
        job_id, data_dir, changes_path, **kwargs)


def _propose_changes_impl(job_id: str, data_dir: Path,
                          changes_path: Any = None, *,
                          dry_run: bool = False,
                          source: str = _operations.SOURCE_CLI,
                          content: Any = None,
                          changes: Any = None) -> Dict[str, Any]:
    """Validate a changeset and import valid changes as pending candidates."""
    job_id = require_job_id(job_id)
    if content is None and changes is not None:
        content = changes
    resolved = pin_data_dir(data_dir)
    if content is None and changes_path is not None \
            and not isinstance(changes_path, (str, Path)):
        content = changes_path
        changes_path = None
    if content is not None:
        entries = parse_changes_content(content, resolved)
    else:
        entries = parse_changes_file(changes_path, resolved)
    job_id, state = _state_or_raise(job_id, resolved)
    processed = _process_entries(job_id, state, entries, build_drafts=True)
    if dry_run:
        processed["created"] = _preview_created(job_id, state, processed)
        return _result(job_id, resolved, processed, dry_run=True)
    if not processed["drafts"]:
        return _result(job_id, resolved, processed, dry_run=False)

    from folith.store_lock import StoreLockTimeout  # noqa: PLC0415

    core = _core()
    try:
        with core.job_state_mutation_lock(job_id):
            fresh = core.load_job_state(job_id)
            if not isinstance(fresh, dict):
                raise JobNotFoundError(f"任务 {job_id} 不存在。")
            processed = _process_entries(job_id, fresh, entries, build_drafts=True)
            if processed["drafts"]:
                first_author = str(processed["drafts"][0].get("author") or "changeset")
                segment_ids = {
                    spec["change"]["change_hash"]: spec["segment_id"]
                    for spec in processed["accepted"]
                }
                operation = _operations.propose_operation_metadata(
                    rejected_count=len(processed["rejected"]),
                    duplicate_count=len(processed["duplicates"]),
                    segment_ids=segment_ids,
                    source=source,
                )
                commit = core.commit_candidates(
                    job_id, processed["drafts"], actor=first_author,
                    audit_candidates=True, audit_source=source,
                    operation=operation)
                processed["created"] = _bind_created(processed, commit)
            else:
                processed["created"] = []
    except StoreLockTimeout as exc:
        recovery = (propose_command(
            job_id, resolved, Path(changes_path).expanduser().resolve(),
            dry_run=dry_run)
            if isinstance(changes_path, (str, Path))
            else schema_command("propose", resolved))
        raise _fail(
            "lock_timeout", str(exc),
            hint="任务正被其他操作占用，请稍后重试同一变更集命令。",
            next_command=recovery) from exc
    except RuntimeError as exc:
        message = str(exc)
        if "后台处理" in message or "正在运行" in message:
            raise _fail(
                "job_busy", message,
                hint="等待当前运行结束后再提交变更集。",
                next_command=status_command(job_id, resolved)) from exc
        raise
    return _result(job_id, resolved, processed, dry_run=False)


def _parse_selected(raw: Any, preview: Mapping[str, Any]) -> Optional[List[int]]:
    changes = {int(row.get("index")) for row in preview.get("changes") or []
               if isinstance(row, Mapping) and isinstance(row.get("index"), int)}
    indexes = sorted(changes)
    if raw is None:
        return indexes
    values: List[Any]
    if isinstance(raw, str):
        values = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        values = list(raw)
    if not values:
        raise _fail("invalid_arguments", "没有选择任何要回修的段落。",
                    hint="省略 --segments 回修预览中的全部可修改段落，或用 0,2 指定段落下标。",
                    next_command="folith findings")
    wanted: List[int] = []
    for value in values:
        try:
            index = int(value)
        except (TypeError, ValueError) as exc:
            raise _fail("invalid_arguments", f"段落下标无效：{value!r}",
                        hint="--segments 接受 0 起始的逗号分隔整数。",
                        next_command="folith findings") from exc
        if index not in wanted:
            wanted.append(index)
    unknown = [index for index in wanted if index not in changes]
    if unknown:
        raise _fail("invalid_arguments",
                    "所选段落不在可修改预览中：" + "、".join(str(item) for item in unknown),
                    hint="重新用 findings 查看建议，只选择预览 changes 中的段落下标。",
                    next_command="folith findings")
    return sorted(wanted)


def propose_repair(job_id: str, data_dir: Path, repair_id: str, *,
                   selected: Any = None, dry_run: bool = False) -> Dict[str, Any]:
    """Preview or apply one human-confirmed consistency repair suggestion."""
    from folith import command_line as _command_line  # noqa: PLC0415
    from folith.application import operations as _operations  # noqa: PLC0415

    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    _job, state = _state_or_raise(job_id, resolved)
    wanted_id = str(repair_id or "").strip()
    if not wanted_id:
        raise _fail("invalid_arguments", "缺少 --repair-id 一致性回修建议 ID。",
                    hint="先用 folith findings JOB --json 查看 repair_suggestions 中的 repair_id。",
                    next_command=_command_line.findings_command(job_id, resolved))
    try:
        preview = _operations.preview_consistency_repair(
            job_id, wanted_id, state=state, source=_operations.SOURCE_CLI)
        chosen = _parse_selected(selected, preview)
    except ValueError as exc:
        raise _fail(
            "invalid_operation", str(exc),
            hint="重新运行 findings 查看最新的回修建议。",
            next_command=_command_line.findings_command(job_id, resolved)) from exc
    row_by_index = {int(row["index"]): dict(row) for row in preview.get("changes") or []
                    if isinstance(row, Mapping) and isinstance(row.get("index"), int)}
    planned = [row_by_index[index] for index in chosen or []]
    changed = 0
    indexes: List[int] = []
    skipped = 0
    if not dry_run:
        try:
            result = _operations.apply_consistency_repair(
                job_id, preview, chosen, actor="cli", confirmed=True,
                source=_operations.SOURCE_CLI)
        except (RuntimeError, ValueError) as exc:
            raise _fail(
                "invalid_operation", str(exc) or type(exc).__name__,
                hint="译文或建议在预览后变化时不会覆盖；请重新查看回修建议。",
                next_command=_command_line.findings_command(job_id, resolved)) from exc
        changed = int(result.get("changed") or 0)
        indexes = list(result.get("indexes") or [])
        skipped = int(result.get("skipped") or 0)
    validation = _validation_report(job_id, resolved)
    target = f"gui:{job_id}/{GUI_TARGET_SUFFIX}"
    return {
        "job_id": job_id,
        "dry_run": bool(dry_run),
        "mode": "consistency_repair",
        "repair_id": wanted_id,
        "kind": str(preview.get("kind") or ""),
        "source": str(preview.get("source") or ""),
        "preferred_target": str(preview.get("preferred_target") or ""),
        "preview": preview,
        "selected": chosen,
        "would_change": planned,
        "changed": changed,
        "indexes": indexes,
        "skipped": skipped,
        "needs_human": True,
        "status": "dry_run" if dry_run else "needs_human",
        "next_action": target,
        "gui_target": target,
        "created_count": 0,
        "accepted_count": 0,
        "rejected_count": 0,
        "duplicate_count": 0,
        "created": [],
        "accepted": [],
        "would_create": [],
        "rejected": [],
        "duplicates": [],
        "validation": validation,
        "validation_status": str(validation.get("status") or ""),
        "blocking_count": int(validation.get("blocking_count") or 0),
        "can_deliver": bool(validation.get("can_deliver")),
        "issues": list(validation.get("issues") or []),
    }


def _parse_compress_segments(raw: Any, total_pairs: int, resolved: Path) -> Optional[List[int]]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    values = [part.strip() for part in raw.split(",") if part.strip()] if isinstance(raw, str) else list(raw)
    if not values:
        raise _fail(
            "invalid_arguments",
            "没有选择任何要压缩的段落。",
            hint="省略 --segments 处理全部符合条件的超长段，或用 0,2 指定 0 起始段落下标。",
            next_command=schema_command("propose", resolved),
        )
    out: List[int] = []
    for item in values:
        try:
            idx = int(item)
        except (TypeError, ValueError) as exc:
            raise _fail(
                "invalid_arguments",
                f"段落下标无效：{item!r}",
                hint="--segments 接受 0 起始的逗号分隔整数。",
                next_command=schema_command("propose", resolved),
            ) from exc
        if idx < 0 or idx >= total_pairs:
            raise _fail(
                "invalid_arguments",
                f"段落下标越界：{idx}（共 {total_pairs} 段）。",
                hint=f"请提供 0 到 {max(0, total_pairs - 1)} 之间的段落下标。",
                next_command=schema_command("propose", resolved),
            )
        if idx not in out:
            out.append(idx)
    return sorted(out)


def _resolve_compress_connection(
    state: Mapping[str, Any],
    resolved: Path,
    connection: Optional[str] = None,
) -> Tuple[str, str, str]:
    from folith.application.cli_run import (  # noqa: PLC0415
        DEFAULT_TARGET_LANG,
        SettingsSources,
        _connection_view,
        _contract,
        _resolve_role_targets,
        connections_command,
    )

    targets = _resolve_role_targets(connection=connection, data_dir=resolved)
    conn = _connection_view(targets)
    vals = dict(conn.get("values") or {})
    target_lang = str(state.get("target_lang") or DEFAULT_TARGET_LANG).strip() or DEFAULT_TARGET_LANG
    sources = SettingsSources(
        explicit={"target_lang": target_lang},
        provider_profile=vals,
    )
    contract = _contract(sources)
    if contract.connection_problem():
        raise _fail(
            "connection_missing",
            f"连接不可用：{contract.connection_problem()}",
            hint="在桌面端补全连接后重试。",
            next_command=connections_command(resolved),
        )
    provider = str(vals.get("provider") or "").strip()
    api_key = str(vals.get("api_key") or "").strip()
    model = str(vals.get("model") or "").strip()
    return provider, api_key, model


def propose_compress_overlong(
    job_id: str,
    data_dir: Path,
    *,
    selected: Any = None,
    dry_run: bool = False,
    connection: Optional[str] = None,
    call_llm_fn: Any = None,
) -> Dict[str, Any]:
    """Plan or generate compression candidates for over-length tabular segments."""
    from folith.tabular import compress as tab_compress  # noqa: PLC0415

    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    job_id, state = _state_or_raise(job_id, resolved)
    pairs = list(state.get("pairs") or [])
    chosen = _parse_compress_segments(selected, len(pairs), resolved)

    core = _core()
    source_bytes = core.load_source(job_id)
    try:
        plan = tab_compress.plan_overlong_compression(
            state, source_bytes or b"", selected_segments=chosen
        )
    except ValueError as exc:
        raise _fail(
            "invalid_operation",
            str(exc),
            hint="超长压缩仅适用于含长度上限列的表格任务。",
            next_command=status_command(job_id, resolved),
        ) from exc

    provider = ""
    api_key = ""
    model = ""
    if not dry_run and plan["eligible_count"] > 0 and call_llm_fn is None:
        provider, api_key, model = _resolve_compress_connection(state, resolved, connection=connection)

    res = tab_compress.compress_overlong_segments(
        job_id,
        selected_segments=chosen,
        dry_run=bool(dry_run),
        provider=provider,
        api_key=api_key,
        model=model,
        actor="cli",
        source=_operations.SOURCE_CLI,
        call_llm_fn=call_llm_fn,
    )

    fresh_state = core.load_job_state(job_id) or state
    fresh_pairs, _seg_map = _segments_by_id(job_id, fresh_state)
    created_rows: List[Dict[str, Any]] = []
    for view in res.get("created") or []:
        idx = view.get("segment_index")
        pair = fresh_pairs[idx] if isinstance(idx, int) and 0 <= idx < len(fresh_pairs) else None
        seg_id = (
            _segment_id(job_id, idx, pair)
            if pair is not None and isinstance(idx, int)
            else str(view.get("segment_uid") or "")
        )
        created_rows.append(_candidate_row(view, line=None, segment_id=seg_id, pair=pair))

    rejected_rows: List[Dict[str, Any]] = []
    for item in res.get("rejected_items") or []:
        idx = item.get("segment_index")
        pair = fresh_pairs[idx] if isinstance(idx, int) and 0 <= idx < len(fresh_pairs) else None
        seg_id = (
            _segment_id(job_id, idx, pair)
            if pair is not None and isinstance(idx, int)
            else str(item.get("unit_id") or "")
        )
        reason_code = str(item.get("reason") or "rejected")
        detail = reason_code
        if reason_code == "still_over_length":
            detail = (
                f"压缩后仍超限（{item.get('after_length')}/{item.get('max_length')}），"
                f"单元 {item.get('unit_id')} 需人工精简"
            )
        rejected_rows.append({
            "line": 0,
            "segment_id": seg_id,
            "code": reason_code,
            "reason": detail,
        })

    validation = _validation_report(job_id, resolved)
    target = f"gui:{job_id}/{GUI_TARGET_SUFFIX}"
    return {
        "job_id": job_id,
        "dry_run": bool(dry_run),
        "mode": "compress_overlong",
        "needs_human": True,
        "status": "dry_run" if dry_run else "needs_human",
        "next_action": target,
        "gui_target": target,
        "created_count": len(created_rows),
        "accepted_count": len(created_rows),
        "rejected_count": len(rejected_rows),
        "duplicate_count": 0,
        "created": created_rows,
        "accepted": created_rows,
        "would_create": [],
        "rejected": rejected_rows,
        "duplicates": [],
        "selected": chosen or [],
        "skipped": int(res.get("skipped_count") or 0),
        "over_length_total": int(res.get("over_length_total") or 0),
        "eligible_count": int(res.get("eligible_count") or 0),
        "estimated_calls": int(res.get("estimated_calls") or 0),
        "llm_calls": int(res.get("llm_calls") or 0),
        "skipped_by_reason": dict(res.get("skipped_by_reason") or {}),
        "rejected_by_reason": dict(res.get("rejected_by_reason") or {}),
        "still_over_length_count": int(res.get("still_over_length_count") or 0),
        "still_over_length_unit_ids": list(res.get("still_over_length_unit_ids") or []),
        "validation": validation,
        "validation_status": str(validation.get("status") or ""),
        "blocking_count": int(validation.get("blocking_count") or 0),
        "can_deliver": bool(validation.get("can_deliver")),
        "issues": list(validation.get("issues") or []),
    }


def candidates_view(job_id: str, data_dir: Path) -> Dict[str, Any]:
    """Read-only projection of all candidate records for one task."""
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    job_id, state = _state_or_raise(job_id, resolved)
    from folith import translation_candidates as _candidates  # noqa: PLC0415

    pairs, _segment_map = _segments_by_id(job_id, state)
    rows: List[Dict[str, Any]] = []
    for record in _candidates.candidate_records(state):
        index = _candidates.resolve_segment_index(state, record)
        pair = (pairs[index]
                if isinstance(index, int) and 0 <= index < len(pairs) else None)
        segment_id = (_segment_id(job_id, index, pair)
                      if pair is not None and isinstance(index, int)
                      else str(record.get("segment_uid") or ""))
        view = _candidates.public_view(record, pair=pair)
        rows.append(_candidate_row(view, line=None, segment_id=segment_id, pair=pair))
    return {
        "job_id": job_id,
        "count": len(rows),
        "pending_count": sum(1 for row in rows
                             if str(row.get("status") or "") == _candidates.STATUS_PENDING),
        "candidates": rows,
    }
