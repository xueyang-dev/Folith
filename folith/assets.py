"""标准资产导出：TBX / TMX / JSONL / delivery_manifest.json。

- TBX：source term、preferred target、forbidden、status、domain、scope、
  note、evidence type（合法 XML + 结构校验）；
- TMX：仅导出“最终译文”或“审校通过且无 blocking/actionable”的段落；
- JSONL：每行一个双语 segment（segment_id/source/target/reviewed/from_tm/
  glossary_entry_ids/findings/delivery_status）；
- delivery_manifest.json：任务级统计与交付信息；
- 所有导出都带条目数量与基本结构校验函数。
"""
from __future__ import annotations

import hashlib
import json
# The standard module is used only to construct XML; parsing uses defusedxml.
import xml.etree.ElementTree as ET  # nosec B405
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from defusedxml.ElementTree import fromstring as safe_xml_fromstring

from . import delivery as _delivery
from . import model_roles
from .page_scope import page_scope_for_state
from . import review_queues
from . import models
from . import translation_target
from .textual import language_tag

XML_DECL = '<?xml version="1.0" encoding="UTF-8"?>\n'


# ---------------- 公共工具 ----------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _source_hash(state: Dict[str, Any]) -> str:
    """源文件哈希：优先 source.bin，其次冻结术语表的 source_hash，最后空串。"""
    src = state.get("_source_bin")
    if isinstance(src, bytes) and src:
        return hashlib.sha256(src).hexdigest()
    fg = state.get("glossary_frozen") or {}
    return str(fg.get("source_hash") or "")


def segment_id(job_id: str, index: int) -> str:
    return f"seg-{job_id}-{index:04d}"


# ---------------- TBX ----------------

def build_tbx(glossary: List[models.GlossaryEntry],
              src_lang: str = "en",
              tgt_lang: str = "zh-CN") -> bytes:
    """术语表 -> TBX 2.0 风格 XML。"""
    entries = models.normalize_glossary(glossary)
    root = ET.Element("martif", {"type": "TBX", "xml:lang": src_lang})
    header = ET.SubElement(root, "martifHeader")
    filedesc = ET.SubElement(header, "fileDesc")
    srcd = ET.SubElement(filedesc, "sourceDesc")
    ET.SubElement(srcd, "p").text = "Folith glossary export"
    enc = ET.SubElement(header, "encodingDesc")
    ET.SubElement(enc, "p", {"type": "XCSURI"}).text = "Folith default XCS"
    text = ET.SubElement(root, "text")
    body = ET.SubElement(text, "body")

    for e in entries:
        term_entry = ET.SubElement(body, "termEntry", {"id": e["id"]})
        # 源术语
        langset_src = ET.SubElement(term_entry, "langSet", {"xml:lang": src_lang})
        tig_src = ET.SubElement(langset_src, "tig")
        ET.SubElement(tig_src, "term").text = e["source"]
        for alias in e.get("source_aliases") or []:
            if alias and alias != e["source"]:
                tig_alias = ET.SubElement(langset_src, "tig")
                ET.SubElement(tig_alias, "term").text = str(alias)
        # 目标术语（首选 + 禁止）
        langset_tgt = ET.SubElement(term_entry, "langSet", {"xml:lang": tgt_lang})
        if e["behavior"] == "preserve":
            tig_tgt = ET.SubElement(langset_tgt, "tig")
            ET.SubElement(tig_tgt, "term").text = e["source"]
            ET.SubElement(tig_tgt, "termNote", {"type": "folith:behavior"}).text = "preserve"
            ET.SubElement(tig_tgt, "termNote", {"type": "termStatus"}).text = e["status"]
        else:
            tig_tgt = ET.SubElement(langset_tgt, "tig")
            ET.SubElement(tig_tgt, "term").text = e["preferred"] or e["target"]
            ET.SubElement(tig_tgt, "termNote", {"type": "termStatus"}).text = e["status"]
            for fb in e["forbidden"]:
                ntig = ET.SubElement(langset_tgt, "ntig")
                grp = ET.SubElement(ntig, "termGrp")
                ET.SubElement(grp, "term").text = fb
                ET.SubElement(grp, "termNote", {"type": "termStatus"}).text = "prohibited"
        # 元数据
        descrip_grp = ET.SubElement(term_entry, "descripGrp")
        if e.get("domain"):
            ET.SubElement(descrip_grp, "descrip", {"type": "subjectField"}).text = e["domain"]
        if e.get("scope"):
            ET.SubElement(descrip_grp, "descrip", {"type": "folith:scope"}).text = e["scope"]
        if e.get("note"):
            ET.SubElement(descrip_grp, "descrip", {"type": "definition"}).text = e["note"]
        ev = (e.get("evidence") or [{}])[0]
        if ev.get("evidence_type"):
            ET.SubElement(descrip_grp, "descrip",
                          {"type": "folith:evidence_type"}).text = ev["evidence_type"]
    return (XML_DECL + ET.tostring(root, encoding="unicode")).encode("utf-8")


def validate_tbx(xml_bytes: bytes,
                 expected_entries: Optional[int] = None) -> List[str]:
    """TBX 结构校验：可解析、根元素正确、termEntry 数量匹配。"""
    problems = []
    try:
        root = safe_xml_fromstring(xml_bytes.decode("utf-8"))
    except Exception as e:
        return [f"TBX 不是合法 XML：{e}"]
    if root.tag != "martif":
        return [f"TBX 根元素应为 martif，实际 {root.tag}"]
    entries = root.findall(".//termEntry")
    if expected_entries is not None and len(entries) != expected_entries:
        problems.append(f"termEntry 数量 {len(entries)} != 期望 {expected_entries}")
    for te in entries:
        langs = te.findall("langSet")
        if len(langs) < 2:
            problems.append(f"termEntry {te.get('id')} 缺少语言集")
        if not te.findall(".//term"):
            problems.append(f"termEntry {te.get('id')} 缺少 term")
    return problems


# ---------------- TMX ----------------

def tmx_eligible(state: Dict[str, Any], index: int, pair: Dict[str, Any]) -> bool:
    """TMX 入库资格：审校通过，且该段无未解决的 blocking/actionable。

    accepted_for_delivery != trusted TM：
    通过人工“接受风险 / 标记已修复”解决的 finding 不代表译文经审校验证，
    该类段落不得进入 TMX final memory。stale 段同样排除。
    """
    if not pair.get("reviewed") or pair.get("stale_due_to_glossary"):
        return False
    if not translation_target.validate_translation_target(
            pair.get("source"), pair.get("target"),
            segment_index=index)["ok"]:
        return False
    for f in state.get("findings") or []:
        if f.get("segment_index") == index \
                and f.get("severity") in ("blocking", "actionable"):
            if f.get("resolved"):
                res = f.get("resolution") or {}
                if res.get("action") in ("accepted_risk", "human_fixed"):
                    return False
                continue
            return False
    return True


def build_tmx(state: Dict[str, Any],
              src_lang: str = "en",
              tgt_lang: str = "zh-CN",
              job_id: str = "") -> bytes:
    """双语对照 -> TMX 1.4 风格 XML（仅合格段落）。"""
    root = ET.Element("tmx", {"version": "1.4"})
    header = ET.SubElement(root, "header", {
        "creationtool": "Folith",
        "segtype": "paragraph",
        "adminlang": "en",
        "srclang": src_lang,
        "datatype": "plaintext",
        "creationdate": _now_iso(),
    })
    ET.SubElement(header, "note").text = f"job_id={job_id}"
    body = ET.SubElement(root, "body")
    for i, pair in enumerate(state.get("pairs") or []):
        if not tmx_eligible(state, i, pair):
            continue
        tu = ET.SubElement(body, "tu", {"segid": segment_id(job_id, i)})
        ET.SubElement(tu, "prop", {"type": "folith:segment_id"}).text = str(i)
        ET.SubElement(tu, "prop", {"type": "folith:job_id"}).text = job_id
        ET.SubElement(tu, "prop", {"type": "folith:from_tm"}).text = str(
            bool(pair.get("from_tm"))).lower()
        tuv_src = ET.SubElement(tu, "tuv", {"xml:lang": src_lang})
        ET.SubElement(tuv_src, "seg").text = pair["source"]
        tuv_tgt = ET.SubElement(tu, "tuv", {"xml:lang": tgt_lang})
        ET.SubElement(tuv_tgt, "seg").text = pair["target"]
    return (XML_DECL + ET.tostring(root, encoding="unicode")).encode("utf-8")


def validate_tmx(xml_bytes: bytes, expected_tus: Optional[int] = None) -> List[str]:
    problems = []
    try:
        root = safe_xml_fromstring(xml_bytes.decode("utf-8"))
    except Exception as e:
        return [f"TMX 不是合法 XML：{e}"]
    if root.tag != "tmx":
        return [f"TMX 根元素应为 tmx，实际 {root.tag}"]
    header = root.find("header")
    if header is None or not header.get("srclang"):
        problems.append("TMX 缺少 header/srclang")
    tus = root.findall(".//tu")
    if expected_tus is not None and len(tus) != expected_tus:
        problems.append(f"tu 数量 {len(tus)} != 期望 {expected_tus}")
    for tu in tus:
        if len(tu.findall("tuv")) != 2:
            problems.append(f"tu {tu.get('segid')} 缺少双语 tuv")
        if not tu.findall(".//seg"):
            problems.append(f"tu {tu.get('segid')} 缺少 seg")
    return problems


# ---------------- JSONL ----------------

def build_jsonl(state: Dict[str, Any], job_id: str = "",
                delivery_status: Optional[str] = None) -> str:
    """每行一个双语 segment 的 JSONL。"""
    validation = translation_target.validate_translation_pairs(
        state.get("pairs") or [], allow_empty=True)
    if validation["blocking"]:
        raise ValueError("JSONL 导出被 Translation Target Invariant 阻止")
    status = delivery_status or state.get("delivery_status") or "draft"
    findings_by_seg: Dict[int, List[Dict[str, Any]]] = {}
    for f in state.get("findings") or []:
        idx = f.get("segment_index")
        if isinstance(idx, int):
            findings_by_seg.setdefault(idx, []).append(f)
    lines = []
    for i, pair in enumerate(state.get("pairs") or []):
        record = {
            "segment_id": segment_id(job_id, i),
            "source": pair.get("source", ""),
            "target": pair.get("target", ""),
            "reviewed": bool(pair.get("reviewed")),
            "from_tm": bool(pair.get("from_tm")),
            "glossary_entry_ids": list(pair.get("glossary_entry_ids") or []),
            "findings": findings_by_seg.get(i, []),
            "delivery_status": status,
        }
        lines.append(json.dumps(record, ensure_ascii=False))
    return "\n".join(lines) + ("\n" if lines else "")


def validate_jsonl(text: str, expected_lines: Optional[int] = None) -> List[str]:
    problems = []
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if expected_lines is not None and len(lines) != expected_lines:
        problems.append(f"JSONL 行数 {len(lines)} != 期望 {expected_lines}")
    for ln in lines:
        try:
            obj = json.loads(ln)
        except Exception as e:
            problems.append(f"JSONL 非法 JSON：{e}")
            continue
        for key in ("segment_id", "source", "target", "reviewed", "from_tm",
                    "glossary_entry_ids", "findings", "delivery_status"):
            if key not in obj:
                problems.append(f"JSONL 行缺少字段 {key}")
    return problems


# ---------------- delivery_manifest.json ----------------

def _original_layout_manifest(summary, skipped_assets) -> Optional[Dict[str, Any]]:
    """Delivery-facing status of the original-layout PDF (#884).

    ``original_layout`` is ``None`` when the format was not requested.  A
    skipped render reports ``status=skipped``; a successful render carries the
    renderer's placed/unresolved counts so the manifest states how complete the
    in-place translation really is.
    """
    if isinstance(summary, dict):
        return {
            "status": str(summary.get("status") or ""),
            "deliverable": bool(summary.get("deliverable")),
            "placed": int(summary.get("placed") or 0),
            "slots": int(summary.get("slots") or 0),
            "unresolved_items": int(summary.get("unresolved_items") or 0),
            "unfinished": int(summary.get("unfinished") or 0),
            "reason": str(summary.get("reason") or ""),
        }
    reason = (skipped_assets or {}).get("original_layout.pdf")
    if not reason:
        return None
    return {
        "status": "skipped", "deliverable": False, "placed": 0, "slots": 0,
        "unresolved_items": 0, "unfinished": 0, "reason": str(reason),
    }


def _known_omissions(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Readable source content the import scope already reported as left out.

    The extraction report is the authority.  Repeating the same categories and
    counts here means a downstream consumer of the delivery bundle can see that
    the translation is not a lossless copy without opening the job state.
    """
    report = state.get("extraction_report")
    if not isinstance(report, dict):
        return []
    return [
        {
            "kind": str(item.get("kind") or ""),
            "label": str(item.get("label") or ""),
            "count": int(item.get("count") or 0),
            "detail": str(item.get("detail") or ""),
            "sample": str(item.get("sample") or ""),
            "pages": [page for page in item.get("pages") or []
                      if isinstance(page, int)],
        }
        for item in report.get("unsupported") or []
        if isinstance(item, dict) and item.get("count")
    ]


def build_delivery_manifest(
    state: Dict[str, Any],
    job_id: str,
    target_lang: str = "",
    provider: str = "",
    model: str = "",
    generated_assets: Optional[List[str]] = None,
    source_filename: str = "",
    translator_config: Optional[Dict[str, Any]] = None,
    reviewer_config: Optional[Dict[str, Any]] = None,
    skipped_assets: Optional[Dict[str, str]] = None,
    renderer_notes: Optional[List[str]] = None,
    original_layout: Optional[Dict[str, Any]] = None,
    bundle: Optional[Dict[str, bytes]] = None,
    source_bin: Optional[bytes] = None,
) -> Dict[str, Any]:
    """生成交付清单（统计与任务状态一致）。"""
    from .translation_evidence import translation_review_readiness
    from . import verbatim_blocks as _verbatim
    from .terminology import terminology_consistency_summary

    counts = _delivery.unresolved_counts(state)
    term_consistency = terminology_consistency_summary(
        state.get("pairs") or [],
        state.get("glossary") or (state.get("glossary_frozen") or {}).get("entries") or [],
        sections=(state.get("document_profile") or {}).get("sections") or None,
        concept_decisions=state.get("concept_decisions"))
    readiness = translation_review_readiness(state)
    review_routes = review_queues.summary(state, readiness, job_id=job_id)
    delivery_review = _delivery.delivery_review_required(state)
    delivery_status = state.get("delivery_status") or "draft"
    if delivery_review["required"] and delivery_status in ("approved", "final"):
        # #798: a stale "final" must not reach the manifest while the current
        # validation still asks for review.
        delivery_status = "review_required"
    fg = state.get("glossary_frozen") or {}
    unresolved = _delivery.unresolved_findings(state)
    translator = model_roles.public_role_config(
        translator_config or {
            "provider": provider, "model": model,
        })
    reviewer = model_roles.public_role_config(
        reviewer_config or state.get("reviewer_config") or {
            "provider": provider, "model": model,
        })
    manifest = {
        "source_filename": source_filename or state.get("filename", ""),
        "source_hash": _source_hash(state),
        # Completeness is part of the delivery contract: known readable
        # omissions and the import status travel with the manifest (#874).
        "extraction_status": (
            (state.get("extraction_report") or {}).get("status")
            if isinstance(state.get("extraction_report"), dict) else None),
        "known_omissions": _known_omissions(state),
        "job_id": job_id,
        "target_language": target_lang,
        "model": model,
        "provider": provider,
        "translator": translator,
        "reviewer": reviewer,
        "translation_target_validation": state.get("delivery_validation") or {
            "status": "not_run",
            "blocking": False,
        },
        "document_profile": state.get("document_profile"),
        "frozen_glossary": {
            "version": fg.get("version"),
            "glossary_hash": fg.get("glossary_hash"),
            "entry_count": len(fg.get("entries") or []),
        } if fg else None,
        "segment_count": len(state.get("pairs") or []),
        "tm_reused_count": state.get("tm_used_count", 0),
        "blocking": counts["blocking"],
        "actionable": counts["actionable"],
        "informational": counts["informational"],
        "review_coverage": {
            "status": readiness.get("coverage_status"),
            "complete": bool(readiness.get("coverage_complete")),
            "ready": bool(readiness.get("ready")),
            "expected": len(readiness.get("expected_segment_ids") or []),
            "reviewed": int(readiness.get("reviewed_count") or 0),
            "skipped": int(readiness.get("skipped_count") or 0),
            "skipped_reasons": dict(readiness.get("skipped_reason_counts") or {}),
        },
        "review_queues": dict(review_routes["counts"]),
        "unresolved_findings": [
            {
                "finding_id": _delivery.finding_id(f),
                "segment_index": f.get("segment_index"),
                "segment_id": segment_id(
                    job_id, f.get("segment_index"))
                if isinstance(f.get("segment_index"), int) else None,
                "severity": f.get("severity"),
                "reason": f.get("reason"),
            }
            for f in unresolved
        ],
        "terminology_consistency": {
            "inconsistent_segments": term_consistency["inconsistent_segments"],
            "inconsistent_terms": term_consistency["inconsistent_terms"],
        },
        "delivery_status": delivery_status,
        # #798: counts + reasons live in the manifest too, not only in the UI,
        # so a downstream reviewer can tell why the delivery is not final.
        "delivery_review": {
            "required": bool(delivery_review["required"]),
            "status": delivery_review.get("status") or "",
            "reasons": list(delivery_review.get("reasons") or []),
            "entity_conflict_count": int(delivery_review.get("entity_conflict_count") or 0),
            "entity_conflicts": list(delivery_review.get("entity_conflicts") or [])[:20],
        },
        "generated_assets": list(generated_assets or []),
        # #875: code blocks and literary <pre> text are not translation units,
        # but they are part of the delivery.  Name them here (with their
        # source text) so a reviewer can check what was carried verbatim.
        "verbatim_blocks": (_verbatim.summary(
                                state,
                                generated_assets=generated_assets,
                                skipped_assets=skipped_assets)
                            if _verbatim.blocks(state) else None),
        # A requested artifact that cannot exist for this source must say so
        # here rather than quietly disappearing from the bundle.
        "skipped_assets": dict(skipped_assets or {}),
        # A generated artifact whose quality the user should know about (e.g.
        # the original-layout PDF ran out of glyphs for the target script)
        # surfaces here in plain language, not only deep in its own report.
        "renderer_notes": [
            dict(note) if isinstance(note, dict) else str(note)
            for note in (renderer_notes or [])
        ],
        "created_at": _now_iso(),
    }
    original = _original_layout_manifest(original_layout, skipped_assets)
    if original is not None:
        manifest["original_layout"] = original
    if bundle is not None and source_bin:
        try:
            verification = _verbatim.verify_delivery_blocks(
                source_filename or state.get("filename", ""),
                source_bin,
                bundle,
                state=state,
                skipped_assets=skipped_assets,
            )
        except Exception as exc:  # noqa: BLE001 - verification must never block delivery packaging
            verification = {
                "ok": False,
                "status": "check_failed",
                "error": f"未能检查交付块完整性：{exc}"[:300],
                "checked_assets": [],
                "expected_verbatim_count": 0,
                "expected_quote_count": 0,
                "omission_count": 0,
                "omissions": [],
                "omitted_in_formats": [],
            }
        if verification.get("status") != "not_applicable":
            manifest["block_verification"] = verification
    scope = page_scope_for_state(state)
    if scope:
        manifest["page_range"] = scope["page_range"]
        manifest["source_total_pages"] = scope["source_total_pages"]
        manifest["omitted_page_ranges"] = list(scope["omitted_page_ranges"])
        manifest["partial_page_range"] = bool(scope.get("partial"))
        manifest["page_scope"] = dict(scope)
        if scope.get("partial"):
            if manifest.get("extraction_status") in (None, "", "complete"):
                manifest["extraction_status"] = "partial"
            manifest["known_omissions"] = list(manifest.get("known_omissions") or []) + [{
                "kind": "page_range",
                "label": "页码范围外的页面",
                "count": int(scope.get("omitted_page_count") or 0),
                "detail": str(scope.get("note") or ""),
                "sample": "",
                "pages": list(scope.get("omitted_pages") or []),
                "ranges": list(scope.get("omitted_page_ranges") or []),
            }]
    return manifest


def validate_manifest(manifest: Dict[str, Any], state: Dict[str, Any]) -> List[str]:
    """manifest 与任务状态一致性校验。"""
    problems = []
    counts = _delivery.unresolved_counts(state)
    if manifest.get("segment_count") != len(state.get("pairs") or []):
        problems.append("segment_count 与任务 pairs 数量不一致")
    if manifest.get("tm_reused_count") != state.get("tm_used_count", 0):
        problems.append("tm_reused_count 与任务状态不一致")
    if manifest.get("blocking") != counts["blocking"]:
        problems.append("blocking 统计与任务状态不一致")
    if manifest.get("actionable") != counts["actionable"]:
        problems.append("actionable 统计与任务状态不一致")
    if manifest.get("informational") != counts["informational"]:
        problems.append("informational 统计与任务状态不一致")
    coverage = manifest.get("review_coverage")
    if isinstance(coverage, dict):
        from .translation_evidence import translation_review_readiness

        readiness = translation_review_readiness(state)
        if coverage.get("reviewed") != int(readiness.get("reviewed_count") or 0):
            problems.append("review_coverage.reviewed 与任务状态不一致")
        if coverage.get("skipped") != int(readiness.get("skipped_count") or 0):
            problems.append("review_coverage.skipped 与任务状态不一致")
        if coverage.get("expected") != len(
                readiness.get("expected_segment_ids") or []):
            problems.append("review_coverage.expected 与任务状态不一致")
        if coverage.get("status") != readiness.get("coverage_status"):
            problems.append("review_coverage.status 与任务状态不一致")
        if coverage.get("complete") != bool(readiness.get("coverage_complete")):
            problems.append("review_coverage.complete 与任务状态不一致")
        if coverage.get("ready") != bool(readiness.get("ready")):
            problems.append("review_coverage.ready 与任务状态不一致")
        if coverage.get("skipped_reasons") != dict(
                readiness.get("skipped_reason_counts") or {}):
            problems.append("review_coverage.skipped_reasons 与任务状态不一致")
    if manifest.get("delivery_status") not in _delivery.DELIVERY_STATUSES:
        problems.append(f"非法 delivery_status：{manifest.get('delivery_status')}")
    unresolved = _delivery.unresolved_findings(state)
    if len(manifest.get("unresolved_findings") or []) != len(unresolved):
        problems.append("unresolved_findings 数量与任务状态不一致")
    fg = state.get("glossary_frozen") or {}
    if fg and manifest.get("frozen_glossary", {}).get("glossary_hash") != \
            fg.get("glossary_hash"):
        problems.append("frozen_glossary hash 与任务状态不一致")
    return problems


def asset_languages(state: Dict[str, Any], target_lang: str = "") -> tuple[str, str]:
    """Use declared task languages; unknown languages remain explicitly unknown."""
    return (language_tag(state.get("source_lang") or ""),
            language_tag(state.get("target_lang") or target_lang or ""))


def export_all(state: Dict[str, Any], job_id: str, target_lang: str = "",
               provider: str = "", model: str = "",
               source_filename: str = "",
               source_bin: Optional[bytes] = None) -> Dict[str, bytes]:
    """一键导出全部标准资产。返回 {文件名: 内容}。"""
    if source_bin is not None:
        state = dict(state)
        state["_source_bin"] = source_bin
    tbx = build_tbx(state.get("glossary") or [], *asset_languages(state, target_lang))
    tmx = build_tmx(state, *asset_languages(state, target_lang), job_id=job_id)
    jsonl = build_jsonl(state, job_id=job_id).encode("utf-8")
    manifest = build_delivery_manifest(
        state, job_id, target_lang, provider, model,
        generated_assets=["terms.tbx", "memory.tmx", "bilingual.jsonl",
                          "delivery_manifest.json"],
        source_filename=source_filename,
        translator_config=state.get("translator_config"),
        reviewer_config=state.get("reviewer_config"))
    return {
        "terms.tbx": tbx,
        "memory.tmx": tmx,
        "bilingual.jsonl": jsonl,
        "delivery_manifest.json": (
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    }
