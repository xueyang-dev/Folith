"""Folith XLIFF round-trip core (#144): XLIFF 1.2 and a bounded XLIFF 2.0 slice.

Port of the contract accepted in PR #217 (``docs/xliff-contract-v1.md``), reduced
to the parts the current main can accept without touching ``core.py`` /
``views.py`` / ``adapter.py`` / ``window.py``:

1. TU/segment boundary is the segmentation boundary: one ``<trans-unit>`` (split
   per ``<seg-source>/<mrk>`` when present) or one 2.0 ``<segment>`` is one Folith
   segment pair; after import the task is locked to paragraph segmentation.
2. Identity: ``file+unit(id)+segment/mid``; write-back keeps it stable.
3. Status: 1.2 ``approved`` / ``target@state`` and 2.0 ``segment@state`` map only
   through the bounded table in :mod:`folith.interop.tu_contract`; review
   acceptance writes back through the promotion whitelist.
4. Locked units (``translate="no"`` inherited from file/group/unit) stay untouched.
5. Inline tags are shown as numbered placeholders ``⟦n⟧`` / ``⟦/n⟧``; payloads
   are carried back verbatim (unknown inline namespaces included).
6. Structural integrity is checked by deterministic XML tree comparison:
   an untouched round-trip has an empty diff; after modification only the target
   subtree (plus the approved review promotion) may differ.
7. Structures that cannot be proven safe (stacked unknown containers, unbalanced
   native code, unmatched target ``<mrk>``, invalid XML, duplicate identities,
   placeholder characters in text) are rejected with a reason and a location —
   never half-written.

XLIFF 2.0 support is deliberately bounded: multiple ``<file>`` elements and one
``<unit>`` with multiple ``<segment>`` children are covered.  ``<file>`` without
an ``id``, ``<ignorable>``, unmapped ``segment/@state``/``@subState`` and unknown
container namespaces are refused instead of guessed.  This is an automated
round-trip only; it is not a claim of independent CAT-tool validation.
"""
from __future__ import annotations

import copy
import hashlib
import io
import re
from collections import deque
from itertools import zip_longest
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import lxml.etree as LET

from folith.interop import mqxliff as _mq
from folith import segment_locks as _segment_locks
from folith.interop import sdlxliff as _sdl

CONTRACT_VERSION = "xliff-v1"

NS12 = "urn:oasis:names:tc:xliff:document:1.2"
NS20 = "urn:oasis:names:tc:xliff:document:2.0"
XLIFF_SUFFIXES = (".xliff", ".xlf")

# Folith 内联占位符（编号标签）。源文本里出现该字符时无法保证安全映射，
# 显式拒绝（TU Contract：无法证明安全的结构显式拒绝并报告）。
PLACEHOLDER_OPEN = "⟦"
TOKEN_RE = re.compile(r"⟦/(\d+)⟧|⟦(\d+)⟧")

# 1.2 内联元素：g 是容器（译文文本嵌在其中）；bpt/ept 是原生代码对；
# ph/x/it 是独立代码。
_INLINE_CONTAINER_12 = {"g"}
_INLINE_OPEN_ONLY_12 = {"bpt", "bx", "ph", "x", "it"}
_INLINE_CLOSE_ONLY_12 = {"ept", "ex"}
# 2.0 内联元素：pc 是容器；ph/cp/sc/sm 开、ec/em 闭（按文档顺序配对）。
_INLINE_CONTAINER_20 = {"pc"}
_INLINE_OPEN_ONLY_20 = {"ph", "cp", "sc", "sm"}
_INLINE_CLOSE_ONLY_20 = {"ec", "em"}

# XLIFF 2.0 segment@state 的有界映射；表外值不能安全推导 Folith 审校状态。
_STATES_20 = frozenset({"initial", "translated", "reviewed", "final"})
# 写回后可能过期的状态属性（2.0 仅 segment/@state 是白名单）。
_STATUS_ATTRS = frozenset({"approved", "state", "status", "state-qualifier", "subState"})

# 1.2 trans-unit 允许携带、且写回时原样保留的子元素。
_TRANS_UNIT_CHILDREN_12 = {
    "source", "seg-source", "target", "note", "context-group", "alt-trans",
}

EPT_SENTINEL = "\x00ept"


class XliffRoundtripError(Exception):
    """XLIFF Contract v1 错误基类；消息必须包含原因与位置。"""


class XliffVersionError(XliffRoundtripError):
    """文件不是受支持的 XLIFF 版本。"""


class XliffStructureError(XliffRoundtripError):
    """结构无法安全映射（未知命名空间容器、缺失 id、损坏节点等）。"""


class XliffTagQAError(XliffRoundtripError):
    """译文 inline 占位符缺失、多余或交叉嵌套。"""


def is_xliff_filename(filename: Any) -> bool:
    return str(filename or "").strip().lower().endswith(XLIFF_SUFFIXES)


def _local(tag: str) -> str:
    if not isinstance(tag, str):
        return "#comment" if tag is LET.Comment else "#pi"
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag


def _ns_of(tag: str) -> str:
    return tag[1:].split("}", 1)[0] if isinstance(tag, str) and tag.startswith("{") else ""


def _is_comment(elem: LET._Element) -> bool:
    return elem.tag is LET.Comment


def _is_pi(elem: LET._Element) -> bool:
    return elem.tag is LET.ProcessingInstruction


def _secure_parser() -> LET.XMLParser:
    """One explicit parser for every XLIFF entry: no DTD, no entities, no network.

    lxml only changed its *defaults* in 5.0 (requirements allow 4.9), so relying
    on the default would leave an older install resolving internal entities or
    loading a DTD.  The flags below are the documented explicit form.
    """
    return LET.XMLParser(
        resolve_entities=False,
        load_dtd=False,
        no_network=True,
        huge_tree=False,
        remove_comments=False,
        remove_pis=False,
    )


def _parse_document(source_bytes: bytes, where: str = "XLIFF 文件"):
    """Parse the whole document (root siblings included) with the secure parser."""
    try:
        tree = LET.parse(io.BytesIO(source_bytes), parser=_secure_parser())
    except LET.XMLSyntaxError as exc:
        line = getattr(exc, "position_lineno", None) or getattr(exc, "lineno", None)
        location = f"第 {line} 行" if line else "位置未知"
        raise XliffStructureError(
            f"{where} XML 解析失败：{exc}（{location}）。文件可能已损坏。") from exc
    except (ValueError, OSError) as exc:
        raise XliffStructureError(f"{where} 无法读取：{exc}") from exc
    root = tree.getroot()
    root_line = getattr(root, "sourceline", None)
    location = f"（第 {root_line} 行前）" if root_line else "（位置未知）"
    doctype = str(getattr(tree.docinfo, "doctype", "") or "")
    if doctype:
        raise XliffStructureError(
            f"{where} 含 DOCTYPE/DTD（{doctype[:120]}）{location}；"
            "出于安全原因拒绝解析。")
    for node in root.iter():
        if isinstance(node.tag, str):
            continue
        if node.tag is LET.Entity:
            node_line = getattr(node, "sourceline", None)
            node_location = f"（第 {node_line} 行）" if node_line else "（位置未知）"
            raise XliffStructureError(
                f"{where} 含 XML 实体引用（{node.text or ''}）{node_location}；"
                "出于安全原因拒绝解析。")
    return tree


def _location(elem: Optional[LET._Element], where: str) -> str:
    line = getattr(elem, "sourceline", None) if elem is not None else None
    if line:
        return f"{where}（第 {line} 行）"
    return where


@dataclass
class XliffUnit:
    """一个可对位的翻译项（TU，或 TU 内的一个 seg / segment）。"""

    instance_id: str
    source_anchor: Dict[str, Any]
    source_version: str
    source: str
    target: str = ""
    source_plain: str = ""
    tags: List[Dict[str, Any]] = field(default_factory=list)
    target_payloads: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    target_anchors: List[Dict[str, Any]] = field(default_factory=list)
    state: Dict[str, Any] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    has_target_element: bool = False

    @property
    def locked(self) -> bool:
        return bool(self.state.get("translate_no"))

    @property
    def reviewed(self) -> bool:
        return bool(self.state.get("reviewed"))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "source_anchor": self.source_anchor,
            "source_version": self.source_version,
            "source": self.source,
            "target": self.target,
            "source_plain": self.source_plain,
            "tags": self.tags,
            "target_payloads": {str(k): v for k, v in self.target_payloads.items()},
            "target_anchors": self.target_anchors,
            "state": self.state,
            "notes": self.notes,
            "has_target_element": self.has_target_element,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "XliffUnit":
        return cls(
            instance_id=data["instance_id"],
            source_anchor=data.get("source_anchor") or {},
            source_version=data.get("source_version") or "",
            source=data.get("source", ""),
            target=data.get("target", ""),
            source_plain=data.get("source_plain", ""),
            tags=[dict(tag) for tag in data.get("tags") or []],
            target_payloads={int(k): dict(v)
                             for k, v in (data.get("target_payloads") or {}).items()},
            target_anchors=[dict(a) for a in data.get("target_anchors") or []],
            state=dict(data.get("state") or {}),
            notes=list(data.get("notes") or []),
            has_target_element=bool(data.get("has_target_element")),
        )


def count_tokens(text: str) -> Dict[int, Dict[str, int]]:
    """占位符清单：``{n: {"open": 出现次数, "close": 出现次数}}``。"""
    counts: Dict[int, Dict[str, int]] = {}
    for match in TOKEN_RE.finditer(text or ""):
        close_id, open_id = match.group(1), match.group(2)
        number = int(close_id or open_id)
        entry = counts.setdefault(number, {"open": 0, "close": 0})
        entry["open" if open_id else "close"] += 1
    return counts


def _serialize(elem: LET._Element) -> str:
    # with_tail=False：负载只含元素本身，尾随文本属于外层内容。
    return LET.tostring(elem, encoding="unicode", with_tail=False)


def _pair_identity(elem: LET._Element) -> Optional[Tuple[str, str]]:
    """Return pairing key per XLIFF 1.2: ``rid`` when present, else ``id``."""
    rid = elem.get("rid")
    if rid:
        return ("rid", rid)
    elem_id = elem.get("id")
    if elem_id:
        return ("id", elem_id)
    return None


def _code_key(elem: LET._Element) -> str:
    """Stable inline-code identity (the standard ``id``, else rid/xid)."""
    for attr in ("id", "rid", "xid"):
        value = elem.get(attr)
        if value:
            return f"{_local(elem.tag)}:{value}"
    return ""


def _payload_element(xml: str) -> LET._Element:
    """Parse a serialized payload, including comment/PI payloads."""
    text = str(xml or "")
    if text.startswith("<!--") or text.startswith("<?"):
        wrapper = LET.fromstring(f"<payload>{text}</payload>",
                                 parser=_secure_parser())
        return wrapper[0]
    return LET.fromstring(text, parser=_secure_parser())


def _require_safe_text(text: str, elem: LET._Element, where: str) -> None:
    if PLACEHOLDER_OPEN in text:
        raise XliffStructureError(
            f"文本包含 Folith 保留的占位符字符 '{PLACEHOLDER_OPEN}'，无法安全映射"
            f"（{_location(elem, where)}）。")


def _raise_structure(message: str) -> None:
    raise XliffStructureError(message)


def _content_items(elem: LET._Element, ns: str, where: str,
                   preserved: List[str], *,
                   allow_sdl_mrk: bool = False,
                   defined_cids: Optional[set[str]] = None) -> Tuple[
                       str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Map mixed source/target content to (placeholder text, payloads, anchors).

    * inline XLIFF elements become numbered placeholders whose payload keeps the
      serialized element (``bx``/``ex`` and ``bpt``/``ept`` pair by ``rid``,
      else ``id``, else LIFO nesting order when neither attribute exists);
    * comments/PIs (whether directly under ``<source>``/``<target>`` or nested
      inside an inline container) are recorded independently of source/target
      tag counts: untouched units preserve them verbatim, while editing a target
      that contains comments/PIs is explicitly refused.
    """
    version = "1.2" if ns == NS12 else "2.0"
    containers = _INLINE_CONTAINER_12 if ns == NS12 else _INLINE_CONTAINER_20
    open_only = _INLINE_OPEN_ONLY_12 if ns == NS12 else _INLINE_OPEN_ONLY_20
    close_only = _INLINE_CLOSE_ONLY_12 if ns == NS12 else _INLINE_CLOSE_ONLY_20

    tags: List[Dict[str, Any]] = []
    tag_by_index: Dict[int, Dict[str, Any]] = {}
    parts: List[str] = []
    counter = [0]
    open_paired: Dict[str, List[Tuple[int, Optional[Tuple[str, str]]]]] = {
        "bpt": [], "bx": [],
    }
    # 2.0 sc/ec、sm/em 的开始编号与可选 id，用于按 startRef 校验配对。
    open_stack: List[Tuple[int, str]] = []
    anchors: List[Dict[str, Any]] = []

    def next_number() -> int:
        counter[0] += 1
        return counter[0]

    def _record_nested_meta(container: LET._Element, host: int) -> None:
        for desc in container.iter():
            if desc is container:
                continue
            if _is_comment(desc) or _is_pi(desc):
                kind = "comment" if _is_comment(desc) else "pi"
                anchors.append({
                    "host_id": host,
                    "kind": kind,
                    "xml": _serialize(desc),
                })
                preserved.append(f"{where} 内联负载的 XML {kind} 原样保留")

    def walk(node: LET._Element, host_id: int) -> None:
        for child in node:
            if _is_comment(child) or _is_pi(child):
                kind = "comment" if _is_comment(child) else "pi"
                anchors.append({
                    "host_id": host_id,
                    "kind": kind,
                    "xml": _serialize(child),
                })
                preserved.append(f"{where} 的 XML {kind} 原样保留")
                tail = child.tail or ""
                if tail:
                    _require_safe_text(tail, child, where)
                    parts.append(tail)
                continue
            tag_local = _local(child.tag)
            child_ns = _ns_of(child.tag)
            if allow_sdl_mrk and child_ns == ns and tag_local == "mrk" and str(child.get("mtype") or "") != "seg":
                mtype = str(child.get("mtype") or "")
                if mtype == "x-sdl-comment":
                    _sdl.validate_sdl_comment_mrk(
                        child, defined_cids or set(), where, _raise_structure,
                    )
                anchors.append({
                    "host_id": host_id,
                    "kind": "sdl_mrk",
                    "mtype": mtype,
                    "xml": _serialize(child),
                })
                preserved.append(f"{where} 的 <mrk mtype={child.get('mtype')!r}> 原样保留")
                head_text = child.text or ""
                if head_text:
                    _require_safe_text(head_text, child, where)
                    parts.append(head_text)
                walk(child, host_id)
            elif child_ns and child_ns != ns:
                number = next_number()
                entry = {"index": number, "kind": f"foreign:{tag_local}",
                         "container": False, "open": _serialize(child),
                         "close": None, "code_id": "", "pair_key": ""}
                tags.append(entry)
                tag_by_index[number] = entry
                parts.append(f"⟦{number}⟧")
                _record_nested_meta(child, number)
                preserved.append(
                    f"未知命名空间内联节点 <{tag_local}> 原样携带（{where}）")
            elif tag_local in containers:
                number = next_number()
                shell = copy.deepcopy(child)
                for grandchild in list(shell):
                    shell.remove(grandchild)
                shell.text = None
                shell.tail = None
                entry = {"index": number, "kind": tag_local, "container": True,
                         "open": _serialize(shell), "close": None,
                         "code_id": _code_key(child), "pair_key": ""}
                tags.append(entry)
                tag_by_index[number] = entry
                parts.append(f"⟦{number}⟧")
                head_text = child.text or ""
                if head_text:
                    _require_safe_text(head_text, child, where)
                    parts.append(head_text)
                walk(child, number)
                parts.append(f"⟦/{number}⟧")
            elif tag_local in open_only:
                number = next_number()
                pair_key = _pair_identity(child) if tag_local in ("bpt", "bx") else None
                entry = {"index": number, "kind": tag_local, "container": False,
                         "open": _serialize(child), "close": None,
                         "code_id": _code_key(child),
                         "pair_key": f"{pair_key[0]}:{pair_key[1]}" if pair_key else ""}
                tags.append(entry)
                tag_by_index[number] = entry
                parts.append(f"⟦{number}⟧")
                _record_nested_meta(child, number)
                if tag_local in ("bpt", "bx"):
                    open_paired[tag_local].append((number, pair_key))
                elif tag_local in ("sc", "sm"):
                    open_stack.append((number, str(child.get("id") or "")))
                # Nested children (e.g. 1.2 <sub>) stay in the payload verbatim.
            elif tag_local in close_only:
                if tag_local in ("ept", "ex"):
                    family = "bpt" if tag_local == "ept" else "bx"
                    pair_key = _pair_identity(child)
                    pool = open_paired[family]
                    matched_idx = None
                    for idx in range(len(pool) - 1, -1, -1):
                        if pool[idx][1] == pair_key:
                            matched_idx = idx
                            break
                    if matched_idx is None:
                        raise XliffStructureError(
                            f"XLIFF {version} 内联标签 <{tag_local}> 没有可配对的开始标记"
                            f"（{_location(child, where)}）。")
                    number, _ = pool.pop(matched_idx)
                    tag_by_index[number]["close"] = _serialize(child)
                    _record_nested_meta(child, number)
                    parts.append(f"⟦/{number}⟧")
                else:  # ec / em: pair with sc / sm by startRef, else innermost
                    if not open_stack:
                        raise XliffStructureError(
                            f"XLIFF {version} 内联标签 <{tag_local}> 没有可配对的开始标记"
                            f"（{_location(child, where)}）。")
                    start_ref = str(child.get("startRef") or "")
                    matched = None
                    if start_ref:
                        for idx in range(len(open_stack) - 1, -1, -1):
                            if open_stack[idx][1] == start_ref:
                                matched = idx
                                break
                        if matched is None:
                            raise XliffStructureError(
                                f"XLIFF {version} 内联标签 <{tag_local} startRef={start_ref!r}> "
                                f"找不到同 id 的开始标记（{_location(child, where)}）。")
                    number = open_stack.pop(
                        matched if matched is not None else len(open_stack) - 1)[0]
                    tag_by_index[number]["close"] = _serialize(child)
                    _record_nested_meta(child, number)
                    parts.append(f"⟦/{number}⟧")
            else:
                raise XliffStructureError(
                    f"XLIFF {version} 内容里出现无法安全映射的节点 <{tag_local}>"
                    f"（命名空间 '{child_ns or '无'}'）"
                    f"（{_location(child, where)}）。")
            tail = child.tail or ""
            if tail:
                _require_safe_text(tail, child, where)
                parts.append(tail)

    head = elem.text or ""
    if head:
        _require_safe_text(head, elem, where)
        parts.append(head)
    walk(elem, 0)

    if open_stack:
        raise XliffStructureError(
            f"XLIFF {version} 内联开始标记没有闭合（{where}）。")
    for family, close_name in (("bpt", "ept"), ("bx", "ex")):
        if open_paired[family]:
            raise XliffStructureError(
                f"XLIFF {version} 内联开始标记 <{family}> 多于 <{close_name}>"
                f"（{where}）。")

    return "".join(parts), tags, anchors


def _bind_target_placeholders(source_tags: List[Dict[str, Any]],
                              target_text: str,
                              target_tags: List[Dict[str, Any]],
                              target_anchors: Optional[List[Dict[str, Any]]] = None
                              ) -> Tuple[str, Dict[int, Dict[str, Any]],
                                         List[Dict[str, Any]]]:
    """Bind target placeholders to source codes by stable code identity.

    A CAT tool may write the target codes in a different order (or with its own
    payloads).  Numbering each side by occurrence would silently swap the code
    payloads when the text changes; identity (``id``/``rid``) keeps each target
    payload attached to the code the file assigned it.
    """
    by_key: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    by_pair_key: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    used: set[int] = set()
    for entry in source_tags:
        kind = str(entry.get("kind") or "")
        code_id = str(entry.get("code_id") or "")
        if code_id:
            by_key.setdefault((kind, code_id), []).append(entry)
        pair_key = str(entry.get("pair_key") or "")
        if pair_key:
            by_pair_key.setdefault((kind, pair_key), []).append(entry)

    def take(table: Dict[Tuple[str, str], List[Dict[str, Any]]],
             kind: str, ident: str) -> Optional[int]:
        if not ident:
            return None
        for candidate in table.get((kind, ident)) or ():
            num = int(candidate["index"])
            if num not in used:
                used.add(num)
                return num
        return None

    mapping: Dict[int, int] = {}
    payloads: Dict[int, Dict[str, Any]] = {}
    for target_entry in target_tags:
        target_number = int(target_entry["index"])
        target_kind = str(target_entry.get("kind") or "")
        source_number = take(by_key, target_kind, str(target_entry.get("code_id") or ""))
        if source_number is None:
            source_number = take(by_pair_key, target_kind,
                                 str(target_entry.get("pair_key") or ""))
        if source_number is None:
            # Fall back for codes without matching id/rid: same kind, document order.
            for candidate in source_tags:
                if int(candidate["index"]) in used:
                    continue
                if str(candidate.get("kind") or "") == target_kind:
                    source_number = int(candidate["index"])
                    used.add(source_number)
                    break
        if source_number is None:
            raise XliffStructureError(
                "译文中包含源文没有的内联代码 "
                f"<{target_entry.get('kind')}>（id '{target_entry.get('code_id') or '无'}'）；"
                "无法安全写回。")
        mapping[target_number] = source_number
        payloads[source_number] = {"open": target_entry.get("open"),
                                   "close": target_entry.get("close")}

    def renumber(match: "re.Match[str]") -> str:
        close_id, open_id = match.group(1), match.group(2)
        number = int(close_id or open_id)
        bound = mapping.get(number)
        if bound is None:
            return match.group(0)
        return f"⟦/{bound}⟧" if close_id else f"⟦{bound}⟧"

    rebound_anchors: List[Dict[str, Any]] = []
    for anchor in target_anchors or ():
        updated = dict(anchor)
        host_id = int(updated.get("host_id") or 0)
        if host_id:
            updated["host_id"] = mapping.get(host_id, host_id)
        rebound_anchors.append(updated)

    return TOKEN_RE.sub(renumber, target_text or ""), payloads, rebound_anchors


# ---------------------------------------------------------------------------
# 提取入口
# ---------------------------------------------------------------------------

def _classify_xliff_root(root: LET._Element) -> str:
    """Return ``"1.2"``/``"2.0"`` only for a declared, consistent XLIFF root."""
    root_ns = _ns_of(root.tag)
    root_local = _local(root.tag)
    root_line = f"（第 {root.sourceline} 行）" if getattr(root, "sourceline", None) else ""
    if root_local != "xliff" or root_ns not in (NS12, NS20):
        raise XliffVersionError(
            f"不是受支持的 XLIFF 文件：根元素为 '{root_local}'"
            f"（命名空间 '{root_ns or '无'}'）{root_line}。"
            "Folith 支持 XLIFF 1.2 与 2.0（SDLXLIFF / MQXLIFF 方言另有专门支持）。")

    version_attr = str(root.get("version") or "").strip()
    if root_ns == NS12 and not version_attr.startswith("1."):
        raise XliffVersionError(
            f"XLIFF 命名空间为 1.2 但 version 属性是 '{version_attr}'{root_line}，"
            "无法安全处理。")
    if root_ns == NS20 and version_attr != "2.0":
        raise XliffVersionError(
            f"XLIFF 2.0 命名空间的 version 属性是 '{version_attr}'{root_line}；"
            "本切片只证明 2.0 结构，无法安全处理其他 2.x 版本。")
    return "1.2" if root_ns == NS12 else "2.0"


def detect_xliff_version(source_bytes: bytes) -> str:
    """Cheap public probe used by task IO before choosing the 1.2/2.0 path."""
    return _classify_xliff_root(_parse_document(source_bytes).getroot())


def extract_xliff_units(source_bytes: bytes) -> Tuple[List[XliffUnit], Dict[str, Any]]:
    """把 XLIFF 1.2 / 2.0 文件解析成翻译项列表与 manifest。"""
    root = _parse_document(source_bytes).getroot()
    version = _classify_xliff_root(root)
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    if version == "2.0":
        units, manifest = _extract_20(root)
    else:
        units, manifest = _extract_12(root)
    for unit in units:
        unit.source_version = source_hash
    identities = [unit.instance_id for unit in units]
    if len(identities) != len(set(identities)):
        raise XliffStructureError("XLIFF 单元身份重复，无法安全写回。")
    manifest["source_hash"] = source_hash
    return units, manifest


def inspect_xliff_package(source_bytes: bytes) -> Dict[str, Any]:
    """预检一个 XLIFF 文件：解析、结构映射并产出 manifest。

    无法安全映射的结构抛 :class:`XliffRoundtripError` 子类（含原因与位置）。
    """
    _units, manifest = extract_xliff_units(source_bytes)
    return manifest


# ---------------------------------------------------------------------------
# 1.2 提取
# ---------------------------------------------------------------------------

def _iter_files_with_key_12(root: LET._Element) -> List[Tuple[str, LET._Element]]:
    """Assign stable ``file_key`` values to each top-level ``<file>`` element."""
    counts: Dict[str, int] = {}
    items: List[Tuple[str, LET._Element]] = []
    for file_ordinal, file_elem in enumerate(
        (child for child in root if _local(child.tag) == "file"), start=1
    ):
        original = str(file_elem.get("original") or "").strip()
        if original:
            counts[original] = counts.get(original, 0) + 1
            file_key = (
                original if counts[original] == 1 else f"{original}#{counts[original]}"
            )
        else:
            file_key = f"f{file_ordinal}"
        items.append((file_key, file_elem))
    return items


def _extract_12(root: LET._Element) -> Tuple[List[XliffUnit], Dict[str, Any]]:
    manifest = _new_manifest("1.2")
    sdl_mode = _sdl.detect_sdlxliff(root, _raise_structure)
    mq_mode = _mq.detect_mqxliff(root, _raise_structure)
    if sdl_mode and mq_mode:
        raise XliffStructureError("文件同时声明 SDLXLIFF 和 MQXLIFF，无法安全确定方言。")
    defined_cids = _sdl.collect_cmt_def_ids(root) if sdl_mode else set()
    manifest["dialect"] = "sdlxliff" if sdl_mode else ("mqxliff" if mq_mode else "xliff12")
    units: List[XliffUnit] = []
    preserved = manifest["preserved"]

    files = []
    for child in root:
        if _is_comment(child) or _is_pi(child):
            preserved.append("文档级注释/处理指令原样保留")
        elif _local(child.tag) == "file":
            files.append(child)
    if not files:
        raise XliffStructureError(
            f"XLIFF 1.2 文件里没有 <file> 元素（第 {root.sourceline} 行）。")
    manifest["file_count"] = len(files)
    for child in root:
        if _local(child.tag) != "file":
            if _is_comment(child) or _is_pi(child):
                continue
            if sdl_mode and _sdl.validate_host_sdl_child("xliff", child, "<xliff>", _raise_structure):
                preserved.append(f"SDLXLIFF <{_local(child.tag)}> 原样保留")
                continue
            if mq_mode and _mq.validate_host_mq_child("xliff", child, "<xliff>", _raise_structure):
                preserved.append(f"MQXLIFF <{_local(child.tag)}> 原样保留")
                continue
            if _ns_of(child.tag) and _ns_of(child.tag) != NS12:
                raise XliffStructureError(
                    f"<xliff> 下出现未知命名空间节点 <{_local(child.tag)}>"
                    f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，"
                    "已显式拒绝。")

    for file_key, file_elem in _iter_files_with_key_12(root):
        file_translate_no = str(file_elem.get("translate") or "yes").lower() == "no"
        body = None
        for child in file_elem:
            if _is_comment(child) or _is_pi(child):
                preserved.append(f"file '{file_key}' 里的注释/处理指令原样保留")
                continue
            local = _local(child.tag)
            if local == "body":
                body = child
            elif local == "header":
                if sdl_mode:
                    _sdl.validate_header_element(child, f"file '{file_key}'", _raise_structure)
                elif mq_mode:
                    _mq.validate_header_element(child, f"file '{file_key}'", _raise_structure)
                preserved.append(f"file '{file_key}' 的 header 元数据原样保留")
            elif _ns_of(child.tag) != NS12:
                raise XliffStructureError(
                    f"<file>（'{file_key}'）下出现未知命名空间节点 <{local}>"
                    f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，"
                    "已显式拒绝。")
            else:
                raise XliffStructureError(
                    f"<file>（'{file_key}'）下出现无法映射的 XLIFF 节点 <{local}>"
                    f"（第 {child.sourceline} 行）。")
        if body is None:
            raise XliffStructureError(
                f"XLIFF 1.2 <file>（'{file_key}'）缺少 <body>"
                f"（第 {file_elem.sourceline} 行）。")

        def walk_body(container: LET._Element, group_locked: bool,
                      file_key: str = file_key, host_local: str = "body") -> None:
            for child in container:
                if _is_comment(child) or _is_pi(child):
                    preserved.append("正文注释/处理指令原样保留")
                    continue
                local = _local(child.tag)
                if local == "group":
                    child_locked = group_locked or \
                        str(child.get("translate") or "yes").lower() == "no"
                    walk_body(child, child_locked, host_local="group")
                elif local == "trans-unit":
                    _extract_trans_unit_12(child, file_key, group_locked,
                                           units, manifest, preserved,
                                           sdl_mode=sdl_mode,
                                           mq_mode=mq_mode,
                                           defined_cids=defined_cids)
                elif sdl_mode and _sdl.validate_host_sdl_child(
                    host_local, child, f"<{host_local}>（file '{file_key}'）", _raise_structure
                ):
                    preserved.append(f"file '{file_key}' 的 <sdl:{local}> 原样保留")
                elif mq_mode and _mq.validate_host_mq_child(
                    host_local, child, f"<{host_local}>（file '{file_key}'）", _raise_structure
                ):
                    preserved.append(f"file '{file_key}' 的 <mq:{local}> 原样保留")
                elif _ns_of(child.tag) != NS12:
                    raise XliffStructureError(
                        f"<body>（file '{file_key}'）里出现未知命名空间节点 <{local}>"
                        f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，"
                        "已显式拒绝。")
                else:
                    raise XliffStructureError(
                        f"<body>（file '{file_key}'）里出现无法映射的节点 <{local}>"
                        f"（第 {child.sourceline} 行）。")

        walk_body(body, file_translate_no)

    manifest["counts"]["units"] = len(units)
    manifest["unit_count"] = len(units)
    manifest["counts"]["locked"] = sum(1 for u in units if u.locked)
    manifest["counts"]["empty_source"] = sum(1 for u in units if not u.source_plain.strip())
    manifest["counts"]["with_inline"] = sum(1 for u in units if u.tags)
    manifest["counts"]["with_target"] = sum(1 for u in units if u.has_target_element)
    manifest["counts"]["notes"] = sum(len(u.notes) for u in units)
    manifest["supported"] = [
        "XLIFF 1.2 翻译单元（trans-unit，含 seg-source 按 seg 对位）",
        "inline 标签：bpt/ept、bx/ex、ph、x、it、g（编号占位符 + 负载保全）",
        "locked 段（translate=\"no\"）原样保留",
        "注释 note / 上下文组 context-group 原样保留",
    ]
    return units, manifest


def _extract_trans_unit_12(tu: LET._Element, file_key: str, inherited_locked: bool,
                           units: List[XliffUnit], manifest: Dict[str, Any],
                           preserved: List[str], *,
                           sdl_mode: bool = False,
                           mq_mode: bool = False,
                           defined_cids: Optional[set[str]] = None) -> None:
    tu_id = str(tu.get("id") or "").strip()
    if not tu_id:
        raise XliffStructureError(
            f"trans-unit 缺少 id 属性（file '{file_key}'，"
            f"第 {tu.sourceline} 行）；没有身份的翻译单元无法安全写回。")
    where = f"file '{file_key}'，trans-unit '{tu_id}'"
    translate_no = inherited_locked or \
        str(tu.get("translate") or "yes").lower() == "no"
    approved = str(tu.get("approved") or "").lower() == "yes"
    seg_defs = _sdl.parse_seg_defs(tu, raise_structure=_raise_structure) if sdl_mode else {}
    mq_info = _mq.parse_tu_attrs(tu, raise_structure=_raise_structure) if mq_mode else None

    source_elem = None
    seg_source_elem = None
    target_elem = None
    notes: List[str] = []
    for child in tu:
        if _is_comment(child) or _is_pi(child):
            preserved.append(f"{where} 的注释/处理指令原样保留")
            continue
        local = _local(child.tag)
        if local == "source" and source_elem is None:
            source_elem = child
        elif local == "seg-source" and seg_source_elem is None:
            seg_source_elem = child
        elif local == "target" and target_elem is None:
            target_elem = child
        elif local == "note":
            notes.append((child.text or "").strip())
        elif local in ("context-group", "alt-trans"):
            preserved.append(f"{where} 的 <{local}> 原样保留")
        elif sdl_mode and _sdl.validate_host_sdl_child("trans-unit", child, where, _raise_structure):
            preserved.append(f"{where} 的 <sdl:{local}> 原样保留")
        elif mq_mode and _mq.validate_host_mq_child("trans-unit", child, where, _raise_structure):
            preserved.append(f"{where} 的 <mq:{local}> 原样保留")
        elif _ns_of(child.tag) != NS12:
            raise XliffStructureError(
                f"{where} 下出现未知命名空间节点 <{local}>"
                f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，已显式拒绝。")
        else:
            raise XliffStructureError(
                f"{where} 下出现无法映射的 XLIFF 节点 <{local}>"
                f"（第 {child.sourceline} 行）。")
    if source_elem is None and seg_source_elem is None:
        raise XliffStructureError(
            f"{where} 缺少 <source>（第 {tu.sourceline} 行）。")

    # 源侧内容：seg-source 按 seg 对位，否则整个 source 一个对位项。
    placeholder_only_tu = False
    if seg_source_elem is not None:
        segs = _sdl.collect_seg_mrks(
            seg_source_elem, NS12, recursive_g=sdl_mode, target_mode=False,
            where=where, raise_structure=_raise_structure,
        )
        if not segs:
            if sdl_mode and _sdl.is_placeholder_only_seg_source(seg_source_elem, NS12):
                placeholder_only_tu = True
                source_items = [(None, source_elem if source_elem is not None else seg_source_elem)]
            else:
                raise XliffStructureError(
                    f"{where} 的 <seg-source> 没有 <seg>"
                    f"（第 {seg_source_elem.sourceline} 行）。")
        else:
            source_items = []
            for seg_ordinal, seg in enumerate(segs, start=1):
                mid = str(seg.get("mid") or "").strip()
                source_items.append((mid or f"s{seg_ordinal}", seg))
    else:
        source_items = [(None, source_elem)]

    # 目标侧内容：有 seg-source 且非纯占位 TU 时，target 里的 mrk mtype="seg" 按 mid 对位。
    target_by_key: Dict[Optional[str], LET._Element] = {}
    if target_elem is not None:
        if seg_source_elem is not None and not placeholder_only_tu:
            target_mrk_list = _sdl.collect_seg_mrks(
                target_elem, NS12, recursive_g=sdl_mode, target_mode=True,
                where=where, raise_structure=_raise_structure, preserved=preserved,
            )
            for mrk in target_mrk_list:
                mid = str(mrk.get("mid") or "").strip()
                if not mid:
                    raise XliffStructureError(
                        f"{where} 的 <target> 里 mtype=\"seg\" 的 <mrk> 缺少 mid"
                        f"（第 {mrk.sourceline} 行）。")
                target_by_key[mid] = mrk
        else:
            target_by_key[None] = target_elem

    target_state = str(target_elem.get("state") or "") \
        if target_elem is not None else ""
    for seg_key, source_item in source_items:
        seg_text, seg_tags, _source_anchors = _content_items(
            source_item, NS12, f"{where} 的 source", preserved,
            allow_sdl_mrk=sdl_mode, defined_cids=defined_cids)
        seg_target = ""
        target_payloads: Dict[int, Dict[str, Any]] = {}
        target_anchors: List[Dict[str, Any]] = []
        target_item = target_by_key.get(seg_key)
        if target_item is not None:
            target_where = f"{where} 的 target" + (f"/mid '{seg_key}'" if seg_key else "")
            raw_target, target_tags, target_anchors = _content_items(
                target_item, NS12, target_where, preserved,
                allow_sdl_mrk=sdl_mode, defined_cids=defined_cids)
            seg_target, target_payloads, target_anchors = _bind_target_placeholders(
                seg_tags, raw_target, target_tags, target_anchors)
        seg_info = seg_defs.get(seg_key or "") if seg_key else None
        seg_locked = (
            translate_no
            or bool(seg_info and seg_info.get("locked"))
            or bool(mq_info and mq_info.get("locked"))
        )
        seg_conf = str(seg_info.get("conf") or "") if seg_info else ""
        seg_reviewed = (
            approved
            or target_state in ("final", "signed-off")
            or bool(seg_info and seg_info.get("reviewed"))
            or bool(mq_info and mq_info.get("reviewed"))
        )
        unit_state: Dict[str, Any] = {
            "translate_no": seg_locked,
            "approved": approved,
            "target_state": target_state,
            "reviewed": seg_reviewed,
        }
        if sdl_mode:
            unit_state["sdl_locked"] = bool(seg_info and seg_info.get("locked"))
            if seg_conf:
                unit_state["sdl_conf"] = seg_conf
            if seg_info and seg_info.get("origin"):
                unit_state["sdl_origin"] = seg_info["origin"]
        if mq_mode and mq_info is not None:
            unit_state["mq_locked"] = bool(mq_info["locked"])
            unit_state["mq_proofread"] = bool(mq_info["proofread"])
            if mq_info["status"]:
                unit_state["mq_status"] = mq_info["status"]
        instance_id = f"{file_key}::{tu_id}" + (f"#{seg_key}" if seg_key else "")
        units.append(XliffUnit(
            instance_id=instance_id,
            source_anchor={"file_key": file_key, "unit_id": tu_id,
                           "seg": seg_key,
                           "kind": "seg" if seg_key else "trans-unit"},
            source_version="",
            source=seg_text,
            target=seg_target,
            source_plain=strip_tokens(seg_text),
            tags=seg_tags,
            target_payloads=target_payloads,
            target_anchors=target_anchors,
            state=unit_state,
            notes=list(notes),
            has_target_element=target_item is not None,
        ))


# ---------------------------------------------------------------------------
# 2.0 提取
# ---------------------------------------------------------------------------

def _iter_files_with_key_20(root: LET._Element) -> List[Tuple[str, LET._Element]]:
    """Return ``(file@id, element)``; 2.0 requires a unique file id."""
    items: List[Tuple[str, LET._Element]] = []
    seen: set[str] = set()
    for file_elem in (
        child for child in root if _local(child.tag) == "file"
    ):
        file_id = str(file_elem.get("id") or "").strip()
        if not file_id:
            raise XliffStructureError(
                f"XLIFF 2.0 <file> 缺少 id 属性（第 {file_elem.sourceline} 行）；"
                "没有文件身份的单元无法安全写回。")
        if file_id in seen:
            raise XliffStructureError(
                f"XLIFF 2.0 <file> id '{file_id}' 重复（第 {file_elem.sourceline} 行）；"
                "单元身份会冲突。")
        seen.add(file_id)
        items.append((file_id, file_elem))
    return items


def _iter_units_20(container: LET._Element) -> List[LET._Element]:
    """Return only structural group/unit descendants, never skeleton payloads."""
    units: List[LET._Element] = []
    for child in container:
        if _is_comment(child) or _is_pi(child) or _ns_of(child.tag) != NS20:
            continue
        local = _local(child.tag)
        if local == "group":
            units.extend(_iter_units_20(child))
        elif local == "unit":
            units.append(child)
    return units


def _languages_20(root: LET._Element, files: List[LET._Element]) -> Tuple[str, str]:
    """Read one unambiguous 2.0 language pair from xliff/file overrides.

    XLIFF 2.0 requires ``srcLang`` on the root element; a file may override it.
    One task can only carry one source language, so conflicting overrides are
    refused instead of silently picking one.  ``trgLang`` is optional.
    """
    if not str(root.get("srcLang") or "").strip():
        raise XliffStructureError(
            f"XLIFF 2.0 根 <xliff> 缺少 srcLang 属性（第 {root.sourceline} 行）；"
            "没有源语言无法安全导入。")
    values: Dict[str, List[str]] = {"srcLang": [], "trgLang": []}
    for element in [root, *files]:
        for key in values:
            values[key].append(str(element.get(key) or "").strip())
    result: Dict[str, str] = {}
    for key, languages in values.items():
        known = {value.casefold() for value in languages if value}
        if len(known) > 1:
            raise XliffStructureError(
                f"XLIFF 2.0 的 {key} 在 <xliff>/<file> 间不一致"
                f"（{', '.join(sorted(known))}，第 {root.sourceline} 行起）；"
                "无法确定任务语言。")
        result[key] = next((value for value in languages if value), "")
    return result["srcLang"], result["trgLang"]


def _extract_20(root: LET._Element) -> Tuple[List[XliffUnit], Dict[str, Any]]:
    manifest = _new_manifest("2.0")
    units: List[XliffUnit] = []
    preserved = manifest["preserved"]

    files = _iter_files_with_key_20(root)
    if not files:
        raise XliffStructureError(
            f"XLIFF 2.0 文件里没有 <file> 元素（第 {root.sourceline} 行）。")
    manifest["file_count"] = len(files)
    manifest["source_language"], manifest["target_language"] = _languages_20(
        root, [file_elem for _file_id, file_elem in files])
    for child in root:
        if _is_comment(child) or _is_pi(child):
            preserved.append("XLIFF 2.0 文档级注释/处理指令原样保留")
            continue
        if _local(child.tag) == "file" and _ns_of(child.tag) == NS20:
            continue
        raise XliffStructureError(
            f"<xliff> 下出现未知命名空间节点 <{_local(child.tag)}>"
            f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，已显式拒绝。")

    for file_id, file_elem in files:
        _walk_container_20(file_elem,
                           str(file_elem.get("translate") or "yes").lower() == "no",
                           f"file '{file_id}'", units, manifest, preserved)

    _finish_manifest(manifest, units, "2.0")
    return units, manifest


def _walk_container_20(container: LET._Element, locked: bool, container_path: str,
                       units: List[XliffUnit], manifest: Dict[str, Any],
                       preserved: List[str]) -> None:
    for child in container:
        if _is_comment(child) or _is_pi(child):
            preserved.append(f"'{container_path}' 的注释/处理指令原样保留")
            continue
        local = _local(child.tag)
        child_ns = _ns_of(child.tag)
        if child_ns and child_ns != NS20:
            raise XliffStructureError(
                f"'{container_path}' 下出现未知命名空间节点 <{local}>"
                f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，已显式拒绝。")
        if local == "group":
            _walk_container_20(
                child,
                locked or str(child.get("translate") or "yes").lower() == "no",
                f"{container_path}/group", units, manifest, preserved)
        elif local == "unit":
            _extract_unit_20(child, container_path, locked,
                             units, manifest, preserved)
        elif local in ("notes", "skeleton", "originalData"):
            preserved.append(f"'{container_path}' 的 <{local}> 原样保留")
        else:
            raise XliffStructureError(
                f"'{container_path}' 下出现无法映射的节点 <{local}>"
                f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，已显式拒绝。")


def _collect_notes_20(node: LET._Element) -> List[str]:
    return [(note.text or "").strip()
            for note in node.iter(f"{{{NS20}}}note")]


def _extract_unit_20(unit_elem: LET._Element, container_path: str,
                     inherited_locked: bool, units: List[XliffUnit],
                     manifest: Dict[str, Any], preserved: List[str]) -> None:
    unit_id = str(unit_elem.get("id") or "").strip()
    if not unit_id:
        raise XliffStructureError(
            f"XLIFF 2.0 <unit> 缺少 id 属性（'{container_path}'，"
            f"第 {unit_elem.sourceline} 行）；没有身份的翻译单元无法安全写回。")
    where = f"{container_path}，unit '{unit_id}'"
    translate_no = inherited_locked or \
        str(unit_elem.get("translate") or "yes").lower() == "no"
    unit_notes: List[str] = []
    segments: List[LET._Element] = []
    for child in unit_elem:
        if _is_comment(child) or _is_pi(child):
            preserved.append(f"{where} 的注释/处理指令原样保留")
            continue
        local = _local(child.tag)
        child_ns = _ns_of(child.tag)
        if child_ns and child_ns != NS20:
            raise XliffStructureError(
                f"{where} 下出现未知命名空间节点 <{local}>"
                f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，已显式拒绝。")
        if local == "segment":
            segments.append(child)
        elif local == "notes":
            unit_notes.extend(_collect_notes_20(child))
            preserved.append(f"{where} 的 <notes> 原样保留")
        elif local == "originalData":
            preserved.append(f"{where} 的 <originalData> 原样保留")
        else:
            raise XliffStructureError(
                f"{where} 下出现无法映射的节点 <{local}>"
                f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，已显式拒绝。")

    if not segments:
        raise XliffStructureError(
            f"{where} 没有 <segment>（第 {unit_elem.sourceline} 行）。")
    for seg_ordinal, seg in enumerate(segments, start=1):
        seg_id = str(seg.get("id") or "").strip() or f"s{seg_ordinal}"
        seg_where = f"{where}，segment '{seg_id}'"
        # Unit notes apply to every segment; a segment note stays on its segment.
        notes = list(unit_notes)
        source_elem = None
        target_elem = None
        for child in seg:
            if _is_comment(child) or _is_pi(child):
                preserved.append(f"{seg_where} 的注释/处理指令原样保留")
                continue
            local = _local(child.tag)
            child_ns = _ns_of(child.tag)
            if child_ns and child_ns != NS20:
                raise XliffStructureError(
                    f"{seg_where} 下出现未知命名空间节点 <{local}>"
                    f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，"
                    "已显式拒绝。")
            if local == "source" and source_elem is None:
                source_elem = child
            elif local == "target" and target_elem is None:
                target_elem = child
            elif local == "notes":
                notes.extend(_collect_notes_20(child))
                preserved.append(f"{seg_where} 的 <notes> 原样保留")
            else:
                raise XliffStructureError(
                    f"{seg_where} 下出现无法映射的节点 <{local}>"
                    f"（第 {child.sourceline} 行）；Folith 无法证明其往返安全，"
                    "已显式拒绝。")
        if source_elem is None:
            raise XliffStructureError(
                f"{seg_where} 缺少 <source>（第 {seg.sourceline} 行）。")
        seg_locked = translate_no or \
            str(seg.get("translate") or "yes").lower() == "no"
        raw_state = str(seg.get("state") or "")
        if raw_state and raw_state not in _STATES_20:
            raise XliffStructureError(
                f"{seg_where} 的 state='{raw_state}'（第 {seg.sourceline} 行）"
                f"不在可映射范围（{', '.join(sorted(_STATES_20))}）；"
                "无法证明状态写回安全，已显式拒绝。")
        seg_text, seg_tags, _anchors_20 = _content_items(
            source_elem, NS20, f"{seg_where} 的 source", preserved)
        seg_target = ""
        target_payloads: Dict[int, Dict[str, Any]] = {}
        target_anchors: List[Dict[str, Any]] = []
        if target_elem is not None:
            raw_target, target_tags, target_anchors = _content_items(
                target_elem, NS20, f"{seg_where} 的 target", preserved)
            seg_target, target_payloads, target_anchors = _bind_target_placeholders(
                seg_tags, raw_target, target_tags, target_anchors)
        file_key = _file_key_of(container_path)
        units.append(XliffUnit(
            instance_id=f"{file_key}::{unit_id}#{seg_id}",
            source_anchor={"file_key": file_key,
                           "unit_id": unit_id, "seg": seg_id,
                           "kind": "segment"},
            source_version="",
            source=seg_text,
            target=seg_target,
            source_plain=strip_tokens(seg_text),
            tags=seg_tags,
            target_payloads=target_payloads,
            target_anchors=target_anchors,
            state={"translate_no": seg_locked, "target_state": raw_state,
                   "reviewed": raw_state in ("reviewed", "final")},
            notes=list(notes),
            has_target_element=target_elem is not None,
        ))


def _file_key_of(container_path: str) -> str:
    # container_path 形如 "file 'f1'" 或 "file 'f1'/group"。
    head = container_path.split("/group", 1)[0]
    return head.split("'", 2)[1] if "'" in head else head


def _finish_manifest(manifest: Dict[str, Any], units: List[XliffUnit],
                     version: str) -> None:
    manifest["counts"]["units"] = len(units)
    manifest["unit_count"] = len(units)
    manifest["counts"]["locked"] = sum(1 for u in units if u.locked)
    manifest["counts"]["empty_source"] = sum(
        1 for u in units if not u.source_plain.strip())
    manifest["counts"]["with_inline"] = sum(1 for u in units if u.tags)
    manifest["counts"]["with_target"] = sum(1 for u in units if u.has_target_element)
    manifest["counts"]["notes"] = sum(len(u.notes) for u in units)
    if version == "1.2":
        manifest["supported"] = [
            "XLIFF 1.2 翻译单元（trans-unit，含 seg-source 时按 seg 对位）",
            "inline 标签：bpt/ept、ph、x、it、g（编号占位符 + 负载保全）",
            "locked 段（translate=\"no\"）原样保留",
            "注释 note / 上下文组 context-group 原样保留",
        ]
    else:
        manifest["supported"] = [
            "XLIFF 2.0 翻译单元（多 file；unit 内多 segment 按 segment 对位）",
            "inline 标签：ph、cp、pc、sc/ec、sm/em（编号占位符 + 负载保全）",
            "locked 段（file/group/unit 继承的 translate=\"no\"）原样保留",
            "元数据 notes / skeleton / originalData 原样保留",
        ]


# ---------------------------------------------------------------------------
# 占位符工具与 manifest
# ---------------------------------------------------------------------------

def strip_tokens(text: str) -> str:
    return TOKEN_RE.sub("", text or "")


def _new_manifest(xliff_version: str) -> Dict[str, Any]:
    return {
        "contract": CONTRACT_VERSION,
        "xliff_version": xliff_version,
        "file_count": 0,
        "unit_count": 0,
        "counts": {"units": 0, "locked": 0, "empty_source": 0,
                   "with_inline": 0, "with_target": 0, "notes": 0},
        "supported": [],
        "preserved": [],
        "rejected": [],
    }


# ---------------------------------------------------------------------------
# 写回
# ---------------------------------------------------------------------------

def _merge_tag_table(tags: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """把同一编号的多条负载（如 bpt 的 open 与 ept 的 close）合并。"""
    table: Dict[int, Dict[str, Any]] = {}
    for entry in tags:
        number = int(entry["index"])
        merged = table.setdefault(
            number, {"index": number, "kind": entry.get("kind", ""),
                     "container": bool(entry.get("container")),
                     "open": None, "close": None})
        if entry.get("open"):
            merged["open"] = entry["open"]
        if entry.get("close"):
            merged["close"] = entry["close"]
        if entry.get("container"):
            merged["container"] = True
    return table


def validate_target_tags(unit: XliffUnit, target_text: str) -> None:
    """确定性 Tag QA：译文的占位符必须与源文一一对应、容器正确嵌套且成对代码先开后闭。"""
    source_counts = count_tokens(unit.source)
    target_counts = count_tokens(target_text or "")
    for number, expected in sorted(source_counts.items()):
        actual = target_counts.get(number, {"open": 0, "close": 0})
        if actual != expected:
            raise XliffTagQAError(
                f"译文占位符与源文不一致（单元 '{unit.instance_id}'）："
                f"⟦{number}⟧ 源文 {expected}，译文 {actual}。"
                "请补齐或删除占位符后重试。")
    for number in sorted(target_counts):
        if number not in source_counts:
            raise XliffTagQAError(
                f"译文包含源文中不存在的占位符 ⟦{number}⟧"
                f"（单元 '{unit.instance_id}'）。")
    # 容器嵌套检查 + 成对空/原生代码（bpt/ept、bx/ex、sc/ec、sm/em）先开后闭检查。
    containers = {int(t["index"]) for t in unit.tags if t.get("container")}
    paired_codes = {
        int(t["index"]) for t in unit.tags
        if not t.get("container")
        and (t.get("close") or t.get("kind") in ("bpt", "bx", "sc", "sm"))
    }
    stack: List[int] = []
    open_balance: Dict[int, int] = {}
    for match in TOKEN_RE.finditer(target_text or ""):
        close_id, open_id = match.group(1), match.group(2)
        if open_id:
            number = int(open_id)
            if number in containers:
                stack.append(number)
            elif number in paired_codes:
                open_balance[number] = open_balance.get(number, 0) + 1
        else:
            number = int(close_id)
            if number in containers:
                if not stack or stack[-1] != number:
                    raise XliffTagQAError(
                        f"译文占位符交叉嵌套（单元 '{unit.instance_id}'）："
                        f"⟦/{number}⟧ 与打开顺序不一致。")
                stack.pop()
            elif number in paired_codes:
                if open_balance.get(number, 0) <= 0:
                    raise XliffTagQAError(
                        f"译文占位符关闭先于打开（单元 '{unit.instance_id}'）："
                        f"⟦/{number}⟧ 出现在 ⟦{number}⟧ 之前。")
                open_balance[number] -= 1


def _render_content(parent: LET._Element, text: str,
                    tag_table: Dict[int, Dict[str, Any]],
                    anchors: Optional[List[Dict[str, Any]]] = None) -> None:
    """把带占位符的译文渲染为 parent 的子节点（payload 深拷贝回填）。

    Editing a target that contains XML comments/PIs (``anchors``) is refused at
    :func:`write_roundtrip_xliff` so comments can never be shifted or dropped.
    """
    if anchors:
        raise XliffStructureError(
            "译文包含 XML 注释/处理指令，暂不支持编辑写回以防注释移位；"
            "请原样保留该段或在原 CAT 工具中处理。")

    payload_cache: Dict[str, LET._Element] = {}

    def payload(xml: str) -> LET._Element:
        elem = payload_cache.get(xml)
        if elem is None:
            elem = _payload_element(xml)
            payload_cache[xml] = elem
        return copy.deepcopy(elem)

    # 每层宿主（parent 或已打开的容器）各自记录「最后放置的节点」，
    # 文本归属规则：宿主还没有子节点 → host.text；否则 → 最后节点的 tail。
    host_stack: List[List[Any]] = [[parent, None]]

    def emit_text(chunk: str) -> None:
        if not chunk:
            return
        host, last = host_stack[-1]
        if last is None:
            host.text = (host.text or "") + chunk
        else:
            last.tail = (last.tail or "") + chunk

    def append_node(elem: LET._Element) -> None:
        host, _ = host_stack[-1]
        host.append(elem)
        host_stack[-1][1] = elem

    for child in list(parent):
        parent.remove(child)
    parent.text = None

    cursor = 0
    for match in TOKEN_RE.finditer(text or ""):
        emit_text(text[cursor:match.start()])
        close_id, open_id = match.group(1), match.group(2)
        number = int(close_id or open_id)
        entry = tag_table.get(number)
        if entry is None:
            raise XliffTagQAError(f"译文占位符 ⟦{number}⟧ 没有对应的负载表。")
        if open_id:
            if entry.get("open"):
                append_node(payload(entry["open"]))
            if entry.get("container"):
                host, _ = host_stack[-1]
                host_stack.append([host[-1], None])
        else:
            if entry.get("container"):
                if len(host_stack) < 2:
                    raise XliffTagQAError(
                        f"译文占位符 ⟦/{number}⟧ 没有对应的开始占位符。")
                closed = host_stack.pop()
                host_stack[-1][1] = closed[0]
            elif entry.get("close"):
                append_node(payload(entry["close"]))
        cursor = match.end()
    emit_text(text[cursor:])


def _resolve_state_units(source_bytes: bytes,
                         state: Dict[str, Any]) -> Tuple[List[XliffUnit], Dict[str, Any]]:
    units, manifest = extract_xliff_units(source_bytes)
    pairs = state.get("pairs") or []
    # 2.0 keeps every segment as a task row, including empty/whitespace-only and
    # placeholder-only sources. 1.2 / SDLXLIFF / MQXLIFF retain their historical
    # non-empty pair set so tasks created by older builds still export.
    if manifest["xliff_version"] == "2.0":
        imported_units = units
    else:
        imported_units = [unit for unit in units if unit.source_plain.strip()]
    if len(pairs) != len(imported_units):
        raise XliffRoundtripError("任务段数与 XLIFF 单元不一致，无法安全写回。")
    for unit in units:
        # 记录文件里现有译文，写回时用于判定「该单元未被修改」。
        unit.state["file_target"] = unit.target
        unit.state["file_reviewed"] = unit.reviewed
    for unit, pair in zip(imported_units, pairs):
        pair = pair or {}
        pair_id = str(pair.get("xliff_instance_id") or "")
        if pair_id != unit.instance_id or pair.get("xliff_source_hash") != manifest["source_hash"]:
            raise XliffRoundtripError(f"单元 '{unit.instance_id}' 的身份或源文件已变化，无法安全写回。")
        if str(pair.get("source") or "").replace("\n", " ") != unit.source.replace("\n", " "):
            raise XliffRoundtripError(f"单元 '{unit.instance_id}' 的源文已变化，无法安全写回。")
        unit.target = str(pair.get("target") or "")
        if _segment_locks.writable_after_unlock(pair):
            # The user lifted an imported lock in this task.  Write the new
            # target, but never rewrite the file's own lock attribute.
            unit.state["original_locked"] = True
            unit.state["translate_no"] = False
        confirmed = bool(pair.get("reviewed") or pair.get("human_accepted"))
        # 2.0 的 reviewed/final 在改译后可以被人工重新确认；不能再要求
        # “文件原本未审”，否则重新确认会被 _revoke_reviewed 覆盖回 translated。
        # 1.2 与方言保持原有的“只对未审单元做提升”语义。
        unit.state["promote_reviewed"] = (
            confirmed if manifest["xliff_version"] == "2.0"
            else confirmed and not unit.reviewed
        )
    return units, manifest


def write_roundtrip_xliff(source_bytes: bytes, units_or_state: Any, *,
                          target_lang: Optional[str] = None) -> Tuple[bytes, Dict[str, Any]]:
    """把译文外科手术式写回原 XLIFF 文件。

    - 未修改的节点原样保留（no-op 往返的结构 diff 为空）；
    - 只有 target 元素的内容与审校提升（1.2 ``approved`` / 2.0 ``state``）允许变化；
    - locked 段永不触碰；
    - Tag QA 失败时抛 :class:`XliffTagQAError`，不产出半成品。
    """
    if isinstance(units_or_state, dict):
        units, manifest = _resolve_state_units(source_bytes, units_or_state)
    elif isinstance(units_or_state, list):
        units = [u if isinstance(u, XliffUnit) else XliffUnit.from_dict(u)
                 for u in units_or_state]
        units, manifest = _rebind_units(source_bytes, units)
    else:
        raise ValueError(f"Unsupported units_or_state type: {type(units_or_state)}")

    # 空译文不参与 Tag QA；如果原文件已有译文，空值代表显式清空。
    # 一旦有译文，占位符必须与源文一一对应。
    for unit in units:
        if unit.locked:
            continue
        desired = unit.target or ""
        file_target = str(unit.state.get("file_target") or "")
        if desired != file_target and unit.target_anchors:
            raise XliffStructureError(
                f"单元 '{unit.instance_id}' 的译文（含嵌套标签）包含 XML 注释/处理指令，"
                "暂不支持编辑写回以防注释移位；请原样保留该段或在原 CAT 工具中处理。")
        if not unit.locked and unit.target.strip():
            validate_target_tags(unit, unit.target)

    tree = _parse_document(source_bytes, "XLIFF 源文件")
    root = tree.getroot()
    xliff_version = manifest["xliff_version"]
    ns = NS12 if xliff_version == "1.2" else NS20
    sdl_mode = manifest.get("dialect") == "sdlxliff"
    mq_mode = manifest.get("dialect") == "mqxliff"
    nodes = _index_units(root, ns)
    target_mrks = _index_target_mrks(root, ns)
    sdl_segs = (
        _sdl.index_sdl_segs(root, _iter_files_with_key_12)
        if (ns == NS12 and sdl_mode)
        else {}
    )

    checked_tus: set[int] = set()
    # Check the actual target XML subtree (including serialized inline payloads)
    # and unmapped mixed status attributes before applying any mutation.
    for unit in units:
        node = nodes.get(unit.instance_id)
        if node is None:
            raise XliffRoundtripError(
                f"源文件里找不到单元 '{unit.instance_id}' 的锚点；源文件与任务不匹配。")
        if unit.locked:
            continue
        desired = unit.target or ""
        file_target = str(unit.state.get("file_target") or "")
        edited = desired != file_target
        orig_reviewed = bool(unit.state.get("file_reviewed", unit.reviewed))
        confirm = bool(unit.state.get("promote_reviewed"))
        # 2.0 允许改译后重新确认 reviewed/final；未改的已审单元不因导入时的
        # pair.reviewed 被计为 promote。1.2 与方言保持原判定。
        promote = (
            bool(confirm and (edited or not orig_reviewed))
            if ns == NS20 else bool(not orig_reviewed and confirm)
        )
        if edited or promote:
            if sdl_mode:
                _sdl.check_mixed_sdl_status(node, unit.instance_id, NS12, _raise_structure)
            elif mq_mode:
                _mq.check_mixed_mq_status(node, unit.instance_id, NS12, _raise_structure)
            elif ns == NS12:
                _check_unmapped_status_12(node, unit.instance_id, NS12, checked_tus=checked_tus)
            else:
                _check_unmapped_status_20(node, unit.instance_id)
        if edited:
            target_node = (
                target_mrks.get(unit.instance_id)
                if unit.source_anchor.get("kind") == "seg"
                else node.find(f"{{{ns}}}target")
            )
            if target_node is not None and any(
                _is_comment(desc) or _is_pi(desc) for desc in target_node.iter()
            ):
                raise XliffStructureError(
                    f"单元 '{unit.instance_id}' 的译文子树（含内联负载）包含 XML 注释/处理指令，"
                    "暂不支持编辑或清空写回以防注释丢失；请原样保留该段。")

    modified = 0
    untouched = 0
    locked_units = 0
    promoted = 0
    modified_original_locked = 0
    for unit in units:
        node = nodes[unit.instance_id]
        if unit.locked:
            locked_units += 1
            continue
        # Whitespace is content under xml:space="preserve": compare exactly, not
        # after stripping, or an edit that only changes edge spaces is skipped.
        desired = unit.target or ""
        file_target = str(unit.state.get("file_target") or "")
        edited = desired != file_target
        if not edited:
            untouched += 1
        else:
            _write_unit_target(node, unit, ns, manifest,
                               target_mrks=target_mrks)
            modified += 1
            if unit.state.get("original_locked"):
                modified_original_locked += 1
        orig_reviewed = bool(unit.state.get("file_reviewed", unit.reviewed))
        confirm = bool(unit.state.get("promote_reviewed"))
        promote = (
            bool(confirm and (edited or not orig_reviewed))
            if ns == NS20 else bool(not orig_reviewed and confirm)
        )
        if sdl_mode:
            orig_conf = str(unit.state.get("sdl_conf") or "")
            if _sdl.update_sdl_seg_conf(
                sdl_segs.get(unit.instance_id),
                orig_conf=orig_conf,
                edited=edited,
                desired_target=desired,
                promote_reviewed=promote,
            ) and promote:
                promoted += 1
        elif mq_mode:
            orig_status = str(unit.state.get("mq_status") or "")
            orig_proofread = bool(unit.state.get("mq_proofread"))
            if _mq.update_mq_tu_status(
                _trans_unit_for(node),
                orig_status=orig_status,
                orig_proofread=orig_proofread,
                edited=edited,
                desired_target=desired,
                promote_reviewed=promote,
            ) and promote:
                promoted += 1
        elif promote:
            _promote_reviewed(node, ns)
            promoted += 1
        elif edited:
            _revoke_reviewed(node, ns, desired)

    output = LET.tostring(tree, encoding="utf-8", xml_declaration=True)
    report = {
        "status": "complete",
        "contract": CONTRACT_VERSION,
        "xliff_version": xliff_version,
        "source_hash": manifest["source_hash"],
        "output_hash": hashlib.sha256(output).hexdigest(),
        "units": len(units),
        "modified_units": modified,
        "modified_original_locked_units": modified_original_locked,
        "untouched_units": untouched,
        "locked_units": locked_units,
        "promoted_review_units": promoted,
        "supported": manifest["supported"],
        "preserved": manifest["preserved"],
        "counts": manifest["counts"],
        "note": "未修改单元的结构字节保持原样；diff 仅允许 target 子树内的白名单变化。",
    }
    return output, report


def _rebind_units(source_bytes: bytes,
                  units: List[XliffUnit]) -> Tuple[List[XliffUnit], Dict[str, Any]]:
    """外部传入 units 时，用源文件重新提取的负载表与锚点覆盖传入值。"""
    extracted, manifest = extract_xliff_units(source_bytes)
    by_id = {u.instance_id: u for u in extracted}
    for unit in units:
        fresh = by_id.get(unit.instance_id)
        if fresh is None:
            raise XliffRoundtripError(
                f"源文件里不存在单元 '{unit.instance_id}'；源文件与任务不匹配。")
        # 2.0 keeps a reviewed/final segment if the caller re-confirms it after
        # editing; the dict path already does this. 1.2 and dialects keep the
        # original "only promote a previously unreviewed unit" rule.
        if manifest["xliff_version"] == "2.0":
            # An empty/whitespace target is not a re-confirmation: the write
            # path must revoke the old reviewed/final state back to initial.
            promote = bool(unit.state.get("promote_reviewed")) or (
                bool(unit.reviewed) and bool((unit.target or "").strip())
            )
        else:
            promote = bool(unit.state.get("promote_reviewed")) or (
                bool(unit.reviewed) and not fresh.reviewed
            )
        unit.source = fresh.source
        unit.tags = fresh.tags
        unit.target_payloads = fresh.target_payloads
        unit.target_anchors = fresh.target_anchors
        unit.source_anchor = fresh.source_anchor
        unit.state = fresh.state
        unit.state["file_target"] = fresh.target
        unit.state["file_reviewed"] = fresh.reviewed
        if promote:
            unit.state["promote_reviewed"] = True
        unit.has_target_element = fresh.has_target_element
        unit.source_version = fresh.source_version
    return units, manifest


def _index_units(root: LET._Element, ns: str) -> Dict[str, LET._Element]:
    """按 Instance ID 建立写回锚点索引。"""
    nodes: Dict[str, LET._Element] = {}
    if ns == NS12:
        sdl_mode = _sdl.detect_sdlxliff(root, _raise_structure)
        for file_key, file_elem in _iter_files_with_key_12(root):
            for tu in file_elem.iter(f"{{{NS12}}}trans-unit"):
                tu_id = tu.get("id") or ""
                seg_source = tu.find(f"{{{NS12}}}seg-source")
                if seg_source is None:
                    nodes[f"{file_key}::{tu_id}"] = tu
                else:
                    segments = _sdl.collect_seg_mrks(
                        seg_source, NS12, recursive_g=sdl_mode, target_mode=False,
                        where=tu_id, raise_structure=_raise_structure,
                    )
                    if not segments and sdl_mode and _sdl.is_placeholder_only_seg_source(seg_source, NS12):
                        nodes[f"{file_key}::{tu_id}"] = tu
                    else:
                        for seg_ordinal, seg in enumerate(segments, start=1):
                            mid = str(seg.get("mid") or "").strip() or f"s{seg_ordinal}"
                            nodes[f"{file_key}::{tu_id}#{mid}"] = seg
    else:
        for file_key, file_elem in _iter_files_with_key_20(root):
            for unit_elem in _iter_units_20(file_elem):
                unit_id = unit_elem.get("id") or ""
                for seg_ordinal, seg in enumerate(
                        unit_elem.findall(f"{{{NS20}}}segment"), start=1):
                    seg_id = str(seg.get("id") or "").strip() or f"s{seg_ordinal}"
                    nodes[f"{file_key}::{unit_id}#{seg_id}"] = seg
    return nodes


def _write_unit_target(node: LET._Element, unit: XliffUnit, ns: str,
                       manifest: Dict[str, Any], *,
                       target_mrks: Optional[Dict[str, LET._Element]] = None) -> None:
    """把 unit.target 写回锚点节点；必要时创建 target 元素。"""
    tag_table = _merge_tag_table(unit.tags)
    for number, payload in unit.target_payloads.items():
        merged = tag_table.setdefault(
            int(number), {"index": int(number), "kind": "", "container": False,
                          "open": None, "close": None})
        if payload.get("open") is not None:
            merged["open"] = payload["open"]
        if payload.get("close") is not None:
            merged["close"] = payload["close"]
    prefix = f"{{{ns}}}"
    if unit.source_anchor.get("kind") == "seg":
        # 1.2 seg-source 的 seg：target 是 TU 级 <target> 里的 <mrk mtype="seg" mid>。
        # SDLXLIFF 可能将 <mrk mtype="seg"> 嵌套在内联 <g> 内，沿父级向上找 <trans-unit>。
        tu = node.getparent()
        while tu is not None and _local(tu.tag) != "trans-unit":
            tu = tu.getparent()
        if tu is None:
            raise XliffRoundtripError(
                f"单元 '{unit.instance_id}' 的源 seg 不在 <trans-unit> 内，无法写回。"
            )
        target_elem = tu.find(f"{prefix}target")
        if target_elem is None:
            target_elem = LET.SubElement(tu, f"{prefix}target")
            _insert_target_in_order_12(tu, target_elem)
        mid = unit.source_anchor.get("seg")
        mrk = (target_mrks or {}).get(unit.instance_id)
        if mrk is None:
            mrk = LET.SubElement(target_elem, f"{prefix}mrk")
            mrk.set("mtype", "seg")
            mrk.set("mid", str(mid))
            if target_mrks is not None:
                target_mrks[unit.instance_id] = mrk
        _render_content(mrk, unit.target, tag_table, unit.target_anchors)
        return
    if unit.source_anchor.get("kind") == "segment":
        target_elem = node.find(f"{prefix}target")
        if target_elem is None:
            target_elem = LET.Element(f"{prefix}target")
            source_elem = node.find(f"{prefix}source")
            if source_elem is not None:
                source_elem.addnext(target_elem)
            else:
                node.insert(0, target_elem)
        _render_content(target_elem, unit.target, tag_table, unit.target_anchors)
        return
    # 1.2 整个 trans-unit 对位。
    tu = node
    target_elem = tu.find(f"{prefix}target")
    if target_elem is None:
        target_elem = LET.Element(f"{prefix}target")
        _insert_target_in_order_12(tu, target_elem)
    _render_content(target_elem, unit.target, tag_table, unit.target_anchors)


def _index_target_mrks(root: LET._Element, ns: str) -> Dict[str, LET._Element]:
    """Build the seg/mrk index once per document (one pass, no per-unit scan)."""
    index: Dict[str, LET._Element] = {}
    if ns != NS12:
        return index
    sdl_mode = _sdl.detect_sdlxliff(root, _raise_structure)
    for file_key, file_elem in _iter_files_with_key_12(root):
        for tu in file_elem.iter(f"{{{NS12}}}trans-unit"):
            target = tu.find(f"{{{NS12}}}target")
            if target is None:
                continue
            tu_id = tu.get("id") or ""
            seg_source = tu.find(f"{{{NS12}}}seg-source")
            if seg_source is None:
                continue
            for child in _sdl.collect_seg_mrks(
                target, NS12, recursive_g=sdl_mode, target_mode=False,
                where=tu_id, raise_structure=_raise_structure,
            ):
                mid = str(child.get("mid") or "").strip()
                if mid:
                    index[f"{file_key}::{tu_id}#{mid}"] = child
    return index


def _insert_target_in_order_12(tu: LET._Element, target_elem: LET._Element) -> None:
    """1.2 的 <target> 必须紧跟 <source>/<seg-source> 之后。"""
    anchor_index = 0
    for index, child in enumerate(tu):
        if _local(child.tag) in ("source", "seg-source"):
            anchor_index = index + 1
    tu.insert(anchor_index, target_elem)


def _trans_unit_for(node: LET._Element) -> Optional[LET._Element]:
    tu = node
    while tu is not None and _local(tu.tag) != "trans-unit":
        tu = tu.getparent()
    return tu if (tu is not None and _local(tu.tag) == "trans-unit") else None


def _check_unmapped_status_12(
    node: LET._Element,
    instance_id: str,
    ns12: str,
    *,
    checked_tus: Optional[set[int]] = None,
) -> None:
    """Refuse unmapped status attributes (namespaced/inline/ancestor) before mutating output."""
    tu = _trans_unit_for(node)
    if tu is None:
        return
    if checked_tus is not None:
        tu_key = id(tu)
        if tu_key in checked_tus:
            return
        checked_tus.add(tu_key)
    status_locals = {"approved", "state", "status", "state-qualifier"}
    candidates: List[LET._Element] = []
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
            if attr_local not in status_locals:
                continue
            if elem is tu and attr_name == "approved":
                continue
            if target_elem is not None and elem is target_elem and attr_name == "state":
                continue
            raise XliffStructureError(
                f"单元 '{instance_id}' 的 <{_local(elem.tag)}> 含未映射状态属性 "
                f"{attr_local}={attr_val!r}；修改译文或审校状态后会过期，已拒绝写回。"
            )


def _check_unmapped_status_20(node: LET._Element, instance_id: str) -> None:
    """Refuse 2.0 status attributes that would become stale after an edit.

    Only unnamespaced ``segment/@state`` is mapped by the promotion/revocation
    whitelist.  ``subState`` (and any status-looking attribute elsewhere in the
    unit or target subtree) cannot be proven safe, so editing refuses before any
    mutation.
    """
    candidates: List[LET._Element] = []
    ancestor = node
    while ancestor is not None:
        candidates.append(ancestor)
        ancestor = ancestor.getparent()
    target_elem = node.find(f"{{{NS20}}}target")
    if target_elem is not None:
        candidates.extend(target_elem.iter())
    for elem in candidates:
        if not isinstance(elem.tag, str):
            continue
        for attr_name, attr_val in elem.attrib.items():
            attr_local = _local(attr_name)
            if attr_local not in _STATUS_ATTRS:
                continue
            if elem is node and attr_name == "state":
                continue
            raise XliffStructureError(
                f"单元 '{instance_id}' 的 <{_local(elem.tag)}> 含未映射状态属性 "
                f"{attr_local}={attr_val!r}；修改译文或审校状态后会过期，已拒绝写回。")


def _promote_reviewed(node: LET._Element, ns: str) -> None:
    """审校提升（白名单）：1.2 设 trans-unit@approved="yes"；2.0 设 state="reviewed"。"""
    if ns == NS12:
        tu = _trans_unit_for(node)
        if tu is not None:
            tu.set("approved", "yes")
            target_elem = tu.find(f"{{{ns}}}target")
            if target_elem is not None and "state" in target_elem.attrib:
                if target_elem.get("state") not in ("final", "signed-off"):
                    target_elem.set("state", "final")
    else:
        if _local(node.tag) == "segment" and \
                node.get("state") not in ("reviewed", "final"):
            node.set("state", "reviewed")


def _revoke_reviewed(node: LET._Element, ns: str,
                     desired_target: str = "") -> None:
    """改译后未重新审校时撤销核准：1.2 降为 approved='no' / state='needs-review-translation'；2.0 按空/非空译文降为 initial/translated。"""
    if ns == NS12:
        tu = _trans_unit_for(node)
        if tu is not None:
            if "approved" in tu.attrib and str(tu.get("approved") or "").lower() != "no":
                tu.set("approved", "no")
            target_elem = tu.find(f"{{{ns}}}target")
            if target_elem is not None and "state" in target_elem.attrib:
                if target_elem.get("state") != "needs-review-translation":
                    target_elem.set("state", "needs-review-translation")
    else:
        if _local(node.tag) == "segment":
            # 2.0 的 state 描述译文本身：清空回到 initial，改译后为 translated；
            # 原先已审的 reviewed/final 必须降级，否则状态会与译文不符。
            state = "initial" if not str(desired_target or "").strip() else "translated"
            if node.get("state") != state:
                node.set("state", state)


def build_roundtrip_xliff(state: Dict[str, Any],
                          source: Optional[bytes]) -> Tuple[bytes, Dict[str, Any]]:
    """与 build_roundtrip_docx 同形的便捷入口：任务 state → 原格式 XLIFF。"""
    if not source:
        raise XliffRoundtripError("任务没有保存的 XLIFF 源文件，无法原格式写回。")
    return write_roundtrip_xliff(source, state,
                                 target_lang=state.get("target_lang"))


# ---------------------------------------------------------------------------
# 结构对比（确定性，不用 LLM）
# ---------------------------------------------------------------------------

def structural_diff(source_bytes: bytes, output_bytes: bytes) -> List[Dict[str, Any]]:
    """确定性 XML 树对比。差异条目：``{"path", "kind", "detail", "inside_target"}``。"""
    tree_a = _parse_document(source_bytes, "XLIFF 源文件")
    tree_b = _parse_document(output_bytes, "XLIFF 输出文件")
    diffs: List[Dict[str, Any]] = []
    _compare_document_siblings(tree_a, tree_b, diffs)
    _compare_nodes(tree_a.getroot(), tree_b.getroot(),
                   _path_of(tree_a.getroot()), False, diffs)
    return diffs


def _path_of(elem: LET._Element) -> str:
    if not isinstance(elem.tag, str):
        return "#comment" if _is_comment(elem) else "#pi"
    attrs = ("id", "original", "mid", "mtype", "state")
    label = _local(elem.tag)
    for attr in attrs:
        value = elem.get(attr)
        if value:
            return f"{label}[@{attr}='{value}']"
    return label


def _meta_node(elem: LET._Element) -> bool:
    return not isinstance(elem.tag, str)


def _node_key(elem: LET._Element) -> tuple:
    if _is_comment(elem):
        return ("#comment", LET.tostring(elem, encoding="unicode", with_tail=False), "")
    if _is_pi(elem):
        return ("#pi", LET.tostring(elem, encoding="unicode", with_tail=False), "")
    for attr in ("id", "original", "mid", "mtype", "rid"):
        value = elem.get(attr)
        if value:
            return (_local(elem.tag), attr, str(value))
    return (_local(elem.tag), "", "")


def _align_children(children_a: List[LET._Element],
                    children_b: List[LET._Element]
                    ) -> Tuple[List[Tuple[int, int]], List[int], List[int]]:
    """Align children by stable identity in O(N) single-pass indexing.

    Inserting a first ``<target>`` shifts every later child (``note`` etc.);
    indexing ``children_b`` by identity key aligns untouched siblings across the
    inserted target in one pass without quadratic ``list.index`` scans.
    """
    positions_b: Dict[tuple, deque[int]] = {}
    for index, child in enumerate(children_b):
        positions_b.setdefault(_node_key(child), deque()).append(index)

    matched: List[Tuple[int, int]] = []
    used_b: set[int] = set()
    only_a: List[int] = []
    for index, child in enumerate(children_a):
        bucket = positions_b.get(_node_key(child))
        if bucket:
            other = bucket.popleft()
            matched.append((index, other))
            used_b.add(other)
        else:
            only_a.append(index)
    only_b = [index for index in range(len(children_b)) if index not in used_b]
    return matched, only_a, only_b


def _compare_document_siblings(tree_a, tree_b,
                               diffs: List[Dict[str, Any]]) -> None:
    """Compare comments/PIs outside the root element (prolog and epilog separately)."""
    def split_siblings(tree):
        root = tree.getroot()
        pre: List[LET._Element] = []
        node = root.getprevious()
        while node is not None:
            pre.append(node)
            node = node.getprevious()
        pre.reverse()
        post: List[LET._Element] = []
        node = root.getnext()
        while node is not None:
            post.append(node)
            node = node.getnext()
        return pre, post

    pre_a, post_a = split_siblings(tree_a)
    pre_b, post_b = split_siblings(tree_b)
    for section, nodes_a, nodes_b in (
        ("prolog", pre_a, pre_b),
        ("epilog", post_a, post_b),
    ):
        for index, (left, right) in enumerate(zip_longest(nodes_a, nodes_b)):
            path = f"document/{section}#{index}"
            if left is None or right is None:
                present = left if left is not None else right
                diffs.append({"path": path,
                              "kind": "removed" if left is not None else "added",
                              "detail": _serialize(present), "inside_target": False})
            elif _serialize(left) != _serialize(right):
                diffs.append({"path": path, "kind": "document",
                              "detail": f"{_serialize(left)[:60]} → {_serialize(right)[:60]}",
                              "inside_target": False})


def _compare_nodes(a: Optional[LET._Element], b: Optional[LET._Element],
                   path: str, inside_target: bool,
                   diffs: List[Dict[str, Any]]) -> None:
    if a is None and b is None:
        return
    if _meta_node(a) if a is not None else False:
        if b is None:
            diffs.append({"path": path, "kind": "removed",
                          "detail": _serialize(a), "inside_target": inside_target})
        elif _serialize(a) != _serialize(b):
            diffs.append({"path": path, "kind": "document",
                          "detail": f"{_serialize(a)[:60]} → {_serialize(b)[:60]}",
                          "inside_target": inside_target})
        return
    if _meta_node(b) if b is not None else False:
        diffs.append({"path": path, "kind": "added",
                      "detail": _serialize(b), "inside_target": inside_target})
        return
    if a is None or b is None:
        present = a if a is not None else b
        inside = inside_target or (a is None and _local(present.tag) in ("target", "mrk"))
        diffs.append({
            "path": path, "kind": "removed" if a is not None else "added",
            "detail": f"<{_local(present.tag)}>", "inside_target": inside})
        return
    if a.tag != b.tag:
        diffs.append({"path": path, "kind": "tag",
                      "detail": f"<{_local(a.tag)}> → <{_local(b.tag)}>",
                      "inside_target": inside_target})
        return
    local = _local(a.tag)
    child_inside = inside_target or local in ("target", "mrk")
    for attr in sorted(set(a.attrib) | set(b.attrib)):
        if a.get(attr) != b.get(attr):
            attr_inside = (
                child_inside
                or (attr == "approved" and local == "trans-unit"
                    and _ns_of(a.tag) == NS12)
                or (attr == "state" and local == "segment"
                    and _ns_of(a.tag) == NS20)
                or (attr == "conf" and local == "seg" and _ns_of(a.tag) == _sdl.SDL_NS)
                or (
                    attr in (f"{{{_mq.MQ_NS}}}status", f"{{{_mq.MQ_NS}}}segmentproofread")
                    and local == "trans-unit"
                )
            )
            diffs.append({
                "path": f"{path}/@{attr}", "kind": "attribute",
                "detail": f"{a.get(attr)!r} → {b.get(attr)!r}",
                "inside_target": attr_inside})
    if (a.text or "") != (b.text or ""):
        diffs.append({
            "path": f"{path}#text", "kind": "text",
            "detail": f"{(a.text or '')[:40]!r} → {(b.text or '')[:40]!r}",
            "inside_target": child_inside})
    children_a = list(a)
    children_b = list(b)
    matched, only_a, only_b = _align_children(children_a, children_b)
    max_right = -1
    for left_index, right_index in matched:
        child_a, child_b = children_a[left_index], children_b[right_index]
        child_path = f"{path}/{_path_of(child_a)}"
        if right_index < max_right:
            order_inside = child_inside or _local(child_a.tag) in ("target", "mrk")
            diffs.append({
                "path": f"{child_path}#order",
                "kind": "order",
                "detail": f"position {left_index} → {right_index}",
                "inside_target": order_inside,
            })
        if right_index > max_right:
            max_right = right_index
        if (child_a.tail or "") != (child_b.tail or ""):
            diffs.append({
                "path": f"{child_path}#tail", "kind": "text",
                "detail": f"{(child_a.tail or '')[:40]!r} → "
                          f"{(child_b.tail or '')[:40]!r}",
                "inside_target": child_inside})
        _compare_nodes(child_a, child_b, child_path, child_inside, diffs)
    for left_index in only_a:
        child_a = children_a[left_index]
        diffs.append({"path": f"{path}/{_path_of(child_a)}#removed",
                      "kind": "removed", "detail": f"<{_local(child_a.tag)}>",
                      "inside_target": child_inside})
    for right_index in only_b:
        child_b = children_b[right_index]
        added_inside = child_inside or _local(child_b.tag) in ("target", "mrk")
        diffs.append({"path": f"{path}/{_path_of(child_b)}#added",
                      "kind": "added", "detail": f"<{_local(child_b.tag)}>",
                      "inside_target": added_inside})


def verify_roundtrip_xliff(source_bytes: bytes, output_bytes: bytes, *,
                           report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """验收检查：no-op 往返 diff 必须为空；修改往返只允许 target 内白名单差异。"""
    diffs = structural_diff(source_bytes, output_bytes)
    whitelisted = [d for d in diffs if d.get("inside_target")]
    unexpected = [d for d in diffs if not d.get("inside_target")]
    return {
        "diff_count": len(diffs),
        "whitelisted": whitelisted,
        "unexpected": unexpected,
        "ok": not unexpected,
        "report": report or {},
    }
