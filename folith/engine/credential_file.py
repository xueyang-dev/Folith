"""Create credential files owner-only from the moment of creation.

write_text() + chmod() leaves a plaintext window under a permissive umask.
Here each write uses a fresh, exclusively-created temp file with mode 0600,
then atomically replaces the target. A stale .tmp from an earlier version is
never reused, so it cannot keep its old permissive mode. On Windows the POSIX
mode is advisory: an explicit, non-inheritable DACL is set on the temp file
before any secret is written (``folith.storage.windows_credential_dacl``).
A plain ``Path.replace`` (MoveFileEx) moves that DACL with the file, so every
subsequent replacement stays owner-only even in a permissive data directory.
"""
from __future__ import annotations

import json
import os
import pathlib
import tempfile

_WINDOWS = os.name == "nt"


def write_credential_json(path: pathlib.Path, payload: dict) -> None:
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp',
                                dir=str(path.parent))
    temp = pathlib.Path(name)
    handed_off = False
    try:
        if _WINDOWS:
            # Thin platform boundary; fail closed if the DACL cannot be set.
            from folith.storage.windows_credential_dacl import apply_owner_only_dacl
            apply_owner_only_dacl(temp)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handed_off = True
            handle.write(data)
        temp.replace(path)
    except BaseException:
        if not handed_off:
            os.close(fd)
        # Clean up only the file this call created; never touch the original.
        try:
            temp.unlink()
        except OSError:
            pass
        raise
