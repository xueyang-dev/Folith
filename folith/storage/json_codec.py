"""Compact UTF-8 JSON for task persistence, with a legacy stdlib fallback."""
from __future__ import annotations

import json
from typing import Any

try:
    import orjson
except ImportError:  # The source install can run without the accelerator.
    orjson = None

COMPACT_JSON = {"ensure_ascii": False, "separators": (",", ":")}

# orjson can decode an out-of-range integer as a rounded float. Detect the
# possible tokens before using it. Runs inside strings only cause a fallback.
_DIGITS = bytes.maketrans(b"123456789", b"000000000")
_WIDE_INTEGER = b"0" * 19
_SCAN_BYTES = 256 * 1024


def loads(payload: bytes, *, utf8_only: bool = False) -> Any:
    if orjson is not None and not any(
            _WIDE_INTEGER in payload[start:start + _SCAN_BYTES + len(_WIDE_INTEGER) - 1].translate(_DIGITS)
            for start in range(0, len(payload), _SCAN_BYTES)):
        try:
            return orjson.loads(payload)
        except orjson.JSONDecodeError:
            # Legacy Python JSON includes NaN, Infinity and escaped surrogates.
            pass
    return json.loads(payload.decode("utf-8") if utf8_only else payload)


def dumps(value: Any) -> bytes:
    if orjson is not None:
        try:
            encoded = orjson.dumps(
                value, option=(orjson.OPT_PASSTHROUGH_DATACLASS
                               | orjson.OPT_PASSTHROUGH_DATETIME
                               | orjson.OPT_PASSTHROUGH_SUBCLASS))
        except orjson.JSONEncodeError:
            # E.g. large integers and dicts with non-string keys.
            pass
        else:
            # Both None and non-finite floats become null with orjson.
            # Keep the legacy encoder for an ambiguous part of the snapshot.
            if b"null" not in encoded:
                return encoded
    return json.dumps(value, **COMPACT_JSON).encode("utf-8")
