"""Canonical names of the on-disk credential files.

Both the owner-only writer (``folith.engine.credential_file``) and the legacy
directory importer must agree on this set: a credential file must never be
copied into a new data directory, where Windows ACLs would be inherited from
an arbitrary parent and pywin32-free DACL application would not be repeated.
Adding another credential file means adding it here once.
"""
from __future__ import annotations

PROVIDER_CONFIG_FILE = "provider_config.json"
OCR_ONLINE_CONFIG_FILE = "ocr_online_config.json"

#: Every plaintext credential file written through the shared owner-only writer.
CREDENTIAL_FILE_NAMES = (PROVIDER_CONFIG_FILE, OCR_ONLINE_CONFIG_FILE)
