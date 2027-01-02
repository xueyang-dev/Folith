"""Deterministic pre-review gating for the translation runtime.

Independent review is the largest measured cost centre of the translation
runtime.  It is valuable exactly when it can catch something the deterministic
layer did not, so the runtime spends review tokens on a batch only when the
batch carries a signal that makes independent judgement worth its price.

This module is deliberately one small rule.  It does **not** score, weight,
learn, call a model, or introduce any new subsystem: it reads signals the
pipeline has already computed before review and answers yes/no.

Two policies exist:

``always``
    Every reviewable batch is independently reviewed.  Still selectable, and
    kept by any task whose recorded ``review_mode`` is ``always``.

``risk_selective``
    The default for new tasks.  A batch with no deterministic risk signal is
    recorded as ``skipped_low_risk`` instead of being sent to the reviewer.
    Skipping never
    changes deterministic QA, terminology checks, structural validation,
    persistence, or the findings already produced locally, and it never marks a
    segment reviewed, approved or TM-eligible.

The caller is responsible for recording the skip as explicit provenance; see
``translation_review_readiness`` and ``review_status``.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .batch_alignment import is_pure_number_segment
from .textual import has_textual_content

REVIEW_MODE_ALWAYS = "always"
REVIEW_MODE_RISK_SELECTIVE = "risk_selective"
REVIEW_MODES = (REVIEW_MODE_ALWAYS, REVIEW_MODE_RISK_SELECTIVE)
DEFAULT_REVIEW_MODE = REVIEW_MODE_RISK_SELECTIVE

#: ``review_status`` / event decision for a batch that was not independently
#: reviewed because deterministic gating proved it low risk.
SKIPPED_LOW_RISK = "skipped_low_risk"

#: Findings in these categories report source text still sitting in the target.
#: Only an actionable/blocking one forces review (#883); informational rows
#: (e.g. capitalized proper-noun residue) must not inflate TM review volume.
COMPLETENESS_CATEGORIES = frozenset({
    "translation_completion",
    "source_language_residue",
})

#: Ordered (signal, reason) pairs.  The first signal that fires decides, so the
#: reason recorded in the audit trail is the strongest one present.
RISK_RULES: Tuple[Tuple[str, str], ...] = (
    ("blocking_findings", "blocking deterministic finding in batch"),
    ("actionable_findings", "actionable deterministic finding in batch"),
    ("completeness_findings",
     "deterministic completion or source-language residue finding in batch"),
    ("repair_attempted", "deterministic repair changed this batch"),
    ("protocol_failure", "provider protocol failure during generation"),
    ("malformed_output", "empty, truncated or structurally invalid target"),
    ("entity_conflict", "entity conflict or drift on a batch segment"),
    # #107: a TM hit was downgraded because its recorded neighbours differ.
    # It is pre-filled as a suggestion, so independent review is the reason the
    # batch is no longer "clean deterministic" -- not a reason to skip it.
    ("context_conflict", "translation-memory context conflict in batch"),
    ("source_quality_flag", "source-quality gate flagged a batch segment"),
    ("relation_risk", "direction or participant roles may be reversed"),
    ("semantic_risk", "semantic role, logic, coreference, or cross-segment risk"),
)

#: What the reader sees for a recorded review reason (Chinese source wording).
REVIEW_REASON_LABELS: Dict[str, str] = {
    "blocking deterministic finding in batch": "自动检查发现阻断问题",
    "actionable deterministic finding in batch": "自动检查发现待处理问题",
    "deterministic completion or source-language residue finding in batch": "疑似漏译或残留原文",
    "deterministic repair changed this batch": "译文经过自动修复",
    "provider protocol failure during generation": "翻译时模型返回异常",
    "empty, truncated or structurally invalid target": "译文为空、截断或结构异常",
    "entity conflict or drift on a batch segment": "人名或专名不一致",
    "translation-memory context conflict in batch": "翻译记忆的上下文不同",
    "source-quality gate flagged a batch segment": "原文质量存疑",
    "direction or participant roles may be reversed": "方向或人物关系可能译反",
    "semantic role, logic, coreference, or cross-segment risk": "语义、逻辑或指代有风险",
    "always_mode": "设置为全部送审",
    "unknown": "未记录",
}


def review_reason_label(reason: Any) -> str:
    """Plain wording for a stored reason token; an unrecognised one is not shown raw."""
    return REVIEW_REASON_LABELS.get(str(reason), REVIEW_REASON_LABELS["unknown"])


def resolve_review_mode(
    explicit: Optional[str] = None,
    pipeline_config: Optional[Mapping[str, Any]] = None,
    state: Optional[Mapping[str, Any]] = None,
) -> str:
    """Resolve the review policy, most specific source first.

    ``explicit`` (an API argument) beats ``pipeline_config["review_mode"]``
    which beats ``state["review_mode"]``.  Anything unrecognised falls back to
    the default ``risk_selective``.  A task that already recorded a mode keeps
    it, because the recorded ``state`` value is consulted before the default.
    """
    candidates = [explicit]
    if isinstance(pipeline_config, Mapping):
        candidates.append(pipeline_config.get("review_mode"))
    if isinstance(state, Mapping):
        candidates.append(state.get("review_mode"))
    for value in candidates:
        if value is None:
            continue
        text = str(value).strip().lower()
        if text in REVIEW_MODES:
            return text
    return DEFAULT_REVIEW_MODE


def batch_risk_signals(
    *,
    findings: Sequence[Mapping[str, Any]] = (),
    fixable: Sequence[Mapping[str, Any]] = (),
    repair_attempted: bool = False,
    protocol_failure: bool = False,
    malformed_output: bool = False,
    entity_conflicts: int = 0,
    context_conflicts: int = 0,
    source_quality_flags: int = 0,
    all_from_tm: bool = False,
) -> Dict[str, Any]:
    """Collect the deterministic signals a batch carries before review.

    Every input is already computed by the translation pipeline; nothing here
    inspects text or calls out to another component.
    """
    blocking = sum(1 for f in findings
                   if isinstance(f, Mapping) and f.get("severity") == "blocking")
    actionable = sum(1 for f in findings
                     if isinstance(f, Mapping) and f.get("severity") == "actionable")
    completeness = sum(
        1 for f in findings
        if isinstance(f, Mapping)
        and str(f.get("category") or "") in COMPLETENESS_CATEGORIES
        and str(f.get("severity") or "") in {"actionable", "blocking"})
    return {
        "blocking_findings": blocking,
        "actionable_findings": actionable,
        "completeness_findings": completeness,
        "unresolved_before_repair": len([f for f in fixable if isinstance(f, Mapping)]),
        "repair_attempted": bool(repair_attempted),
        "protocol_failure": bool(protocol_failure),
        "malformed_output": bool(malformed_output),
        "entity_conflict": int(entity_conflicts or 0),
        "context_conflict": int(context_conflicts or 0),
        "source_quality_flag": int(source_quality_flags or 0),
        "all_from_tm": bool(all_from_tm),
    }


def should_run_independent_review(signals: Mapping[str, Any]) -> Tuple[bool, str]:
    """Return ``(run_review, reason)`` for one batch.

    ``reason`` is a stable machine-readable token, so the audit trail explains
    exactly which signal justified the decision.
    """
    for key, reason in RISK_RULES:
        value = signals.get(key)
        if isinstance(value, bool):
            if value:
                return True, reason
            continue
        try:
            if int(value or 0) > 0:
                return True, reason
        except (TypeError, ValueError):
            if value:
                return True, reason
    if signals.get("all_from_tm"):
        return False, "already_reviewed_tm"
    return False, "clean_deterministic"


# These are reasons to request the existing bilingual review, not findings.
# In particular, a fluent translation can reverse a relation without losing
# any tokens. Do not let a heuristic rewrite it or override reviewed memory.
# Keep the pairs narrow: routing every "not ... but" sentence more than doubled
# the review volume of a full book and found errors no better than chance.
_OPPOSING_RELATIONS = (
    (re.compile(r"\b(?:out of|away from|exit from)\b", re.I), re.compile("入口|进入|通往")),
    (re.compile(r"\b(?:into|entrance to)\b", re.I), re.compile("出口|逃离|脱离")),
    (re.compile(r"\b(?:mentor|teacher|instructor)s?\b", re.I), re.compile("门徒|学生|学徒|弟子")),
    (re.compile(r"\b(?:disciple|apprentice|pupil)s?\b", re.I), re.compile("导师|老师|师父")),
)


_HAN_RE = re.compile(r"[一-龥]")
_LEGAL_CONTEXT_RE = re.compile(
    r"\b(?:court|trial|judge|law|legal|lawsuit|crime|criminal|police|verdict|"
    r"plaintiff|defendant|prosecut\w*|appeal|hearing|jury|guilty|statute|"
    r"attorney|lawyer|offen[cs]e|litigation)\b",
    re.I,
)
_OTHER_ENTITY_CUE_RE = re.compile(
    r"\b(?:another|other|second|third|different|distinct|separate|alternative|"
    r"further|additional|extra|rival|else|unlike|contrary)\b",
    re.I,
)
_CONCESSIVE_ZH_RE = re.compile(
    r"不利|逆境|困难|阻力|悬殊|渺茫|微乎其微|不太可能|重重",
)

# General bilingual (EN -> ZH) mismatch signals: fire when a known English
# syntactic construction appears alongside a Chinese target pattern that often
# indicates a role reversal, scope error, broken slot, or ungrounded split.
# They are intentionally book-agnostic and never reference domain keywords.
_BILINGUAL_SEMANTIC_RULES: Tuple[Tuple[str, Any], ...] = (
    (
        "agent_patient_role",
        lambda s, t, _p: bool(
            (
                re.search(r"\bthe\s+[a-z]{4,}(?:ed|en)\s+by\s+(?:the\s+)?[a-z]", s, re.I)
                and re.search(r"在[^，。；]{1,18}[中里]", t)
                and not re.search(
                    r"由[^，。；]{1,16}|被(?!.{1,4}者[的在，。；])[^，。；]{1,16}所|"
                    r"(?<!被)受[^，。；]{1,14}(?:所|的)",
                    t,
                )
            )
            or (
                re.search(
                    r"\b(?:exempt(?:ed|ion)?|excused|relieved|absolved|freed|spared)"
                    r"\s+from\s+(?:our|their|his|her|my|your)\b",
                    s,
                    re.I,
                )
                and re.search(r"(?:被?免除|免于)[^，。；]{0,6}(?:我们|他们|我|你|他|她)的?", t)
            )
            or (
                re.search(
                    r"\b(?:arrangements?|agreed|arranged|contracted|negotiated)"
                    r"\s+with\b[^.;!?]{1,60}\bto\s+"
                    r"(?:give|pay|provide|fund|cover|supply|contribute|reimburse)\b",
                    s,
                    re.I,
                )
                and re.search(
                    r"(?:安排|谈妥|约定|协商|协议)[^，。；]{0,6}[，,]?\s*"
                    r"由(?:我们|我)[^，。；]{0,8}(?:给|支付|提供|出|承担)",
                    t,
                )
            )
        ),
    ),
    (
        "logic_relation",
        lambda s, t, _p: bool(
            (
                re.search(r"\bon\s+the\s+grounds?\s+of\b|\bbecause\s+of\s+being\s+what\b", s, re.I)
                and re.search(r"\b(?:terms?|calls?|labels?|describes?|names?|dubs?)\b", s, re.I)
                and re.search(r"(?:因|由于)被[^，。；]{0,8}(?:称|叫|命名|定义)为", t)
            )
            or (
                re.search(r"(?:\(|[—–-]\s*)\s*if\s+not\b", s, re.I)
                and any(
                    not re.search(r"即便|即使|哪怕|就算|如果算不上", seg)
                    for seg in re.findall(
                        r"（([^）]*(?:不是|而非|而不是|算不上)[^）]*)）"
                        r"|\(([^)]*(?:不是|而非|而不是|算不上)[^)]*)\)"
                        r"|——([^——]*(?:不是|而非|而不是|算不上)[^——]*)",
                        t,
                    )
                    for seg in ("".join(seg),)
                )
            )
            or (
                (
                    re.search(r"\beither\b[^.;!?]{1,60}\bor\b", s, re.I)
                    or re.search(r",\s*[a-z]+\s+or\s+[a-z]+[.;!?]", s, re.I)
                )
                and re.search(r"无论[^，。；]{1,20}(?:还是|或)[^，。；]{0,10}都|既[^，。；]{1,16}又", t)
            )
            or (
                re.search(r"\ball\s+the\s+(?:worse|better)\s+for\b", s, re.I)
                and re.search(r"就(?:更|更加|愈发)(?:糟糕|差|不好|好)|变得更加", t)
            )
        ),
    ),
    (
        "negation_scope",
        lambda s, t, _p: bool(
            (
                re.search(r"\bwithout\s+(?:any\s+)?[a-z]+\s+(?:as\s+to|about|regarding)\b", s, re.I)
                and re.search(r"(?:毫无|并无|没有)", t)
                and re.search(r"具有|拥有|存在", t)
            )
            or (
                re.search(r"\bagainst\s+(?:all|every)\b", s, re.I)
                and not _CONCESSIVE_ZH_RE.search(t)
            )
        ),
    ),
    (
        "missing_core_component",
        lambda _s, t, _p: bool(
            re.search(
                r"(?:(?<!不)是|(?<!因)为|吸引的是|成为的是|提供的是|带来的是|"
                r"得到的?是|需要的?是)\s*[，,、]?\s*(?:而非|而不是)",
                t,
            )
        ),
    ),
    (
        "coreference_attachment",
        lambda s, t, _p: bool(
            re.search(r"另一个|另一位|另一种|另一项|另一处", t)
            and not _OTHER_ENTITY_CUE_RE.search(s)
        ),
    ),
    (
        "polysemy_context",
        # Singular/plural contrast across clauses can signal a change of sense.
        lambda s, t, _p: bool(
            re.search(r"\b([a-z]{4,})s\b[^.!?]{0,100}[,;:][^.!?]{0,100}\b\1\b", s, re.I)
            and re.search(r"([\u4e00-\u9fff]{2})[^。！？]{0,60}[，；：][^。！？]{0,60}\1", t)
        ),
    ),
    (
        "polysemy_context",
        lambda s, t, _p: bool(
            re.search(r"\b[Ii]n\s+(?:the\s+case\s+of|[A-Z][a-z]+['’]s\s+case)\b", s)
            and not _LEGAL_CONTEXT_RE.search(s)
            and re.search(r"(?<![答方档提文图草个])案(?=[中里子件的，。；：、\s]|$)", t)
        ),
    ),
)

# High-risk English syntactic / cross-segment structures that routinely induce
# fluent mistranslations even when surface target keywords look normal.
_STRUCTURAL_SEMANTIC_RULES: Tuple[Tuple[str, Any], ...] = (
    (
        "comparison_direction",
        lambda s, _t, _p: bool(
            re.search(
                r"\bas\s+[a-z-]{3,}\s+as\s+(?:the\s+|a\s+|an\s+|its\s+|their\s+|"
                r"our\s+|his\s+|her\s+)?[a-z-]+(?:\s+[a-z-]+){0,3}\s+"
                r"(?:is|are|was|were|becomes?|seems?|remains?|feels?)\s+[a-z-]{3,}\b",
                s,
                re.I,
            )
            or re.search(
                r"\b(?:worst|best|most|least|highest|lowest|largest|smallest|"
                r"first|last|greater|lesser)\b[^.;!?]{0,25}\brather\s+than\b",
                s,
                re.I,
            )
        ),
    ),
    (
        "negation_scope",
        lambda s, _t, _p: bool(
            re.search(r"\bfar\s+from\s+(?:being\s+)?[a-z]{3,}ing\b", s, re.I)
        ),
    ),
    (
        "coreference_attachment",
        lambda s, _t, _p: bool(
            re.search(
                r",\s*(?:[a-z]+\s+){0,2}(?:described|known|regarded|registered|"
                r"labelled|labeled|referred\s+to|characterized|defined|cited|"
                r"remembered|hailed|dismissed)\s+(?:[a-z]+\s+)?(?:as|under|by)\b",
                s,
                re.I,
            )
            or re.search(
                r"\b(?:the|a|an|this|that|its|their|our|his|her)\s+[a-z-]{3,},"
                r"\s+[a-z-]{3,}\s+(?:or|and)\s+[a-z-]{3,},\s+(?:of|to|in|for|from|on|by)\b",
                s,
                re.I,
            )
            or re.search(r"\(\s*[a-z]{3,}ing\s+(?:them|it|these|those|him|her)\b", s, re.I)
            or re.search(r"\b(?:in|on|at|to|from|through|by|with|into)\s+which\b", s, re.I)
        ),
    ),
    (
        "cross_segment_dependency",
        lambda s, t, prev_source: bool(
            (
                len(s) >= 40
                and re.search(
                    r"\b(?:from|with|for|of|to|in|on|by|at|into|onto|without|"
                    r"through|between|against|the|a|an|and|or|but|that|which|whose)\s*$",
                    s.strip(),
                    re.I,
                )
            )
            or (
                len(t) >= 20
                and re.search(r"(?:而不|以便|以及|或与|与|同|于|将|把|被)$", t.strip())
            )
            or (
                len(s.lstrip()) >= 20
                and s.lstrip()[0].islower()
                and bool(prev_source)
                and prev_source.rstrip()[-1:] not in ".!?:;\"'”’)]"
            )
        ),
    ),
)


def semantic_risk_reasons(
    pair: Mapping[str, Any],
    *,
    previous_source: str = "",
) -> List[str]:
    """Return stable semantic risk category tokens for one translated pair.

    These are routing reasons to run independent bilingual review, never QA
    findings or automatic rewrites.  Reviewed TM entries keep their existing
    bypass, and non-Chinese targets skip the bilingual EN -> ZH checks.
    """
    if pair.get("from_tm"):
        return []
    source = str(pair.get("source") or "")
    target = str(pair.get("target") or "")
    if not source or not _HAN_RE.search(target):
        return []
    prev_source = str(previous_source or "")
    reasons: List[str] = []
    for code, predicate in (*_BILINGUAL_SEMANTIC_RULES, *_STRUCTURAL_SEMANTIC_RULES):
        if code not in reasons and predicate(source, target, prev_source):
            reasons.append(code)
    return reasons


def _relation_risk(pair: Mapping[str, Any]) -> bool:
    if pair.get("from_tm"):
        return False
    source = str(pair.get("source") or "")
    target = str(pair.get("target") or "")
    if not source or not _HAN_RE.search(target):
        return False
    return any(dst.search(target) and src.search(source)
               for src, dst in _OPPOSING_RELATIONS)


def batch_signals_from_context(
    *,
    findings: Sequence[Mapping[str, Any]] = (),
    fixable: Sequence[Mapping[str, Any]] = (),
    repair_attempted: bool = False,
    batch_pairs: Sequence[Mapping[str, Any]] = (),
    blocked_local_indexes: Sequence[int] = (),
    protocol_failure: bool = False,
    findings_all: Sequence[Mapping[str, Any]] = (),
    segment_ids: Sequence[int] = (),
    previous_source: str = "",
) -> Dict[str, Any]:
    """Derive the signal dict from the pipeline's own batch context."""
    ids = {int(value) for value in segment_ids}
    conflicts = 0
    for finding in findings_all:
        if not isinstance(finding, Mapping):
            continue
        if finding.get("type") != "entity_conflict":
            continue
        segment_id = finding.get("segment_id", finding.get("segment_index"))
        if isinstance(segment_id, int) and not isinstance(segment_id, bool) \
                and segment_id in ids:
            conflicts += 1
    pairs = [p for p in batch_pairs if isinstance(p, Mapping)]
    # Segments at blocked_local_indexes were intentionally skipped by the quality
    # gate (e.g. page numbers, unscannable fragments).  They carry no translation
    # output, so an empty target at those positions is expected and must not be
    # treated as a model failure.  Only a genuinely empty translation from a
    # non-blocked position triggers malformed_output.
    blocked = {int(i) for i in (blocked_local_indexes or ())}

    def _intentionally_skipped(idx: int, pair: Mapping[str, Any]) -> bool:
        # Quality-gated pairs (``source_review_required``), pure numbers and
        # non-textual auto-filled pairs carry no model translation to check.
        if idx in blocked:
            return True
        if str(pair.get("review_status") or "") == "source_review_required":
            return True
        source = pair.get("source")
        if not isinstance(source, str) or not source:
            return False
        return not has_textual_content(source) or is_pure_number_segment(source)

    malformed = False
    for idx, pair in enumerate(pairs):
        if _intentionally_skipped(idx, pair):
            continue
        target = str(pair.get("target") or "")
        if not target.strip():
            malformed = True
            break
    all_from_tm = bool(pairs) and all(bool(p.get("from_tm")) for p in pairs)
    context_conflicts = sum(1 for p in pairs if p.get("tm_context_conflict"))
    signals = batch_risk_signals(
        findings=findings,
        fixable=fixable,
        repair_attempted=repair_attempted,
        protocol_failure=protocol_failure,
        malformed_output=malformed,
        entity_conflicts=conflicts,
        context_conflicts=context_conflicts,
        # Blocked segments were already handled by the quality gate and carry no
        # translation output; reviewing them would find nothing.  Do not count
        # them as source_quality_flags so a batch that contains only
        # quality-gated fragments (page numbers, etc.) is not sent to review on
        # that basis alone.
        source_quality_flags=0,
        all_from_tm=all_from_tm,
    )
    signals["relation_risk"] = any(
        _relation_risk(pair) for idx, pair in enumerate(pairs)
        if not _intentionally_skipped(idx, pair))
    risk_reasons: List[str] = []
    for idx, pair in enumerate(pairs):
        if _intentionally_skipped(idx, pair):
            continue
        prev = str(pairs[idx - 1].get("source") or "") if idx > 0 else previous_source
        for reason in semantic_risk_reasons(pair, previous_source=prev):
            if reason not in risk_reasons:
                risk_reasons.append(reason)
    signals["semantic_risk"] = bool(risk_reasons)
    signals["semantic_risk_reasons"] = risk_reasons
    return signals


def describe_signals(signals: Mapping[str, Any]) -> List[str]:
    """Human-readable list of the signals that fired (for logs and reports)."""
    fired = []
    for key, reason in RISK_RULES:
        value = signals.get(key)
        if isinstance(value, bool):
            if value:
                fired.append(reason)
        else:
            try:
                if int(value or 0) > 0:
                    fired.append(reason)
            except (TypeError, ValueError):
                if value:
                    fired.append(reason)
    if signals.get("all_from_tm"):
        fired.append("already_reviewed_tm")
    return fired
