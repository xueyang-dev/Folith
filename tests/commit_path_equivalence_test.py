"""#656 · the commit-path optimisations must be output-equivalent.

The five changes in #656 replace whole-document re-derivation with incremental
indexes and views.  "Faster" is only acceptable if the run is byte-identical, so
this module runs the *same* synthetic book twice in one process:

* once against the branch implementation;
* once with the reference implementations restored (the old per-batch linear
  findings scan, the old copying evidence index, the old per-batch known-forms
  rebuild, and ``_runtime_review_context`` forced back onto
  ``select_target_context``).

Then it compares digests of ``pairs``, ``findings``, ``review_evidence``, the
project translation memory and ``context_packet_log`` -- the artefacts the
issue's acceptance criteria name.  A digest mismatch is a semantic regression,
not a speed trade-off.

The fixture deliberately produces work for every changed path: segments using a
*forbidden* rendering of a locked term (deterministic terminology findings plus
retrospective evidence), clean segments that are reviewed and promoted to TM,
and one context packet per batch.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

#: ``2026-12-01T00:39:48+00:00`` — the shape ``_utc_now_iso`` writes.
_ISO_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _both_iso_timestamps(left: object, right: object) -> bool:
    return (isinstance(left, str) and isinstance(right, str)
            and bool(_ISO_TIMESTAMP.match(left)) and bool(_ISO_TIMESTAMP.match(right)))

import core
from folith import models
from folith import persistence_profiler
from folith import translation_evidence as _evidence
from folith.engine import commit_index as _commit_index
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal

TARGET_LANG = "简体中文"


# --------------------------------------------------------------------------- #
# environment
# --------------------------------------------------------------------------- #
@pytest.fixture
def temp_job_env(tmp_path: Path, monkeypatch):
    old_out = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    repo.invalidate_cache()
    journal.reset_dir_cache()
    persistence_profiler.disable()
    persistence_profiler.reset()
    core.reset_tm_dir_cache()
    monkeypatch.setenv("FOLIOTHREAD_STATE_SNAPSHOT_INTERVAL_S", "3600")
    monkeypatch.delenv("FOLIOTHREAD_STATE_SNAPSHOT_EVERY", raising=False)
    monkeypatch.delenv("FOLITH_STATE_JOURNAL", raising=False)
    monkeypatch.delenv("FOLIOTHREAD_STATE_JOURNAL", raising=False)
    try:
        yield tmp_path
    finally:
        core.OUTPUT_DIR = old_out
        repo.invalidate_cache()
        journal.reset_dir_cache()
        persistence_profiler.disable()
        persistence_profiler.reset()
        core.reset_tm_dir_cache()


def _glossary():
    return [models.normalize_glossary_entry({
        "id": "term-violet", "source": "Violet", "target": "维奥莱特",
        "preferred": "维奥莱特", "forbidden": ["紫罗兰"],
        "behavior": "translate", "status": "locked"})]


#: Two segments use the *forbidden* rendering (so the deterministic terminology
#: checks and the retrospective layer both have work); the rest are clean and
#: therefore TM-eligible after review.
TRANSLATIONS = {
    "The Life of Violet begins in the northern archive.":
        "《紫罗兰》的故事从北方档案馆开始。",
    "Nobody tells Violet what happened in the archive that winter.":
        "没有人告诉维奥莱特那个冬天档案馆里发生了什么。",
    "Violet asks again about the letter she lost in the archive.":
        "紫罗兰再次询问她在档案馆里丢失的那封信。",
    "The archive keeps every letter Violet ever wrote.":
        "档案馆保存着维奥莱特写过的每一封信。",
    "A clerk in the archive hands the wrong folder to the reader.":
        "档案馆的职员把错误的文件夹递给读者。",
    "The reading room closes early in the winter months.":
        "冬季的阅览室提前关门。",
    "Outside the archive, the snow keeps falling on the square.":
        "档案馆外，雪一直落在广场上。",
    "The river freezes over before the new year arrives.":
        "新年到来之前，河面就结了冰。",
}

SOURCES = list(TRANSLATIONS)


def _fake_llm(_provider, _api_key, _model, system_prompt, user_prompt, **_kwargs):
    if "独立的翻译审校专家" in (system_prompt or ""):
        return json.dumps({"findings": [], "evidence_requests": []},
                          ensure_ascii=False)
    translated = []
    for line in user_prompt.splitlines():
        stripped = line.strip()
        if not stripped or not stripped[0].isdigit():
            continue
        _, _, source = stripped.partition(". ")
        translated.append(TRANSLATIONS.get(source.strip(), f"译文：{source.strip()}"))
    return json.dumps(translated, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# reference implementations (the pre-#656 code paths)
# --------------------------------------------------------------------------- #
class _LinearFindings:
    """The per-batch linear scan ``FindingsBySegment`` replaced."""

    def __init__(self, findings=None, mode=_commit_index.KEY_MODE_FIRST):
        self._findings = findings if findings is not None else []
        self._mode = mode

    def sync(self) -> int:
        return 0

    def by_segment(self, segment_id, upto=None):
        limit = len(self._findings) if upto is None else upto
        findings = self._findings[:limit]
        if self._mode == _commit_index.KEY_MODE_ANY:
            return [finding for finding in findings
                    if finding.get("segment_index") == segment_id
                    or finding.get("segment_id") == segment_id]
        return [finding for finding in findings
                if finding.get("segment_id", finding.get("segment_index")) == segment_id]

    def has_for_segment(self, segment_id) -> bool:
        return bool(self.by_segment(segment_id))

    def __len__(self) -> int:
        return len(self._findings)


class _RebuiltKnownForms:
    """The per-batch full rebuild ``KnownFormsIndex`` replaced."""

    def __init__(self, glossary=None):
        self._glossary = list(glossary or ())
        self._candidates = []
        self._records = []
        self._pending = ()

    def refresh_candidates(self, candidates):
        self._candidates = list(candidates or ())
        return 0

    def refresh_records(self, records):
        self._records = list(records or ())
        return 0

    def set_pending(self, forms):
        self._pending = tuple(forms)
        return len(self._pending)

    def _forms(self):
        forms = {str(entry.get("source") or "").casefold()
                 for entry in self._glossary if isinstance(entry, dict)}
        forms.update(
            str(item.get("source") or item.get("source_expression") or "").casefold()
            for item in self._candidates if isinstance(item, dict))
        for record in self._records:
            forms.add(str(record.get("source_form") or "").casefold())
            forms.update(str(alias or "").casefold()
                         for alias in record.get("aliases") or [])
        forms.update(self._pending)
        forms.discard("")
        return forms

    def __contains__(self, form):
        return str(form or "").casefold() in self._forms()

    def __iter__(self):
        return iter(self._forms())

    def __len__(self) -> int:
        return len(self._forms())


def _reference_evidence_index(paras, pairs, batch_pairs, glossary, document_profile,
                              document_synopsis, section_digests, findings_all,
                              blind=False, candidate_targets=None,
                              blocked_source_indexes=None, findings_index=None):
    """The pre-#656 copying implementation, kept here as the reference."""
    blocked = {int(index) for index in (blocked_source_indexes or set())
               if isinstance(index, int) and not isinstance(index, bool)}
    safe_paras = ["" if index in blocked else source
                  for index, source in enumerate(paras or [])]
    safe_pairs = []
    for index, pair in enumerate(list(pairs or []) + list(batch_pairs or [])):
        if index not in blocked or not isinstance(pair, dict):
            safe_pairs.append(pair)
            continue
        safe_pair = dict(pair)
        for key in ("source", "target", "initial_target", "accepted_target",
                    "suggested_target"):
            safe_pair[key] = ""
        safe_pairs.append(safe_pair)
    safe_findings = [
        finding for finding in findings_all or []
        if not (isinstance(finding, dict)
                and finding.get("type") == "source_quality_gate"
                and isinstance(finding.get("segment_index"), int)
                and not isinstance(finding.get("segment_index"), bool)
                and finding.get("segment_index") in blocked)
    ]
    return _evidence.TranslationEvidenceIndex(
        safe_paras, safe_pairs, glossary, document_profile,
        document_synopsis, section_digests, safe_findings,
        blind=blind, candidate_targets=candidate_targets)


class _ObservedRun:
    """Run one pipeline pass, observing snapshots and TM writes.

    ``reference=True`` also restores every pre-#656 code path.  Every patch is
    undone on exit so the two passes of a comparison stay independent: a
    recorder left installed would count the other pass's writes.
    """

    def __init__(self, *, reference: bool):
        self._reference = reference
        self._restore = []
        self.snapshots = []
        self.tm_writes = []

    def _patch(self, owner, name, value):
        self._restore.append((owner, name, getattr(owner, name)))
        setattr(owner, name, value)

    def __enter__(self):
        if self._reference:
            self._patch(core, "_translation_evidence_index",
                        _reference_evidence_index)
            self._patch(_commit_index, "FindingsBySegment", _LinearFindings)
            self._patch(_commit_index, "KnownFormsIndex", _RebuiltKnownForms)
            original_runtime = core._runtime_review_context

            def reference_runtime(state, offset, batch_len, glossary_text,
                                  style_rules, target_lang, provenance=None):
                # Drop the ledger: the reference walk is what must be compared.
                return original_runtime(state, offset, batch_len, glossary_text,
                                        style_rules, target_lang)

            self._patch(core, "_runtime_review_context", reference_runtime)
        original_save = core.save_job_state
        original_tm = core.save_tm
        snapshots = self.snapshots
        tm_writes = self.tm_writes

        def recording_save(job_id, state):
            snapshots.append(len(state.get("pairs") or []))
            return original_save(job_id, state)

        def recording_tm(tm, project):
            tm_writes.append(json.loads(json.dumps(tm, sort_keys=True)))
            return original_tm(tm, project)

        self._patch(core, "save_job_state", recording_save)
        self._patch(core, "save_tm", recording_tm)
        return self

    def __exit__(self, *exc_info):
        for owner, name, value in reversed(self._restore):
            setattr(owner, name, value)
        self._restore = []
        return False


# --------------------------------------------------------------------------- #
# run + digest
# --------------------------------------------------------------------------- #
#: A whole wall-clock value: ``2026-12-01T05:41:28+00:00``.  Anchored, so a
#: sentence that merely mentions a time is left alone.
_WHOLE_ISO_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")


def _normalise_timestamps(value):
    """Collapse whole wall-clock values so a hash can ignore *when* it ran.

    A-126: `retrospective_evidence` records carry `recorded_at`, written by
    `_now_iso()` at the moment the pass runs — two passes one second apart hash
    differently even though every other field is identical.  Verified before
    changing this: with the two passes forced into different seconds, the only
    differing field was `recorded_at`.

    The rule stays as narrow as #704's: only a string that is *entirely* an ISO
    timestamp is replaced.  An arbitrary value that differs still changes the
    hash, so this cannot hide a real difference.
    """
    if isinstance(value, str):
        return "<wall-clock>" if _WHOLE_ISO_TIMESTAMP.match(value) else value
    if isinstance(value, dict):
        return {key: _normalise_timestamps(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalise_timestamps(item) for item in value]
    return value


def _digest(value, job_id: str = "") -> str:
    payload = json.dumps(_normalise_timestamps(value), ensure_ascii=False,
                         sort_keys=True, separators=(",", ":"), default=str)
    if job_id:
        # The two passes necessarily use different job ids; that identifier is
        # the only textual difference their artefacts are allowed to have.
        payload = payload.replace(job_id, "<job>")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _run(job_id: str, monkeypatch, *, reference: bool):
    state = core.new_job_state("violet.docx")
    state["paras"] = list(SOURCES)
    # ``always`` keeps every batch independently reviewed: the fixture needs a
    # conflict batch (findings + retrospective evidence) *and* clean batches that
    # become TM-eligible, so the TM-equivalence assertion is not vacuous.
    state["review_mode"] = "always"
    # A dedicated project per run: translation memory is project-scoped, and an
    # A/B comparison must not let the first pass answer the second pass.
    state["project_id"] = f"proj-{job_id}"
    core.save_job_state(job_id, state)
    monkeypatch.setattr(core, "call_llm", _fake_llm)
    recorder = _ObservedRun(reference=reference)
    core.reset_tm_dir_cache()
    with recorder:
        core.translate_stage(
            state, job_id, glossary=_glossary(), provider="DeepSeek", api_key="k",
            model="m", target_lang=TARGET_LANG, style_rules="",
            enable_review=True, use_tm=True, batch_size=2,
            translation_concurrency=1)
    loaded = core.load_job_state(job_id) or state
    return loaded, recorder


def _artefact_digests(state, tm_writes, job_id: str = "") -> dict:
    return {
        "pairs": _digest([
            {key: pair.get(key) for key in (
                "source", "target", "initial_target", "accepted_target",
                "reviewed", "review_status", "target_provenance", "from_tm")}
            for pair in (state.get("pairs") or [])], job_id),
        "findings": _digest(state.get("findings") or [], job_id),
        "review_evidence": _digest(state.get("review_evidence") or [], job_id),
        "context_packet_log": _digest(
            state.get("context_packet_log") or [], job_id),
        "glossary_injection_log": _digest(
            state.get("glossary_injection_log") or [], job_id),
        "retrospective_evidence": _digest(
            state.get("retrospective_evidence") or [], job_id),
        "retrospective_suggestions": _digest(
            state.get("retrospective_suggestions") or [], job_id),
        # ``duration_ms`` is a stopwatch reading, not an output.
        "retrospective_stats": _digest({
            key: value for key, value
            in (state.get("retrospective_stats") or {}).items()
            if key != "duration_ms"}, job_id),
        "knowledge_feedback_policy": _digest(
            state.get("knowledge_feedback_policy") or {}, job_id),
        "tm": _digest(tm_writes, job_id),
    }


def test_commit_path_is_byte_equivalent_to_the_reference_paths(
        temp_job_env: Path, monkeypatch):
    branch_state, _branch = _run("equiv-branch", monkeypatch, reference=False)
    reference_state, _reference = _run("equiv-reference", monkeypatch, reference=True)

    branch = _artefact_digests(branch_state, [], "equiv-branch")
    reference = _artefact_digests(reference_state, [], "equiv-reference")

    # Element-wise first on the collections that carry the reviewer's inputs, so
    # a failure names the entry instead of only the digest.
    for key in ("context_packet_log", "glossary_injection_log", "review_evidence",
                "findings", "retrospective_evidence"):
        left_items = branch_state.get(key) or []
        right_items = reference_state.get(key) or []
        assert len(left_items) == len(right_items), (key, len(left_items),
                                                     len(right_items))
        for index, (left, right) in enumerate(zip(left_items, right_items)):
            if left == right:
                continue
            differing = {
                field: (left.get(field), right.get(field))
                for field in set(left) | set(right)
                if left.get(field) != right.get(field)}
            # Two things may legitimately differ between the passes: the job id
            # (that is what "equiv-" tags) and a wall-clock timestamp, because
            # the two runs need not fall in the same second — on Windows they
            # routinely do not.  Everything else must be identical, field by
            # field; a timestamp-shaped difference is accepted only when *both*
            # sides are ISO timestamps, so an arbitrary value cannot slip through.
            for field, (left_value, right_value) in differing.items():
                if _both_iso_timestamps(left_value, right_value):
                    continue
                for value in (left_value, right_value):
                    assert "equiv-" in json.dumps(value, ensure_ascii=False,
                                                  default=str), (key, index,
                                                                 field, value)

    for key in sorted(set(branch) | set(reference)):
        assert branch[key] == reference[key], key

    # The fixture must actually exercise the changed paths, otherwise the
    # equality above would be vacuous.
    assert branch_state["findings"], "fixture produced no findings"
    assert branch_state["review_evidence"], "fixture produced no review evidence"
    assert branch_state["glossary_injection_log"]
    assert any(pair.get("reviewed") for pair in branch_state["pairs"]), \
        "fixture promoted nothing through review"


def test_commit_path_keeps_the_translation_memory_identical(
        temp_job_env: Path, monkeypatch):
    _branch_state, branch = _run("tm-branch", monkeypatch, reference=False)
    _reference_state, reference = _run("tm-reference", monkeypatch, reference=True)
    assert branch.tm_writes, "fixture promoted nothing to TM"
    assert len(branch.tm_writes) == len(reference.tm_writes)
    assert branch.tm_writes[-1] == reference.tm_writes[-1]


def test_retrospective_evidence_no_longer_forces_a_snapshot(
        temp_job_env: Path, monkeypatch):
    """A run whose batches produce evidence must follow the snapshot cadence."""
    state, recorder = _run("retro-cadence", monkeypatch, reference=False)
    assert state.get("retrospective_evidence"), "fixture produced no evidence"
    # Baseline snapshot (no pairs yet) plus, at most, the loop-exit snapshot.
    assert len(recorder.snapshots) <= 2, recorder.snapshots


def test_timestamp_tolerance_only_accepts_timestamp_shapes():
    """The escape hatch is narrow on purpose: both sides must be timestamps."""
    assert _both_iso_timestamps("2026-12-01T00:39:48+00:00",
                                "2026-12-01T00:40:01+00:00")
    assert not _both_iso_timestamps("2026-12-01T00:39:48+00:00", "other")
    assert not _both_iso_timestamps("a", "b")
    assert not _both_iso_timestamps(None, "2026-12-01T00:39:48+00:00")


def test_digest_ignores_only_whole_wall_clock_values():
    """A-126: the hash may ignore *when* a pass ran, and nothing else."""
    left = {"recorded_at": "2026-12-01T05:41:28+00:00", "status": "candidate"}
    right = {"recorded_at": "2026-12-01T05:41:29+00:00", "status": "candidate"}
    assert _digest(left) == _digest(right)

    # A real difference still changes the hash.
    assert _digest(left) != _digest({**right, "status": "dismissed"})
    # Text that merely mentions a time is not normalised.
    assert _digest({"note": "at 2026-12-01T05:41:28+00:00 we ran"}) != _digest(
        {"note": "at 2026-12-01T05:41:29+00:00 we ran"})
