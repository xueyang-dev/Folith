"""MQXLIFF dialect support for :mod:`folith.interop.xliff_roundtrip` (#146 Slice A).

Scope (Slice A only, per Gate A compatibility matrix):
- Detect MQXLIFF by declared XML namespace URI (literal ``MQXliff``) on root
  ``<xliff>`` or ``<file>``, never by filename suffix or text substrings.
- Reject unknown ``mq:`` containers/nodes at every host or subtree position and
  reject unsampled/unknown ``mq:status`` values (including ``Reviewer2/3Confirmed``).
- Whitelist Gate A §3 metadata containers (``docinformation``, ``export-path``,
  ``commitinfos``, ``minorversions``, ``insertedmatch``, ``comments``,
  ``startingws``, ``endingws``, ``originalsource``, ``nosplitjoins``,
  ``warnings40``) for untouched preservation.
- Map trans-unit-level ``mq:locked="locked"``, ``mq:segmentproofread``, and
  ``mq:status`` into unit lock/review state; writing edited targets or promoting
  review remains explicitly refused in Slice A (core/UI stay read-only).
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional

MQ_NS = "MQXliff"
NS12 = "urn:oasis:names:tc:xliff:document:1.2"
MQ_STATUS_REVIEWED = frozenset({"ManuallyConfirmed", "Reviewer1Confirmed", "Proofread"})
MQ_STATUS_UNREVIEWED = frozenset({
    "NotStarted",
    "PartiallyEdited",
    "MachineTranslated",
    "PreTranslated",
})
MQ_STATUS_KNOWN = MQ_STATUS_REVIEWED | MQ_STATUS_UNREVIEWED

# Gate A §3: allowed MQXLIFF extension containers directly under standard XLIFF hosts.
MQ_HOST_CHILDREN: Dict[str, frozenset[str]] = {
    "xliff": frozenset(),
    "header": frozenset({"docinformation", "export-path"}),
    "group": frozenset(),
    "trans-unit": frozenset({
        "commitinfos",
        "endingws",
        "insertedmatch",
        "minorversions",
        "nosplitjoins",
        "originalsource",
        "startingws",
        "warnings40",
        "comments",
    }),
}

XLIFF12_HEADER_CHILDREN = frozenset({
    "skl", "phase-group", "glossary", "reference", "count-group", "prop-group",
    "note", "tool",
})

# Allowed child local-names inside each MQ_NS node.
MQ_SUBTREE_CHILDREN: Dict[str, frozenset[str]] = {
    "docinformation": frozenset({
        "doccomments", "externalpreviewinfo", "lqamodel", "tagdefinition", "versioninfos",
    }),
    "doccomments": frozenset(),
    "lqamodel": frozenset(),
    "versioninfos": frozenset({"minorversioninfo"}),
    "minorversioninfo": frozenset({"details"}),
    "details": frozenset(),
    "tagdefinition": frozenset({"tagdefelement"}),
    "tagdefelement": frozenset({"tagdefattribute"}),
    "tagdefattribute": frozenset(),
    "externalpreviewinfo": frozenset({"previewidsbylabels"}),
    "previewidsbylabels": frozenset({"previewidbylabel"}),
    "previewidbylabel": frozenset(),
    "export-path": frozenset(),
    "commitinfos": frozenset({"commitinfo"}),
    "commitinfo": frozenset(),
    "minorversions": frozenset({"historical-unit"}),
    "historical-unit": frozenset({
        "comments", "commitinfos", "endingws", "insertedmatch",
        "nosplitjoins", "originalsource", "startingws",
    }),
    "insertedmatch": frozenset(),
    "nosplitjoins": frozenset({"nosplitjoin"}),
    "nosplitjoin": frozenset(),
    "originalsource": frozenset(),
    "startingws": frozenset(),
    "endingws": frozenset(),
    "warnings40": frozenset({"errorwarning"}),
    "errorwarning": frozenset(),
    "comments": frozenset({"comment"}),
    "comment": frozenset(),
}

# Standard XLIFF 1.2 containers carried inside historical-unit / insertedmatch.
_OPAQUE_NS12_PARENTS: Dict[str, frozenset[str]] = {
    "historical-unit": frozenset({"source", "target", "note", "context-group"}),
    "insertedmatch": frozenset({"source", "target"}),
}


def _local(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag


def _ns_of(tag: Any) -> str:
    return tag[1:].split("}", 1)[0] if isinstance(tag, str) and tag.startswith("{") else ""


def has_declared_mq_xmlns(root: Any) -> bool:
    """Return True if root ``<xliff>`` or a top-level ``<file>`` declares ``MQXliff``."""
    candidates = [root] + [
        child for child in root if isinstance(child.tag, str) and _local(child.tag) == "file"
    ]
    for elem in candidates:
        if _ns_of(elem.tag) == MQ_NS or MQ_NS in (elem.nsmap or {}).values():
            return True
    return False


def detect_mqxliff(root: Any, raise_structure: Callable[[str], None]) -> bool:
    """Return True if root ``<xliff>`` or ``<file>`` declares ``MQXliff``."""
    found = has_declared_mq_xmlns(root)
    if not found:
        for elem in root.iter():
            if not isinstance(elem.tag, str):
                continue
            if _ns_of(elem.tag) == MQ_NS:
                raise_structure(
                    f"出现 MQXLIFF 节点 <{_local(elem.tag)}> 但根元素或 <file> 未声明 "
                    f"MQXliff 命名空间（第 {elem.sourceline} 行）；已显式拒绝。"
                )
    return found


def _validate_opaque_ns12(elem: Any, where: str, raise_structure: Callable[[str], None]) -> None:
    for node in elem.iter():
        if not isinstance(node.tag, str):
            continue
        if _ns_of(node.tag) != NS12:
            raise_structure(
                f"{where} 的历史/匹配片段内出现非 XLIFF 1.2 节点 <{_local(node.tag)}>"
                f"（第 {node.sourceline} 行）；已显式拒绝。"
            )


def validate_mq_subtree(
    elem: Any,
    where: str,
    raise_structure: Callable[[str], None],
) -> None:
    """Validate that an MQXLIFF extension node and its descendants stay in §3 whitelist."""
    local = _local(elem.tag)
    if _ns_of(elem.tag) != MQ_NS:
        raise_structure(
            f"{where} 的 MQXLIFF 节点 <{local}> 命名空间异常（第 {elem.sourceline} 行）。"
        )
    allowed_mq = MQ_SUBTREE_CHILDREN.get(local)
    if allowed_mq is None:
        raise_structure(
            f"{where} 下出现未纳入 MQXLIFF Gate A 白名单的节点 <{local}>"
            f"（第 {elem.sourceline} 行）；已显式拒绝。"
        )
    allowed_ns12 = _OPAQUE_NS12_PARENTS.get(local, frozenset())
    for child in elem:
        if not isinstance(child.tag, str):
            continue
        child_ns = _ns_of(child.tag)
        child_local = _local(child.tag)
        if child_ns == NS12 and child_local in allowed_ns12:
            _validate_opaque_ns12(child, f"{where}/<{local}>", raise_structure)
            continue
        if child_ns != MQ_NS or child_local not in allowed_mq:
            raise_structure(
                f"<{local}> 下出现未纳入 MQXLIFF 白名单的子节点 <{child_local}>"
                f"（{where}，第 {child.sourceline} 行）；已显式拒绝。"
            )
        validate_mq_subtree(child, where, raise_structure)


def validate_host_mq_child(
    host_local: str,
    elem: Any,
    where: str,
    raise_structure: Callable[[str], None],
) -> bool:
    """Return True if *elem* is a valid ``MQ_NS`` child of *host_local*, else False or raise."""
    if _ns_of(elem.tag) != MQ_NS:
        return False
    local = _local(elem.tag)
    allowed = MQ_HOST_CHILDREN.get(host_local, frozenset())
    if local not in allowed:
        raise_structure(
            f"<{host_local}>（{where}）下出现未纳入 MQXLIFF 白名单的节点 <{local}>"
            f"（第 {elem.sourceline} 行）；已显式拒绝。"
        )
    validate_mq_subtree(elem, where, raise_structure)
    return True


def validate_header_element(
    header_elem: Any,
    where: str,
    raise_structure: Callable[[str], None],
) -> None:
    """Validate all children inside ``<file>/<header>`` for MQXLIFF documents."""
    for child in header_elem:
        if not isinstance(child.tag, str):
            continue
        ns = _ns_of(child.tag)
        local = _local(child.tag)
        if ns == MQ_NS:
            validate_host_mq_child("header", child, f"{where}/header", raise_structure)
        elif ns == NS12 and local in XLIFF12_HEADER_CHILDREN:
            continue
        else:
            raise_structure(
                f"<header>（{where}）里出现未知节点 <{local}>"
                f"（第 {child.sourceline} 行）；已显式拒绝。"
            )


def parse_tu_attrs(
    tu_elem: Any,
    *,
    raise_structure: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Read MQXLIFF ``mq:*`` attributes on ``<trans-unit>``; reject unknown ``mq:status``."""
    locked_raw = str(tu_elem.get(f"{{{MQ_NS}}}locked") or "").strip().lower()
    proofread_raw = str(tu_elem.get(f"{{{MQ_NS}}}segmentproofread") or "").strip().lower()
    status = str(tu_elem.get(f"{{{MQ_NS}}}status") or "").strip()
    if status and status not in MQ_STATUS_KNOWN:
        msg = (
            f"<trans-unit id={tu_elem.get('id')!r}> 的 mq:status={status!r} 处于未采样或"
            f"不受支持状态（第 {tu_elem.sourceline} 行），Folith 显式拒绝以防状态语义失真。"
        )
        if raise_structure is not None:
            raise_structure(msg)
        raise ValueError(msg)
    locked = locked_raw == "locked"
    proofread = proofread_raw == "segmentproofread"
    return {
        "locked": locked,
        "proofread": proofread,
        "status": status,
        "reviewed": proofread or (status in MQ_STATUS_REVIEWED),
    }
