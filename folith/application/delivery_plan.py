"""Which deliverables a task will produce, read from its saved choices only.

``working_export.working_export_plan`` answers the same question for the CLI, but
it reads the source document and artifact files.  The delivery page asks on every
refresh, so this module looks at the task state alone: cheap, and never writes.
"""
from __future__ import annotations

from typing import Any, Mapping

#: Delivery switch -> file name, in the order the page shows them.
_CONTENT_OUTPUTS: tuple[tuple[str, str], ...] = (
    ("deliver_plain_docx", "translation.docx"),
    ("deliver_original_docx", "original_format.docx"),
    ("deliver_pdf", "translation.pdf"),
    ("deliver_original_pdf", "original_layout.pdf"),
    ("deliver_epub", "translation.epub"),
    ("deliver_markdown", "translation.md"),
    ("deliver_original_tabular", "translation.tabular"),
    ("deliver_bilingual_docx", "bilingual.docx"),
    ("deliver_bilingual_epub", "bilingual.epub"),
    ("enable_annotate", "annotated_bilingual.docx"),
    ("deliver_jsonl", "bilingual.jsonl"),
    ("deliver_tmx", "memory.tmx"),
    ("deliver_terms_xlsx", "terms.xlsx"),
    ("deliver_tbx", "terms.tbx"),
)


def planned_outputs(state: Mapping[str, Any]) -> list[str]:
    """File names of the content outputs the next delivery is going to contain."""
    import core  # noqa: PLC0415 - keep this module import-light

    saved = state.get("delivery_config")
    if not isinstance(saved, dict) or not saved:
        # A task from before delivery choices existed gets the historical bundle.
        names = ["stage2_bilingual.docx"] if state.get("p2_done") else []
        if state.get("auto_terms"):
            names.append("auto_terms.xlsx")
        return names + ["terms.tbx", "memory.tmx", "bilingual.jsonl"]
    config = core.normalize_delivery_config(
        saved, enable_report=state.get("report_enabled", False),
        enable_annotate=state.get("enable_annotate", False))
    filename = str(state.get("filename") or "")
    names = []
    for key, name in _CONTENT_OUTPUTS:
        if not config.get(key):
            continue
        if key == "deliver_original_docx" and not core.original_format_docx_applicable(filename):
            continue
        if key == "deliver_original_pdf" and not filename.lower().endswith(".pdf"):
            continue
        if key == "deliver_markdown" and not filename.lower().endswith((".md", ".markdown")):
            continue
        if key == "deliver_original_tabular":
            from folith.tabular.export import tabular_asset_name  # noqa: PLC0415
            from folith.tabular.pipeline import is_tabular_filename  # noqa: PLC0415
            if not is_tabular_filename(filename):
                continue
            names.append(tabular_asset_name(filename))
            continue
        names.append(name)
    return names
