"""Lossless raw-ZIP XLSX reader and surgical writer (#1098).

Reads string cells (shared strings and inline strings) directly from OOXML
worksheet/sharedStrings XML and applies edits by surgically splicing only the
modified ``<c>`` cell elements (and appending new ``<si>`` entries to
``sharedStrings.xml`` when needed).  Never saves through ``openpyxl``:

- Empty edits return the exact input bytes unchanged.
- Non-empty edits rewrite only touched worksheet XMLs (and ``sharedStrings.xml``
  when a shared-string cell is modified).  All untouched ZIP entries (other
  sheets, styles, charts, drawings, comments, themes, etc.) are copied
  byte-for-byte identically in their original ZIP order.
- Inside a modified worksheet XML, untouched elements (rows, cells,
  ``<dataValidations>``, ``<conditionalFormatting>``, ``<mergeCells>``, etc.)
  remain byte-for-byte identical.
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from lxml import etree as LET

from .common import EditConflictError, EditSpec, Entry, ParseError, normalize_edits

#: Hard cap on actual decompressed bytes read from an XLSX archive (1 GiB).
MAX_DECOMPRESSED_BYTES: int = 1024 * 1024 * 1024

_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

_TAG_WORKBOOK_SHEETS = f"{{{_MAIN_NS}}}sheets"
_TAG_SHEET = f"{{{_MAIN_NS}}}sheet"
_TAG_SI = f"{{{_MAIN_NS}}}si"
_TAG_T = f"{{{_MAIN_NS}}}t"
_TAG_R = f"{{{_MAIN_NS}}}r"
_TAG_RPR = f"{{{_MAIN_NS}}}rPr"
_TAG_COLS = f"{{{_MAIN_NS}}}cols"
_TAG_COL = f"{{{_MAIN_NS}}}col"
_TAG_SHEET_DATA = f"{{{_MAIN_NS}}}sheetData"
_TAG_ROW = f"{{{_MAIN_NS}}}row"
_TAG_C = f"{{{_MAIN_NS}}}c"
_TAG_F = f"{{{_MAIN_NS}}}f"
_TAG_V = f"{{{_MAIN_NS}}}v"
_TAG_IS = f"{{{_MAIN_NS}}}is"
_TAG_MERGE_CELLS = f"{{{_MAIN_NS}}}mergeCells"
_TAG_MERGE_CELL = f"{{{_MAIN_NS}}}mergeCell"
_TAG_COMMENT = f"{{{_MAIN_NS}}}comment"
_TAG_TEXT = f"{{{_MAIN_NS}}}text"
_ATTR_R_ID = f"{{{_REL_NS}}}id"

_DTD_DECL_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_XML_ILLEGAL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_CELL_REF_RE = re.compile(r"^([A-Za-z]+)([1-9][0-9]*)$")
_SHEET_DATA_SPAN_RE = re.compile(
    r"<(?P<pfx>[A-Za-z_][\w.-]*:)?sheetData\b(?P<attrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'/])*)(?:/\s*>|>(?P<inner>.*?)</(?P=pfx)?sheetData>)",
    re.DOTALL,
)
_ROW_ELEM_RE = re.compile(
    r"<(?P<pfx>[A-Za-z_][\w.-]*:)?row\b(?P<attrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'/])*)(?:(?P<self>/\s*>)|>(?P<body>.*?)</(?P=pfx)?row>)",
    re.DOTALL,
)
_CELL_ELEM_RE = re.compile(
    r"<(?P<pfx>[A-Za-z_][\w.-]*:)?c\b(?P<attrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'/])*)(?:(?P<self>/\s*>)|>(?P<body>.*?)</(?P=pfx)?c>)",
    re.DOTALL,
)
_DIMENSION_RE = re.compile(
    r"<(?P<pfx>[A-Za-z_][\w.-]*:)?dimension\b(?P<attrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'/])*)(?P<tail>/?\s*>)",
    re.DOTALL,
)
_REF_ATTR_RE = re.compile(r"""(\bref\s*=\s*)(?:"([^"]+)"|'([^']+)')""")
_ROW_OPEN_OR_CELL_RE = re.compile(
    r"<(?P<rpfx>[A-Za-z_][\w.-]*:)?row\b(?P<rattrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'/])*)/?\s*>"
    r"|<(?P<cpfx>[A-Za-z_][\w.-]*:)?c\b(?P<cattrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'/])*)(?:/\s*>|>(?P<cbody>.*?)</(?P=cpfx)?c>)",
    re.DOTALL,
)
_ATTR_R_RE = re.compile(r"""\br\s*=\s*(?:"([^"]+)"|'([^']+)')""")
_SST_OPEN_RE = re.compile(r"<(?P<pfx>[A-Za-z_][\w.-]*:)?sst\b(?P<attrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'/])*)>", re.DOTALL)
_SST_CLOSE_RE = re.compile(r"</(?:[A-Za-z_][\w.-]*:)?sst\s*>")
_SST_SELF_CLOSE_RE = re.compile(r"<(?P<pfx>[A-Za-z_][\w.-]*:)?sst\b(?P<attrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'/])*)/\s*>", re.DOTALL)
_COUNT_ATTR_RE = re.compile(r"""(\bcount\s*=\s*)(?:"(\d+)"|'(\d+)')""")
_UNIQUE_COUNT_ATTR_RE = re.compile(r"""(\buniqueCount\s*=\s*)(?:"(\d+)"|'(\d+)')""")
_V_ELEM_RE = re.compile(
    r"<(?P<pfx>[A-Za-z_][\w.-]*:)?v\b[^>]*>.*?</(?P=pfx)?v>",
    re.DOTALL,
)
_IS_ELEM_RE = re.compile(
    r"<(?P<pfx>[A-Za-z_][\w.-]*:)?is\b[^>]*>.*?</(?P=pfx)?is>",
    re.DOTALL,
)
_XMLNS_DECL_RE = re.compile(r"""\s+xmlns(?::[A-Za-z_][\w.-]*)?=(?:"[^"]*"|'[^']*')""")

_COL_INT_CACHE: Dict[str, int] = {}
_INT_COL_CACHE: Dict[int, str] = {}


def _col_letters_to_int(letters: str) -> int:
    upper = letters.upper()
    cached = _COL_INT_CACHE.get(upper)
    if cached is not None:
        return cached
    val = 0
    for ch in upper:
        val = val * 26 + (ord(ch) - 64)
    _COL_INT_CACHE[upper] = val
    return val


def _int_to_col_letters(col: int) -> str:
    cached = _INT_COL_CACHE.get(col)
    if cached is not None:
        return cached
    n = col
    chars: List[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(65 + rem))
    out = "".join(reversed(chars))
    _INT_COL_CACHE[col] = out
    return out


def _split_cell_ref(ref: str) -> Tuple[int, int]:
    """Return ``(row, col)`` (1-based) for an A1 cell reference."""
    m = _CELL_REF_RE.match(ref)
    if not m:
        raise ParseError(f"Invalid cell reference: {ref!r}")
    return int(m.group(2)), _col_letters_to_int(m.group(1))


def _xml_parse(raw: bytes, *, context: str = "XML") -> LET._Element:
    if _DTD_DECL_RE.search(raw[:4096]):
        raise ParseError(f"External entities / DTD declarations are forbidden in {context}.")
    parser = LET.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=True,
        recover=False,
    )
    try:
        return LET.fromstring(raw, parser=parser)
    except LET.XMLSyntaxError as exc:
        raise ParseError(f"Malformed XML in {context}: {exc}") from exc


def _resolve_rel_target(source_part: str, target: str) -> str:
    cleaned = str(target or "").strip().replace("\\", "/")
    if not cleaned:
        return ""
    if cleaned.startswith("/"):
        return posixpath.normpath(cleaned.lstrip("/"))
    base = posixpath.dirname(source_part)
    return posixpath.normpath(posixpath.join(base, cleaned)) if base else posixpath.normpath(cleaned)


def _rels_path_for(part_path: str) -> str:
    directory = posixpath.dirname(part_path)
    basename = posixpath.basename(part_path)
    if directory:
        return f"{directory}/_rels/{basename}.rels"
    return f"_rels/{basename}.rels"


def _xml_escape_text(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\r", "&#13;")
    )


def _needs_xml_space_preserve(text: str) -> bool:
    if not text:
        return False
    if text[0].isspace() or text[-1].isspace():
        return True
    return "\n" in text or "\r" in text or "\t" in text or "  " in text


def _render_t_element(text: str, prefix: str = "") -> str:
    space_attr = ' xml:space="preserve"' if _needs_xml_space_preserve(text) else ""
    return f"<{prefix}t{space_attr}>{_xml_escape_text(text)}</{prefix}t>"


def _serialize_rpr_inner(rpr: Optional[LET._Element], prefix: str = "") -> str:
    if rpr is None:
        return ""
    raw = LET.tostring(rpr, encoding="unicode")
    raw = _XMLNS_DECL_RE.sub("", raw)
    if prefix:
        # Rewrite bare tags to match prefixed sheet/sst namespace if needed.
        raw = re.sub(r"<(/?)([A-Za-z_][\w.-]*)([\s/>])", rf"<\1{prefix}\2\3", raw)
    return raw


@dataclass(frozen=True, slots=True)
class _SharedStringItem:
    text: str
    rich_text: bool
    first_rpr_xml: str


@dataclass(frozen=True, slots=True)
class _SheetInfo:
    name: str
    index: int
    path: str
    state: str  # "visible" | "hidden" | "veryHidden"


def _extract_rich_container(el: LET._Element) -> Tuple[str, bool, str]:
    """Extract ``(text, rich_text, first_rpr_xml)`` from an ``<si>`` or ``<is>`` element."""
    runs = el.findall(_TAG_R)
    if runs:
        parts: List[str] = []
        rpr_signatures: Set[str] = set()
        first_rpr_xml = ""
        for idx, run in enumerate(runs):
            rpr = run.find(_TAG_RPR)
            rpr_xml = _serialize_rpr_inner(rpr) if rpr is not None else ""
            if idx == 0:
                first_rpr_xml = rpr_xml
            rpr_signatures.add(rpr_xml)
            t_el = run.find(_TAG_T)
            if t_el is not None and t_el.text:
                parts.append(t_el.text)
        rich = len(runs) > 1 or bool(first_rpr_xml)
        return "".join(parts), rich, first_rpr_xml
    t_el = el.find(_TAG_T)
    return (t_el.text or "") if t_el is not None else "", False, ""


class _BudgetedZip:
    """Read XLSX ZIP archive while enforcing an actual-read decompressed size cap."""

    def __init__(self, data: bytes, max_bytes: int = MAX_DECOMPRESSED_BYTES) -> None:
        if not isinstance(data, (bytes, bytearray)):
            raise ParseError("XLSX input must be bytes.")
        raw = bytes(data)
        if not raw:
            raise ParseError("Empty XLSX input.")
        if raw.startswith(_OLE2_MAGIC):
            raise ParseError("Encrypted or legacy Office compound file is not supported.")
        self.raw = raw
        self.max_bytes = max_bytes
        self.total_read = 0
        self.cache: Dict[str, bytes] = {}
        try:
            self.zf = zipfile.ZipFile(io.BytesIO(raw), "r")
        except (zipfile.BadZipFile, OSError) as exc:
            raise ParseError(f"Not a valid ZIP/XLSX archive: {exc}") from exc
        self.infolist: List[zipfile.ZipInfo] = self.zf.infolist()
        self.by_name: Dict[str, zipfile.ZipInfo] = {info.filename: info for info in self.infolist}

        # Reject encrypted entries or Office encryption containers up front.
        for info in self.infolist:
            if info.flag_bits & 0x1:
                self.close()
                raise ParseError(f"Encrypted ZIP entry is not supported: {info.filename}")
            lower = info.filename.lower()
            if lower in {"encryptioninfo", "encryptedpackage"} or lower.endswith("/encryptioninfo"):
                self.close()
                raise ParseError("Encrypted XLSX package is not supported.")

    def close(self) -> None:
        self.zf.close()

    def __enter__(self) -> "_BudgetedZip":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def has(self, name: str) -> bool:
        return name in self.by_name

    def read_entry(self, name: str) -> bytes:
        cached = self.cache.get(name)
        if cached is not None:
            return cached
        info = self.by_name.get(name)
        if info is None:
            raise ParseError(f"Missing required XLSX archive member: {name}")
        chunks: List[bytes] = []
        try:
            with self.zf.open(info, "r") as stream:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    self.total_read += len(chunk)
                    if self.total_read > self.max_bytes:
                        raise ParseError(
                            f"Decompressed XLSX size exceeds {self.max_bytes} byte limit."
                        )
                    chunks.append(chunk)
        except ParseError:
            raise
        except RuntimeError as exc:
            raise ParseError(f"Cannot read XLSX entry {name} (possibly encrypted): {exc}") from exc
        except (zipfile.BadZipFile, OSError, EOFError) as exc:
            raise ParseError(f"Corrupt XLSX entry {name}: {exc}") from exc
        blob = b"".join(chunks)
        self.cache[name] = blob
        return blob

    def verify_all_entries_within_budget(self) -> None:
        """Stream any unread ZIP entries to verify actual total decompressed size."""
        for info in self.infolist:
            if info.is_dir() or info.filename in self.cache:
                continue
            try:
                with self.zf.open(info, "r") as stream:
                    while True:
                        chunk = stream.read(65536)
                        if not chunk:
                            break
                        self.total_read += len(chunk)
                        if self.total_read > self.max_bytes:
                            raise ParseError(
                                f"Decompressed XLSX size exceeds {self.max_bytes} byte limit."
                            )
            except ParseError:
                raise
            except RuntimeError as exc:
                raise ParseError(
                    f"Cannot read XLSX entry {info.filename} (possibly encrypted): {exc}"
                ) from exc
            except (zipfile.BadZipFile, OSError, EOFError) as exc:
                raise ParseError(f"Corrupt XLSX entry {info.filename}: {exc}") from exc


def _parse_rels(bz: _BudgetedZip, rels_path: str) -> Dict[str, Tuple[str, str]]:
    """Return ``{rId: (type_uri, target)}`` for a ``.rels`` file (or empty dict)."""
    if not bz.has(rels_path):
        return {}
    root = _xml_parse(bz.read_entry(rels_path), context=rels_path)
    out: Dict[str, Tuple[str, str]] = {}
    for rel in root:
        rid = str(rel.get("Id") or "")
        rtype = str(rel.get("Type") or "")
        target = str(rel.get("Target") or "")
        if rid:
            out[rid] = (rtype, target)
    return out


def _locate_workbook(bz: _BudgetedZip) -> str:
    pkg_rels = _parse_rels(bz, "_rels/.rels")
    for _rid, (rtype, target) in pkg_rels.items():
        if rtype.rstrip("/").endswith("/officeDocument"):
            resolved = _resolve_rel_target("", target)
            if bz.has(resolved):
                return resolved
    if bz.has("xl/workbook.xml"):
        return "xl/workbook.xml"
    raise ParseError("Archive is not a valid XLSX workbook (missing workbook.xml).")


def _load_workbook_structure(
    bz: _BudgetedZip,
) -> Tuple[str, List[_SheetInfo], Optional[str]]:
    wb_path = _locate_workbook(bz)
    wb_root = _xml_parse(bz.read_entry(wb_path), context=wb_path)
    if not wb_root.tag.endswith("}workbook") and wb_root.tag != "workbook":
        raise ParseError("Root document is not a SpreadsheetML workbook.")
    wb_rels = _parse_rels(bz, _rels_path_for(wb_path))

    shared_strings_path: Optional[str] = None
    for _rid, (rtype, target) in wb_rels.items():
        if rtype.rstrip("/").endswith("/sharedStrings"):
            cand = _resolve_rel_target(wb_path, target)
            if bz.has(cand):
                shared_strings_path = cand
            break
    if shared_strings_path is None and bz.has("xl/sharedStrings.xml"):
        shared_strings_path = "xl/sharedStrings.xml"

    sheets: List[_SheetInfo] = []
    sheets_el = wb_root.find(_TAG_WORKBOOK_SHEETS)
    if sheets_el is None:
        raise ParseError("Workbook is missing <sheets> element.")
    for idx, sh in enumerate(sheets_el.findall(_TAG_SHEET)):
        name = str(sh.get("name") or "")
        rid = str(sh.get(_ATTR_R_ID) or "")
        state = str(sh.get("state") or "visible")
        if state not in {"visible", "hidden", "veryHidden"}:
            state = "visible"
        rel = wb_rels.get(rid)
        if rel is None:
            continue
        rtype, target = rel
        if not rtype.rstrip("/").endswith("/worksheet"):
            continue
        sheet_path = _resolve_rel_target(wb_path, target)
        if not bz.has(sheet_path):
            raise ParseError(f"Workbook references missing worksheet: {sheet_path}")
        sheets.append(_SheetInfo(name=name, index=idx, path=sheet_path, state=state))

    if not sheets:
        raise ParseError("Workbook contains no worksheets.")
    return wb_path, sheets, shared_strings_path


def _load_shared_strings(bz: _BudgetedZip, sst_path: Optional[str]) -> List[_SharedStringItem]:
    if sst_path is None or not bz.has(sst_path):
        return []
    root = _xml_parse(bz.read_entry(sst_path), context=sst_path)
    items: List[_SharedStringItem] = []
    for si in root.findall(_TAG_SI):
        text, rich, first_rpr_xml = _extract_rich_container(si)
        items.append(_SharedStringItem(text=text, rich_text=rich, first_rpr_xml=first_rpr_xml))
    return items


def _load_sheet_comments(bz: _BudgetedZip, sheet_path: str) -> Dict[str, str]:
    rels = _parse_rels(bz, _rels_path_for(sheet_path))
    comments: Dict[str, str] = {}
    for _rid, (rtype, target) in rels.items():
        if not rtype.rstrip("/").endswith("/comments"):
            continue
        cpath = _resolve_rel_target(sheet_path, target)
        if not bz.has(cpath):
            continue
        root = _xml_parse(bz.read_entry(cpath), context=cpath)
        for cm in root.iter(_TAG_COMMENT):
            ref = str(cm.get("ref") or "").strip().upper()
            if not ref:
                continue
            text_el = cm.find(_TAG_TEXT)
            if text_el is None:
                continue
            text, _rich, _rpr = _extract_rich_container(text_el)
            comments[ref] = text
    return comments


@dataclass(slots=True)
class SheetLayout:
    """Per-sheet visibility, merged ranges, and non-writable cell classification."""

    name: str
    sheet_hidden: bool
    hidden_col_ranges: List[Tuple[int, int]]
    hidden_rows: Set[int]
    merged_rects: List[Tuple[int, int, int, int]]
    formula_refs: Set[str]
    non_text_refs: Set[str]
    formula_rects: List[Tuple[int, int, int, int]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.formula_rects is None:
            self.formula_rects = []


def _parse_formula_rect(f_el: Any) -> Optional[Tuple[int, int, int, int]]:
    """Return inclusive ``(r1, c1, r2, c2)`` for ``<f t="array|dataTable" ref="...">``."""
    f_type = str(f_el.get("t") or "").strip()
    if f_type not in {"array", "dataTable"}:
        return None
    ref = str(f_el.get("ref") or "").strip()
    if not ref:
        return None
    if ":" in ref:
        tl, br = ref.split(":", 1)
        try:
            r1, c1 = _split_cell_ref(tl.strip())
            r2, c2 = _split_cell_ref(br.strip())
        except ParseError:
            return None
        return (min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2))
    try:
        r1, c1 = _split_cell_ref(ref)
    except ParseError:
        return None
    return (r1, c1, r1, c1)


def _in_rects(row_num: int, col_num: int, rects: Sequence[Tuple[int, int, int, int]]) -> bool:
    for r1, c1, r2, c2 in rects:
        if r1 <= row_num <= r2 and c1 <= col_num <= c2:
            return True
    return False


def is_col_hidden(col_1based: int, hidden_col_ranges: Sequence[Tuple[int, int]]) -> bool:
    """Return True when 1-based *col_1based* falls inside any hidden ``<col>`` range."""
    for lo, hi in hidden_col_ranges:
        if lo <= col_1based <= hi:
            return True
    return False


def _classify_non_string_cell_lock(c_el: Any, cell_type: Optional[str]) -> str:
    """Shared cell-element writeability classifier used by BOTH open and set_cells.

    Returns ``"target_formula"`` for formula cells, ``"target_non_text"`` for
    numbers/dates/booleans/errors/cached-formula-strings/unknown types, or ``""``
    for empty cells (``<c/>``, ``<c s="1"/>``, empty ``t="n"``).
    """
    if c_el.find(_TAG_F) is not None:
        return "target_formula"
    if cell_type in {"b", "e", "d", "str"}:
        return "target_non_text"
    if cell_type in (None, "n"):
        v_el = c_el.find(_TAG_V)
        if v_el is not None and (v_el.text or "").strip() != "":
            return "target_non_text"
        return ""
    return "target_non_text"


def target_cell_lock_reason(
    row_num: int,
    col_num: int,
    cell_ref: str,
    *,
    formula_refs: Set[str],
    non_text_refs: Set[str],
    merged_rects: Sequence[Tuple[int, int, int, int]],
    formula_rects: Sequence[Tuple[int, int, int, int]] = (),
) -> str:
    """Single source of truth for cell writeability shared by open_document and set_cells.

    Returns ``"target_merged"``, ``"target_formula"``, ``"target_non_text"``, or ``""``.
    """
    if merged_rects and _is_non_top_left_merged(row_num, col_num, merged_rects):
        return "target_merged"
    if cell_ref in formula_refs or (formula_rects and _in_rects(row_num, col_num, formula_rects)):
        return "target_formula"
    if cell_ref in non_text_refs:
        return "target_non_text"
    return ""


def _parse_sheet_entries_and_layout(
    sheet: _SheetInfo,
    sheet_xml: bytes,
    shared_strings: Sequence[_SharedStringItem],
    comments: Mapping[str, str],
) -> Tuple[List[Entry], SheetLayout]:
    root = _xml_parse(sheet_xml, context=sheet.path)

    # Hidden columns (from <cols><col ... hidden="1|true"/> — independent of whether cells are populated)
    hidden_col_ranges: List[Tuple[int, int]] = []
    cols_el = root.find(_TAG_COLS)
    if cols_el is not None:
        for col_el in cols_el.findall(_TAG_COL):
            if str(col_el.get("hidden") or "").lower() in {"1", "true"}:
                try:
                    cmin = int(col_el.get("min") or "0")
                    cmax = int(col_el.get("max") or "0")
                    if cmin > 0 and cmax >= cmin:
                        hidden_col_ranges.append((cmin, cmax))
                except ValueError:
                    pass

    # Merged cells
    merged_top_lefts: Dict[str, str] = {}
    merged_rects_with_ref: List[Tuple[int, int, int, int, str]] = []
    merged_rects: List[Tuple[int, int, int, int]] = []
    mc_el = root.find(_TAG_MERGE_CELLS)
    if mc_el is not None:
        for mc in mc_el.findall(_TAG_MERGE_CELL):
            ref = str(mc.get("ref") or "").strip()
            if ":" in ref:
                tl, br = ref.split(":", 1)
                try:
                    r1, c1 = _split_cell_ref(tl.strip())
                    r2, c2 = _split_cell_ref(br.strip())
                except ParseError:
                    continue
                tl_upper = tl.strip().upper()
                merged_top_lefts[tl_upper] = ref
                merged_rects_with_ref.append((r1, c1, r2, c2, ref))
                merged_rects.append((r1, c1, r2, c2))
            elif ref:
                try:
                    r1, c1 = _split_cell_ref(ref)
                except ParseError:
                    continue
                ref_upper = ref.upper()
                merged_top_lefts[ref_upper] = ref
                merged_rects_with_ref.append((r1, c1, r1, c1, ref))

    def _merged_range_for(row_idx: int, col_idx: int) -> Optional[str]:
        for r1, c1, r2, c2, rng in merged_rects_with_ref:
            if r1 <= row_idx <= r2 and c1 <= col_idx <= c2:
                return rng
        return None

    sheet_hidden = sheet.state in {"hidden", "veryHidden"}
    hidden_rows: Set[int] = set()
    formula_refs: Set[str] = set()
    formula_rects: List[Tuple[int, int, int, int]] = []
    non_text_refs: Set[str] = set()

    sheet_data = root.find(_TAG_SHEET_DATA)
    if sheet_data is None:
        return [], SheetLayout(
            name=sheet.name,
            sheet_hidden=sheet_hidden,
            hidden_col_ranges=hidden_col_ranges,
            hidden_rows=hidden_rows,
            merged_rects=merged_rects,
            formula_refs=formula_refs,
            non_text_refs=non_text_refs,
            formula_rects=formula_rects,
        )

    entries: List[Entry] = []
    implicit_row = 0

    for row_el in sheet_data.findall(_TAG_ROW):
        r_attr = row_el.get("r")
        if r_attr:
            try:
                row_idx = int(r_attr)
            except ValueError:
                row_idx = implicit_row + 1
        else:
            row_idx = implicit_row + 1
        implicit_row = row_idx
        row_hidden = str(row_el.get("hidden") or "").lower() in {"1", "true"}
        if row_hidden:
            hidden_rows.add(row_idx)
        implicit_col = 0

        for c_el in row_el.findall(_TAG_C):
            c_ref_raw = c_el.get("r")
            if c_ref_raw:
                c_ref = c_ref_raw.strip().upper()
                row_num, col_num = _split_cell_ref(c_ref)
                implicit_col = col_num
            else:
                implicit_col += 1
                row_num = row_idx
                col_num = implicit_col
                c_ref = f"{_int_to_col_letters(col_num)}{row_num}"

            # Formulas and cached formula results are NEVER translatable or writable entries.
            f_el = c_el.find(_TAG_F)
            if f_el is not None:
                formula_refs.add(c_ref)
                f_rect = _parse_formula_rect(f_el)
                if f_rect is not None:
                    formula_rects.append(f_rect)
                continue

            cell_type = c_el.get("t")
            if cell_type == "s":
                v_el = c_el.find(_TAG_V)
                if v_el is None or v_el.text is None:
                    continue
                try:
                    ss_idx = int(v_el.text.strip())
                except ValueError as exc:
                    raise ParseError(
                        f"Invalid shared string index {v_el.text!r} at {sheet.name}!{c_ref}"
                    ) from exc
                if not (0 <= ss_idx < len(shared_strings)):
                    raise ParseError(
                        f"Shared string index {ss_idx} out of range at {sheet.name}!{c_ref}"
                    )
                ss_item = shared_strings[ss_idx]
                text = ss_item.text
                rich_text = ss_item.rich_text
                first_rpr_xml = ss_item.first_rpr_xml
                extra_ss_idx: Optional[int] = ss_idx
            elif cell_type == "inlineStr":
                is_el = c_el.find(_TAG_IS)
                if is_el is None:
                    continue
                text, rich_text, first_rpr_xml = _extract_rich_container(is_el)
                extra_ss_idx = None
            else:
                lock_kind = _classify_non_string_cell_lock(c_el, cell_type)
                if lock_kind == "target_formula":
                    formula_refs.add(c_ref)
                elif lock_kind == "target_non_text":
                    non_text_refs.add(c_ref)
                continue

            s_attr = c_el.get("s")
            style_index = int(s_attr) if s_attr is not None and s_attr.isdigit() else None
            is_tl = c_ref in merged_top_lefts
            m_range = merged_top_lefts.get(c_ref) if is_tl else (
                _merged_range_for(row_num, col_num) if merged_rects_with_ref else None
            )

            meta: Dict[str, Any] = {
                "sheet": sheet.name,
                "sheet_index": sheet.index,
                "sheet_path": sheet.path,
                "cell": c_ref,
                "row": row_num,
                "col": col_num,
                "sheet_state": sheet.state,
                "sheet_hidden": sheet_hidden,
                "row_hidden": row_hidden,
                "col_hidden": is_col_hidden(col_num, hidden_col_ranges) if hidden_col_ranges else False,
                "merged_top_left": is_tl,
                "merged_range": m_range,
                "cell_type": cell_type,
                "rich_text": rich_text,
                "style_index": style_index,
            }
            if extra_ss_idx is not None:
                meta["_shared_string_index"] = extra_ss_idx
            if first_rpr_xml:
                meta["_first_rpr_xml"] = first_rpr_xml

            entries.append(
                Entry(
                    entry_id=f"{sheet.name}!{c_ref}",
                    start=col_num,
                    end=col_num,
                    source=text,
                    target="",
                    key=c_ref,
                    comment=comments.get(c_ref, ""),
                    line=row_num,
                    meta=meta,
                )
            )
    return entries, SheetLayout(
        name=sheet.name,
        sheet_hidden=sheet_hidden,
        hidden_col_ranges=hidden_col_ranges,
        hidden_rows=hidden_rows,
        merged_rects=merged_rects,
        formula_refs=formula_refs,
        non_text_refs=non_text_refs,
        formula_rects=formula_rects,
    )


def read_with_layout(data: bytes) -> Tuple[List[Entry], Dict[str, SheetLayout]]:
    """Read string entries AND per-sheet layout/lock metadata in a single XML pass."""
    with _BudgetedZip(data) as bz:
        _wb_path, sheets, sst_path = _load_workbook_structure(bz)
        shared_strings = _load_shared_strings(bz, sst_path)
        entries: List[Entry] = []
        layouts: Dict[str, SheetLayout] = {}
        for sheet in sheets:
            comments = _load_sheet_comments(bz, sheet.path)
            sheet_xml = bz.read_entry(sheet.path)
            sheet_entries, layout = _parse_sheet_entries_and_layout(
                sheet, sheet_xml, shared_strings, comments
            )
            entries.extend(sheet_entries)
            layouts[sheet.name] = layout
        bz.verify_all_entries_within_budget()
    return entries, layouts


def read(data: bytes) -> List[Entry]:
    """Read all translatable string cells from an XLSX workbook without openpyxl."""
    entries, _layouts = read_with_layout(data)
    return entries


def _build_si_xml(text: str, first_rpr_xml: str, prefix: str = "") -> str:
    t_xml = _render_t_element(text, prefix=prefix)
    if first_rpr_xml:
        rpr = first_rpr_xml
        if prefix:
            rpr = re.sub(r"<(/?)([A-Za-z_][\w.-]*)([\s/>])", rf"<\1{prefix}\2\3", rpr)
        return f"<{prefix}si><{prefix}r>{rpr}{t_xml}</{prefix}r></{prefix}si>"
    return f"<{prefix}si>{t_xml}</{prefix}si>"


def _build_is_inner_xml(text: str, first_rpr_xml: str, prefix: str = "") -> str:
    t_xml = _render_t_element(text, prefix=prefix)
    if first_rpr_xml:
        rpr = first_rpr_xml
        if prefix:
            rpr = re.sub(r"<(/?)([A-Za-z_][\w.-]*)([\s/>])", rf"<\1{prefix}\2\3", rpr)
        return f"<{prefix}r>{rpr}{t_xml}</{prefix}r>"
    return t_xml


def _patch_shared_strings_xml(
    sst_bytes: bytes,
    appended_items: Sequence[Tuple[str, str]],
) -> bytes:
    """Append new ``<si>`` elements to raw ``sharedStrings.xml`` preserving all existing entries."""
    if not appended_items:
        return sst_bytes
    text = sst_bytes.decode("utf-8")
    added = len(appended_items)

    # Self-closing empty <sst .../> case
    m_self = _SST_SELF_CLOSE_RE.search(text)
    if m_self and _SST_CLOSE_RE.search(text) is None:
        pfx = m_self.group("pfx") or ""
        attrs = m_self.group("attrs")
        attrs = _bump_sst_counts(attrs, added)
        new_sis = "".join(_build_si_xml(val, rpr, prefix=pfx) for val, rpr in appended_items)
        rebuilt = (
            text[: m_self.start()]
            + f"<{pfx}sst{attrs}>{new_sis}</{pfx}sst>"
            + text[m_self.end() :]
        )
        return rebuilt.encode("utf-8")

    m_open = _SST_OPEN_RE.search(text)
    m_close = _SST_CLOSE_RE.search(text)
    if m_open is None or m_close is None:
        raise ParseError("Malformed sharedStrings.xml: missing <sst> root tags.")

    pfx = m_open.group("pfx") or ""
    new_attrs = _bump_sst_counts(m_open.group("attrs"), added)
    new_sis = "".join(_build_si_xml(val, rpr, prefix=pfx) for val, rpr in appended_items)

    pieces = [
        text[: m_open.start()],
        f"<{pfx}sst{new_attrs}>",
        text[m_open.end() : m_close.start()],
        new_sis,
        text[m_close.start() :],
    ]
    return "".join(pieces).encode("utf-8")


def _bump_sst_counts(attrs: str, added: int) -> str:
    def _inc(m: re.Match[str]) -> str:
        num = int(m.group(2) or m.group(3))
        quote = '"' if m.group(2) is not None else "'"
        return f"{m.group(1)}{quote}{num + added}{quote}"

    attrs = _COUNT_ATTR_RE.sub(_inc, attrs, count=1)
    attrs = _UNIQUE_COUNT_ATTR_RE.sub(_inc, attrs, count=1)
    return attrs


def _patch_sheet_xml(
    sheet_bytes: bytes,
    cell_updates: Mapping[str, Tuple[str, str, str]],
) -> bytes:
    """Surgically splice only edited ``<c>`` elements inside ``<sheetData>``.

    ``cell_updates`` maps uppercase cell ref (e.g. ``"A1"``) to
    ``(cell_type, new_payload, first_rpr_xml)`` where ``new_payload`` is the
    new shared string index string (for ``"s"``) or new text (for ``"inlineStr"``).
    All untouched rows, cells, ``<dataValidations>``, ``<conditionalFormatting>``,
    ``<mergeCells>``, and drawings remain byte-for-byte identical.
    """
    if not cell_updates:
        return sheet_bytes
    text = sheet_bytes.decode("utf-8")
    m_sd = _SHEET_DATA_SPAN_RE.search(text)
    if m_sd is None:
        raise ParseError("Worksheet XML is missing <sheetData>.")

    inner_start = m_sd.start("inner")
    inner_text = m_sd.group("inner")
    remaining = set(cell_updates.keys())
    spans: List[Tuple[int, int, str]] = []

    implicit_row = 0
    implicit_col = 0
    for m in _ROW_OPEN_OR_CELL_RE.finditer(inner_text):
        if m.group("rattrs") is not None:
            m_r = _ATTR_R_RE.search(m.group("rattrs"))
            if m_r:
                raw_r = m_r.group(1) or m_r.group(2)
                implicit_row = int(raw_r) if raw_r.isdigit() else implicit_row + 1
            else:
                implicit_row += 1
            implicit_col = 0
            continue

        cattrs = m.group("cattrs")
        m_cr = _ATTR_R_RE.search(cattrs)
        if m_cr:
            c_ref = (m_cr.group(1) or m_cr.group(2)).strip().upper()
            _r_num, implicit_col = _split_cell_ref(c_ref)
        else:
            implicit_col += 1
            c_ref = f"{_int_to_col_letters(implicit_col)}{implicit_row}"

        if c_ref not in remaining:
            continue
        remaining.remove(c_ref)

        cell_type, payload, first_rpr_xml = cell_updates[c_ref]
        cpfx = m.group("cpfx") or ""
        cbody = m.group("cbody") or ""

        if cell_type == "s":
            m_v = _V_ELEM_RE.search(cbody)
            if m_v is None:
                raise ParseError(f"Shared string cell {c_ref} is missing <v> element.")
            vpfx = m_v.group("pfx") or cpfx
            new_body = cbody[: m_v.start()] + f"<{vpfx}v>{payload}</{vpfx}v>" + cbody[m_v.end() :]
        elif cell_type == "inlineStr":
            m_is = _IS_ELEM_RE.search(cbody)
            if m_is is None:
                raise ParseError(f"Inline string cell {c_ref} is missing <is> element.")
            ispfx = m_is.group("pfx") or cpfx
            is_inner = _build_is_inner_xml(payload, first_rpr_xml, prefix=ispfx)
            new_body = cbody[: m_is.start()] + f"<{ispfx}is>{is_inner}</{ispfx}is>" + cbody[m_is.end() :]
        else:
            raise EditConflictError(f"Cell {c_ref} is not a writable string cell ({cell_type!r}).")

        new_cell_xml = f"<{cpfx}c{cattrs}>{new_body}</{cpfx}c>"
        spans.append((inner_start + m.start(), inner_start + m.end(), new_cell_xml))
        if not remaining:
            break

    if remaining:
        raise EditConflictError(f"Could not locate edited cell(s) in worksheet XML: {sorted(remaining)}")

    pieces: List[str] = []
    cursor = 0
    for start, end, repl in spans:
        if start > cursor:
            pieces.append(text[cursor:start])
        pieces.append(repl)
        cursor = end
    if cursor < len(text):
        pieces.append(text[cursor:])
    return "".join(pieces).encode("utf-8")


def _clone_zip_info(src: zipfile.ZipInfo) -> zipfile.ZipInfo:
    dst = zipfile.ZipInfo(filename=src.filename, date_time=src.date_time)
    dst.compress_type = src.compress_type
    dst.comment = src.comment
    dst.extra = src.extra
    dst.create_system = src.create_system
    dst.create_version = src.create_version
    dst.extract_version = src.extract_version
    dst.flag_bits = src.flag_bits & ~0x8  # clear data-descriptor bit for writestr
    dst.volume = src.volume
    dst.internal_attr = src.internal_attr
    dst.external_attr = src.external_attr
    return dst


def write(data: bytes, edits: EditSpec) -> bytes:
    """Apply cell edits surgically to an XLSX archive without saving through openpyxl."""
    normalized = normalize_edits(edits)
    for eid, new_val in normalized:
        m_bad = _XML_ILLEGAL_CHAR_RE.search(new_val)
        if m_bad is not None:
            raise EditConflictError(
                f"Replacement for {eid!r} contains illegal XML 1.0 control character U+{ord(m_bad.group(0)):04X}."
            )

    with _BudgetedZip(data) as bz:
        _wb_path, sheets, sst_path = _load_workbook_structure(bz)
        if not normalized:
            bz.verify_all_entries_within_budget()
            return bytes(data)

        shared_strings = _load_shared_strings(bz, sst_path)
        sheet_by_name: Dict[str, _SheetInfo] = {s.name: s for s in sheets}

        # Group requested edits by sheet and validate every target belongs to a known sheet.
        edits_by_sheet: Dict[str, List[Tuple[str, str, str]]] = {}
        for eid, new_val in normalized:
            if "!" not in eid:
                raise EditConflictError(f"Unknown entry_id (expected 'Sheet!Cell'): {eid!r}")
            s_name, c_ref = eid.rsplit("!", 1)
            if s_name not in sheet_by_name:
                raise EditConflictError(f"Unknown worksheet in entry_id: {eid!r}")
            edits_by_sheet.setdefault(s_name, []).append((eid, c_ref.upper(), new_val))

        # Parse only sheets touched by edits to verify every target is a valid string cell.
        sheet_updates: Dict[str, Dict[str, Tuple[str, str, str]]] = {}
        appended_ss: List[Tuple[str, str]] = []
        next_ss_idx = len(shared_strings)

        for s_name, sheet_edits in edits_by_sheet.items():
            sheet = sheet_by_name[s_name]
            sheet_xml = bz.read_entry(sheet.path)
            entries, _layout = _parse_sheet_entries_and_layout(sheet, sheet_xml, shared_strings, {})
            by_id = {e.entry_id: e for e in entries}
            updates: Dict[str, Tuple[str, str, str]] = {}
            for eid, _c_ref, new_val in sheet_edits:
                entry = by_id.get(eid)
                if entry is None:
                    raise EditConflictError(
                        f"Unknown or non-string cell cannot be edited: {eid!r}"
                    )
                cell_type = str(entry.meta.get("cell_type") or "")
                first_rpr = str(entry.meta.get("_first_rpr_xml") or "")
                cell_ref = str(entry.meta["cell"])
                if cell_type == "s":
                    if sst_path is None:
                        raise ParseError("Workbook has shared string cell without sharedStrings.xml.")
                    new_idx = next_ss_idx
                    next_ss_idx += 1
                    appended_ss.append((new_val, first_rpr))
                    updates[cell_ref] = ("s", str(new_idx), "")
                elif cell_type == "inlineStr":
                    updates[cell_ref] = ("inlineStr", new_val, first_rpr)
                else:
                    raise EditConflictError(f"Cell {eid!r} is not editable ({cell_type!r}).")
            sheet_updates[sheet.path] = updates

        bz.verify_all_entries_within_budget()

        # Build patched payloads only for modified XML entries.
        patched: Dict[str, bytes] = {}
        for s_path, updates in sheet_updates.items():
            patched[s_path] = _patch_sheet_xml(bz.read_entry(s_path), updates)
        if appended_ss and sst_path is not None:
            patched[sst_path] = _patch_shared_strings_xml(bz.read_entry(sst_path), appended_ss)

        # Repackage ZIP preserving exact entry order and byte-identical untouched members.
        out_buf = io.BytesIO()
        with zipfile.ZipFile(out_buf, "w") as zout:
            for info in bz.infolist:
                cloned = _clone_zip_info(info)
                if info.filename in patched:
                    zout.writestr(cloned, patched[info.filename])
                else:
                    zout.writestr(cloned, bz.read_entry(info.filename))
        return out_buf.getvalue()


def _expand_dimension_xml(text: str, written_coords: Sequence[Tuple[int, int]]) -> str:
    if not written_coords:
        return text
    m_dim = _DIMENSION_RE.search(text)
    if m_dim is None:
        return text
    attrs = m_dim.group("attrs")
    m_ref = _REF_ATTR_RE.search(attrs)
    if m_ref is None:
        return text
    old_ref = (m_ref.group(2) or m_ref.group(3) or "").strip()
    if ":" in old_ref:
        tl, br = old_ref.split(":", 1)
        try:
            min_r, min_c = _split_cell_ref(tl.strip())
            max_r, max_c = _split_cell_ref(br.strip())
        except ParseError:
            return text
    else:
        try:
            min_r, min_c = _split_cell_ref(old_ref)
            max_r, max_c = min_r, min_c
        except ParseError:
            return text
    new_min_r = min(min_r, *(r for r, _c in written_coords))
    new_min_c = min(min_c, *(c for _r, c in written_coords))
    new_max_r = max(max_r, *(r for r, _c in written_coords))
    new_max_c = max(max_c, *(c for _r, c in written_coords))
    if (new_min_r, new_min_c, new_max_r, new_max_c) == (min_r, min_c, max_r, max_c):
        return text
    if (new_min_r, new_min_c) == (new_max_r, new_max_c):
        new_ref = f"{_int_to_col_letters(new_min_c)}{new_min_r}"
    else:
        new_ref = f"{_int_to_col_letters(new_min_c)}{new_min_r}:{_int_to_col_letters(new_max_c)}{new_max_r}"
    quote = '"' if m_ref.group(2) is not None else "'"
    new_attrs = attrs[: m_ref.start()] + f"{m_ref.group(1)}{quote}{new_ref}{quote}" + attrs[m_ref.end() :]
    pfx = m_dim.group("pfx") or ""
    tail = m_dim.group("tail")
    return text[: m_dim.start()] + f"<{pfx}dimension{new_attrs}{tail}" + text[m_dim.end() :]


def _render_new_inline_cell(cell_ref: str, text_val: str, style_index: Optional[int], pfx: str = "") -> str:
    s_attr = f' s="{style_index}"' if style_index is not None else ""
    t_xml = _render_t_element(text_val, prefix=pfx)
    return f'<{pfx}c r="{cell_ref}"{s_attr} t="inlineStr"><{pfx}is>{t_xml}</{pfx}is></{pfx}c>'


def _patch_sheet_xml_set_cells(
    sheet_bytes: bytes,
    existing_updates: Mapping[str, Tuple[str, str, str]],
    empty_cell_updates: Mapping[str, str],
    insert_cells: Mapping[Tuple[int, int], Tuple[str, str, Optional[int]]],
    written_coords: Sequence[Tuple[int, int]],
) -> bytes:
    """Surgically update existing cells, fill styled empty cells, and insert missing cells/rows."""
    if not existing_updates and not empty_cell_updates and not insert_cells:
        return sheet_bytes

    # Fast path when only updating existing string cells (identical to write())
    if existing_updates and not empty_cell_updates and not insert_cells:
        return _patch_sheet_xml(sheet_bytes, existing_updates)

    text = sheet_bytes.decode("utf-8")
    m_sd = _SHEET_DATA_SPAN_RE.search(text)
    if m_sd is None:
        raise ParseError("Worksheet XML is missing <sheetData>.")
    sd_pfx = m_sd.group("pfx") or ""
    sd_attrs = m_sd.group("attrs") or ""
    inner_text = m_sd.group("inner")

    # Group missing-cell insertions by 1-based row number
    inserts_by_row: Dict[int, List[Tuple[int, str, str, Optional[int]]]] = {}
    for (r_num, c_num), (c_ref, val, style_idx) in insert_cells.items():
        inserts_by_row.setdefault(r_num, []).append((c_num, c_ref, val, style_idx))
    for lst in inserts_by_row.values():
        lst.sort(key=lambda item: item[0])

    # Self-closing empty <sheetData/> -> build all rows in ascending row order
    if inner_text is None:
        row_chunks: List[str] = []
        for r_num in sorted(inserts_by_row.keys()):
            cells_xml = "".join(
                _render_new_inline_cell(c_ref, val, style_idx, pfx=sd_pfx)
                for _c_num, c_ref, val, style_idx in inserts_by_row[r_num]
            )
            row_chunks.append(f'<{sd_pfx}row r="{r_num}">{cells_xml}</{sd_pfx}row>')
        rebuilt = (
            text[: m_sd.start()]
            + f"<{sd_pfx}sheetData{sd_attrs}>{''.join(row_chunks)}</{sd_pfx}sheetData>"
            + text[m_sd.end() :]
        )
        rebuilt = _expand_dimension_xml(rebuilt, written_coords)
        return rebuilt.encode("utf-8")

    # Determine which rows need patching
    touched_rows: Set[int] = set(inserts_by_row.keys())
    for ref in existing_updates:
        r_num, _c = _split_cell_ref(ref)
        touched_rows.add(r_num)
    for ref in empty_cell_updates:
        r_num, _c = _split_cell_ref(ref)
        touched_rows.add(r_num)

    inner_start = m_sd.start("inner")
    inner_end = m_sd.end("inner")
    remaining_existing = set(existing_updates.keys())
    remaining_empty = set(empty_cell_updates.keys())
    sorted_insert_rows = sorted(inserts_by_row.keys())
    ins_row_ptr = 0
    n_insert_rows = len(sorted_insert_rows)

    # Scan rows inside <sheetData> and build surgical spans
    sd_spans: List[Tuple[int, int, str]] = []
    implicit_row = 0

    for rm in _ROW_ELEM_RE.finditer(inner_text):
        rpfx = rm.group("pfx") or sd_pfx
        rattrs = rm.group("attrs") or ""
        m_rr = _ATTR_R_RE.search(rattrs)
        if m_rr:
            raw_r = m_rr.group(1) or m_rr.group(2)
            row_num = int(raw_r) if raw_r.isdigit() else implicit_row + 1
        else:
            row_num = implicit_row + 1
        implicit_row = row_num

        # Insert any new rows with row_num < current row_num right before this row (O(N) pointer)
        if ins_row_ptr < n_insert_rows and sorted_insert_rows[ins_row_ptr] < row_num:
            new_rows_xml: List[str] = []
            while ins_row_ptr < n_insert_rows and sorted_insert_rows[ins_row_ptr] < row_num:
                nr = sorted_insert_rows[ins_row_ptr]
                ins_row_ptr += 1
                cells_xml = "".join(
                    _render_new_inline_cell(c_ref, val, style_idx, pfx=sd_pfx)
                    for _c_num, c_ref, val, style_idx in inserts_by_row[nr]
                )
                new_rows_xml.append(f'<{sd_pfx}row r="{nr}">{cells_xml}</{sd_pfx}row>')
            sd_spans.append((inner_start + rm.start(), inner_start + rm.start(), "".join(new_rows_xml)))

        if row_num not in touched_rows:
            continue

        # This row exists in <sheetData>, so any inserts for row_num go inside it
        if ins_row_ptr < n_insert_rows and sorted_insert_rows[ins_row_ptr] == row_num:
            ins_row_ptr += 1
        row_inserts = list(inserts_by_row.get(row_num, ()))

        # Self-closing empty <row r="5" .../>
        if rm.group("self") is not None:
            cells_xml = "".join(
                _render_new_inline_cell(c_ref, val, style_idx, pfx=rpfx)
                for _c_num, c_ref, val, style_idx in row_inserts
            )
            clean_rattrs = rattrs.rstrip()
            repl = f"<{rpfx}row{clean_rattrs}>{cells_xml}</{rpfx}row>"
            sd_spans.append((inner_start + rm.start(), inner_start + rm.end(), repl))
            continue

        # Existing non-empty <row ...>...</row>: splice only touched cells and column-ordered inserts
        rbody = rm.group("body") or ""
        rbody_abs_start = inner_start + rm.start("body")
        rbody_abs_end = inner_start + rm.end("body")
        row_spans: List[Tuple[int, int, str]] = []
        implicit_col = 0
        ins_idx = 0

        for cm in _CELL_ELEM_RE.finditer(rbody):
            cpfx = cm.group("pfx") or rpfx
            cattrs = cm.group("attrs") or ""
            m_cr = _ATTR_R_RE.search(cattrs)
            if m_cr:
                c_ref = (m_cr.group(1) or m_cr.group(2)).strip().upper()
                _r, col_num = _split_cell_ref(c_ref)
                implicit_col = col_num
            else:
                implicit_col += 1
                col_num = implicit_col
                c_ref = f"{_int_to_col_letters(col_num)}{row_num}"

            # Insert any missing cells with col < col_num right before this <c>
            before_cells: List[str] = []
            while ins_idx < len(row_inserts) and row_inserts[ins_idx][0] < col_num:
                _ic, ic_ref, ic_val, ic_style = row_inserts[ins_idx]
                before_cells.append(_render_new_inline_cell(ic_ref, ic_val, ic_style, pfx=rpfx))
                ins_idx += 1
            if before_cells:
                row_spans.append((rbody_abs_start + cm.start(), rbody_abs_start + cm.start(), "".join(before_cells)))

            if c_ref in remaining_existing:
                remaining_existing.remove(c_ref)
                cell_type, payload, first_rpr_xml = existing_updates[c_ref]
                cbody = cm.group("cbody") if "cbody" in cm.groupdict() else (cm.group("body") or "")
                if cell_type == "s":
                    m_v = _V_ELEM_RE.search(cbody)
                    if m_v is None:
                        raise ParseError(f"Shared string cell {c_ref} is missing <v> element.")
                    vpfx = m_v.group("pfx") or cpfx
                    new_body = cbody[: m_v.start()] + f"<{vpfx}v>{payload}</{vpfx}v>" + cbody[m_v.end() :]
                else:
                    m_is = _IS_ELEM_RE.search(cbody)
                    if m_is is None:
                        raise ParseError(f"Inline string cell {c_ref} is missing <is> element.")
                    ispfx = m_is.group("pfx") or cpfx
                    is_inner = _build_is_inner_xml(payload, first_rpr_xml, prefix=ispfx)
                    new_body = cbody[: m_is.start()] + f"<{ispfx}is>{is_inner}</{ispfx}is>" + cbody[m_is.end() :]
                row_spans.append((
                    rbody_abs_start + cm.start(),
                    rbody_abs_start + cm.end(),
                    f"<{cpfx}c{cattrs}>{new_body}</{cpfx}c>",
                ))
            elif c_ref in remaining_empty:
                remaining_empty.remove(c_ref)
                new_val = empty_cell_updates[c_ref]
                clean_cattrs = cattrs.rstrip()
                # Preserve existing attributes (including s="..."), set t="inlineStr"
                if re.search(r'\bt\s*=', clean_cattrs):
                    clean_cattrs = re.sub(r"""(\bt\s*=\s*)(?:"[^"]*"|'[^']*')""", r'\1"inlineStr"', clean_cattrs, count=1)
                else:
                    clean_cattrs = f'{clean_cattrs} t="inlineStr"'
                t_xml = _render_t_element(new_val, prefix=cpfx)
                row_spans.append((
                    rbody_abs_start + cm.start(),
                    rbody_abs_start + cm.end(),
                    f"<{cpfx}c{clean_cattrs}><{cpfx}is>{t_xml}</{cpfx}is></{cpfx}c>",
                ))

        # Any remaining inserts for this row go at the end of the row (before </row>)
        if ins_idx < len(row_inserts):
            tail_cells = "".join(
                _render_new_inline_cell(ic_ref, ic_val, ic_style, pfx=rpfx)
                for _ic, ic_ref, ic_val, ic_style in row_inserts[ins_idx:]
            )
            row_spans.append((rbody_abs_end, rbody_abs_end, tail_cells))

        sd_spans.extend(row_spans)

    # Append any remaining new rows (greater than all existing rows) before </sheetData>
    if ins_row_ptr < n_insert_rows:
        tail_rows: List[str] = []
        while ins_row_ptr < n_insert_rows:
            nr = sorted_insert_rows[ins_row_ptr]
            ins_row_ptr += 1
            cells_xml = "".join(
                _render_new_inline_cell(c_ref, val, style_idx, pfx=sd_pfx)
                for _c_num, c_ref, val, style_idx in inserts_by_row[nr]
            )
            tail_rows.append(f'<{sd_pfx}row r="{nr}">{cells_xml}</{sd_pfx}row>')
        sd_spans.append((inner_end, inner_end, "".join(tail_rows)))

    if remaining_existing or remaining_empty:
        missing = sorted(remaining_existing | remaining_empty)
        raise EditConflictError(f"Could not locate target cell(s) in worksheet XML: {missing}")

    # Apply spans in order (stable sort preserves insertion order at identical offsets)
    sd_spans.sort(key=lambda item: (item[0], item[1]))
    pieces: List[str] = []
    cursor = 0
    for start, end, repl in sd_spans:
        if start > cursor:
            pieces.append(text[cursor:start])
        pieces.append(repl)
        cursor = end
    if cursor < len(text):
        pieces.append(text[cursor:])
    rebuilt = "".join(pieces)
    rebuilt = _expand_dimension_xml(rebuilt, written_coords)
    return rebuilt.encode("utf-8")


def _inspect_sheet_for_set_cells(
    sheet: _SheetInfo,
    sheet_xml: bytes,
    shared_strings: Sequence[_SharedStringItem],
) -> Tuple[
    Dict[str, Entry],
    Dict[str, Optional[int]],
    Set[str],
    Set[str],
    Dict[str, Optional[int]],
    List[Tuple[int, int, int, int]],
    List[Tuple[int, int, int, int]],
]:
    """Return ``(string_entries_by_ref, empty_styled_cells, formula_refs, non_text_refs, all_style_by_ref, merged_rects, formula_rects)``."""
    root = _xml_parse(sheet_xml, context=sheet.path)

    merged_rects: List[Tuple[int, int, int, int]] = []
    mc_el = root.find(_TAG_MERGE_CELLS)
    if mc_el is not None:
        for mc in mc_el.findall(_TAG_MERGE_CELL):
            ref = str(mc.get("ref") or "").strip()
            if ":" in ref:
                tl, br = ref.split(":", 1)
                try:
                    r1, c1 = _split_cell_ref(tl.strip())
                    r2, c2 = _split_cell_ref(br.strip())
                    merged_rects.append((r1, c1, r2, c2))
                except ParseError:
                    continue

    string_entries: Dict[str, Entry] = {}
    empty_cells: Dict[str, Optional[int]] = {}
    formula_refs: Set[str] = set()
    formula_rects: List[Tuple[int, int, int, int]] = []
    non_text_refs: Set[str] = set()
    all_style_by_ref: Dict[str, Optional[int]] = {}

    sheet_data = root.find(_TAG_SHEET_DATA)
    if sheet_data is None:
        return (
            string_entries,
            empty_cells,
            formula_refs,
            non_text_refs,
            all_style_by_ref,
            merged_rects,
            formula_rects,
        )

    implicit_row = 0
    for row_el in sheet_data.findall(_TAG_ROW):
        r_attr = row_el.get("r")
        if r_attr and r_attr.isdigit():
            row_idx = int(r_attr)
        else:
            row_idx = implicit_row + 1
        implicit_row = row_idx
        implicit_col = 0

        for c_el in row_el.findall(_TAG_C):
            c_ref_raw = c_el.get("r")
            if c_ref_raw:
                c_ref = c_ref_raw.strip().upper()
                row_num, col_num = _split_cell_ref(c_ref)
                implicit_col = col_num
            else:
                implicit_col += 1
                row_num = row_idx
                col_num = implicit_col
                c_ref = f"{_int_to_col_letters(col_num)}{row_num}"

            s_attr = c_el.get("s")
            style_index = int(s_attr) if s_attr is not None and s_attr.isdigit() else None
            if style_index is not None:
                all_style_by_ref[c_ref] = style_index

            f_el = c_el.find(_TAG_F)
            if f_el is not None:
                formula_refs.add(c_ref)
                f_rect = _parse_formula_rect(f_el)
                if f_rect is not None:
                    formula_rects.append(f_rect)
                continue

            cell_type = c_el.get("t")
            v_el = c_el.find(_TAG_V)
            is_el = c_el.find(_TAG_IS)

            if cell_type == "s":
                if v_el is None or v_el.text is None:
                    empty_cells[c_ref] = style_index
                    continue
                try:
                    ss_idx = int(v_el.text.strip())
                except ValueError as exc:
                    raise ParseError(f"Invalid shared string index at {sheet.name}!{c_ref}") from exc
                if not (0 <= ss_idx < len(shared_strings)):
                    raise ParseError(f"Shared string index out of range at {sheet.name}!{c_ref}")
                ss_item = shared_strings[ss_idx]
                meta: Dict[str, Any] = {
                    "cell": c_ref,
                    "cell_type": "s",
                    "style_index": style_index,
                }
                if ss_item.first_rpr_xml:
                    meta["_first_rpr_xml"] = ss_item.first_rpr_xml
                string_entries[c_ref] = Entry(
                    entry_id=f"{sheet.name}!{c_ref}",
                    start=col_num,
                    end=col_num,
                    source=ss_item.text,
                    key=c_ref,
                    line=row_num,
                    meta=meta,
                )
            elif cell_type == "inlineStr":
                if is_el is None:
                    empty_cells[c_ref] = style_index
                    continue
                text_val, _rich, first_rpr_xml = _extract_rich_container(is_el)
                meta = {
                    "cell": c_ref,
                    "cell_type": "inlineStr",
                    "style_index": style_index,
                }
                if first_rpr_xml:
                    meta["_first_rpr_xml"] = first_rpr_xml
                string_entries[c_ref] = Entry(
                    entry_id=f"{sheet.name}!{c_ref}",
                    start=col_num,
                    end=col_num,
                    source=text_val,
                    key=c_ref,
                    line=row_num,
                    meta=meta,
                )
            else:
                lock_kind = _classify_non_string_cell_lock(c_el, cell_type)
                if lock_kind == "target_formula":
                    formula_refs.add(c_ref)
                elif lock_kind == "target_non_text":
                    non_text_refs.add(c_ref)
                else:
                    empty_cells[c_ref] = style_index

    return (
        string_entries,
        empty_cells,
        formula_refs,
        non_text_refs,
        all_style_by_ref,
        merged_rects,
        formula_rects,
    )


def _is_non_top_left_merged(row_num: int, col_num: int, merged_rects: Sequence[Tuple[int, int, int, int]]) -> bool:
    for r1, c1, r2, c2 in merged_rects:
        if r1 <= row_num <= r2 and c1 <= col_num <= c2:
            if (row_num, col_num) != (r1, c1):
                return True
    return False


def set_cells(
    data: bytes,
    cells: EditSpec,
    *,
    style_sources: Optional[Mapping[str, Any]] = None,
) -> bytes:
    """Write text into existing string cells, styled empty cells, or missing cells/rows.

    - Existing string cells follow the same surgical path as :func:`write`.
    - Styled empty cells keep their ``s`` attribute and become ``inlineStr``.
    - Missing cells/rows are inserted in column/row order, expanding
      ``<dimension>`` and optionally cloning style ``s`` from ``style_sources``.
    - Targeting formulas, numbers, dates, booleans, errors, or non-top-left
      merged cells raises :class:`EditConflictError` and writes nothing.
    """
    normalized = normalize_edits(cells)
    for eid, new_val in normalized:
        m_bad = _XML_ILLEGAL_CHAR_RE.search(new_val)
        if m_bad is not None:
            raise EditConflictError(
                f"Replacement for {eid!r} contains illegal XML 1.0 control character U+{ord(m_bad.group(0)):04X}."
            )

    with _BudgetedZip(data) as bz:
        _wb_path, sheets, sst_path = _load_workbook_structure(bz)
        if not normalized:
            bz.verify_all_entries_within_budget()
            return bytes(data)

        shared_strings = _load_shared_strings(bz, sst_path)
        sheet_by_name: Dict[str, _SheetInfo] = {s.name: s for s in sheets}

        # Group targets by sheet using rsplit("!", 1) so sheet names containing '!' work cleanly
        targets_by_sheet: Dict[str, List[Tuple[str, str, int, int, str]]] = {}
        seen_sheet_cell: Set[Tuple[str, str]] = set()
        for eid, new_val in normalized:
            if "!" not in eid:
                raise EditConflictError(f"Invalid target cell id (expected 'Sheet!Cell'): {eid!r}")
            s_name, raw_ref = eid.rsplit("!", 1)
            if s_name not in sheet_by_name:
                raise EditConflictError(f"Unknown worksheet in cell id: {eid!r}")
            c_ref = raw_ref.strip().upper()
            try:
                r_num, c_num = _split_cell_ref(c_ref)
            except ParseError as exc:
                raise EditConflictError(f"Invalid cell address in {eid!r}") from exc
            sc_key = (s_name, c_ref)
            if sc_key in seen_sheet_cell:
                raise EditConflictError(f"Duplicate cell target: {eid!r}")
            seen_sheet_cell.add(sc_key)
            targets_by_sheet.setdefault(s_name, []).append((eid, c_ref, r_num, c_num, new_val))

        style_map = style_sources or {}
        appended_ss: List[Tuple[str, str]] = []
        next_ss_idx = len(shared_strings)
        sheet_plans: Dict[
            str,
            Tuple[
                Dict[str, Tuple[str, str, str]],
                Dict[str, str],
                Dict[Tuple[int, int], Tuple[str, str, Optional[int]]],
                List[Tuple[int, int]],
            ],
        ] = {}

        for s_name, items in targets_by_sheet.items():
            sheet = sheet_by_name[s_name]
            sheet_xml = bz.read_entry(sheet.path)
            (
                str_entries,
                empty_cells,
                formula_refs,
                non_text_refs,
                all_styles,
                merged_rects,
                formula_rects,
            ) = _inspect_sheet_for_set_cells(sheet, sheet_xml, shared_strings)

            existing_updates: Dict[str, Tuple[str, str, str]] = {}
            empty_updates: Dict[str, str] = {}
            insert_cells: Dict[Tuple[int, int], Tuple[str, str, Optional[int]]] = {}
            written_coords: List[Tuple[int, int]] = []

            for eid, c_ref, r_num, c_num, new_val in items:
                lock_reason = target_cell_lock_reason(
                    r_num,
                    c_num,
                    c_ref,
                    formula_refs=formula_refs,
                    non_text_refs=non_text_refs,
                    merged_rects=merged_rects,
                    formula_rects=formula_rects,
                )
                if lock_reason == "target_merged":
                    raise EditConflictError(
                        f"Cannot write to non-top-left merged cell: {eid!r}"
                    )
                if lock_reason in ("target_formula", "target_non_text"):
                    raise EditConflictError(
                        f"Cannot overwrite non-string/formula cell: {eid!r}"
                    )
                written_coords.append((r_num, c_num))

                if c_ref in str_entries:
                    entry = str_entries[c_ref]
                    cell_type = str(entry.meta.get("cell_type") or "")
                    first_rpr = str(entry.meta.get("_first_rpr_xml") or "")
                    if cell_type == "s":
                        if sst_path is None:
                            raise ParseError("Workbook has shared string cell without sharedStrings.xml.")
                        new_idx = next_ss_idx
                        next_ss_idx += 1
                        appended_ss.append((new_val, first_rpr))
                        existing_updates[c_ref] = ("s", str(new_idx), "")
                    else:
                        existing_updates[c_ref] = ("inlineStr", new_val, first_rpr)
                elif c_ref in empty_cells:
                    empty_updates[c_ref] = new_val
                else:
                    # Resolve optional style from style_sources
                    style_idx: Optional[int] = None
                    src_spec = style_map.get(eid)
                    if src_spec is None:
                        src_spec = style_map.get(f"{s_name}!{c_ref}")
                    if isinstance(src_spec, int) and not isinstance(src_spec, bool) and src_spec >= 0:
                        style_idx = src_spec
                    elif isinstance(src_spec, str) and src_spec.strip():
                        src_ref = src_spec.rsplit("!", 1)[-1].strip().upper()
                        style_idx = all_styles.get(src_ref)
                    insert_cells[(r_num, c_num)] = (c_ref, new_val, style_idx)

            sheet_plans[sheet.path] = (existing_updates, empty_updates, insert_cells, written_coords)

        bz.verify_all_entries_within_budget()

        patched: Dict[str, bytes] = {}
        for s_path, (ex_upd, em_upd, ins_cells, coords) in sheet_plans.items():
            patched[s_path] = _patch_sheet_xml_set_cells(
                bz.read_entry(s_path), ex_upd, em_upd, ins_cells, coords
            )
        if appended_ss and sst_path is not None:
            patched[sst_path] = _patch_shared_strings_xml(bz.read_entry(sst_path), appended_ss)

        out_buf = io.BytesIO()
        with zipfile.ZipFile(out_buf, "w") as zout:
            for info in bz.infolist:
                cloned = _clone_zip_info(info)
                if info.filename in patched:
                    zout.writestr(cloned, patched[info.filename])
                else:
                    zout.writestr(cloned, bz.read_entry(info.filename))
        return out_buf.getvalue()


__all__ = [
    "MAX_DECOMPRESSED_BYTES",
    "SheetLayout",
    "is_col_hidden",
    "read",
    "read_with_layout",
    "set_cells",
    "target_cell_lock_reason",
    "write",
]
