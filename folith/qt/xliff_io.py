"""Worker-thread entry points for importing and exporting bilingual files."""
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
            i18n.tr("双语文件（XLIFF 1.2 / SDLXLIFF / MQXLIFF） ({v0})", v0=bilingual))


def bilingual_filter() -> str:
    """Translated file-dialog filter for the bilingual-import entry (#526)."""
    from . import i18n

    bilingual = " ".join(f"*{item}" for item in sorted(BILINGUAL_SUFFIXES))
    return i18n.tr("双语文件（XLIFF 1.2 / SDLXLIFF / MQXLIFF） ({v0})", v0=bilingual)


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
    if dialect not in {"sdlxliff", "mqxliff"}:
        return False
    return confirmed_roundtrip(state, job_id)


def _mqxliff_namespace_confirmed(job_id: str | None) -> bool:
    """True only when *job_id*'s source declares the memoQ namespace on ``xliff`` or ``file``."""
    if not job_id:
        return False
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
    serialises the task's current translation state through ``xliff_writer``.
    """
    from folith import xliff_writer

    return xliff_writer.export_task(job_id, destination)
