"""Concordance bilingual corpus search engine (#149).

CAT-standard bilingual concordance search:

- searches a keyword in the source or the target direction across the project TM
  and the task pairs (same project, same target language);
- returns a result model with both snippets, highlight spans, provenance
  (TMX import / reviewed TM / task + segment), review state, timestamp and a
  relevance score;
- sorts by relevance or by time;
- pure local: no model, LLM or network call anywhere on the search path;
- bounded on 50,000+ entries (see ``tests/concordance_test.py`` for the numbers).

The engine is deliberately separate from the Qt panel: the *same* call serves the
CLI/tests and the workbench panel, so a UI change can never change the hit set.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from folith.textual import normalize_language
from folith.translation_memory import tm_record_language, tm_unscope_key


@dataclass
class ConcordanceItem:
    """One bilingual concordance match record."""
    source: str
    target: str
    source_highlights: List[Tuple[int, int]] = field(default_factory=list)
    target_highlights: List[Tuple[int, int]] = field(default_factory=list)
    origin: str = ""
    origin_type: str = ""  # "tm_import" | "tm_reviewed" | "task_pair"
    reviewed: bool = False
    review_status: str = "unreviewed"
    updated_at: str = ""
    job_id: str = ""
    segment_index: int = -1
    task_name: str = ""
    direction: str = "source"
    score: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "source_highlights": list(self.source_highlights),
            "target_highlights": list(self.target_highlights),
            "origin": self.origin,
            "origin_type": self.origin_type,
            "reviewed": self.reviewed,
            "review_status": self.review_status,
            "updated_at": self.updated_at,
            "job_id": self.job_id,
            "segment_index": self.segment_index,
            "task_name": self.task_name,
            "direction": self.direction,
            "score": round(self.score, 4),
        }


def find_match_spans(text: str, query: str, *, case_sensitive: bool = False) -> List[Tuple[int, int]]:
    """Return non-overlapping (start, end) index spans of query in text."""
    if not text or not query:
        return []
    flags = 0 if case_sensitive else re.IGNORECASE
    escaped = re.escape(query)
    try:
        return [(m.start(), m.end()) for m in re.finditer(escaped, text, flags=flags)]
    except re.error:
        return []


def calculate_relevance(
    text: str,
    query: str,
    spans: Sequence[Tuple[int, int]],
    *,
    reviewed: bool = False,
    is_tm: bool = False,
    case_sensitive: bool = False,
) -> float:
    """Calculate relevance score for ranking."""
    if not spans:
        return 0.0
    text_clean = text.strip()
    query_clean = query.strip()
    if not case_sensitive:
        text_cmp = text_clean.casefold()
        query_cmp = query_clean.casefold()
    else:
        text_cmp = text_clean
        query_cmp = query_clean

    # Exact full match
    if text_cmp == query_cmp:
        score = 100.0
    # Starts with (prefix match)
    elif text_cmp.startswith(query_cmp):
        score = 80.0 + (len(query_cmp) / max(len(text_cmp), 1)) * 10.0
    # Whole-word / token boundary match
    elif any(
        (start == 0 or not text[start - 1].isalnum()) and
        (end == len(text) or not text[end].isalnum())
        for start, end in spans
    ):
        score = 70.0 + (len(query_clean) / max(len(text_clean), 1)) * 15.0
    else:
        # Substring match
        score = 50.0 + (len(query_clean) / max(len(text_clean), 1)) * 20.0

    # Match count bonus (capped at 5 matches)
    match_count = min(len(spans), 5)
    score += (match_count - 1) * 2.0

    # Early appearance bonus: matches near beginning get slight boost
    if spans:
        first_start = spans[0][0]
        pos_ratio = max(0.0, 1.0 - (first_start / max(len(text), 1)))
        score += pos_ratio * 3.0

    # Reviewed state bonus
    if reviewed:
        score += 5.0

    # TM authoritative record bonus
    if is_tm:
        score += 2.0

    return score


def format_highlighted_html(text: str, spans: Sequence[Tuple[int, int]]) -> str:
    """Format text as HTML with highlight spans wrapped in a styled mark tag."""
    import html
    if not text:
        return ""
    if not spans:
        return html.escape(text)

    # Sort and merge overlapping spans
    sorted_spans = sorted(spans, key=lambda s: s[0])
    merged: List[Tuple[int, int]] = []
    for start, end in sorted_spans:
        if not merged:
            merged.append((start, end))
        else:
            prev_s, prev_e = merged[-1]
            if start <= prev_e:
                merged[-1] = (prev_s, max(prev_e, end))
            else:
                merged.append((start, end))

    parts: List[str] = []
    last = 0
    for start, end in merged:
        if start > last:
            parts.append(html.escape(text[last:start]))
        matched_str = text[start:end]
        parts.append(
            f"<span style='background-color: rgba(245, 158, 11, 0.32); "
            f"color: inherit; font-weight: 600; border-radius: 2px; padding: 0 2px;'>"
            f"{html.escape(matched_str)}</span>"
        )
        last = end
    if last < len(text):
        parts.append(html.escape(text[last:]))
    return "".join(parts)


#: Shown on ``ConcordanceReport.warnings`` when the project TM file cannot be read.
#: Plain engine text (not a Qt catalog key) so a corrupt memory is visible without
#: editing ``folith/resources/locales/qt-*.json``.
TM_UNREADABLE_WARNING = "翻译记忆文件已损坏或无法读取，本次检索未包含项目记忆。"

# ``tm_project_id`` / ``state_target_lang`` only touch the in-memory state mapping
# (no disk, no JSON). A bad mapping can raise these; anything else is a bug.
_TM_RESOLVE_ERRORS = (KeyError, TypeError, ValueError)

# ``core.load_tm`` swallows most read failures and returns an empty memory.
# These are the ones that can still escape. An empty result is probed on disk
# so a corrupt file is not reported as "no project memory".
_TM_LOAD_ERRORS = (
    FileNotFoundError,
    OSError,
    json.JSONDecodeError,
    UnicodeDecodeError,
    ValueError,
    KeyError,
    TypeError,
)


def _tm_warning(filename: str, detail: object) -> str:
    # ``str(OSError)`` appends ``exc.filename`` (the absolute path). The caller
    # already passes the basename; keep only the reason so warnings and the
    # status line never leak a host directory.
    if isinstance(detail, OSError):
        detail = detail.strerror or type(detail).__name__
    text = " ".join(str(detail or "").split())
    if len(text) > 160:
        text = text[:157] + "..."
    if text:
        return f"{TM_UNREADABLE_WARNING}（{filename}：{text}）"
    return f"{TM_UNREADABLE_WARNING}（{filename}）"


def _unreadable_tm_warning(project_id: Optional[str]) -> str:
    """Return a visible warning when the TM file exists but cannot be parsed.

    ``core.load_tm`` turns a corrupt file into an empty memory, which a search
    would otherwise report as "no project matches". Missing files are normal
    (a project may have no memory yet) and stay silent. Programming errors
    propagate.
    """
    from folith.engine.tm_store import tm_path
    from folith.storage import json_codec
    from folith.storage.atomic_file import read_shared_bytes

    path = tm_path(project_id)
    try:
        payload = read_shared_bytes(path)
    except FileNotFoundError:
        return ""
    except OSError as exc:
        return _tm_warning(path.name, exc)
    try:
        raw = json_codec.loads(payload, utf8_only=True)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        return _tm_warning(path.name, exc)
    if not isinstance(raw, Mapping):
        return _tm_warning(path.name, "内容不是 JSON 对象")
    return ""


@dataclass
class ConcordanceReport:
    """Hits plus the *true* number of matches, before ``limit`` truncation.

    ``search_concordance`` keeps returning a plain list for callers that only
    want the hits; the panel needs the total so a 2,000-hit search does not get
    reported as "500 results" (CX-81 blocker 4).

    ``warnings`` is empty unless the project TM file could not be read. The
    strings are the user-visible hint (see :data:`TM_UNREADABLE_WARNING`).
    """
    items: List[ConcordanceItem] = field(default_factory=list)
    total: int = 0
    limit: int = 0
    warnings: List[str] = field(default_factory=list)

    @property
    def truncated(self) -> bool:
        return self.total > len(self.items)


def search_concordance_report(
    query: str,
    *,
    direction: str = "source",  # "source" | "target"
    project_id: Optional[str] = None,
    state: Optional[Mapping[str, Any]] = None,
    tm: Optional[Mapping[str, Any]] = None,
    extra_jobs: Optional[Sequence[Mapping[str, Any]]] = None,
    target_lang: Optional[str] = None,
    sort_by: str = "relevance",  # "relevance" | "time"
    case_sensitive: bool = False,
    limit: int = 500,
) -> ConcordanceReport:
    """Search bilingual concordance and report the true hit count.

    Zero model/LLM/network dependency. Fully local and deterministic.
    """
    q = str(query or "").strip()
    if not q:
        return ConcordanceReport(limit=limit)

    dir_key = "target" if str(direction or "").lower() == "target" else "source"
    warnings: List[str] = []

    # Resolve context from state if available.
    # Only mapping-shape failures fall back to the raw state fields. A
    # programming error (RuntimeError and anything outside _TM_RESOLVE_ERRORS)
    # propagates instead of being reported as "no project".
    current_job_id = ""
    if isinstance(state, Mapping):
        current_job_id = str(state.get("job_id") or "")
        if not project_id:
            try:
                from folith.engine.tm_store import tm_project_id
                project_id = tm_project_id(state)
            except _TM_RESOLVE_ERRORS:
                project_id = str(state.get("project_id") or "")
        if not target_lang:
            try:
                from folith.engine.tm_store import state_target_lang
                target_lang = state_target_lang(state)
            except _TM_RESOLVE_ERRORS:
                target_lang = str(state.get("target_lang") or "")

    # Lazy-load TM if not provided. Read the memory once. ``core.load_tm``
    # turns a corrupt file into an empty memory, so only that empty result is
    # probed — a healthy non-empty TM must not be parsed a second time.
    # Programming errors propagate; expected read failures become a warning.
    if tm is None:
        try:
            import core
            tm = core.load_tm(project_id)
        except _TM_LOAD_ERRORS as exc:
            warnings.append(_tm_warning("translation_memory.json", exc))
            tm = {}
        except AttributeError:
            # A JSON array / string / number is not a memory. ``load_tm`` calls
            # ``raw.items()`` outside its own guard, so that shape escapes as
            # AttributeError. Probe the file and warn only when it is actually
            # unreadable; any other AttributeError is still a bug.
            problem = _unreadable_tm_warning(project_id)
            if not problem:
                raise
            warnings.append(problem)
            tm = {}
        else:
            if not tm:
                problem = _unreadable_tm_warning(project_id)
                if problem:
                    warnings.append(problem)

    normalized_tgt = normalize_language(target_lang) if target_lang else ""

    results: List[ConcordanceItem] = []

    # 1. Search Project TM
    for key, record in (tm or {}).items():
        if not isinstance(record, Mapping):
            continue
        if normalized_tgt:
            rec_lang = tm_record_language(key, record)
            if rec_lang and rec_lang != normalized_tgt:
                continue

        _, src = tm_unscope_key(key)
        tgt = str(record.get("target") or "")
        if not src and not tgt:
            continue

        searched_text = src if dir_key == "source" else tgt
        spans = find_match_spans(searched_text, q, case_sensitive=case_sensitive)
        if not spans:
            continue

        is_import = record.get("source") == "tmx_import" or record.get("origin") == "tmx_import"
        origin = "项目 TM (TMX 导入)" if is_import else "项目 TM (审校入库)"
        origin_type = "tm_import" if is_import else "tm_reviewed"
        reviewed = bool(record.get("reviewed", True))
        review_status = "reviewed" if reviewed else "unreviewed"
        updated_at = str(record.get("updated_at") or record.get("timestamp") or "")

        score = calculate_relevance(
            searched_text, q, spans,
            reviewed=reviewed, is_tm=True, case_sensitive=case_sensitive,
        )

        results.append(ConcordanceItem(
            source=src,
            target=tgt,
            source_highlights=spans if dir_key == "source" else [],
            target_highlights=spans if dir_key == "target" else [],
            origin=origin,
            origin_type=origin_type,
            reviewed=reviewed,
            review_status=review_status,
            updated_at=updated_at,
            job_id="",
            segment_index=-1,
            task_name="",
            direction=dir_key,
            score=score,
        ))

    # 2. Search Current Task Pairs
    if isinstance(state, Mapping) and "pairs" in state:
        task_title = str(
            state.get("task_name") or state.get("filename")
            or state.get("title") or "当前任务"
        )
        for idx, pair in enumerate(state.get("pairs") or []):
            if not isinstance(pair, Mapping):
                continue
            src = str(pair.get("source") or "")
            tgt = str(pair.get("target") or "")
            if not src and not tgt:
                continue

            searched_text = src if dir_key == "source" else tgt
            spans = find_match_spans(searched_text, q, case_sensitive=case_sensitive)
            if not spans:
                continue

            reviewed = bool(pair.get("reviewed"))
            review_status = str(pair.get("review_status") or ("reviewed" if reviewed else "unreviewed"))
            updated_at = str(pair.get("updated_at") or pair.get("timestamp") or state.get("updated_at") or "")

            score = calculate_relevance(
                searched_text, q, spans,
                reviewed=reviewed, is_tm=False, case_sensitive=case_sensitive,
            )

            results.append(ConcordanceItem(
                source=src,
                target=tgt,
                source_highlights=spans if dir_key == "source" else [],
                target_highlights=spans if dir_key == "target" else [],
                origin=f"{task_title} #{idx + 1}",
                origin_type="task_pair",
                reviewed=reviewed,
                review_status=review_status,
                updated_at=updated_at,
                job_id=current_job_id,
                segment_index=idx,
                task_name=task_title,
                direction=dir_key,
                score=score,
            ))

    # 3. Search Extra Jobs in Project
    for job in extra_jobs or []:
        job_state = job.get("state") if isinstance(job, Mapping) and "state" in job else job
        if not isinstance(job_state, Mapping):
            continue
        extra_job_id = str(job.get("job_id") if isinstance(job, Mapping) else job_state.get("job_id") or "")
        if extra_job_id and extra_job_id == current_job_id:
            continue

        extra_task_title = str(
            job_state.get("task_name") or job_state.get("filename")
            or job_state.get("title") or extra_job_id or "项目任务"
        )
        for idx, pair in enumerate(job_state.get("pairs") or []):
            if not isinstance(pair, Mapping):
                continue
            src = str(pair.get("source") or "")
            tgt = str(pair.get("target") or "")
            if not src and not tgt:
                continue

            searched_text = src if dir_key == "source" else tgt
            spans = find_match_spans(searched_text, q, case_sensitive=case_sensitive)
            if not spans:
                continue

            reviewed = bool(pair.get("reviewed"))
            review_status = str(pair.get("review_status") or ("reviewed" if reviewed else "unreviewed"))
            updated_at = str(pair.get("updated_at") or pair.get("timestamp") or job_state.get("updated_at") or "")

            score = calculate_relevance(
                searched_text, q, spans,
                reviewed=reviewed, is_tm=False, case_sensitive=case_sensitive,
            )

            results.append(ConcordanceItem(
                source=src,
                target=tgt,
                source_highlights=spans if dir_key == "source" else [],
                target_highlights=spans if dir_key == "target" else [],
                origin=f"{extra_task_title} #{idx + 1}",
                origin_type="task_pair",
                reviewed=reviewed,
                review_status=review_status,
                updated_at=updated_at,
                job_id=extra_job_id,
                segment_index=idx,
                task_name=extra_task_title,
                direction=dir_key,
                score=score,
            ))

    # Sort results.  Timestamps arrive from three different writers (TM records,
    # task pairs, legacy events) and are not guaranteed to share one format, so
    # "sort by time" parses them instead of comparing raw strings; an
    # unparseable value sorts to the bottom instead of lexicographically
    # outranking real timestamps.
    if sort_by == "time":
        results.sort(key=lambda item: (_timestamp_key(item.updated_at), item.score),
                     reverse=True)
    else:
        results.sort(key=lambda item: (item.score, _timestamp_key(item.updated_at)),
                     reverse=True)

    total = len(results)
    return ConcordanceReport(
        items=results[:limit], total=total, limit=limit, warnings=list(warnings))


def search_concordance(
    query: str,
    *,
    direction: str = "source",  # "source" | "target"
    project_id: Optional[str] = None,
    state: Optional[Mapping[str, Any]] = None,
    tm: Optional[Mapping[str, Any]] = None,
    extra_jobs: Optional[Sequence[Mapping[str, Any]]] = None,
    target_lang: Optional[str] = None,
    sort_by: str = "relevance",  # "relevance" | "time"
    case_sensitive: bool = False,
    limit: int = 500,
) -> List[ConcordanceItem]:
    """The hits only (kept for CLI/tests); see :func:`search_concordance_report`."""
    return search_concordance_report(
        query, direction=direction, project_id=project_id, state=state, tm=tm,
        extra_jobs=extra_jobs, target_lang=target_lang, sort_by=sort_by,
        case_sensitive=case_sensitive, limit=limit).items


def _timestamp_key(value: str) -> float:
    """Parse an ISO-ish timestamp into a sortable number (0.0 when unknown)."""
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 0.0
    if parsed.tzinfo is None:
        return parsed.timestamp()
    return parsed.timestamp()
