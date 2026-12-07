"""SDLXLIFF dialect support for :mod:`folith.interop.xliff_roundtrip` (#145 Slices A/B).

Scope (per Gate A/B compatibility matrix):
- Detect SDLXLIFF by declared namespace URI (``http://sdl.com/FileTypes/SdlXliff/1.0``),
  never by prefix string or filename suffix alone.
- Reject unsupported ``sdl:version != "1.0"``, ``Rejected*`` / unknown ``sdl:seg/@conf``,
  orphan ``x-sdl-comment`` ``@sdl:cid``, or unknown ``sdl:`` containers/nodes.
- Whitelist Gate A §3 metadata & inline containers (``doc-info``, ``tag-defs``,
  ``fmt-defs``, ``cxt-defs``, ``node-defs``, ``file-info``, ``filetype-info``,
  ``ref-files``, ``cxts``, ``seg-defs``) for untouched preservation.
- Collect ``<mrk mtype="seg">`` recursively through inline ``<g>`` wrappers on both
  ``<seg-source>`` and ``<target>``, and handle placeholder-only ``<seg-source>``
  units without fabricating segments.
- Bidirectional ``<sdl:seg>`` ``@locked`` and ``@conf`` mapping (``Draft``,
  ``Translated``, ``ApprovedTranslation``, ``ApprovedSignOff`` without downgrading
  SignOff on untouched/approved exports, and revoking stale approval on edited targets).
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

SDL_NS = "http://sdl.com/FileTypes/SdlXliff/1.0"
NS12 = "urn:oasis:names:tc:xliff:document:1.2"
SUPPORTED_SDL_VERSION = "1.0"
SDL_TRUTHY = frozenset({"true", "yes", "1", "locked"})
SDL_CONF_REVIEWED = frozenset({"ApprovedTranslation", "ApprovedSignOff"})
SDL_CONF_KNOWN = frozenset({
    "Unspecified",
    "Draft",
    "Translated",
    "ApprovedTranslation",
    "ApprovedSignOff",
})

# Gate A §3: allowed SDLXLIFF extension containers directly under standard hosts.
SDL_HOST_CHILDREN: Dict[str, frozenset[str]] = {
    "xliff": frozenset({"doc-info"}),
    "header": frozenset({
        "tag-defs", "fmt-defs", "cxt-defs", "node-defs",
        "file-info", "filetype-info", "ref-files", "header",
    }),
    "group": frozenset({"cxts"}),
    "trans-unit": frozenset({"seg-defs"}),
}

# Standard XLIFF 1.2 <header> children that may sit alongside sdl:* metadata.
XLIFF12_HEADER_CHILDREN = frozenset({
    "skl", "phase-group", "glossary", "reference", "count-group", "prop-group",
    "note", "tool",
})

# Allowed child local-names inside each SDLXLIFF extension node.
SDL_SUBTREE_CHILDREN: Dict[str, frozenset[str]] = {
    "doc-info": frozenset({"cmt-defs"}),
    "cmt-defs": frozenset({"cmt-def"}),
    "cmt-def": frozenset({"Comments"}),
    "Comments": frozenset({"Comment"}),
    "Comment": frozenset({"value"}),
    "header": frozenset({
        "tag-defs", "fmt-defs", "cxt-defs", "node-defs",
        "file-info", "filetype-info", "ref-files",
    }),
    "tag-defs": frozenset({"tag"}),
    "tag": frozenset({"bpt", "bpt-props", "ept", "ph", "st", "fmt", "props", "value"}),
    "bpt": frozenset({"value"}),
    "bpt-props": frozenset({"value"}),
    "ept": frozenset({"value"}),
    "ph": frozenset({"value"}),
    "st": frozenset({"value"}),
    "fmt": frozenset({"value"}),
    "props": frozenset({"value"}),
    "fmt-defs": frozenset({"fmt-def"}),
    "fmt-def": frozenset({"value"}),
    "cxt-defs": frozenset({"cxt-def"}),
    "cxt-def": frozenset({"fmt", "props", "value"}),
    "node-defs": frozenset({"node-def"}),
    "node-def": frozenset({"cxt", "value"}),
    "cxts": frozenset({"cxt", "node"}),
    "cxt": frozenset(),
    "node": frozenset(),
    "file-info": frozenset({"sniff-info", "value"}),
    "sniff-info": frozenset({"detected-source-lang", "value"}),
    "detected-source-lang": frozenset(),
    "filetype-info": frozenset({"filetype-id", "value"}),
    "filetype-id": frozenset(),
    "ref-files": frozenset({"ref-file"}),
    "ref-file": frozenset(),
    "seg-defs": frozenset({"seg"}),
    "seg": frozenset({"value", "rep", "prev-origin"}),
    "prev-origin": frozenset({"prev-origin", "value"}),
    "rep": frozenset(),
    "value": frozenset(),
}

_PLACEHOLDER_LOCALS = frozenset({"x", "ph", "bpt", "ept", "bx", "ex", "it", "g"})


def _local(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag


def _ns_of(tag: Any) -> str:
    return tag[1:].split("}", 1)[0] if isinstance(tag, str) and tag.startswith("{") else ""


def has_declared_sdl_xmlns(root: Any) -> bool:
    """Return True if root ``<xliff>`` or a top-level ``<file>`` declares ``SDL_NS``."""
    candidates = [root] + [
        child for child in root if isinstance(child.tag, str) and _local(child.tag) == "file"
    ]
    for elem in candidates:
        if _ns_of(elem.tag) == SDL_NS or SDL_NS in (elem.nsmap or {}).values():
            return True
        if elem.get(f"{{{SDL_NS}}}version") is not None:
            return True
    return False


def document_declares_sdl_xmlns(document: Any) -> bool:
    """Return True if parsed ``XliffDocument`` declares ``SDL_NS`` on ``<xliff>`` or ``<file>``."""
    xml_doc = getattr(document, "xml", None)
    elements = getattr(xml_doc, "elements", None) or ()
    for element in elements:
        depth = len(getattr(element, "path", ()))
        if depth not in (0, 1):
            continue
        if depth == 1 and element.qname.split(":", 1)[-1] != "file":
            continue
        if getattr(element, "namespace", "") == SDL_NS:
            return True
        for attr in getattr(element, "attrs", ()) or ():
            if (attr.qname == "xmlns" or attr.qname.startswith("xmlns:")) and attr.value == SDL_NS:
                return True
            if getattr(attr, "namespace", "") == SDL_NS or (
                attr.qname.startswith("{") and attr.qname[1:].split("}", 1)[0] == SDL_NS
            ):
                return True
    return False


def document_has_seg_source(document: Any) -> bool:
    """Return True if parsed ``XliffDocument`` contains any ``<seg-source>`` element."""
    xml_doc = getattr(document, "xml", None)
    elements = getattr(xml_doc, "elements", None) or ()
    return any(element.qname.split(":", 1)[-1] == "seg-source" for element in elements)


def detect_sdlxliff(root: Any, raise_structure: Callable[[str], None]) -> bool:
    """Return True if root ``<xliff>`` or ``<file>`` declares SDL_NS; reject unsupported ``sdl:version``."""
    found = has_declared_sdl_xmlns(root)
    version_attr = f"{{{SDL_NS}}}version"
    for elem in root.iter():
        if not isinstance(elem.tag, str):
            continue
        ver = elem.get(version_attr)
        if ver is not None:
            if not found:
                raise_structure(
                    f"出现 sdl:version={ver!r} 属性但根元素或 <file> 未声明 SDL 命名空间"
                    f"（第 {elem.sourceline} 行）；已显式拒绝。"
                )
            if str(ver).strip() != SUPPORTED_SDL_VERSION:
                raise_structure(
                    f"SDLXLIFF 版本 {ver!r} 不受支持（第 {elem.sourceline} 行）；"
                    f"Slice A 仅支持 '{SUPPORTED_SDL_VERSION}'。"
                )
    return found


_MIXED_STATUS_LOCALS = frozenset({"approved", "state", "status", "state-qualifier"})


def check_mixed_sdl_status(
    node: Any,
    instance_id: str,
    ns12: str,
    raise_structure: Callable[[str], None],
) -> None:
    """Refuse editing/promoting SDLXLIFF when unmapped XLIFF status attrs could go stale."""
    tu = node
    while tu is not None and _local(tu.tag) != "trans-unit":
        tu = tu.getparent()
    if tu is None:
        return
    candidates: List[Any] = []
    anc = tu
    while anc is not None:
        candidates.append(anc)
        anc = anc.getparent()
    target_elem = tu.find(f"{{{ns12}}}target")
    if target_elem is not None:
        candidates.extend(target_elem.iter())
    for elem in candidates:
        if not isinstance(elem.tag, str):
            continue
        for attr_name, attr_val in elem.attrib.items():
            attr_local = _local(attr_name)
            if attr_local in _MIXED_STATUS_LOCALS:
                raise_structure(
                    f"单元 '{instance_id}' 的 <{_local(elem.tag)}> 含混合状态属性 "
                    f"{attr_local}={attr_val!r}；SDLXLIFF 仅映射 <sdl:seg/@conf>，"
                    "无法安全同步该状态，已在生成输出前拒绝写回。"
                )


def validate_sdl_subtree(
    elem: Any,
    where: str,
    raise_structure: Callable[[str], None],
) -> None:
    """Validate that an SDLXLIFF extension node and its descendants stay in §3 whitelist."""
    local = _local(elem.tag)
    if _ns_of(elem.tag) != SDL_NS:
        raise_structure(
            f"{where} 的 SDLXLIFF 节点 <{local}> 命名空间异常（第 {elem.sourceline} 行）。"
        )
    allowed_children = SDL_SUBTREE_CHILDREN.get(local)
    if allowed_children is None:
        raise_structure(
            f"{where} 下出现未纳入 SDLXLIFF Gate A 白名单的节点 <{local}>"
            f"（第 {elem.sourceline} 行）；已显式拒绝。"
        )
    for child in elem:
        if not isinstance(child.tag, str):
            continue
        child_local = _local(child.tag)
        if _ns_of(child.tag) != SDL_NS or child_local not in allowed_children:
            raise_structure(
                f"<{local}> 下出现未纳入 SDLXLIFF 白名单的子节点 <{child_local}>"
                f"（{where}，第 {child.sourceline} 行）；已显式拒绝。"
            )
        validate_sdl_subtree(child, where, raise_structure)


def validate_host_sdl_child(
    host_local: str,
    elem: Any,
    where: str,
    raise_structure: Callable[[str], None],
) -> bool:
    """Return True if *elem* is a valid SDL_NS child of *host_local*, else False or raise."""
    if _ns_of(elem.tag) != SDL_NS:
        return False
    local = _local(elem.tag)
    allowed = SDL_HOST_CHILDREN.get(host_local, frozenset())
    if local not in allowed:
        raise_structure(
            f"<{host_local}>（{where}）下出现未纳入 SDLXLIFF 白名单的节点 <{local}>"
            f"（第 {elem.sourceline} 行）；已显式拒绝。"
        )
    validate_sdl_subtree(elem, where, raise_structure)
    return True


def validate_header_element(
    header_elem: Any,
    where: str,
    raise_structure: Callable[[str], None],
) -> None:
    """Validate all children inside ``<file>/<header>`` for SDLXLIFF documents."""
    for child in header_elem:
        if not isinstance(child.tag, str):
            continue
        ns = _ns_of(child.tag)
        local = _local(child.tag)
        if ns == SDL_NS:
            validate_host_sdl_child("header", child, f"{where}/header", raise_structure)
        elif ns == NS12 and local in XLIFF12_HEADER_CHILDREN:
            continue
        else:
            raise_structure(
                f"<header>（{where}）里出现未知节点 <{local}>"
                f"（第 {child.sourceline} 行）；已显式拒绝。"
            )


def is_placeholder_only_seg_source(seg_source_elem: Any, ns12: str) -> bool:
    """Return True if ``<seg-source>`` contains only inline placeholders and zero ``<mrk>``."""
    has_placeholder = False

    def walk(node: Any) -> bool:
        nonlocal has_placeholder
        if (node.text or "").strip():
            return False
        for child in node:
            if not isinstance(child.tag, str):
                if (child.tail or "").strip():
                    return False
                continue
            local = _local(child.tag)
            if _ns_of(child.tag) != ns12 or local == "mrk" or local not in _PLACEHOLDER_LOCALS:
                return False
            has_placeholder = True
            if local == "g":
                if not walk(child):
                    return False
            if (child.tail or "").strip():
                return False
        return True

    return walk(seg_source_elem) and has_placeholder


def collect_seg_mrks(
    container: Any,
    ns12: str,
    *,
    recursive_g: bool,
    target_mode: bool,
    where: str,
    raise_structure: Callable[[str], None],
    preserved: Optional[List[str]] = None,
) -> List[Any]:
    """Collect ``<mrk mtype="seg">`` (or ``<seg>``) nodes, descending ``<g>`` in SDLXLIFF."""
    found: List[Any] = []

    def walk(node: Any) -> None:
        for child in node:
            if not isinstance(child.tag, str):
                if preserved is not None:
                    preserved.append(f"{where} 的注释/处理指令原样保留")
                continue
            local = _local(child.tag)
            ns = _ns_of(child.tag)
            if local == "seg" or (local == "mrk" and child.get("mtype") == "seg"):
                found.append(child)
            elif recursive_g and ns == ns12 and local == "g":
                walk(child)
            elif recursive_g and ns == ns12 and local in _PLACEHOLDER_LOCALS:
                # Trados places inter-segment skeleton tags like <x/> outside <mrk mtype="seg">.
                continue
            elif target_mode:
                raise_structure(
                    f"{where} 的 <target> 里存在无法对位到 seg 的节点 "
                    f"<{local}>（第 {child.sourceline} 行）。"
                )

    walk(container)
    return found


def parse_seg_defs(
    tu_elem: Any,
    *,
    raise_structure: Optional[Callable[[str], None]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Read ``<sdl:seg-defs>/<sdl:seg>`` attributes keyed by ``@id``; reject ``Rejected*`` conf."""
    by_mid: Dict[str, Dict[str, Any]] = {}
    seg_defs = tu_elem.find(f"{{{SDL_NS}}}seg-defs")
    if seg_defs is None:
        return by_mid
    for seg in seg_defs:
        if not isinstance(seg.tag, str) or _ns_of(seg.tag) != SDL_NS or _local(seg.tag) != "seg":
            continue
        seg_id = str(seg.get("id") or "").strip()
        if not seg_id:
            continue
        locked_raw = str(seg.get("locked") or "").strip().lower()
        conf = str(seg.get("conf") or "").strip()
        if conf and (conf.startswith("Rejected") or conf not in SDL_CONF_KNOWN):
            msg = (
                f"<sdl:seg id={seg_id!r}> 的 conf={conf!r} 处于驳回或不受支持状态"
                f"（第 {seg.sourceline} 行），Folith 显式拒绝以防状态语义失真。"
            )
            if raise_structure is not None:
                raise_structure(msg)
            raise ValueError(msg)
        origin = str(seg.get("origin") or "").strip()
        by_mid[seg_id] = {
            "locked": locked_raw in SDL_TRUTHY,
            "conf": conf,
            "origin": origin,
            "reviewed": conf in SDL_CONF_REVIEWED,
        }
    return by_mid


def collect_cmt_def_ids(root: Any) -> set[str]:
    """Return declared ``@id`` values under ``<xliff>/<sdl:doc-info>/<sdl:cmt-defs>``."""
    cids: set[str] = set()
    doc_info = root.find(f"{{{SDL_NS}}}doc-info")
    if doc_info is None:
        return cids
    cmt_defs = doc_info.find(f"{{{SDL_NS}}}cmt-defs")
    if cmt_defs is None:
        return cids
    for cmt in cmt_defs:
        if isinstance(cmt.tag, str) and _ns_of(cmt.tag) == SDL_NS and _local(cmt.tag) == "cmt-def":
            cid = str(cmt.get("id") or "").strip()
            if cid:
                cids.add(cid)
    return cids


def validate_sdl_comment_mrk(
    elem: Any,
    defined_cids: set[str],
    where: str,
    raise_structure: Callable[[str], None],
) -> None:
    """Verify ``<mrk mtype='x-sdl-comment'>`` references an existing ``cmt-def`` id."""
    cid = str(elem.get(f"{{{SDL_NS}}}cid") or elem.get("cid") or "").strip()
    if not cid:
        raise_structure(
            f"{where} 的批注锚点 <mrk mtype='x-sdl-comment'> 缺少 sdl:cid"
            f"（第 {elem.sourceline} 行）；已显式拒绝。"
        )
    if cid not in defined_cids:
        raise_structure(
            f"{where} 的批注锚点 sdl:cid={cid!r} 在 <sdl:cmt-defs> 中不存在"
            f"（第 {elem.sourceline} 行）；已显式拒绝以防悬空引用。"
        )


def index_sdl_segs(
    root: Any,
    iter_files_with_key: Callable[[Any], List[tuple[str, Any]]],
) -> Dict[str, Any]:
    """Index ``<sdl:seg-defs>/<sdl:seg>`` elements by ``file_key::tu_id#mid``."""
    segs: Dict[str, Any] = {}
    for file_key, file_elem in iter_files_with_key(root):
        for tu in file_elem.iter(f"{{{NS12}}}trans-unit"):
            tu_id = tu.get("id") or ""
            seg_defs = tu.find(f"{{{SDL_NS}}}seg-defs")
            if seg_defs is None:
                continue
            for seg in seg_defs:
                if (
                    isinstance(seg.tag, str)
                    and _ns_of(seg.tag) == SDL_NS
                    and _local(seg.tag) == "seg"
                ):
                    seg_id = str(seg.get("id") or "").strip()
                    if seg_id:
                        segs[f"{file_key}::{tu_id}#{seg_id}"] = seg
    return segs


def update_sdl_seg_conf(
    seg_elem: Optional[Any],
    *,
    orig_conf: str,
    edited: bool,
    desired_target: str,
    promote_reviewed: bool,
) -> bool:
    """Apply Slice B bidirectional ``sdl:seg/@conf`` mapping; returns True if changed."""
    if seg_elem is None:
        return False
    before = str(seg_elem.get("conf") or "")
    new_conf: Optional[str]
    if promote_reviewed:
        # SignOff stays ApprovedSignOff (never downgraded to ApprovedTranslation).
        new_conf = "ApprovedSignOff" if orig_conf == "ApprovedSignOff" else "ApprovedTranslation"
    elif edited:
        if orig_conf:
            new_conf = "Translated" if desired_target.strip() else "Draft"
        else:
            # Gate A M5: preserve omitted @conf for unconfirmed segments that had none.
            new_conf = None
    else:
        new_conf = orig_conf or None

    if new_conf is None:
        if "conf" in seg_elem.attrib:
            del seg_elem.attrib["conf"]
    elif seg_elem.get("conf") != new_conf:
        seg_elem.set("conf", new_conf)
    after = str(seg_elem.get("conf") or "")
    return before != after
