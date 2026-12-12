"""Worker-thread entry points for importing and exporting bilingual files."""
import os
import stat
import threading
from collections import OrderedDict
from pathlib import Path

from . import adapter


BILINGUAL_SUFFIXES = frozenset({".xlf", ".xliff", ".sdlxliff", ".mqxliff"})


def picker_filters(source_suffixes):
    """Two named filters instead of one mixed 'documents' list (#526).

    Kept here (next to the suffix contract) so both the dialog and tests read
    the same definition; every suffix in ``BILINGUAL_SUFFIXES`` is advertised.
    """
    from . import i18n

    documents = " ".join(f"*{item}" for item in sorted(source_suffixes))
    bilingual = " ".join(f"*{item}" for item in sorted(BILINGUAL_SUFFIXES))
    return (i18n.tr("文档 ({v0})", v0=documents),
            i18n.tr("双语文件（XLIFF 1.2 / 2.0 / SDLXLIFF / MQXLIFF） ({v0})", v0=bilingual))


def bilingual_filter() -> str:
    """Translated file-dialog filter for the bilingual-import entry (#526)."""
    from . import i18n

    bilingual = " ".join(f"*{item}" for item in sorted(BILINGUAL_SUFFIXES))
    return i18n.tr("双语文件（XLIFF 1.2 / 2.0 / SDLXLIFF / MQXLIFF） ({v0})", v0=bilingual)


def import_file(path: str, *, project_id: str | None = None,
                roundtrip: bool | None = None) -> dict:
    source = Path(path).expanduser()
    if source.stat().st_size > adapter.MAX_SOURCE_BYTES:
        raise ValueError("双语文件超过大小限制。")
    with source.open("rb") as stream:
        payload = stream.read(adapter.MAX_SOURCE_BYTES + 1)
    if len(payload) > adapter.MAX_SOURCE_BYTES:
        raise ValueError("双语文件超过大小限制。")
    if roundtrip is None:
        return adapter.core.import_xliff_task(source.name, payload, project_id=project_id)
    return adapter.core.import_xliff_task(
        source.name, payload, project_id=project_id, roundtrip=roundtrip)


def import_files(paths: list[str], *, project_id: str | None = None) -> list[dict]:
    results = []
    for path in paths:
        try:
            results.append({"result": import_file(path, project_id=project_id), "error": ""})
        except Exception as exc:
            results.append({"result": None, "path": path, "error": str(exc)})
    return results


def export_file(job_id: str, destination: str, *, write_targets: bool = False) -> dict:
    return adapter.core.export_xliff_task(job_id, destination, write_targets=write_targets)


def confirmed_roundtrip(state: dict | None, job_id: str | None = None) -> bool:
    """Persisted ``roundtrip is True``, narrowed for MQXLIFF by a live namespace check.

    SDLXLIFF keeps the CX-126 rule: only an explicit ``True`` counts. MQXLIFF
    additionally requires the stored source to declare the real memoQ
    namespace, the same pair of checks ``export_xliff_task`` uses. A missing
    flag, a spoofed note, or a file that never declared the namespace does not.

    The namespace half is a bounded ``(job_id, mtime_ns, size)`` cache. Warm it
    with :func:`warm_roundtrip` on a worker thread; a later GUI-thread call then
    only stats ``source.bin`` and does not read or parse it.
    """
    meta = (state or {}).get("xliff") or {}
    if meta.get("roundtrip") is not True:
        return False
    if meta.get("dialect") != "mqxliff":
        return True
    return _mqxliff_namespace_confirmed(job_id)


def can_write_targets(state: dict | None, job_id: str | None = None) -> bool:
    """Return True when bilingual target write-back is enabled for *state*."""
    meta = (state or {}).get("xliff") or {}
    dialect = meta.get("dialect", "")
    if dialect == "xliff12":
        return True
    if dialect == "xliff20":
        return confirmed_roundtrip(state, job_id)
    if dialect not in {"sdlxliff", "mqxliff"}:
        return False
    return confirmed_roundtrip(state, job_id)


def warm_roundtrip(state: dict | None, job_id: str | None = None) -> bool:
    """Fill the MQXLIFF namespace cache off the GUI thread.

    ``open_job`` calls this from its TaskRunner ``read()``. Returns the same
    answer as :func:`confirmed_roundtrip`.
    """
    return confirmed_roundtrip(state, job_id)


def sync_delivery_bilingual(delivery, state: dict | None, job_id: str | None = None) -> None:
    """Apply bilingual export controls from a state the worker already loaded.

    Safe on the GUI thread once :func:`warm_roundtrip` has run: the namespace
    answer is a cache hit, not a source read or an XML parse.
    """
    meta = (state or {}).get("xliff") or {}
    delivery.set_bilingual_dialect(
        meta.get("dialect", ""), roundtrip=confirmed_roundtrip(state, job_id))
    delivery.set_any_xliff_availability(len((state or {}).get("pairs") or []))


#: Signature cache for the memoQ namespace check. The key is the source file's
#: identity, not the parsed bytes, so a GUI-thread hit never opens the file.
_NS_CACHE_MAX = 32
_NS_CACHE: OrderedDict[tuple[str, int, int], bool] = OrderedDict()
_NS_CACHE_LOCK = threading.Lock()


def _source_signature(job_id: str) -> tuple[int, int] | None:
    """``(st_mtime_ns, st_size)`` of ``source.bin``, or None when it is not a file.

    No on-disk file (including a test that monkeypatches ``load_source`` without
    writing ``source.bin``) must not be cached: the bytes are not tied to a
    signature and the next call may return something else.
    """
    try:
        path = Path(adapter.core.job_dir(job_id)) / "source.bin"
    except (OSError, TypeError, ValueError):
        return None
    try:
        stamp = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(stamp.st_mode):
        return None
    return stamp.st_mtime_ns, stamp.st_size


def _cached_namespace(key: tuple[str, int, int]) -> bool | None:
    with _NS_CACHE_LOCK:
        if key not in _NS_CACHE:
            return None
        _NS_CACHE.move_to_end(key)
        return _NS_CACHE[key]


def _store_namespace(key: tuple[str, int, int], confirmed: bool) -> None:
    with _NS_CACHE_LOCK:
        _NS_CACHE[key] = confirmed
        _NS_CACHE.move_to_end(key)
        while len(_NS_CACHE) > _NS_CACHE_MAX:
            _NS_CACHE.popitem(last=False)


def _mqxliff_namespace_confirmed(job_id: str | None) -> bool:
    """True only when *job_id*'s source declares the memoQ namespace on ``xliff`` or ``file``."""
    if not job_id:
        return False
    signature = _source_signature(job_id)
    if signature is not None:
        cached = _cached_namespace((job_id, *signature))
        if cached is not None:
            return cached
    confirmed = _namespace_in_source(job_id)
    # Drop the result when the file moved during the read, and never remember a
    # payload that did not come from source.bin.
    if signature is not None and _source_signature(job_id) == signature:
        _store_namespace((job_id, *signature), confirmed)
    return confirmed


def _namespace_in_source(job_id: str) -> bool:
    payload = adapter.core.load_source(job_id)
    if not isinstance(payload, (bytes, bytearray)) or not payload:
        return False
    from folith.interop.mqxliff import document_declares_mq_xmlns
    from folith.interop.xliff12 import parse_xliff12

    try:
        document = parse_xliff12(bytes(payload))
    except ValueError:
        return False
    return bool(document_declares_mq_xmlns(document))


def export_any_file(job_id: str, destination: str) -> dict:
    """#526: export any task as a fresh XLIFF 1.2 file (generated, not original).

    Unlike :func:`export_file` this works for DOCX/EPUB/PDF/TXT/MD tasks: it
    serialises the task's current translation state through
    ``folith.interop.xliff_writer``.
    """
    from folith.interop import xliff_writer

    return xliff_writer.export_task(job_id, destination)
