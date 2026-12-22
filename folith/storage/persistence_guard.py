"""Strict read classification shared by small whole-file JSON stores.

Read-only callers may keep returning an empty view for every failure.  A writer
must not use that tolerant view as the base of a whole-file replacement:

* missing file -> ``MISSING`` (an empty baseline);
* read error -> propagate untouched, so the original file is never replaced;
* decode/shape error -> move the damaged file to an unused ``.corrupt[.N]``
  sibling (never overwriting an existing backup) and treat the baseline as
  missing.
"""
from __future__ import annotations

import errno
import json
from pathlib import Path

from folith.storage import atomic_file as _atomic_file

MISSING = object()
CORRUPT_BACKUP_SUFFIX = ".corrupt"


class ContentCorrupt(ValueError):
    """The existing file exists but cannot be decoded/shaped as expected."""


def _is_missing(exc):
    return (isinstance(exc, FileNotFoundError)
            or getattr(exc, "errno", None) == errno.ENOENT)


def read_bytes_for_write(path):
    """Return the existing bytes, or ``MISSING`` only for a missing file."""
    try:
        return _atomic_file.read_shared_bytes(path)
    except OSError as exc:
        if _is_missing(exc):
            return MISSING
        raise


def decode_json_for_write(payload, *, loads=None, validate=None):
    """Decode *payload* or raise :class:`ContentCorrupt`."""
    try:
        value = (loads(payload) if loads is not None
                 else json.loads(payload.decode("utf-8")))
        if validate is not None and not validate(value):
            raise ValueError("unexpected JSON shape")
    except ContentCorrupt:
        raise
    except (ValueError, UnicodeError, TypeError) as exc:
        raise ContentCorrupt(str(exc)) from exc
    return value


def read_existing_json_for_write(path, *, loads=None, validate=None):
    """Return existing decoded JSON, ``MISSING``, or raise on read/corrupt."""
    payload = read_bytes_for_write(path)
    if payload is MISSING:
        return MISSING
    return decode_json_for_write(payload, loads=loads, validate=validate)


def backup_corrupt(path, suffix=CORRUPT_BACKUP_SUFFIX):
    """Rename *path* to an unused ``<name><suffix>[.N]`` sibling."""
    path = Path(path)
    candidate = path.with_name(path.name + suffix)
    counter = 0
    while candidate.exists():
        counter += 1
        candidate = path.with_name(f"{path.name}{suffix}.{counter}")
    path.rename(candidate)
    return candidate


def recover_existing_json_for_write(path, *, loads=None, validate=None):
    """Read existing JSON for a writer, backing up corrupt content first."""
    try:
        return read_existing_json_for_write(path, loads=loads,
                                            validate=validate)
    except ContentCorrupt:
        backup_corrupt(path)
        return MISSING
