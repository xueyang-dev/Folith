"""Split out of core.py.

Moved verbatim out of ``core.py``; ``core`` re-exports every public and private
name defined here.  Anything still owned by ``core`` is read late-bound through
``_c`` so that tests (and callers) that patch ``core.X`` keep working.
"""

import importlib
import io
import os
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from defusedxml import ElementTree as ET
from pathlib import Path
from folith import models as _models
from folith import list_markers as _list_markers
from folith.engine import migration_report
from folith.engine import link_integrity as _links
from folith.engine import written_numbers as _written_numbers
from folith.engine._link import core as _c
from folith.textual import is_english_language


# #659: pandas is only needed when an Excel termbase is actually imported.
# The module-level ``pd`` name stays available through ``__getattr__`` (and is
# cached on first read) so external patching keeps working; internal callers
# use ``_pd()`` so a patched ``glossary_checks.pd`` is honoured too.
_LAZY_IMPORTS = {"pd": ("pandas", None)}
_UNLOADED = object()


def __getattr__(name):
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = spec
    module = importlib.import_module(module_name)
    value = module if attr is None else getattr(module, attr)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


def _pd():
    """Resolve pandas on first real termbase import (patchable via ``pd``)."""
    value = globals().get("pd", _UNLOADED)
    return value if value is not _UNLOADED else globals()["__getattr__"]("pd")


#: 术语库表头里被真正读取的列；其余列在导入时丢弃（计入元数据丢失）。
_TERMBASE_COLUMNS = frozenset({
    "Source", "Target", "Behavior", "Status", "Preferred", "Forbidden",
    "Scope", "Note",
})

#: 身份属性不是「元数据」：导入后由存储层重新分配，未保留不算丢失。
_TMX_IDENTITY_ATTRIBUTES = frozenset({"tuid", "oid", "segid"})
_TBX_IDENTITY_ATTRIBUTES = frozenset({"id"})

_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


class ParsedEntries(list):
    """解析结果列表（向后兼容的 ``list``）附带结构化导入报告。

    ``parse_termbase*`` 的既有调用方拿到的是普通列表；开启报告后返回本类的
    实例，``len`` / 迭代 / 相等比较行为完全不变，报告通过 ``.report`` 读取。

    注意：``.copy()`` 或切片返回的是普通 ``list``，**不带** ``.report``——
    需要报告时直接读原对象的属性。
    """

    report = None

    def __init__(self, entries=(), report=None):
        super().__init__(entries)
        self.report = report


def _read_payload(file_stream):
    """读取上传内容一次；返回 bytes（报告要用它算大小与哈希）。

    既接受文件对象（``BytesIO`` / 上传流 / 打开的文件），也接受路径字符串或
    ``Path``——``parse_termbase`` / ``parse_termbase_csv`` 在 #150 之前直接把它
    交给 pandas，因此路径入参是既有公开行为，必须继续可用。
    """
    if hasattr(file_stream, "read"):
        payload = file_stream.read()
    elif isinstance(file_stream, (str, bytes, os.PathLike)):
        payload = Path(file_stream).read_bytes()
    else:
        raise ValueError(
            "导入需要文件对象或文件路径（file-like object or path）")
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return bytes(payload or b"")


def _safe_write_report(report, *, report_dir=None, project_id=None):
    """Success path: a report that cannot be written is a warning, not a failure.

    #150 defines the report as a side product of a successful import; a
    read-only directory, a full disk or a too-long name must never turn a
    written translation memory into an error the caller cannot interpret.
    """
    try:
        migration_report.write_report(
            report, directory=report_dir, project_id=project_id)
    except OSError as exc:
        report["warnings"].append({
            "code": "report_not_written",
            "message": f"报告未能落盘（导入已完成）：{exc}",
            "count": 0,
        })


def _begin_report(kind, file_stream):
    """先读一次上传内容，再构造空报告（大小与哈希来自同一份 bytes）。"""
    file_name = migration_report.stream_name(file_stream)
    payload = _read_payload(file_stream)
    return migration_report.new_report(
        kind, file_name=file_name, file_bytes=payload), payload


def parse_termbase(file_stream, *, target_lang=None, source_lang=None,
                   report=False, report_dir=None):
    """解析用户上传的术语库 Excel，返回概念化术语条目列表。

    必选列：Source / Target；可选列：Behavior（translate/preserve）、
    Status（locked/provisional）、Preferred（首选译名）、Forbidden（禁止译名，
    可用 ; 或 , 分隔）、Scope、Note。解析失败抛出 ValueError（不再静默吞错）。

    ``report=True``（或给出 ``report_dir``）时返回 :class:`ParsedEntries`：
    列表本身不变，``.report`` 是结构化导入报告（分类计数、元数据丢失、
    语言对检查），并已按项目目录约定落盘 JSON + Markdown。
    """
    requested = bool(report) or report_dir is not None
    base, payload = _begin_report("xlsx", file_stream)
    try:
        df = _pd().read_excel(io.BytesIO(payload))
    except Exception as e:
        error = f"无法读取 Excel 文件：{e}"
        if requested:
            raise _report_failure(base, error, report_dir=report_dir) from e
        raise ValueError(error) from e
    df.columns = [str(c).strip() for c in df.columns]
    try:
        entries = _termbase_df_to_entries(df)
    except Exception as e:
        if requested:
            raise _report_failure(base, str(e), report_dir=report_dir) from e
        raise
    return _finish_termbase(base, df, entries, requested,
                            target_lang=target_lang, source_lang=source_lang,
                            report_dir=report_dir)


def _report_failure(report, message, *, report_dir=None, project_id=None):
    return migration_report.attach_failure(
        report, message, directory=report_dir, project_id=project_id)


def _normalize_termbase_columns(df):
    """Accept BOM/lower-case/aliased headers without silently dropping columns."""
    aliases = {
        "source": "Source", "target": "Target", "behavior": "Behavior",
        "status": "Status", "preferred": "Preferred", "forbidden": "Forbidden",
        "scope": "Scope", "note": "Note", "备注": "Note", "状态": "Status",
        "原文": "Source", "译文": "Target", "译名": "Target",
    }
    renamed = {}
    for column in df.columns:
        key = str(column).strip().lstrip("\ufeff")
        renamed[column] = aliases.get(key.casefold(), key)
    return df.rename(columns=renamed)


def _normalize_term_status(value):
    """Map the spreadsheet vocabulary to the runtime's locked/provisional."""
    text = str(value or "").strip().casefold()
    if text in {"approved", "locked", "已批准", "已锁定", "锁定", "confirmed"}:
        return "locked"
    if text in {"unapproved", "pending", "provisional", "待确认", "未批准"}:
        return "provisional"
    return str(value or "").strip()


def _termbase_df_to_entries(df):
    df = _normalize_termbase_columns(df)
    if "Source" not in df.columns or "Target" not in df.columns:
        raise ValueError("术语库缺少 Source / Target 列，请检查表头")
    df = df.dropna(subset=["Source", "Target"])
    entries = []
    for _, row in df.iterrows():
        entry = {"source": str(row["Source"]).strip(),
                 "target": str(row["Target"]).strip()}
        for col, key in (("Behavior", "behavior"), ("Status", "status"),
                         ("Preferred", "preferred"), ("Scope", "scope"),
                         ("Note", "note")):
            if col in df.columns and _pd().notna(row[col]):
                entry[key] = str(row[col]).strip()
        if entry.get("status"):
            entry["status"] = _normalize_term_status(entry["status"])
            entry["source_status"] = str(row["Status"]).strip().casefold().replace("未批准", "unapproved")
        if "Forbidden" in df.columns and _pd().notna(row["Forbidden"]):
            entry["forbidden"] = [x.strip() for x in
                                  re.split(r"[;；,，]", str(row["Forbidden"])) if x.strip()]
        entries.append(entry)
    return entries


def parse_termbase_csv(file_stream, *, target_lang=None, source_lang=None,
                       report=False, report_dir=None):
    """CSV 术语库：列约定与 Excel 一致（Source/Target 必选）。

    ``report=True`` 时与 :func:`parse_termbase` 产出完全相同的报告结构。
    """
    requested = bool(report) or report_dir is not None
    base, payload = _begin_report("csv", file_stream)
    try:
        df = _pd().read_csv(io.BytesIO(payload), encoding="utf-8-sig")
    except Exception as e:
        error = f"无法读取 CSV 文件：{e}"
        if requested:
            raise _report_failure(base, error, report_dir=report_dir) from e
        raise ValueError(error) from e
    df.columns = [str(c).strip() for c in df.columns]
    try:
        entries = _termbase_df_to_entries(df)
    except Exception as e:
        if requested:
            raise _report_failure(base, str(e), report_dir=report_dir) from e
        raise
    return _finish_termbase(base, df, entries, requested,
                            target_lang=target_lang, source_lang=source_lang,
                            report_dir=report_dir)


def _finish_termbase(base, df, entries, requested, *, target_lang, source_lang,
                     report_dir):
    """术语表导入的收尾：报告 -> 落盘 -> 返回（列表本身不变）。"""
    if not requested:
        return entries
    _fill_termbase_report(base, df, entries, target_lang=target_lang,
                          source_lang=source_lang)
    migration_report.finalize(base)
    _safe_write_report(base, report_dir=report_dir)
    return ParsedEntries(entries, report=base)


def _fill_termbase_report(report, df, entries, *, target_lang=None,
                          source_lang=None):
    """把一行一条的术语表映射成分类计数 + 丢列清单。

    「总单元」= 数据行数；「已导入」= 返回的条目数；Source/Target 缺失而被
    ``_termbase_df_to_entries`` 丢掉的行计入缺语言对。术语库文件本身不携带
    语言，因此语言对永远是「文件未声明」（显式警告），不会被假装成通过。
    """
    counts = migration_report.empty_counts()
    total = int(len(df.index))
    imported = int(len(entries))
    counts["total"] = total
    counts["imported"] = imported
    counts["skipped_missing_pair"] = max(0, total - imported)
    migration_report.set_counts(report, counts)

    extra_columns = sorted(str(name) for name in df.columns
                           if str(name) not in _TERMBASE_COLUMNS)
    affected = 0
    if extra_columns and "Source" in df.columns and "Target" in df.columns:
        kept = df.dropna(subset=["Source", "Target"])
        affected = int(kept[extra_columns].notna().any(axis=1).sum())
    migration_report.record_loss(report, "termbase_extra_columns",
                                 affected=affected, fields=extra_columns)
    migration_report.set_loss_total(report, affected)

    report["language_pair"] = migration_report.language_pair_report(
        expected_target=target_lang, declared_source=source_lang,
        declared_targets=())


def _local_name(tag):
    return str(tag).rsplit("}", 1)[-1]


def _xml_lang(node):
    """``xml:lang`` 属性；ElementTree 会把前缀展开成命名空间键。"""
    if node is None:
        return ""
    return str(node.get(_XML_LANG) or node.get("xml:lang")
               or node.get("lang") or "").strip()


def _tbx_entry_status(term_entry) -> str:
    """Read TBX termStatus; missing/unknown stays provisional.

    TBX has no single canonical status vocabulary; Trados exports commonly use
    ``locked``/``provisional`` while other tools write ``approved``/``draft``.
    Only explicit locked/approved values may enter the hard constraint block.
    """
    values = []
    for node in term_entry.iter():
        if _local_name(node.tag) == "termNote" \
                and str(node.get("type") or "").strip().lower() == "termstatus":
            values.append(str(node.text or "").strip().casefold())
    if any(value in {"locked", "approved", "confirmed", "已锁定", "已批准"} for value in values):
        return "locked"
    return "provisional"


def parse_termbase_tbx(file_stream, *, target_lang=None, source_lang=None,
                       report=False, report_dir=None):
    """解析 TBX 术语库（Trados MultiTerm 等标准格式）。

    每个 termEntry 取前两种语言的第一个 term，作为 source/target；
    导入条目默认 status=locked（导入即视为已固定译名）。

    ``target_lang`` 是调用方（项目/任务）要求的目标语言，只用于**校验**：
    可证明不同的 termEntry 直接拒绝（绝不改标）；无法判定的按目标语言接收并
    在报告里 warning；语言对判定与 TMX 共用
    ``migration_report.language_compatibility``。
    ``report=True`` 时返回 :class:`ParsedEntries`（``list`` 子类，行为不变），
    ``.report`` 是结构化导入报告；多语言 / 同语言多词条 / termNote / descrip
    / entry/root 元数据的丢失清单都在报告里（只统计实际入库的语言与 entry 级
    元数据），不随解析结果丢失。
    """
    requested = bool(report) or report_dir is not None
    base, payload = _begin_report("tbx", file_stream)
    try:
        root = ET.fromstring(payload)
    except Exception as e:
        error = f"无法解析 TBX 文件：{e}"
        if requested:
            raise _report_failure(base, error, report_dir=report_dir) from e
        raise ValueError(error) from e

    expected = str(target_lang or "").strip()
    declared_source = str(root.get("srclang") or _xml_lang(root)
                          or source_lang or "").strip()
    counts = migration_report.empty_counts()
    declared_targets = []
    same_units = mismatch_units = unverified_units = undeclared_units = 0
    entries, loss_units = [], 0
    for term_entry in root.iter():
        if _local_name(term_entry.tag) != "termEntry":
            continue
        counts["total"] += 1
        pairs, unlabelled, used_lang_sets = _tbx_language_pairs(term_entry)
        if len(pairs) < 2:
            # 未标注语言的 langSet 是"语言未知"；只有一种语言是"缺语言对"。
            counts["skipped_language_unknown" if unlabelled
                   else "skipped_missing_pair"] += 1
            continue
        declared_target = str(pairs[1][0] or "").strip()
        if expected:
            if not declared_target:
                undeclared_units += 1
            else:
                declared_targets.append(declared_target)
                verdict = migration_report.language_compatibility(
                    declared_target, expected)
                if verdict == "different":
                    counts["skipped_language_mismatch"] += 1
                    mismatch_units += 1
                    continue
                if verdict == "unknown":
                    unverified_units += 1
                else:
                    same_units += 1
        elif declared_target:
            declared_targets.append(declared_target)
        entries.append({"source": pairs[0][1], "target": pairs[1][1],
                        "behavior": "translate", "status": _tbx_entry_status(term_entry)})
        counts["imported"] += 1
        if requested:  # 元数据盘点只服务于报告。
            loss = _tbx_metadata_loss(term_entry, pairs, used_lang_sets)
            if loss:
                loss_units += 1
                for category, fields in loss.items():
                    migration_report.record_loss(base, category, affected=1,
                                                 fields=fields)
    if requested and counts["imported"]:
        migration_report.record_loss(
            base, "tbx_root_metadata", affected=1,
            fields=_tbx_root_metadata_fields(root))
    migration_report.set_counts(base, counts)
    migration_report.set_loss_total(base, loss_units)
    base["language_pair"] = migration_report.language_pair_report(
        expected_target=expected, declared_source=declared_source,
        declared_targets=declared_targets, same_units=same_units,
        mismatch_units=mismatch_units, unverified_units=unverified_units,
        undeclared_units=undeclared_units)

    if not entries:
        error = "TBX 中未找到可导入的术语（需要至少两种语言的 langSet）"
        detail = migration_report.zero_import_detail(base)
        if detail:
            error = f"{error}；{detail}"
        migration_report.finalize(base)
        if requested:
            _safe_write_report(base, report_dir=report_dir)
        raise migration_report.ImportReportError(
            error, base if requested else None)
    if not requested:
        return entries
    migration_report.finalize(base)
    _safe_write_report(base, report_dir=report_dir)
    return ParsedEntries(entries, report=base)


def _tbx_language_pairs(term_entry):
    """termEntry -> ([(lang, term), ...], 有未标注 langSet, 参与配对的 langSet)。

    选择语义与拆分前完全一致：按文档顺序，每种语言取第一个非空 term，最多
    两种语言；未标注 ``xml:lang`` 的 langSet 不参与配对。第三个返回值是**实际
    参与配对/入库的 langSet 元素**，元数据丢失清单必须按它来算，否则一个没有
    ``<term>`` 的 langSet 会让「第三种语言」清单错位（review M1）。
    """
    pairs = []
    unlabelled = False
    seen = set()
    used_lang_sets = []
    for lang_set in term_entry.iter():
        if _local_name(lang_set.tag) != "langSet":
            continue
        lang = _xml_lang(lang_set)
        term = None
        for node in lang_set.iter():
            if _local_name(node.tag) == "term" and (node.text or "").strip():
                term = node.text.strip()
                break
        if not lang:
            if term:
                unlabelled = True
            continue
        if term and lang not in seen:
            seen.add(lang)
            pairs.append((lang, term))
            used_lang_sets.append(lang_set)
        if len(pairs) >= 2:
            break
    return pairs, unlabelled, used_lang_sets


#: termEntry 里除 term/langSet/descrip 之外的元数据元素（M4）。
_TBX_ENTRY_METADATA_TAGS = frozenset({
    "admin", "context", "externalCrossReference", "ref", "xref",
})


def _tbx_metadata_loss(term_entry, pairs, used_lang_sets):
    """已导入 termEntry 中被丢弃的元数据：类别 -> 字段集合。

    只统计**实际参与导入的那两个 langSet** 以及 entry 级元数据；未被导入的
    langSet（没有 term、或属于第三种语言）里的 termNote/descrip 不重复计入——
    它们随语言一起被丢弃，已由 extra_languages/语言分类计数说明。
    """
    fields = {category: set() for category, _label
              in migration_report.LOSS_CATEGORIES["tbx"]}
    # termEntry 的 id 是条目身份（导入后重新分配），不算元数据丢失。
    for attribute in term_entry.attrib:
        name = _local_name(attribute)
        if name not in _TBX_IDENTITY_ATTRIBUTES:
            fields["tbx_term_entry_attributes"].add(name)
    used_ids = {id(lang_set) for lang_set in used_lang_sets}
    used_langs = [lang for lang, _term in pairs]
    for lang_set in term_entry.iter():
        if _local_name(lang_set.tag) != "langSet":
            continue
        lang = _xml_lang(lang_set)
        terms = [node for node in lang_set.iter()
                 if _local_name(node.tag) == "term"
                 and (node.text or "").strip()]
        if not lang or not terms:
            continue
        if id(lang_set) in used_ids:
            if len(terms) > 1:
                fields["tbx_multiple_terms"].add(lang)
            for node in lang_set.iter():
                if _local_name(node.tag) == "termNote":
                    note_type = str(node.get("type") or "termNote").strip()
                    # termStatus is consumed into entry.status, not lost.
                    if note_type.casefold() != "termstatus":
                        fields["tbx_term_note"].add(note_type)
        elif lang in used_langs:
            # 同语言的第二个 langSet：词条被丢弃（同语言多词条）。
            fields["tbx_multiple_terms"].add(lang)
        else:
            fields["tbx_extra_languages"].add(lang)
    # entry 级元数据（descripGrp / xref / ref / context / admin…）。
    for child in term_entry:
        if _local_name(child.tag) == "langSet":
            continue
        for node in child.iter():
            name = _local_name(node.tag)
            if name == "descrip":
                fields["tbx_descrip"].add(
                    str(node.get("type") or "descrip").strip())
            elif name in _TBX_ENTRY_METADATA_TAGS:
                fields["tbx_entry_metadata"].add(name)
    return {category: sorted(values) for category, values in fields.items()
            if values}


def _tbx_root_metadata_fields(root):
    """``<martif>`` 下 ``<text>`` 以外的元素名（header/admin/transac…）。"""
    fields = set()
    for child in root:
        if _local_name(child.tag) == "text":
            continue
        for node in child.iter():
            name = _local_name(node.tag)
            if name != "martif":
                fields.add(name)
    return sorted(fields)


#: TMX 1.4b 的行内代码元素：内容是原格式的标记（`<b>`、`{1}` 之类），不是
#: 译文的一部分——丢掉元素内容，保留元素之后的文字（tail）。
_TMX_CODE_TAGS = frozenset({"bpt", "ept", "it", "ph", "ut"})


def _tmx_seg_text(node):
    """`<seg>` 的完整文字；含无法可靠处理的行内内容时返回 None。

    只读 `seg.text` 会在第一个行内标签处截断（`The <hi>meeting</hi> starts`
    只剩 `The`），截断后的半句还会作为记忆入库。`<hi>` 是带格式的正文，照常
    读出；代码元素见 `_TMX_CODE_TAGS`；其他元素（含 `<sub>`）语义不明，整个
    单元跳过，宁可不导入，不导入半句。
    """
    parts = [node.text or ""]
    for child in node:
        name = _local_name(child.tag)
        if name == "hi":
            inner = _tmx_seg_text(child)
            if inner is None:
                return None
            parts.append(inner)
        elif name not in _TMX_CODE_TAGS:
            return None
        parts.append(child.tail or "")
    return "".join(parts)


def _tmx_metadata_loss(tu):
    """已导入 TU 中被丢弃的元数据：类别 -> 字段集合。

    ``tuid`` / ``oid`` / ``segid`` 是条目身份，导入后重新分配，不算丢失；
    其余 tu 属性（creationdate / changeid / srclang …）以及 tu 下的
    prop / note、tuv 属性、第三种语言都只能报告、不保留（0.8.2 范围）。
    """
    fields = {category: set() for category, _label
              in migration_report.LOSS_CATEGORIES["tmx"]}
    for attribute in tu.attrib:
        name = _local_name(attribute)
        if name not in _TMX_IDENTITY_ATTRIBUTES:
            fields["tmx_tu_attributes"].add(name)
    for node in tu.iter():
        tag = _local_name(node.tag)
        if tag == "prop":
            fields["tmx_prop"].add(str(node.get("type") or "prop").strip())
        elif tag == "note":
            fields["tmx_note"].add(str(node.get("type") or "note").strip())
    languages = []
    for tuv in tu:
        if _local_name(tuv.tag) != "tuv":
            continue
        for attribute in tuv.attrib:
            name = _local_name(attribute)
            if name != "lang":
                fields["tmx_tuv_attributes"].add(name)
        lang = _xml_lang(tuv)
        seg = next((node for node in tuv
                    if _local_name(node.tag) == "seg"), None)
        if lang and seg is not None and "".join(seg.itertext()).strip() \
                and lang not in languages:
            languages.append(lang)
    for lang in languages[2:]:
        fields["tmx_extra_languages"].add(lang)
    return {category: sorted(values) for category, values in fields.items()
            if values}


def _tmx_header_fields(header):
    """``<header>`` 上被丢弃的属性与子元素名（文件级元数据，M4）。"""
    fields = {_local_name(attribute) for attribute in header.attrib}
    for child in header:
        fields.add(_local_name(child.tag))
    return sorted(fields)


def classify_tmx_unit(tu, *, existing_keys=(), expected_target=""):
    """Pure per-unit TMX decision shared by ``import_tmx`` and previews.

    Reads one ``<tu>`` and returns the classification without mutating any
    store.  ``existing_keys`` only answers membership (a mapping or set); the
    caller owns adding an accepted unit to its preview/import map.

    ``outcome`` is ``added`` / ``conflict`` / ``rejected`` / ``skipped``;
    ``count_key`` matches the existing migration-report count vocabulary,
    ``legacy_skipped`` reproduces the legacy ``import_tmx`` skip counter, and
    the language-pair counters let previews build the same language_pair block
    without reimplementing the rules.
    """
    texts, languages, unsupported = [], [], False
    for tuv in tu:
        if _local_name(tuv.tag) != "tuv":
            continue
        seg = next((node for node in tuv
                    if _local_name(node.tag) == "seg"), None)
        text = _tmx_seg_text(seg) if seg is not None else ""
        if text is None:
            unsupported = True
            break
        if text.strip():
            texts.append(text.strip())
            languages.append(_xml_lang(tuv))
        if len(texts) >= 2:
            break

    decision = {
        "outcome": "",
        "reason": "",
        "count_key": "",
        "legacy_skipped": False,
        "source": texts[0] if texts else "",
        "target": texts[-1] if len(texts) >= 2 else "",
        "declared_target": "",
        "declared_targets": [],
        "verdict": "",
        "language": "",
        "key": "",
        "same_units": 0,
        "mismatch_units": 0,
        "unverified_units": 0,
        "undeclared_units": 0,
    }
    if unsupported:
        decision.update(outcome="rejected", reason="unsupported_inline",
                        count_key="skipped_unsupported_inline",
                        legacy_skipped=True)
        return decision
    if len(texts) < 2:
        decision.update(outcome="rejected", reason="missing_pair",
                        count_key="skipped_missing_pair")
        return decision

    src, tgt = texts[0], texts[-1]
    expected = str(expected_target or "").strip()
    declared_target = str(languages[-1] or "").strip()
    decision.update(source=src, target=tgt, declared_target=declared_target)
    if expected:
        if not declared_target:
            decision["undeclared_units"] = 1
        else:
            decision["declared_targets"] = [declared_target]
            verdict = migration_report.language_compatibility(
                declared_target, expected)
            decision["verdict"] = verdict
            if verdict == "different":
                decision.update(
                    outcome="rejected", reason="language_mismatch",
                    count_key="skipped_language_mismatch",
                    legacy_skipped=True, mismatch_units=1)
                return decision
            if verdict == "unknown":
                decision["unverified_units"] = 1
            else:
                decision["same_units"] = 1
    elif declared_target:
        decision["declared_targets"] = [declared_target]

    if not _c._tm_eligible(src, tgt):
        decision.update(outcome="rejected", reason="ineligible",
                        count_key="skipped_ineligible")
        return decision
    language = expected or declared_target
    key = _c.tm_scope_key(language, src)
    if not key:
        decision.update(outcome="rejected", reason="language_unknown",
                        count_key="skipped_language_unknown")
        return decision
    decision["language"] = language
    decision["key"] = key
    if key in existing_keys:
        decision.update(outcome="conflict", reason="conflict",
                        count_key="skipped_conflict",
                        legacy_skipped=True)
        return decision
    decision.update(outcome="added", reason="imported", count_key="imported")
    return decision


def import_tmx(file_stream, project_id=None, target_lang=None, *,
               report=False, report_dir=None):
    """导入 TMX 翻译记忆（Trados / memoQ 等导出的标准格式）。

    按 <tu> 的 <tuv><seg> 文本对入库：仅接受源文含字母/数字且译文非空的
    单元；与现有翻译记忆冲突的源文跳过（不覆盖项目内已审校条目）。<seg> 里的
    行内标签按 `_tmx_seg_text` 处理，含无法可靠处理的行内内容的单元也计入跳过。

    条目必须带上**目标语言**，否则不入库——语言未知的记忆一旦落盘，就会成为
    下一次跨语言命中的来源。语言取调用方显式给出的 `target_lang`（调用方
    知道"这份记忆是给哪个目标语言的"）；调用方没给时退回目标 <tuv xml:lang>。
    刻意**不**把 BCP-47 代码（`zh-CN`）翻译成本应用的显示名（`简体中文`）：
    猜测式映射会让导入"看起来成功、实际永不命中"，比显式失败更糟。

    ``target_lang`` 同时是**语言对校验的期望值**，判定走
    ``migration_report.language_compatibility``（仓库既有 source-language 目录
    + ``language_tag``）：

    * 可证明同一种语言（``简体中文`` / ``zh`` / ``zh-CN`` / ``chinese``）-> 入库；
    * 可证明不同（``zh-CN`` vs ``zh-TW``、``en`` vs ``zh``）-> 该单元拒绝
      （计入 ``skipped_language_mismatch``），绝不改标成 `target_lang`；
    * 无法判定（如 ``zh-Hans``——仓库没有 script/region 推断）-> 按 `target_lang`
      入库并在报告里 warning，**不阻断**（与 #150 之前的行为一致）；
    * 文件/单元没有声明目标语言 -> 同样按调用方语言入库，报告记为
      ``undeclared``。

    整份文件都可证明不同时零条新增，沿用既有的 ``ValueError``，消息会写明
    "因语言不符拒绝 N 条（文件声明 X，目标 Y）"。

    ``report=True``（或给出 ``report_dir``）时返回
    ``{"added": n, "skipped": m, "report": {...}}``；``skipped`` 现在包含
    冲突、行内内容无法处理**和语言不符拒绝**（既有键的语义补充，见文档）。
    其余分类只在报告里。零新增/失败时 ``ValueError`` 带 ``.report``
    （``folith.engine.migration_report``），报告 JSON + Markdown 已按项目目录
    约定落盘；落盘失败只记 warning，不会让已成功的导入失败。
    """
    requested = bool(report) or report_dir is not None
    base, payload = _begin_report("tmx", file_stream)
    try:
        root = ET.fromstring(payload)
    except Exception as e:
        error = f"无法解析 TMX 文件：{e}"
        if requested:
            raise _report_failure(base, error, report_dir=report_dir,
                                  project_id=project_id) from e
        raise ValueError(error) from e

    header = next((node for node in root
                   if _local_name(node.tag) == "header"), None)
    declared_source = str((header.get("srclang") if header is not None else "")
                          or _xml_lang(header) or "").strip()

    existing = _c.load_tm(project_id)
    expected = str(target_lang or "").strip()
    counts = migration_report.empty_counts()
    declared_targets = []
    same_units = mismatch_units = unverified_units = undeclared_units = 0
    added = skipped = loss_units = 0
    for tu in root.iter():
        if _local_name(tu.tag) != "tu":
            continue
        counts["total"] += 1
        decision = classify_tmx_unit(
            tu, existing_keys=existing, expected_target=expected)
        counts[decision["count_key"]] += 1
        if decision["legacy_skipped"]:
            skipped += 1
        declared_targets.extend(decision["declared_targets"])
        same_units += decision["same_units"]
        mismatch_units += decision["mismatch_units"]
        unverified_units += decision["unverified_units"]
        undeclared_units += decision["undeclared_units"]
        if decision["outcome"] != "added":
            continue
        tgt = decision["target"]
        language, key = decision["language"], decision["key"]
        record = _c.tm_record(tgt, language)
        record["source"] = "tmx_import"
        existing[key] = record
        added += 1
        if requested:  # 元数据盘点只服务于报告；不请求报告时不额外遍历 TU。
            loss = _tmx_metadata_loss(tu)
            if loss:
                loss_units += 1
                for category, fields in loss.items():
                    migration_report.record_loss(base, category, affected=1,
                                                 fields=fields)
    if requested and counts["imported"] and header is not None:
        # 文件级 header 元数据只随文件丢一次，不计入「受影响条目」。
        migration_report.record_loss(
            base, "tmx_header", affected=1, fields=_tmx_header_fields(header))

    migration_report.set_counts(base, counts)
    migration_report.set_loss_total(base, loss_units)
    base["language_pair"] = migration_report.language_pair_report(
        expected_target=expected, declared_source=declared_source,
        declared_targets=declared_targets, same_units=same_units,
        mismatch_units=mismatch_units, unverified_units=unverified_units,
        undeclared_units=undeclared_units)

    if not added:
        error = ("TMX 中未找到可导入的新翻译单元（源文需含字母/数字、目标语言需显式指定"
                 "或可从 xml:lang 确定，且不与现有记忆冲突）")
        detail = migration_report.zero_import_detail(base)
        if detail:
            error = f"{error}；{detail}"
        migration_report.finalize(base)
        if requested:
            _safe_write_report(base, report_dir=report_dir,
                               project_id=project_id)
        raise migration_report.ImportReportError(
            error, base if requested else None)

    try:
        _c.save_tm(existing, project_id)
    except Exception as e:
        error = f"写入翻译记忆失败：{e}"
        migration_report.mark_write_failed(base, added)
        migration_report.finalize(base, error=error)
        if requested:
            _safe_write_report(base, report_dir=report_dir,
                               project_id=project_id)
        raise migration_report.ImportReportError(
            error, base if requested else None) from e
    if not requested:
        return {"added": added, "skipped": skipped}
    migration_report.finalize(base)
    _safe_write_report(base, report_dir=report_dir, project_id=project_id)
    return {"added": added, "skipped": skipped, "report": base}


def extract_auto_terms(paragraphs, target_lang, provider, api_key, model):
    """自动抽取术语库（兼容旧接口：返回 {source: target}）。

    新实现（folith.terminology.extract_auto_terms_v2）：分布式采样、
    全量 occurrences、candidate 状态与 model_knowledge 证据。
    """
    from folith.terminology import extract_auto_terms_v2
    entries, _warnings = extract_auto_terms_v2(
        paragraphs, target_lang, provider, api_key, model)
    return {e["source"]: e["target"] for e in entries}


# ================= 概念化术语表（对齐 localize-anything 的 Glossary 模型）=================
def normalize_glossary(entries):
    """标准化术语条目（委托 folith.models，兼容旧字段并新增 id/occurrences/evidence）。"""
    return _models.normalize_glossary(entries)


def glossary_block(glossary):
    """把术语表渲染成注入翻译/审校 prompt 的文本块。"""
    from folith.terminology import prompt_glossary_entries, source_forms
    glossary = prompt_glossary_entries(glossary)
    locked_translate = [e for e in glossary if e["behavior"] == "translate" and e["status"] == "locked"]
    preserve = [e for e in glossary if e["behavior"] == "preserve"]
    provisional = [e for e in glossary if e["behavior"] == "translate" and e["status"] != "locked"]
    lines = []
    if locked_translate:
        lines.append("【锁定术语（必须使用首选译名，不得使用禁止译名）】：")
        for e in locked_translate:
            seg = f"- {' / '.join(source_forms(e))} -> {e['preferred']}"
            if e["forbidden"]:
                seg += f"（禁止：{'、'.join(e['forbidden'])}）"
            lines.append(seg)
    if preserve:
        lines.append("【必须保留原文的术语/名称】：" + "、".join(e["source"] for e in preserve))
    if provisional:
        lines.append("【建议术语（仅供参考，请优先采用）】：")
        for e in provisional:
            lines.append(f"- {' / '.join(source_forms(e))} -> {e['target']}")
    return "\n".join(lines)


def glossary_to_terms(glossary):
    """翻译行为术语 -> 扁平 dict（供报告生成等场景使用）。"""
    return {e["source"]: (e["preferred"] or e["target"])
            for e in glossary if e["behavior"] == "translate" and e["target"]}


def check_glossary_compliance(src, tgt, glossary, segment_id=None,
                              section_profile=None, entries=None, matcher=None,
                              target_lang="", concept_decisions=None, state=None,
                              concept_section_id=None, document_profile=None):
    """锁定术语的确定性合规检查（委托 folith.terminology：entry_id/segment_id 级）。

    `entries` / `matcher` 可选（Phase 8 §9）：批次内术语表不变时，调用方预派生一次
    即可，避免每个 segment 都重新归一化整张术语表。
    """
    from folith.terminology import check_glossary_compliance as _qa
    return _qa(src, tgt, glossary, segment_id=segment_id,
               section_profile=section_profile, entries=entries, matcher=matcher,
               target_lang=target_lang, concept_decisions=concept_decisions,
               state=state, concept_section_id=concept_section_id,
               document_profile=document_profile)


def extract_preserved_tokens(text):
    """提取源文本中必须原样保留的 token（占位符/URL/邮箱/DOI/引用标注）。"""
    return {m.group(0): m.lastgroup for m in _c.PRESERVE_RE.finditer(text or "")}


# Keep accented names intact. The target offsets, not a rejoined bag of
# letters, define what the reviewer actually sees.
_RESIDUAL_WORD = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ſ]{5,}")
# Words are one fragment only when nothing but spaces and short Latin words
# ("of", "in", "was") sits between them. Punctuation and target text split them.
_RESIDUAL_GAP = re.compile(r"\s+(?:[A-Za-zÀ-ÖØ-öø-ÿĀ-ſ'’]{1,4}\s+)*")
# "example.co.uk/page.html" printed without a scheme.
_BARE_URL = re.compile(r"(?<![\w.-])(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}/[\w./?=&%#~+-]*", re.ASCII)
# A translated term followed by its original in brackets: 怨恨（ressentiment）.
_GLOSS_OPEN = re.compile(r"[\u3400-\u9fff”’』」》]\s*[（(]\s*$")


def find_residuals(src, tgt, target_lang, document_profile=None):
    """检测目标语言中残留的源语言片段。

    返回 [(片段, severity)]，同一片段只报一次。只有中间没有中文和标点的词才算同一片段。
    含小写普通词（如 cafeteria）、全大写词组或较长汉字串 -> actionable；
    首字母都大写的词（多半是人名、乐队名）以及译名后括注的原文 -> informational。
    启发式，不替代审校。
    """
    if is_no_translation_needed(src):
        return []
    # Metalinguistic spans (#867) are language evidence: when the user opted
    # in, keeping the original form is the desired behaviour, not a leak.
    from folith import metalinguistic as _meta
    protected = ([item["text"] for item in _meta.extract_candidates(src or "")]
                 if _meta.protection_enabled(document_profile) else [])
    def is_protected(text):
        folded = str(text or "")
        return bool(folded) and any(
            _meta.preserved_form_present(item, folded, casefold=True)
            for item in protected)
    tgt_clean = _BARE_URL.sub("·", _c.PRESERVE_RE.sub("·", tgt or ""))
    if is_english_language(target_lang):
        source_runs = set(re.findall(r'[\u4e00-\u9fff]{2,}', src or ""))
        return [(c, "actionable" if len(c) >= 4 else "informational")
                for c in re.findall(r'[\u4e00-\u9fff]{2,}', tgt_clean)
                if any(c in run for run in source_runs) and not is_protected(c)]
    src_words = {w.casefold() for w in _RESIDUAL_WORD.findall(src or "")}
    result = []
    run = []

    def emit():
        if not run:
            return
        phrase = tgt_clean[run[0].start():run[-1].end()]
        # A capitalized phrase is usually a kept name. Ordinary lowercase words
        # and all-caps headings are the ones that still need translating.
        likely_name = all(not m.group().islower() for m in run) and (
            len(run) == 1 or not phrase.isupper())
        glossed = (len(run) <= 3 and _GLOSS_OPEN.search(tgt_clean, 0, run[0].start())
                   and tgt_clean[run[-1].end():].lstrip()[:1] in ("）", ")"))
        item = (phrase, "informational" if likely_name or glossed else "actionable")
        if item not in result:
            result.append(item)
        run.clear()

    for match in _RESIDUAL_WORD.finditer(tgt_clean):
        word = match.group()
        if word.casefold() not in src_words or is_protected(word):
            emit()
            continue
        if run and not _RESIDUAL_GAP.fullmatch(tgt_clean, run[-1].end(), match.start()):
            emit()
        run.append(match)
    emit()
    return result


# A shared surname in a credit ("Alice M. and Robert J. Smith") makes the
# two isolated periods unambiguously name initials. Keep this narrow: treating
# every single-letter token as an initial would hide "Plan A. We ...".
_SHARED_SURNAME_INITIALS = re.compile(
    r"\b[A-Z][a-z]+\s+[A-Z]\.\s+and\s+[A-Z][a-z]+\s+[A-Z]\.\s+[A-Z][a-z]+\b")
_DOTTED_INITIALISM = re.compile(r"\b(?:[A-Z]\.){2,}")
# A compound such as ``L.A.-based`` or ``D.C.‐area`` joins the final dot of the
# initialism to a word with hyphen punctuation.  Only an immediately adjacent
# hyphen followed by a word continues the sentence; a spaced or terminal dot is
# still a real boundary.  Covers ASCII hyphen, Unicode hyphen (U+2010) and
# non-breaking hyphen (U+2011).
_INITIALISM_CONTINUATION = re.compile(
    r"""[”"'’)\]]*(?:[,;:]|\s+[a-z]|[-\u2010\u2011](?=[^\W\d_]))""")


def _normalize_initialism_dots(match):
    """Drop internal dots and keep the final dot when it can end a sentence."""
    initialism = match.group()
    letters = initialism.replace(".", "")
    if (_c._ABBREV_RE.fullmatch(initialism)
            or _INITIALISM_CONTINUATION.match(match.string, match.end())):
        return letters
    return letters + "."


def _count_sentences(text):
    """粗粒度句数统计：按终结符切分（引号/括号闭合归并到前一句）。"""
    # German examples, era names and ordinal centuries are not sentence ends.
    text = re.sub(
        r"\b(?:z\.\s*(?:B|Th)|[uv]\.\s*[aä]|[vn]\.\s*Chr|d\.\s*[hi]|"
        r"u\.\s*(?:s\.\s*w|e\.\s*a|dgl|A)|a\.\s*a\.\s*O|usw)\.", "abbr", text)
    text = re.sub(r"\b(\d{1,2})\.(?=\s*(?:Jahrhundert|Breite-|,\s*\d{1,2}\.))", r"\1", text)
    text = re.sub(r"(?<=°)\s*(?:[NS]\.\s*)?Br\.", " latitude", text)
    # Page locators, dates in parentheses and initials before small-cap surnames.
    text = re.sub(r"\b(?:[Vv]gl\.\s*)?[pS]\.(?=\s*\d)", "page", text)
    text = re.sub(r"\b(\d{1,2})\.(?=\),)", r"\1", text)
    text = re.sub(r"\b(?:[A-Z]{1,3}\.\s+){2,}(?=[A-ZÄÖÜ]{3,}\b)", "initials ", text)
    text = _DOTTED_INITIALISM.sub(_normalize_initialism_dots, text)
    text = _c._ABBREV_RE.sub(" ", text)
    text = _SHARED_SURNAME_INITIALS.sub(lambda match: match.group().replace(".", ""), text)
    parts = re.split(r"[.!?…。！？؟۔]+[”\"'’)\]]*", text)
    return sum(1 for p in parts if p.strip())


_TERMINAL_PUNCT = frozenset(".!?…:;。！？；：؟۔")
_CLOSING_WRAPPER_CHARS = "\"'”’»」』）)]】〕 "
_OPENING_WRAPPER_CHARS = "\"'“‘«「『（([【〔 "
_HARD_SENTENCE_END = frozenset(".!?。！？؟۔")
_CJK_SCRIPT_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def _ends_open(text: str, terminals: frozenset[str] = _TERMINAL_PUNCT) -> bool:
    stripped = str(text or "").rstrip().rstrip(_CLOSING_WRAPPER_CHARS)
    return bool(stripped) and stripped[-1] not in terminals


def _starts_lowercase(text: str) -> bool:
    stripped = str(text or "").lstrip().lstrip(_OPENING_WRAPPER_CHARS)
    return bool(stripped) and stripped[0].isalpha() and stripped[0].islower()


def _join_adjacent(left: str, right: str) -> str:
    left_s, right_s = str(left or "").rstrip(), str(right or "").lstrip()
    if (left_s and right_s
            and _CJK_SCRIPT_RE.match(left_s[-1])
            and _CJK_SCRIPT_RE.match(right_s[0])):
        return left_s + right_s
    return f"{left_s} {right_s}".strip()


def document_length_ratio_baseline(sources, targets, *, min_samples: int = 10) -> float | None:
    """Median ``len(tgt) / len(src)`` across substantial translated pairs."""
    ratios = []
    for src, tgt in zip(sources or (), targets or ()):
        s = str(src or "")
        t = str(tgt or "").strip()
        if len(s) >= 60 and t:
            ratios.append(len(t) / len(s))
    if len(ratios) < min_samples:
        return None
    ratios.sort()
    mid = len(ratios) // 2
    return (ratios[mid - 1] + ratios[mid]) / 2 if len(ratios) % 2 == 0 else ratios[mid]


def _is_cjk_compression_pair(src: str, tgt: str) -> bool:
    cjk_tgt = len(_CJK_SCRIPT_RE.findall(tgt))
    cjk_src = len(_CJK_SCRIPT_RE.findall(src))
    latin_src = sum(1 for ch in src if ch.isascii() and ch.isalpha())
    return latin_src >= 20 and cjk_src == 0 and cjk_tgt >= 1


def cross_segment_reordering_evidence(
    sources, targets, index: int, *, doc_median_ratio: float | None = None,
) -> dict | None:
    """Detect when a short target reflects content moved into an open neighbor.

    Only applies to non-empty targets that fail single-segment
    ``is_incomplete_translation``.  Requires all of:

    * an open syntactic boundary (neighbor ends without terminal punctuation and
      continuation starts with a lowercase letter);
    * an open target boundary (first half's target has not closed the sentence);
    * combined source/target pass ``is_incomplete_translation``;
    * the neighbor's target carries a measurable length surplus above the
      document (or script-pair) baseline, tightened further when the neighbor
      is much longer than the flagged segment.
    """
    if not sources or not targets or not (0 <= index < len(sources)) or index >= len(targets):
        return None
    src = str(sources[index] or "")
    tgt = str(targets[index] or "").strip()
    if not src.strip() or not tgt:
        return None

    candidates = []
    if index > 0:
        prev_src = str(sources[index - 1] or "")
        prev_tgt = str(targets[index - 1] or "").strip()
        if prev_src.strip() and prev_tgt and _ends_open(prev_src) and _starts_lowercase(src) and _ends_open(prev_tgt, _HARD_SENTENCE_END):
            candidates.append(("previous", index - 1, prev_src, prev_tgt, src, tgt))
    if index + 1 < len(sources) and index + 1 < len(targets):
        next_src = str(sources[index + 1] or "")
        next_tgt = str(targets[index + 1] or "").strip()
        if next_src.strip() and next_tgt and _ends_open(src) and _starts_lowercase(next_src) and _ends_open(tgt, _HARD_SENTENCE_END):
            candidates.append(("next", index + 1, src, tgt, next_src, next_tgt))

    for direction, neighbor_idx, first_src, first_tgt, second_src, second_tgt in candidates:
        neighbor_src = str(sources[neighbor_idx] or "")
        neighbor_tgt = str(targets[neighbor_idx] or "").strip()
        combined_src = _join_adjacent(first_src, second_src)
        combined_tgt = _join_adjacent(first_tgt, second_tgt)
        if is_incomplete_translation(combined_src, combined_tgt):
            continue
        neighbor_ratio = len(neighbor_tgt) / max(1, len(neighbor_src))
        combined_ratio = len(combined_tgt) / max(1, len(combined_src))
        large_neighbor = len(neighbor_src) > 3 * max(1, len(src))
        if doc_median_ratio is not None:
            min_neighbor = max(0.20, (1.25 if large_neighbor else 1.15) * doc_median_ratio)
            min_combined = max(0.20, 0.80 * doc_median_ratio)
        elif _is_cjk_compression_pair(combined_src, combined_tgt):
            min_neighbor = 0.40 if large_neighbor else 0.35
            min_combined = 0.25
        else:
            min_neighbor = 1.20 if large_neighbor else 1.10
            min_combined = 0.80
        if neighbor_ratio >= min_neighbor and combined_ratio >= min_combined:
            return {
                "direction": direction,
                "neighbor_index": neighbor_idx,
                "segment_src_len": len(src),
                "segment_tgt_len": len(tgt),
                "combined_src_len": len(combined_src),
                "combined_tgt_len": len(combined_tgt),
                "neighbor_ratio": round(neighbor_ratio, 3),
                "combined_ratio": round(combined_ratio, 3),
                "baseline_ratio": round(doc_median_ratio, 3) if doc_median_ratio is not None else None,
            }
    return None


def is_incomplete_translation(src, tgt):
    """疑似漏译/截断判定（双重规则，实测调优）：
    1. 字符级：长原文（≥120 字符）配极短译文（<15%）——只拦灾难性截断，
       英译中正常比例可低至 0.2-0.3，不能用高阈值；
    2. 句子级：原文 ≥2 句而译文不足一半句数，且字符占比 <35%——
       截断译文必然句数对不上，完整译文即使语言再凝练也很少掉一半句。
    """
    tgt = (tgt or "").strip()
    if not tgt:
        return True
    if len(src) >= 120 and len(tgt) < 0.15 * len(src):
        return True
    src_sents = _count_sentences(src)
    if src_sents >= 2:
        tgt_sents = _count_sentences(tgt)
        if tgt_sents < src_sents * 0.5 and len(tgt) < 0.35 * len(src):
            return True
    return False


def _deterministic_finding(segment_index, severity, category, summary,
                           explanation, recommendation, *, source_span=None,
                           target_span=None, reason=None, kind=None,
                           detected_text=None, **extra):
    """Build an evidence-free but actionable deterministic QA finding."""
    finding = {
        "segment_index": segment_index, "segment_id": segment_index,
        "type": "check", "severity": severity,
        "category": category, "summary": summary,
        "source_span": source_span, "target_span": target_span,
        "explanation": explanation, "recommendation": recommendation,
        "confidence": None, "detector": "Deterministic QA",
        "diagnostic_version": 1,
        "reason": reason or summary,
    }
    if kind:
        finding["kind"] = kind
    if detected_text:
        finding["detected_text"] = detected_text
    finding.update({key: value for key, value in extra.items() if value is not None})
    return finding


def _globalize_batch_findings(findings, offset):
    """Persist repair findings in document-global, never batch-local, space."""
    return [
        {**finding,
         "segment_id": offset + finding["segment_id"],
         "segment_index": offset + finding["segment_index"]}
        for finding in findings
    ]


# ---------------------------------------------------------------------------
# No-translation-needed suppression
#
# A segment whose whole content is a machine identifier or pure number does not
# need translation.  The identical-to-source check (translation_completion) must
# not fire for these; they are definitionally correct when target == source.
#
# In scope (whole-segment match only):
#   • bare email address, URL (http/https/www), DOI, or ISBN/ISSN
#   • pure numbers / numeric dates / ranges: ASCII digits and structural
#     punctuation only — no letters, no CJK, no Eastern Arabic numerals
#   • table rows (pipe- or tab-delimited) where every non-empty cell is one
#     of the above
#
# Out of scope (keeps firing):
#   • Chinese/Japanese/Korean text, Latin words, era+number, index lines,
#     anything with a unit word, any sentence that merely contains a URL or
#     a number
#
# Numerals decision: only ASCII digits [0-9] qualify as "pure numbers".
# Eastern Arabic digit strings (٠-٩, ۰-۹) are excluded so that identical
# Eastern Arabic digits for a non-Arabic target still fire (the digits should
# have been converted by the translation pipeline).
# ---------------------------------------------------------------------------

_NO_TRANS_EMAIL = re.compile(r'^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$', re.IGNORECASE)
_NO_TRANS_URL = re.compile(r'^(?:https?://\S+|www\.\S+)$', re.IGNORECASE)
_NO_TRANS_DOI = re.compile(r'^10\.\d{4,9}/\S+$', re.IGNORECASE)
# ISBN or ISSN with optional separators; also handles Japanese "ISBN<13 digits> C<4 digits>"
# NDC catalogue codes (e.g. "C3022") that follow the ISBN on the same line.
_NO_TRANS_ISBN_ISSN = re.compile(
    r'^(?:ISBN[-\s:]?[\d\s-]+(?:\s+[A-Z]\d{4})?|ISSN[-\s:]?\d{4}-\d{3}[\dXx])$',
    re.IGNORECASE,
)
# Pure numbers: ASCII digits plus structural punctuation only.
# No letters (Latin or other), no CJK, no Eastern Arabic digits.
_NO_TRANS_NUMBER = re.compile(
    r'^[0-9\s\-–—./,:;()[\]{}<>+%°\'"#$€£¥₩₽₺₿∞×*÷‰′″~^|@!?،]+$'
)


def _is_no_trans_cell(text: str) -> bool:
    """True if *text* (stripped) is a bare machine identifier or pure number."""
    s = text.strip()
    return bool(
        s and (
            _NO_TRANS_EMAIL.match(s)
            or _NO_TRANS_URL.match(s)
            or _links.is_bare_url(s)
            or _NO_TRANS_DOI.match(s)
            or _NO_TRANS_ISBN_ISSN.match(s)
            or _NO_TRANS_NUMBER.match(s)
        )
    )


_ROMAN_NUMERAL = re.compile(r"(?=.)(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")


def _is_roman_numeral_row(text: str) -> bool:
    """A row of volume numbers, as on a scanned series page ("VI. VII. VIII.").

    OCR reads "VII" as "VU", so a minority of such tokens is accepted.  Names in
    capitals use the same letters ("LI XIU"), so two tokens are only numerals
    when both are valid, free of L, and rising.
    """
    tokens = [token.rstrip(".") for token in re.split(r"[\s,–-]+", text) if token]
    if len(tokens) < 2 or not all(_ROMAN_NUMERAL.fullmatch(token.replace("U", "II"))
                                  for token in tokens):
        return False
    if len(tokens) > 2:
        return sum("U" not in token for token in tokens) * 2 > len(tokens)
    if re.search("[LU]", "".join(tokens)):
        return False
    values = [sum({"I": 1, "V": 5, "X": 10}[char] for char in token)
              - 2 * ("IV" in token or "IX" in token) for token in tokens]
    return values[0] < values[1]


def is_no_translation_needed(src: str) -> bool:
    """Return True if the whole source segment deterministically needs no translation.

    Suppresses the identical-to-source check for bare emails, URLs, DOIs,
    ISBNs/ISSNs, pure ASCII numbers/dates/ranges, and table rows whose every
    cell is one of those.  Every other case — Han text, Latin words, index
    lines, era+number, unit phrases, sentences containing a URL — returns False
    so the check keeps firing.
    """
    raw = str(src or '')
    s = re.sub(r'\s+', ' ', raw).strip()
    if not s:
        return False
    # A reference number followed only by a URL carries no prose.
    link = re.fullmatch(r"\[\d+\]\s+((?:https?://|www\.)\S+)", s, re.I)
    if link and _is_no_trans_cell(link[1]):
        return True
    if re.fullmatch(r"[A-Z]{2,4}\s*[∙·]\s*[A-Z]{2,4}|[«»“”‘’]+", s):
        return True
    if _is_no_trans_cell(s):
        return True
    if _is_roman_numeral_row(s):
        return True
    # Table row: pipe- or tab-delimited; suppress only when ALL cells are
    # in-scope (a row that mixes numbers with translated labels is not safe).
    # Pipe rows are checked on the normalised string.  Tab rows must be split
    # on the original ``raw`` string because normalisation converts tabs to
    # spaces, making '\t' in s always False.
    if '|' in s:
        cells = [c.strip() for c in s.split('|') if c.strip()]
        if cells and all(_is_no_trans_cell(c) for c in cells):
            return True
    elif '\t' in raw:
        cells = [re.sub(r'\s+', ' ', c).strip() for c in raw.split('\t')]
        cells = [c for c in cells if c]
        if cells and all(_is_no_trans_cell(c) for c in cells):
            return True
    return False


# ---------------------------------------------------------------------------
# Han-script awareness for Simplified Chinese targets
#
# When the target language is Simplified Chinese and the source is identical to
# the target, there are three possible explanations:
#   (a) The source contains Traditional/JP kanji that SHOULD be converted →
#       actionable finding, kind="han_not_simplified".
#   (b) The source is short and already in valid Simplified/shared-Han form →
#       informational (the chars are genuinely ambiguous; must still be visible).
#   (c) The source is long and already in valid Simplified/shared-Han form →
#       keep the original actionable finding (a long text left unchanged is
#       suspicious even if no individual char signals conversion).
#
# Threshold: segments ≤ _SHORT_HAN_THRESHOLD chars (excluding a trailing page-
# number list) use case (b); longer use (c).  Dot-leader lines (table-of-contents
# format) are never eligible for the informational downgrade regardless of length;
# that guard lives in core.py where `leader_line` is computed.
# ---------------------------------------------------------------------------

_SHORT_HAN_THRESHOLD = 10  # characters (not bytes)

# Trailing page-number pattern: space + digit(s) + optional commas/dashes/spaces
# e.g. " 56", " 15, 26-30", " 1, 3–5, 42".  Stripped before measuring length so
# that index lines do not inflate into the long-actionable group.
_PAGE_NUM_SUFFIX_RE = re.compile(r'\s+\d[\d\s,;.–—-]*$')

# ---------------------------------------------------------------------------
# Codec-based non-simplified character detection
#
# A Han character is considered "non-simplified" when it encodes in Shift-JIS
# but NOT in GB2312.  Shift-JIS covers Japanese and Traditional forms that
# have no Simplified Chinese equivalent in GB2312.  Characters that encode in
# both standards (e.g. 後, 浜) may still be Traditional/JP forms — those are
# listed in _FORCED_TRUE so they still trigger.
#
# _EXCEPTIONS contains Shift-JIS-only characters that legitimately appear in
# Simplified Chinese text (proper names, classical vocabulary, Buddhist terms)
# and should NOT trigger the han_not_simplified check.
# ---------------------------------------------------------------------------

_FORCED_TRUE: frozenset[str] = frozenset({
    '後',  # U+5F8C: in GB2312 for compatibility; Traditional/JP form of 后
    '浜',  # U+6D5C: in GB2312; JP shinjitai of 濱, not standard Simplified Chinese
})

_EXCEPTIONS: frozenset[str] = frozenset({
    # Place names and personal names with no standard Simplified alternative:
    '塚',  # U+585A: Japanese place/personal name component (e.g. 一里塚, 塚田)
    '潟',  # U+6F5F: Japanese geography (新潟 = Niigata); no Simplified equivalent
    '昇',  # U+6607: personal name component; also variant of 升 in classical texts
    '祐',  # U+7950: personal name component (e.g. 天祐, 祐子); common in proper nouns
    '楯',  # U+696F: literary/onomastic variant for "shield"; used in Simplified names
    # Classical and specialised vocabulary retained in Simplified Chinese writing:
    '祇',  # U+7947: Buddhist term 祇园 (Jetavana grove); widely used in Simplified scholarship
    '畤',  # U+7564: ancient altar term in Classical Chinese history (e.g. 四畤 in 史记)
})

# Normalized Simplified Chinese target-language labels (normalize_language output).
_SIMP_CHINESE_LABELS: frozenset[str] = frozenset({
    "简体中文", "simplified chinese", "chi_sim",
    "zh-cn", "zh_cn", "zh", "chinese", "中文", "汉语",
})

# Han Unified Ideographs (all planes) — same range the script-leak check uses.
_HAN_CRE = re.compile(
    r"[一-鿿㐀-䶿"
    r"\U00020000-\U0002A6DF"
    r"\U0002A700-\U0002CEAF\U0002CEB0-\U0002EBEF]"
)
# Hiragana, Katakana (full- and half-width), Katakana Phonetic Extensions.
_KANA_CRE = re.compile(r"[぀-ヿㇰ-ㇿ･-ﾟ]")
# Japanese quotation marks that do not appear in Chinese.
_JP_BRACKET_CRE = re.compile(r"[『』「」]")
# Any Latin letter.
_LATIN_CRE = re.compile(r"[A-Za-z]")


def is_simplified_chinese_target(target_lang: str) -> bool:
    """Return True when *target_lang* resolves to Simplified Chinese (loose)."""
    from folith.textual import normalize_language
    return normalize_language(str(target_lang or "")) in _SIMP_CHINESE_LABELS


def _qualifies_for_han_check(src: str) -> bool:
    """True if *src* has Han chars and no kana, no Latin, no JP corner brackets.

    Segments with kana are definitively Japanese; segments with Latin are mixed
    or technical; segments with JP-exclusive quotation marks are likely Japanese
    prose.  Those are left to the existing actionable path unchanged.
    """
    s = str(src or "")
    return (
        bool(_HAN_CRE.search(s))
        and not _KANA_CRE.search(s)
        and not _JP_BRACKET_CRE.search(s)
        and not _LATIN_CRE.search(s)
    )


def _is_sjis_encodable(c: str) -> bool:
    """Return True if the single character *c* encodes without error in Shift-JIS."""
    try:
        c.encode('shift_jis')
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def _is_gb2312_encodable(c: str) -> bool:
    """Return True if the single character *c* encodes without error in GB2312."""
    try:
        c.encode('gb2312')
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def _non_simplified_chars(text: str) -> list[str]:
    """Return Han chars in *text* that are non-simplified, in order, deduplicated.

    A character is considered non-simplified when:
    * it is in ``_FORCED_TRUE`` (GB2312-compatible but Traditional/JP), OR
    * it encodes in Shift-JIS but NOT in GB2312, AND is NOT in ``_EXCEPTIONS``.

    Shift-JIS-only characters are Japanese or Traditional forms with no
    Simplified equivalent in GB2312.  Characters in ``_EXCEPTIONS`` are Shift-
    JIS-only but legitimately used in Simplified Chinese proper names or
    classical texts and should not trigger the check.
    """
    seen: set[str] = set()
    result: list[str] = []
    for c in str(text or ''):
        if c in seen or not _HAN_CRE.match(c):
            continue
        if c in _FORCED_TRUE:
            seen.add(c)
            result.append(c)
        elif c not in _EXCEPTIONS and _is_sjis_encodable(c) and not _is_gb2312_encodable(c):
            seen.add(c)
            result.append(c)
    return result


def _content_len_for_threshold(src_norm: str) -> int:
    """Length of *src_norm* after stripping a trailing page-number list.

    Index entries like "渡口重国 15, 26-30" report a length of 4 (the Han
    name) rather than the full string, so the threshold correctly places them
    in the short / informational group instead of inflating them into the
    long / actionable group.
    """
    return len(_PAGE_NUM_SUFFIX_RE.sub('', src_norm))


# ---------------------------------------------------------------------------
# #101: numeric / unit / tag structure checks
#
# These are mechanical signals, not semantic ones: a number that disappears, a
# unit that changes meaning (km -> m) or a markup tag that no longer exists are
# objective structural drift.  The findings carry a ``kind`` so the grouping
# layer can present one traceable group per token type; the checks stay local
# and deterministic (no model call, no prescan).
# ---------------------------------------------------------------------------

# ASCII word boundaries on purpose: ``\w`` is Unicode-aware, so "第0段" would
# look like a digit glued to a word and every CJK-adjacent number would be
# "missing".  Digits inside ASCII identifiers (``Term0``, ``v2``) are still
# excluded, and those are preserved-token territory, not numbers.
_NUMBER_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:[.,]\d+)*(?![A-Za-z0-9_]|\.[A-Za-z0-9_])")
_UNIT_EQUIVALENTS = {
    "km": {"km", "公里", "千米", "kilometer", "kilometers", "kilometre", "kilometres"},
    "kg": {"kg", "公斤", "千克", "kilogram", "kilograms"},
    "cm": {"cm", "厘米", "centimeter", "centimeters", "centimetre", "centimetres"},
    "mm": {"mm", "毫米", "millimeter", "millimeters", "millimetre", "millimetres"},
    "m": {"m", "米", "公尺", "meter", "meters", "metre", "metres"},
    "mi": {"mi", "英里", "mile", "miles"},
    "ft": {"ft", "英尺", "foot", "feet"},
    "lb": {"lb", "磅", "lbs", "pound", "pounds"},
    "oz": {"oz", "盎司", "ounce", "ounces"},
    "mph": {"mph", "英里每小时", "miles per hour"},
    "kph": {"kph", "公里每小时", "kilometers per hour", "kilometres per hour"},
    "ms": {"ms", "毫秒", "millisecond", "milliseconds"},
    "min": {"min", "分钟", "minute", "minutes"},
    "h": {"h", "小时", "hour", "hours"},
    "s": {"s", "秒", "second", "seconds"},
    "%": {"%", "％", "percent", "per cent"},
    "°C": {"°C", "℃", "摄氏度", "degrees Celsius", "degree Celsius"},
}
_TAG_TOKEN_RE = re.compile(r"</?[A-Za-z!][^<>]{0,158}>")
_UNIT_CANONICAL = {variant.casefold(): unit
                   for unit, variants in _UNIT_EQUIVALENTS.items() for variant in variants}


def _quantity_pattern(units):
    alternatives = sorted(units, key=lambda unit: (-len(unit), unit))
    # Latin unit words must end at a word boundary, including before CJK
    # prose ("5 km以内"). CJK spellings and symbols can precede unspaced prose.
    forms = []
    for unit in alternatives:
        form = r"(?-i:m)" if unit == "m" else re.escape(unit)
        if unit[-1].isascii() and unit[-1].isalpha():
            form += r"(?:(?!\w)|(?=[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7ff]))"
        forms.append(form)
    return re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:[.,]\d+)*)\s*("
                      + "|".join(forms) + r")(?![²³/]|\^\d)", re.IGNORECASE)


_UNIT_TOKEN_RE = _quantity_pattern(_UNIT_EQUIVALENTS.keys() | {"℃", "％"})
_TARGET_UNIT_TOKEN_RE = _quantity_pattern(_UNIT_CANONICAL)
_LSD_CURRENCY_RE = re.compile(
    r"£\s*\d[\d,]*(?:\.\d+)?"
    r"(?:\s+\d+\s*[sd](?![A-Za-z])){1,2}",
    re.IGNORECASE,
)


def _multiset(values):
    counts = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return counts


def _strip_preserved(text):
    """Return *text* as the comparison string used by the structure checks.

    Identifiers covered by the preserved-token check become spaces.  A counted
    plural's tight ``s`` is masked the same way (#859): ``three 7s`` compares as
    ``three 7 ``, so the digit is checked as a number instead of a duration
    while the digit itself and every offset stay intact.  The original text is
    never modified; only this comparison copy is.
    """
    cleaned = _c.PRESERVE_RE.sub(" ", str(text or ""))
    matches = list(_UNIT_TOKEN_RE.finditer(cleaned))
    counted_plurals = _count_plural_indices(cleaned, matches)
    mask_positions = [match.start(2)
                      for idx, match in enumerate(matches)
                      if idx in counted_plurals]
    for lsd in _LSD_CURRENCY_RE.finditer(cleaned):
        mask_positions.extend(
            lsd.start() + offset
            for offset, char in enumerate(lsd.group(0))
            if char in "sSdD"
        )
    for position in mask_positions:
        cleaned = cleaned[:position] + " " + cleaned[position + 1:]
    return cleaned


# #858: an amount is a currency plus a number and, when present, its magnitude.
# The magnitude is part of the amount, so "$8 million" is not the number "8":
# the target may legitimately write it as "800 万" (USD).  Only complete,
# explicitly-currency-bearing spans are amounts; a bare number is still a bare
# number and is never allowed to stand in for an unmatched amount.
_AMOUNT_SCALES = {
    "thousand": Decimal(1000),
    "million": Decimal(10 ** 6),
    "millionen": Decimal(10 ** 6),
    "milliarde": Decimal(10 ** 9),
    "milliarden": Decimal(10 ** 9),
    "billionen": Decimal(10 ** 12),
    "billion": Decimal(10 ** 9),
    "trillion": Decimal(10 ** 12),
    # Finance abbreviations; they only count next to an explicit currency, so
    # they never reclassify an ordinary "5 m" measurement.
    "tn": Decimal(10 ** 12), "bn": Decimal(10 ** 9), "b": Decimal(10 ** 9),
    "mn": Decimal(10 ** 6), "m": Decimal(10 ** 6), "k": Decimal(1000),
    # Chinese magnitude words combine, so longer forms must win in the regex:
    # 万亿 = 10^12, 千亿 = 10^11, ... 万 = 10^4.
    "万亿": Decimal(10 ** 12),
    "千亿": Decimal(10 ** 11),
    "百亿": Decimal(10 ** 10),
    "十亿": Decimal(10 ** 9),
    "千万": Decimal(10 ** 7),
    "百万": Decimal(10 ** 6),
    "十万": Decimal(10 ** 5),
    "万": Decimal(10 ** 4),
    "亿": Decimal(10 ** 8),
    # Traditional forms share the same magnitudes.
    "萬億": Decimal(10 ** 12),
    "千億": Decimal(10 ** 11),
    "百億": Decimal(10 ** 10),
    "十億": Decimal(10 ** 9),
    "千萬": Decimal(10 ** 7),
    "百萬": Decimal(10 ** 6),
    "十萬": Decimal(10 ** 5),
    "萬": Decimal(10 ** 4),
    "億": Decimal(10 ** 8),
    "만": Decimal(10 ** 4), "억": Decimal(10 ** 8),
}

#: Currency spellings seen in source/target prose, mapped to an ISO-like code.
#: Bare ``$`` is the ambiguous dollar-family marker: only ``US$``/``USD`` (and
#: the spelled-out US forms below) pin USD.  A symbol such as ``¥`` is
#: deliberately read as CNY rather than guessed per context.
_AMOUNT_CURRENCIES = {
    "franc": "FRANC", "francs": "FRANC", "法郎": "FRANC",
    "swiss francs": "CHF", "swiss franc": "CHF", "瑞士法郎": "CHF", "chf": "CHF",
    "french francs": "FRF", "french franc": "FRF", "法国法郎": "FRF", "frf": "FRF",
    "us$": "USD", "$": "$", "usd": "USD", "dollar": "USD", "dollars": "USD",
    "us-dollar": "USD", "us dollar": "USD", "us dollars": "USD", "u.s. dollar": "USD",
    "u.s. dollars": "USD", "美元": "USD", "美金": "USD",
    "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR", "欧元": "EUR",
    # Bare "pounds" is also a weight unit and bare "won" is an English verb;
    # leave those to the unit/number checks instead of inventing a currency.
    "£": "GBP", "gbp": "GBP", "pound sterling": "GBP",
    "pounds sterling": "GBP", "英镑": "GBP",
    "¥": "CNY", "￥": "CNY", "cny": "CNY", "rmb": "CNY", "yuan": "CNY",
    "renminbi": "CNY", "人民币": "CNY", "元": "CNY",
    "jpy": "JPY", "yen": "JPY", "日元": "JPY", "日圆": "JPY",
    "hk$": "HKD", "hkd": "HKD", "港元": "HKD", "港币": "HKD",
    "₩": "KRW", "krw": "KRW", "韩元": "KRW",
    "₹": "INR", "inr": "INR", "rupee": "INR", "rupees": "INR", "卢比": "INR",
    "₽": "RUB", "rub": "RUB", "ruble": "RUB", "rubles": "RUB", "卢布": "RUB",
    "a$": "AUD", "aud": "AUD", "澳元": "AUD",
    "c$": "CAD", "cad": "CAD", "加元": "CAD",
}

#: What a bare ``$`` may mean; an explicit US$/USD/美元 still means only USD.
_AMOUNT_DOLLAR_FAMILY = frozenset({"USD", "CAD", "AUD", "HKD"})

#: Common amount signs.  Negative signs may precede the currency, follow it,
#: or (Chinese) precede the number; the sign is part of the matched span.
_AMOUNT_NEGATIVE_SIGNS = frozenset({"-", "−", "－", "负", "負"})
_AMOUNT_POSITIVE_SIGNS = frozenset({"+", "＋"})
_AMOUNT_SIGN = r"[-−－+＋负負]"


def _alternation(terms):
    """Longest-first regex alternation; Latin words end at a word boundary."""
    parts = []
    for term in sorted(terms, key=lambda value: (-len(value), value)):
        pattern = re.escape(term)
        if term[-1].isascii() and term[-1].isalpha():
            pattern += r"(?![A-Za-z])"
        parts.append(pattern)
    return "(?:" + "|".join(parts) + ")"


_AMOUNT_CURRENCY_ALT = _alternation(_AMOUNT_CURRENCIES)
_AMOUNT_SCALE_ALT = _alternation(_AMOUNT_SCALES)
_AMOUNT_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
# Prefix form: ``$8 million`` / ``US$6 billion`` / ``USD 58 million``.
# Signs are allowed before and/or after the currency: ``-$6 million``,
# ``$-6 million``.
_AMOUNT_PREFIX_RE = re.compile(
    rf"(?:(?P<sign_before>{_AMOUNT_SIGN})\s*)?"
    rf"(?P<currency>{_AMOUNT_CURRENCY_ALT})\s*"
    rf"(?P<sign_after>{_AMOUNT_SIGN})?\s*"
    rf"(?P<number>{_AMOUNT_NUMBER})"
    rf"(?:\s*(?P<scale>{_AMOUNT_SCALE_ALT}))?"
    rf"(?:\s*(?P<suffix>{_AMOUNT_CURRENCY_ALT}))?",
    re.IGNORECASE,
)
# Suffix form: ``8 million dollars`` / ``800 万美元`` / ``60 亿美元``.
# The sign may precede the number: ``-600 万美元`` / ``负600万美元``.
_AMOUNT_SUFFIX_RE = re.compile(
    rf"(?<![A-Za-z0-9_.])"
    rf"(?:(?P<sign>{_AMOUNT_SIGN})\s*)?"
    rf"(?P<number>{_AMOUNT_NUMBER})"
    rf"(?:\s*(?P<scale>{_AMOUNT_SCALE_ALT}))?"
    rf"\s*(?P<currency>{_AMOUNT_CURRENCY_ALT})",
    re.IGNORECASE,
)


def _amount_sign(match):
    """±1 for the sign groups in *match*, or ``None`` for conflicting signs."""
    signs = (match.groupdict().get("sign_before"),
             match.groupdict().get("sign_after"),
             match.groupdict().get("sign"))
    negative = any(sign in _AMOUNT_NEGATIVE_SIGNS for sign in signs if sign)
    positive = any(sign in _AMOUNT_POSITIVE_SIGNS for sign in signs if sign)
    if negative and positive:
        return None
    return -1 if negative else 1


def _amount_currency(token):
    """Return ``(display label, accepted ISO codes)`` for a currency token."""
    code = _AMOUNT_CURRENCIES.get((token or "").casefold())
    if not code:
        return None
    if code == "$":
        return "$", _AMOUNT_DOLLAR_FAMILY
    return code, frozenset({code})


def _parse_amount(match, *, prefix):
    """Return the normalized amount carried by *match*, or ``None``."""
    raw_number = match.group("number")
    try:
        value = Decimal(raw_number.replace(",", ""))
    except (InvalidOperation, AttributeError):
        return None
    sign = _amount_sign(match)
    if sign is None:
        return None
    scale = match.group("scale")
    if scale:
        value *= _AMOUNT_SCALES[scale.casefold()]
    spec = _amount_currency(match.group("currency"))
    if spec is None:
        return None
    currency, currencies = spec
    if prefix:
        suffix_token = match.groupdict().get("suffix")
        if suffix_token:
            suffix_spec = _amount_currency(suffix_token)
            if suffix_spec is None:
                return None
            shared = currencies & suffix_spec[1]
            if not shared:
                # Conflicting symbols in one span: leave it to the number check
                # rather than inventing which currency was meant.
                return None
            currencies = shared
            if len(shared) == 1:
                currency = next(iter(shared))
            elif suffix_spec[0] != "$":
                currency = suffix_spec[0]
    return {
        "text": match.group(0),
        "start": match.start(),
        "end": match.end(),
        "value": value * sign,
        "currency": currency,
        "currencies": currencies,
        "number": raw_number,
        "scale": scale or "",
    }


def _collect_amounts(text):
    """Amount spans in *text*, with nested prefix/suffix matches collapsed."""
    candidates = []
    for match in _AMOUNT_PREFIX_RE.finditer(text):
        parsed = _parse_amount(match, prefix=True)
        if parsed:
            candidates.append(parsed)
    for match in _AMOUNT_SUFFIX_RE.finditer(text):
        parsed = _parse_amount(match, prefix=False)
        if parsed:
            candidates.append(parsed)
    # Prefer the widest span so "$8 million dollars" is one amount, not "$8"
    # plus "8 million dollars"; then restore reading order.
    candidates.sort(key=lambda item: (-(item["end"] - item["start"]), item["start"]))
    picked = []
    for item in candidates:
        if any(item["start"] < other["end"] and other["start"] < item["end"]
               for other in picked):
            continue
        picked.append(item)
    picked.sort(key=lambda item: item["start"])
    return picked


def _amount_findings(src_amounts, tgt_amounts, segment_index):
    """One-to-one amount equivalence findings for one segment.

    Every source amount consumes at most one target amount.  A target amount
    only matches when both the normalized value (number x magnitude, sign
    included) and an acceptable currency agree.  A bare ``$`` accepts the
    dollar family while explicit US$/USD stays USD; a changed order of
    magnitude, a missing amount, a sign flip or a different currency still
    reports the complete source amount.
    """
    findings = []
    used = set()
    missing = {}
    order = []
    for source in src_amounts:
        matched = False
        for index, target in enumerate(tgt_amounts):
            if index in used:
                continue
            if (target["value"] == source["value"]
                    and target["currencies"] & source["currencies"]):
                used.add(index)
                matched = True
                break
        if matched:
            continue
        key = (source["text"], source["value"], source["currency"])
        if key not in missing:
            missing[key] = [source, 0]
            order.append(key)
        missing[key][1] += 1
    unused_targets = [target for index, target in enumerate(tgt_amounts)
                      if index not in used]
    for key in order:
        source, count = missing[key]
        currency_mismatch = next(
            (target for target in unused_targets
             if target["value"] == source["value"]
             and not (target["currencies"] & source["currencies"])), None)
        magnitude_mismatch = next(
            (target for target in unused_targets
             if target["currencies"] & source["currencies"]
             and target["value"] != source["value"]), None)
        if currency_mismatch is not None:
            reason = f"金额「{source['text']}」在译文中的币种不一致"
            summary = f"译文金额币种与原文「{source['text']}」不一致"
            explanation = (
                f"原文金额「{source['text']}」折算后与译文金额"
                f"「{currency_mismatch['text']}」数值相同，但币种是 "
                f"{source['currency']}，译文写成了 "
                f"{currency_mismatch['currency']}。明确币种不一致会改变事实含义。")
        elif magnitude_mismatch is not None:
            reason = f"金额「{source['text']}」在译文中缺失或数值/量级不一致"
            summary = f"译文金额「{source['text']}」数值或量级不一致"
            explanation = (
                f"原文金额「{source['text']}」为 {source['value']} "
                f"{source['currency']}；译文出现同币种金额"
                f"「{magnitude_mismatch['text']}」，但数值或量级不相等"
                f"（原文金额出现 {count} 次）。")
        else:
            reason = f"金额「{source['text']}」在译文中缺失或不等值"
            summary = f"译文遗漏金额「{source['text']}」"
            explanation = (
                f"原文金额「{source['text']}」为 {source['value']} "
                f"{source['currency']}，译文中没有找到等值、等量级且币种一致的"
                f"完整金额（出现 {count} 次）。"
                "译文中任意位置的裸数字不能代替金额。")
        findings.append(_deterministic_finding(
            segment_index, "actionable", "numeric_integrity",
            summary, explanation,
            "核对原文金额的数值、量级和币种，在译文中补回完整等值金额；"
            "无法唯一确定的请人工确认。",
            source_span=source["text"], target_span="", kind="number",
            detected_text=source["text"], group_token=source["text"],
            group_type="number", occurrence=count,
            expected_amount=str(source["value"]),
            expected_currency=source["currency"], reason=reason))
    return findings


# Short finance abbreviations (m, k, ...) are ambiguous without currency.
_COUNT_SCALE = _alternation(k for k in _AMOUNT_SCALES if not k.isascii() or len(k) > 2)
_SCALED_COUNT = re.compile(
    rf"(?<![A-Za-z0-9_.])(?P<sign>{_AMOUNT_SIGN})?\s*(?P<number>{_AMOUNT_NUMBER})"
    rf"\s*(?P<scale>{_COUNT_SCALE})", re.IGNORECASE)


def _expand_counts(text, amounts, written=None):
    """Spell out scaled counts; ``written`` collects value -> number as written."""
    # Remove amounts first so their digits cannot satisfy a second quantity.
    for item in reversed(amounts):
        text = text[:item["start"]] + " " + text[item["end"]:]

    def expand(match):
        value = Decimal(match["number"].replace(",", "")) * _AMOUNT_SCALES[match["scale"].casefold()]
        sign = "-" if match["sign"] in _AMOUNT_NEGATIVE_SIGNS else ""
        token = sign + format(value.normalize(), "f")
        if written is not None:
            written[token] = match["number"]
        return " " + token + " "

    return _SCALED_COUNT.sub(expand, text)


_CJK_IDEOGRAPH = re.compile(r"[\u3400-\u9fff]")
_ZH_NEGATIVE = re.compile(r"[负負]|零下|冰点以下")


def _scale_word_kept(number, tgt):
    """``7 million`` -> ``7 millones``: same number, a scale word we do not know.

    Chinese scales are all known, so a bare number there still counts as lost.
    """
    folded = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in tgt)
    digits = re.escape(number).replace(r"\.", "[.,\u066b]")
    return any(not _CJK_IDEOGRAPH.match(m[1]) for m in re.finditer(
        rf"(?<![\d.,]){digits}\s*([^\W\d_])", folded))


def _sign_in_words(tgt):
    """Only a Chinese target has a known, closed set of words for a minus."""
    return not _CJK_IDEOGRAPH.search(tgt) or bool(_ZH_NEGATIVE.search(tgt))


def check_number_structure(src, tgt, target_lang, segment_index=0):
    """Report source numbers/amounts that no longer occur in the target.

    Numbers inside URLs / citations / placeholders are excluded here: those are
    reported by the preserved-token check, and duplicating them would make one
    real problem look like two.  A unit's number is reported by the unit check.

    Amounts are compared as complete spans (currency + value x magnitude) before
    bare numbers are counted.  Their digits are then removed from both sides so
    a bare "8" elsewhere in the target can never satisfy "$8 million", and a
    matched "800 万美元" cannot be reused by an unrelated source number.
    """
    findings = []
    src_clean = _strip_preserved(src)
    tgt_clean = _strip_preserved(tgt)
    # Normalize German decimal commas before parsing the whole amount.
    # Three digits after a comma could also be a thousands group.
    if re.search(r"\b(?:Millionen|Milliarden?|Billionen|Prozent|Euro|US-Dollar)\b", src_clean):
        src_clean = re.sub(r"(?<![\d.,])(\d+),(\d{1,2})(?=\s+(?:Millionen|Milliarden?|Billionen|Prozent|Euro|US-Dollar)\b)",
                           r"\1.\2", src_clean)
        tgt_clean = re.sub(r"(\d+),(\d{1,2})(?=\s*[%％])", r"\1.\2", tgt_clean)
        src_clean = re.sub(r"\bvon (\d+),(\d{1,2})(?= auf \d+(?:\.\d+)? Prozent\b)",
                           r"von \1.\2", src_clean, flags=re.I)
    grouped = r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\d)"
    src_clean = re.sub(grouped, lambda m: "".join(m[0].split()), src_clean)
    tgt_clean = re.sub(grouped, lambda m: "".join(m[0].split()), tgt_clean)
    src_amounts = _collect_amounts(src_clean)
    tgt_amounts = _collect_amounts(tgt_clean)
    findings.extend(_amount_findings(src_amounts, tgt_amounts, segment_index))
    written = {}
    src_clean = _expand_counts(src_clean, src_amounts, written)
    tgt_clean = _expand_counts(tgt_clean, tgt_amounts)
    unit_spans = [(m.start(), m.end()) for m in _UNIT_TOKEN_RE.finditer(src_clean)]

    def _inside_unit(position):
        return any(start <= position < end for start, end in unit_spans)

    def signed_token(match):
        prefix = match.string[match.start()-1:match.start()]
        token = match.group(0)
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", token):
            token = token.replace(",", "")
        if prefix in _AMOUNT_NEGATIVE_SIGNS and (
                match.start() < 2 or not match.string[match.start()-2].isdigit()):
            return "-" + token
        return token

    src_numbers = [(signed_token(m), m.start()) for m in _NUMBER_TOKEN_RE.finditer(src_clean)
                   if not _inside_unit(m.start())]
    if not src_numbers:
        return findings
    target_counts = _multiset(
        _c._numerals.fold_digits(signed_token(m), target_lang)
        for m in _NUMBER_TOKEN_RE.finditer(tgt_clean))
    missing = {}
    for token, _position in src_numbers:
        folded = _c._numerals.fold_digits(token, target_lang)
        if target_counts.get(folded, 0) > 0:
            target_counts[folded] -= 1
        elif folded.startswith("-") and target_counts.get(folded[1:], 0) > 0 \
                and _sign_in_words(tgt):
            target_counts[folded[1:]] -= 1
        elif token in written and _scale_word_kept(written[token], tgt_clean):
            continue
        else:
            missing[token] = missing.get(token, 0) + 1
    for token, count in missing.items():
        findings.append(_deterministic_finding(
            segment_index, "actionable", "numeric_integrity",
            f"译文遗漏数字「{token}」",
            f"原文中的数字「{token}」在当前译文中找不到（出现 {count} 次）。"
            "数字、页码、金额或引用的改动会直接改变事实含义。",
            "核对原文数字并在译文中补回；若数字确实应随语境变化，请人工确认后忽略本提示。",
            source_span=token, target_span="", kind="number",
            detected_text=token, group_token=token, group_type="number",
            occurrence=count, reason=f"数字「{token}」在译文中缺失"))
    return findings


#: Fullwidth ASCII digits mapped to standard ASCII for target decade matching.
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")

#: Chinese century numerals (18th–22nd century → 1700s–2100s).
_ZH_CENTURY_VALUES = {
    "十八": 18, "十九": 19, "二十": 20, "二十一": 21, "二十二": 22,
}

#: Chinese two-digit decade numerals mapped to ASCII decade suffixes.
_ZH_DECADE_VALUES = {
    "零零": "00", "〇〇": "00", "一十": "10", "十": "10",
    "二十": "20", "三十": "30", "四十": "40", "五十": "50",
    "六十": "60", "七十": "70", "八十": "80", "九十": "90",
}

#: Non-overlapping target decade/century expressions paired with a specific
#: numeric decade (e.g. ``1980年代``, ``二十世纪四十年代``, ``八十年代``, ``00年代``,
#: ``18世纪``, ``1980er Jahre``, ``années 1980``, ``década de 1980``,
#: ``1980-е годы``).  Bare decade words without a number never match (#797).
_TARGET_DECADE_RE = re.compile(
    r"(?:"
    r"(?<![\d一二三四五六七八九十百千])"
    r"(?P<cjk_cent>18|19|20|21|22|二十一|二十二|十八|十九|二十)\s*(?:世纪|世紀)\s*"
    r"(?P<cjk_cdec>[0-9]0|零零|〇〇|二十|三十|四十|五十|六十|七十|八十|九十|一十|十)\s*年代"
    r"|"
    r"(?<!\d)(?P<cjk_full>(?:17|18|19|20|21)[0-9]0)\s*年代"
    r"|"
    r"(?:(?<!\d)['’]?(?P<cjk_short_d>[0-9]0)"
    r"|(?<![一二三四五六七八九十百千])(?P<cjk_short_zh>零零|〇〇|二十|三十|四十|五十|六十|七十|八十|九十|一十|十))\s*年代"
    r"|"
    r"(?<![\d一二三四五六七八九十百千])"
    r"(?P<cjk_cent_only>18|19|20|21|22|二十一|二十二|十八|十九|二十)\s*(?:世纪|世紀)"
    r"|"
    r"(?<!\d)(?P<de_full>(?:17|18|19|20|21)[0-9]0)er(?:\s*(?:Jahre|Jahren|Jahrzehnt|Jahrzehnte))?\b"
    r"|"
    r"(?<!\d)(?P<de_short>[0-9]0)er\s*(?:Jahre|Jahren|Jahrzehnt|Jahrzehnte)\b"
    r"|"
    r"\b(?:ann[ée]es|d[ée]cennie(?:s)?\s+(?:des\s+)?|d[ée]cada\s+de\s+(?:los\s+)?|a[ñn]os)\s*"
    r"(?:(?P<rom_full>(?:17|18|19|20|21)[0-9]0)|(?P<rom_short>[0-9]0))\b"
    r"|"
    r"(?<!\d)(?:(?P<ru_full>(?:17|18|19|20|21)[0-9]0)|(?P<ru_short>[0-9]0))"
    r"-(?:е|х)\s*(?:годы|годов|гг\.?)"
    r"|"
    r"(?<!\d)(?P<eu_cent>18|19|20|21|22)"
    r"(?:th\s+century|\.\s*Jahrhundert|e\s+si[èe]cle|\s*(?:-й\s+)?век)"
    r")",
    re.IGNORECASE,
)


def _parse_century(raw: str) -> int:
    return _ZH_CENTURY_VALUES[raw] if raw in _ZH_CENTURY_VALUES else int(raw)


def _extract_target_decades(tgt: str) -> list[tuple[str, str]]:
    """Return each explicit numbered decade/century mention in *tgt* in order.

    Each item is ``(kind, digits)`` where ``kind`` is ``"full"`` (4-digit decade
    like ``"1980"``), ``"short"`` (2-digit decade like ``"80"`` or ``"00"``), or
    ``"century"`` (4-digit century start like ``"1700"`` for ``18世纪``).
    """
    text = str(tgt or "").translate(_FULLWIDTH_DIGITS)
    if not text:
        return []
    # Chinese coordinated decades share a final 年代, e.g. 60、70和80年代.
    # Expand on the comparison copy only; pairing below remains one-to-one.
    text = re.sub(
        r"(?<!\d)(?:\d{2})?\d0(?:\s*[、和及与至]\s*(?:\d{2})?\d0)+\s*年代",
        lambda m: re.sub(r"0(?=\s*[、和及与至])", "0年代", m.group()), text)
    text = re.sub(r"(?<![一二三四五六七八九十])([二三四五六七八九])([二三四五六七八九])十年代",
                  r"\1十年代\2十年代", text)  # 八九十年代
    tokens: list[tuple[str, str]] = []
    for match in _TARGET_DECADE_RE.finditer(text):
        cjk_cent = match.group("cjk_cent")
        if cjk_cent is not None:
            century = _parse_century(cjk_cent)
            raw_dec = match.group("cjk_cdec")
            dec = _ZH_DECADE_VALUES.get(raw_dec, raw_dec)
            tokens.append(("full", f"{century - 1}{dec}"))
            continue
        for group_name in ("cjk_full", "de_full", "rom_full", "ru_full"):
            val = match.group(group_name)
            if val is not None:
                tokens.append(("full", val))
                break
        else:
            cjk_short_zh = match.group("cjk_short_zh")
            if cjk_short_zh is not None:
                tokens.append(("short", _ZH_DECADE_VALUES[cjk_short_zh]))
                continue
            for group_name in ("cjk_short_d", "de_short", "rom_short", "ru_short"):
                val = match.group(group_name)
                if val is not None:
                    tokens.append(("short", val))
                    break
            else:
                cent_raw = match.group("cjk_cent_only") or match.group("eu_cent")
                if cent_raw is not None:
                    century = _parse_century(cent_raw)
                    tokens.append(("century", f"{century - 1}00"))
    return tokens


def _tight_s_suffix(src: str, match) -> str | None:
    """Return the number when *match* is a digit with a solid ``s`` suffix.

    This is the shared shape test for the #797 decade rule and the #859
    counted-plural rule: ``1980s`` / ``7s`` are candidates, ``30 s`` is not.
    """
    if match.group(2).casefold() != "s":
        return None
    number = match.group(1)
    # Any separator means the writer meant a quantity (`30 s`).
    if src[match.start(1) + len(number):match.start(2)]:
        return None
    return number


#: A count word directly before a tight ``s`` makes the digit a plural noun
#: ("three 7s", "several 0s"), not a measured duration.
_COUNT_CONTEXT_RE = re.compile(
    r"(?:\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|"
    r"thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|dozen|"
    r"dozens|score|scores|several|many|few|couple|multiple|both)\b"
    r"(?:\s+of)?\s+)$",
    re.IGNORECASE,
)

#: A tight-s plural directly followed by one of these nouns is the duration of
#: that noun ("two 7s delays"), not a free-standing count of digit plurals.
_DURATION_NOUN_RE = re.compile(
    r"\s+(?:delays?|intervals?|pauses?|waits?|durations?|timeouts?|"
    r"periods?|windows?|gaps?|spans?)\b",
    re.IGNORECASE,
)


def _count_plural_indices(src: str, matches: list) -> set[int]:
    """Return indices of tight-s matches that are explicit counted plurals.

    The preceding count word must make the digit itself a plural noun.  A
    following duration noun keeps it a quantity ("two 7s delays" means two
    delays of 7 seconds), so this stays deliberately narrow (#859).
    Callers mask the tight ``s`` in the comparison copy, so the digit is
    checked as a number instead of a duration; the original text is untouched.
    """
    exempt: set[int] = set()
    for idx, match in enumerate(matches):
        if _tight_s_suffix(src, match) is None:
            continue
        if _DURATION_NOUN_RE.match(src, match.end()):
            continue
        if _COUNT_CONTEXT_RE.search(src[:match.start(1)]):
            exempt.add(idx)
    return exempt


def _source_decade_spec(src: str, match) -> tuple[str, str] | None:
    """Return ``("full"|"short", digits)`` if *match* has an English decade shape.

    Requires a solid ``s`` suffix (no whitespace before ``s``) and a decade
    multiple of ten: a 4-digit century year (``1700s``–``2190s``) or a
    two-digit form with or without an apostrophe (``'80s``, ``70s``). The
    target must still name the same decade for the match to count.
    """
    number = _tight_s_suffix(src, match)
    if number is None:
        return None
    if not (number.isdigit() and number.endswith("0")):
        return None
    if len(number) == 4 and number[:2] in ("17", "18", "19", "20", "21"):
        return ("full", number)
    if len(number) == 2 and not _DURATION_NOUN_RE.match(src, match.end()):
        return ("short", number)
    return None


def _decade_token_matches(target_token: tuple[str, str],
                          source_spec: tuple[str, str]) -> bool:
    """True when *target_token* names the same decade as *source_spec*."""
    tkind, tnum = target_token
    skind, snum = source_spec
    if tkind == "century":
        return skind == "full" and snum == tnum
    if tkind == "full":
        return (skind == "full" and snum == tnum) or (skind == "short" and tnum[2:] == snum)
    if tkind == "short":
        return (skind == "short" and snum == tnum) or (skind == "full" and snum[2:] == tnum)
    return False


def _exempt_decade_indices(src: str, tgt: str, matches: list) -> set[int]:
    """Return indices into *matches* exempted by one-to-one target decade pairing.

    Rules (#797, CX-133):
    - Every target decade mention cancels at most one source decade occurrence.
    - The target mention must name the same decade number (``1980s`` ↔
      ``1980年代`` / ``八十年代`` / ``80年代``; ``2000s`` ↔ ``2000年代`` / ``00年代``).
    - Exact 4-digit/century mentions are paired before 2-digit abbreviations.
    - If a single target mention could still match multiple distinct source
      decade numbers in the segment (e.g. ``1880s`` and ``1980s`` with only
      ``八十年代``), neither is exempted so unit warnings are preserved.
    """
    specs: dict[int, tuple[str, str]] = {}
    for idx, match in enumerate(matches):
        spec = _source_decade_spec(src, match)
        if spec is not None:
            specs[idx] = spec
    if not specs:
        return set()
    target_tokens = _extract_target_decades(tgt)
    if not target_tokens:
        return set()
    # Pair exact 4-digit and century mentions before 2-digit abbreviations.
    ordered_tokens = (
        [t for t in target_tokens if t[0] in ("full", "century")]
        + [t for t in target_tokens if t[0] == "short"]
    )
    exempt: set[int] = set()
    for token in ordered_tokens:
        candidates = [
            idx for idx, spec in specs.items()
            if idx not in exempt and _decade_token_matches(token, spec)
        ]
        if not candidates:
            continue
        distinct_specs = {specs[idx] for idx in candidates}
        if len(distinct_specs) > 1:
            continue
        exempt.add(candidates[0])
    return exempt


def check_unit_structure(src, tgt, target_lang, segment_index=0):
    """Report units whose number or unit system drifted between source and target."""
    findings = []
    src_clean = _strip_preserved(src)
    tgt_clean = _strip_preserved(tgt)
    all_source_matches = list(_UNIT_TOKEN_RE.finditer(src_clean))
    exempt_decades = _exempt_decade_indices(src_clean, tgt_clean, all_source_matches)
    # A tight plural at the start of a translated title (808s and Heartbreak)
    # can lose its English plural marker. Require the same number in title marks.
    title_numbers = re.findall(r"《\s*(\d+)(?=[与和及、])", tgt_clean)
    for idx, match in enumerate(all_source_matches):
        number = _tight_s_suffix(src_clean, match)
        if (number in title_numbers
                and re.match(r"\s+(?:and|&)\s+[A-Z]", src_clean[match.end():])):
            title_numbers.remove(number)
            exempt_decades.add(idx)
    source_quantities = [
        match for idx, match in enumerate(all_source_matches)
        if idx not in exempt_decades
    ]
    # #870: a currency-bearing amount such as "$8m" already uses "m" as a
    # magnitude, so its span must not also enter the independent unit check.
    # Overlap alone is filtered; a bare measurement ("5 m") is not an amount
    # and keeps reporting unit drift.
    amount_spans = [(item["start"], item["end"])
                    for item in _collect_amounts(src_clean)]
    source_quantities = [
        match for match in source_quantities
        if not any(start < match.end() and match.start() < end
                   for start, end in amount_spans)
    ]
    if not source_quantities:
        return findings
    target_quantities = {
        (_c._numerals.fold_digits(number, target_lang), _UNIT_CANONICAL[unit.casefold()])
        for number, unit in _TARGET_UNIT_TOKEN_RE.findall(tgt_clean)
    }
    target_numbers = {number for number, _unit in target_quantities}
    target_numbers.update(_c._numerals.fold_digits(number, target_lang)
                          for number in _NUMBER_TOKEN_RE.findall(tgt_clean))
    for match in source_quantities:
        number, unit = match.group(1), match.group(2)
        canonical = _UNIT_CANONICAL[unit.casefold()]
        folded = _c._numerals.fold_digits(number, target_lang)
        number_present = folded in target_numbers
        unit_present = (folded, canonical) in target_quantities
        if unit_present:
            continue
        problems = []
        if not number_present:
            problems.append("数字缺失")
        if not unit_present:
            problems.append("单位缺失或已改写")
        findings.append(_deterministic_finding(
            segment_index, "actionable", "unit_integrity",
            f"译文数量单位「{number} {canonical}」不完整",
            f"原文使用「{number} {canonical}」，译文缺少对应数字或单位（"
            + "、".join(problems) + "）。单位改写会改变量级或含义。",
            "核对数值与单位后补回或改写；无法从原文唯一确定的，请人工确认。",
            source_span=f"{number} {canonical}", target_span="",
            kind="unit", detected_text=f"{number} {canonical}",
            group_token=f"{canonical}", group_type="unit",
            expected_number=number, expected_unit=canonical,
            reason=f"单位「{number} {canonical}」在译文中不完整"))
    return findings


def check_tag_structure(src, tgt, segment_index=0):
    """Report markup tags lost from the target (structure drift, not semantics)."""
    findings = []
    src_tags = _multiset(_TAG_TOKEN_RE.findall(str(src or "")))
    tgt_tags = _multiset(_TAG_TOKEN_RE.findall(str(tgt or "")))
    missing = {tag: count - tgt_tags.get(tag, 0)
               for tag, count in src_tags.items()
               if count > tgt_tags.get(tag, 0)}
    for tag, count in missing.items():
        findings.append(_deterministic_finding(
            segment_index, "actionable", "format_integrity",
            f"译文遗漏标记「{tag}」",
            f"原文中的标记「{tag}」在译文中缺失（{count} 处）。标记丢失会破坏"
            "排版、链接或富文本结构。",
            "补回标记并保持其成对关系；不要为了可读性删除结构标记。",
            source_span=tag, target_span="", kind="tag", detected_text=tag,
            group_token=tag, group_type="tag", occurrence=count,
            reason=f"标记「{tag}」在译文中缺失"))
    return findings


def check_list_marker_structure(src, tgt, segment_index=0, target_lang=""):
    """Report list/number prefixes the translation invented (#889)."""
    added = _list_markers.added_markers(src, tgt, target_lang)
    if not added:
        return []
    shown = "、".join(f"「{marker}」" for marker in added[:4])
    if len(added) > 4:
        shown += f" 等 {len(added)} 个"
    return [_deterministic_finding(
        segment_index, "actionable", "format_integrity",
        "译文新增了原文没有的编号或列表标记",
        f"原文该段没有列表/编号前缀，译文却新增了 {shown}。这是交付文本里凭空多出的结构内容，"
        "可能与原文的著录格式或章节编号冲突。",
        "删除译文中新增的编号/列表标记，保持与原文一致；原文已有编号时按原编号和格式保留。",
        target_span=added[0], kind="added_list_marker",
        detected_text=added[0],
        reason=f"译文新增列表标记 {shown}")]


def _check_german_context(src, tgt, segment_index):
    """Context may justify these choices. Ask the reviewer before changing them."""
    findings = []
    # Flag explicit possessive relationships, not every narrative mention of
    # “die Schwester” after a character has already been introduced.
    if (re.search(r"\b(?:mein|dein|sein|ihr|unser|euer|eur)(?:e[rmns]?)?\s+"
                  r"(?:Bruder|Schwester|Geschwister)\b", src, re.I)
            and not re.search(r"\b(?:älter|jünger|klein|groß)\w*", src, re.I)
            and re.search(r"哥哥|姐姐|弟弟|妹妹|兄妹|姐弟", tgt)):
        findings.append(_deterministic_finding(
            segment_index, "informational", "accuracy",
            "亲属长幼需结合上下文确认", "本句德文未直接说明长幼，中文译文区分了年龄顺序。",
            "核对相邻段落及人物关系。有依据时保留，否则用姓名或中性称谓。",
            kind="kinship_order"))
    if (re.search(r"\bAnmerkungen\b.*\bLiteratur\b", src)
            and "文学" in tgt and len(src) < 80):
        findings.append(_deterministic_finding(
            segment_index, "informational", "accuracy",
            "请核对 Literatur 在标题中的含义", "注释与 Literatur 并列时可能指参考文献。",
            "检查后文是否为书目，若是则用参考文献。", kind="bibliography_heading"))
    return findings


def _quantity_findings(src, tgt, target_lang, segment_index):
    """Number and unit losses that remain once written-out numbers are read."""
    def run(source, target):
        return (check_number_structure(source, target, target_lang, segment_index)
                + check_unit_structure(source, target, target_lang, segment_index))

    src, tgt = _written_numbers.normalize_german_numbers(str(src or ""), str(tgt or ""))
    findings = run(src, tgt)
    if not findings or not _CJK_IDEOGRAPH.search(tgt):
        return findings
    expanded = _expand_counts(src, [])
    wanted = [token.replace(",", "") for token in _NUMBER_TOKEN_RE.findall(expanded)
              if re.fullmatch(r"\d+(?:,\d{3})*(?:\.\d+)?", token)]
    read = _written_numbers.han_to_digits(tgt, wanted)
    if read == tgt:
        return findings
    lost = {(item.get("kind"), item.get("detected_text")) for item in run(src, read)}
    return [item for item in findings
            if (item.get("kind"), item.get("detected_text")) in lost]


def check_token_structure(src, tgt, target_lang, segment_index=0):
    """All #101 deterministic structure checks for one segment."""
    return (_quantity_findings(src, tgt, target_lang, segment_index)
            + check_tag_structure(src, tgt, segment_index)
            + _check_german_context(src, tgt, segment_index)
            + check_list_marker_structure(src, tgt, segment_index, target_lang))
