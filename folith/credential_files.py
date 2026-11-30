"""Canonical names of the on-disk credential files.

Both the owner-only writer (``folith.engine.credential_file``) and the legacy
directory importer must agree on this set: a credential file must never be
copied into a new data directory, where Windows ACLs would be inherited from
an arbitrary parent and pywin32-free DACL application would not be repeated.
Adding another credential file means adding it here once.
"""
from __future__ import annotations

import os
from fnmatch import fnmatchcase

PROVIDER_CONFIG_FILE = "provider_config.json"
OCR_ONLINE_CONFIG_FILE = "ocr_online_config.json"

#: Every plaintext credential file written through the shared owner-only writer.
CREDENTIAL_FILE_NAMES = (PROVIDER_CONFIG_FILE, OCR_ONLINE_CONFIG_FILE)

#: Operator copies (``*.bak``, ``*.old``, …) are anchored on a full canonical
#: name followed by a dot: ``notes.txt.bak`` and ``provider_config.json2`` are
#: ordinary files; ``provider_config.json.bak`` is still a credential.
CREDENTIAL_COPY_PATTERNS = tuple(f"{name}.*" for name in CREDENTIAL_FILE_NAMES)


def is_credential_name(name: str) -> bool:
    """One verdict for the backup exporter and the legacy directory importer.

    Both paths must exclude the exact credential names *and* their copies:
    ``shutil.copy2`` never carries a Windows DACL, so an imported copy would
    inherit whatever ACL its new parent grants.
    """
    # Windows filesystems are case-insensitive: keep the old backup-side
    # fnmatch.fnmatch behaviour there, without changing POSIX semantics.
    probe = name.lower() if os.name == "nt" else name
    return (probe in CREDENTIAL_FILE_NAMES
            or any(fnmatchcase(probe, pattern)
                   for pattern in CREDENTIAL_COPY_PATTERNS))
