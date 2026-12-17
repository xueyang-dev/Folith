"""#1020: an empty model target is retried once, then blocks delivery/review."""
from __future__ import annotations

import pytest

import core
from folith import delivery, review_queues, workbench_view
from folith.application import inspection
from folith.storage import job_repository as repo
from offline_provider import OfflineProvider

TARGET_LANG = "简体中文"


@pytest.fixture
def job_env(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    try:
        yield tmp_path
    finally:
        repo.invalidate_cache()


class _EmptyHeadingProvider(OfflineProvider):
    """Return an empty target for the short heading 'Air' on chosen attempts."""

    def __init__(self, *, always_empty: bool):
        super().__init__()
        self.always_empty = always_empty
        self.title_calls = 0

    def _translate(self, user_prompt):
        targets = []
        for index, source in enumerate(self._numbered(user_prompt)):
            if "Air" in source:
                self.title_calls += 1
                targets.append("" if self.always_empty or self.title_calls == 1
                               else "空气")
            else:
                targets.append(self._target(source, index))
        return targets


def _run_stage(job_id: str, provider: OfflineProvider) -> dict:
    state = core.new_job_state("heading.docx")
    state.update(paras=["Air", "Machine"], target_lang=TARGET_LANG,
                 use_tm=False, translation_core_review_required=False)
    core.save_job_state(job_id, state)
    old_call = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, job_id, [], "DeepSeek", "k", "m", TARGET_LANG, "",
            enable_review=False, use_tm=False, batch_size=8,
            translation_concurrency=1, knowledge_feedback=False)
    finally:
        core.call_llm = old_call
    finished = core.load_job_state(job_id)
    # The pipeline marks the translation phase complete after translate_stage;
    # only then can a still-empty target count as a finished blocker.
    finished["p2_done"] = True
    core.save_job_state(job_id, finished)
    return finished


def test_empty_heading_is_retried_once_and_uses_the_retry(job_env):
    provider = _EmptyHeadingProvider(always_empty=False)
    state = _run_stage("empty-heading-retry", provider)
    assert provider.title_calls == 2, "empty target must trigger exactly one retry"
    assert state["pairs"][0]["target"] == "空气"
    assert state["pairs"][1]["target"]
    assert not delivery.unresolved_blocking(state)
    assert not any("empty_target" in str(item)
                   for item in state.get("findings") or [])


def test_empty_heading_after_retry_is_blocking_must_review_and_export_prompt(
        job_env, monkeypatch):
    provider = _EmptyHeadingProvider(always_empty=True)
    state = _run_stage("empty-heading-blocked", provider)
    assert provider.title_calls == 2, "only one automatic retry, then mark it"
    pair = state["pairs"][0]
    assert pair["target"] == ""
    assert pair.get("empty_target_retry_exhausted") is True
    blocking = delivery.unresolved_blocking(state)
    assert len(blocking) >= 1
    assert any(item.get("segment_index") == 0
               and item.get("severity") == "blocking" for item in blocking)
    assert delivery.unresolved_counts(state)["blocking"] >= 1

    routes = review_queues.summary(state, job_id="empty-heading-blocked")
    assert routes["segments"]["0"]["queue"] == review_queues.MUST_REVIEW
    view = workbench_view.review_workbench_view(state)
    review_queues.attach(view, state, job_id="empty-heading-blocked")
    item = next(item for item in view["queue_items"]
                if item.get("segment_index") == 0)
    assert item["review_queue"] == review_queues.MUST_REVIEW

    validation = core.validate_delivery_translation_state(state)
    assert validation["blocking"] is True
    assert any(issue.get("code") == "empty_target"
               and issue.get("severity") == "blocking"
               for issue in validation["issues"])
    # Export assets still build so untranslated units stay visible in reports
    # and original-format write-back (#196); the gate above remains blocking.
    bundle = core.build_delivery_assets("empty-heading-blocked", state)
    assert isinstance(bundle, dict)
    assert core.validate_delivery_translation_state(state)["blocking"] is True


def test_legacy_empty_target_without_finding_still_counts_as_blocking(job_env):
    state = core.new_job_state("legacy.docx")
    state.update(
        p1_done=True, p2_done=True, target_lang=TARGET_LANG,
        paras=["Air", "Machine"],
        pairs=[
            {"source": "Air", "target": "", "initial_target": ""},
            {"source": "Machine", "target": "机器", "initial_target": "机器"},
        ],
        findings=[],
    )
    core.save_job_state("legacy-empty-heading", state)
    payload = inspection.job_show_view("legacy-empty-heading", job_env)
    assert payload["blocking_count"] >= 1
    assert payload["delivery"]["blocking_count"] >= 1
    assert payload["can_deliver"] is False
    assert payload["delivery"]["can_deliver"] is False
    assert payload["blockers"]
    assert any("译文" in str(issue) for issue in payload["delivery"]["issues"])
    from folith.application import cli_run
    with pytest.raises(cli_run.CliCommandError) as export_error:
        cli_run.export_job("legacy-empty-heading", job_env, working=True,
                           output_dir=str(job_env / "exported"))
    assert export_error.value.code == "export_not_ready"
    assert "译文" in str(export_error.value) or "阻塞" in str(export_error.value)

    routes = review_queues.summary(state, job_id="legacy-empty-heading")
    assert routes["segments"]["0"]["queue"] == review_queues.MUST_REVIEW
    view = workbench_view.review_workbench_view(state)
    review_queues.attach(view, state, job_id="legacy-empty-heading")
    assert any(item.get("segment_index") == 0
               and item.get("review_queue") == review_queues.MUST_REVIEW
               for item in view["queue_items"])
    from folith.qt import adapter
    qt_view = adapter.review_queue("legacy-empty-heading")
    assert any(item.get("segment_index") == 0
               and item.get("review_queue") == review_queues.MUST_REVIEW
               for item in qt_view["queue_items"])
    assert qt_view["review_queues"]["counts"]["must_review"] >= 1
