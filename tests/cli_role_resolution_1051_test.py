"""#1051: unified GUI/CLI role-model resolution and complete online disclosure."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import core
from folith import privacy_mode, role_resolution
from folith.application import cli_ops, cli_run
from folith.model_connections import effective_config
from folith.qt import adapter
from folith.qt.engine_config import EngineConfig


LOCAL_MAIN = "http://127.0.0.1:1111/v1"
LOCAL_AUX = "http://127.0.0.1:2222/v1"
LOCAL_REVIEW = "http://127.0.0.1:3333/v1"
LOCAL_VISION = "http://127.0.0.1:4444/v1"
REMOTE_AUX = "https://aux.example.invalid/v1"
REMOTE_REVIEW = "https://review.example.invalid/v1"
SECRET = "SYNTHETIC-SECRET-1051"


def _profile(*, remote_aux=False, remote_review=False, remote_vision=False):
    return {
        "provider": "Local Gateway", "model": "main-base", "api_key": "",
        "base_url": LOCAL_MAIN,
        "connections": [
            {"id": "main", "name": "main", "provider": "Local Gateway",
             "model": "main-base", "api_key": "", "base_url": LOCAL_MAIN},
            {"id": "aux", "name": "aux",
             "provider": "OpenAI" if remote_aux else "Local Gateway",
             "model": "aux-base", "api_key": SECRET if remote_aux else "",
             "base_url": REMOTE_AUX if remote_aux else LOCAL_AUX},
            {"id": "rev", "name": "rev",
             "provider": "OpenAI" if remote_review else "Local Gateway",
             "model": "rev-base", "api_key": SECRET if remote_review else "",
             "base_url": REMOTE_REVIEW if remote_review else LOCAL_REVIEW},
            {"id": "vis", "name": "vis",
             "provider": "OpenAI" if remote_vision else "Local Gateway",
             "model": "vis-base", "api_key": SECRET if remote_vision else "",
             "base_url": LOCAL_VISION if not remote_vision else
             "https://vision.example.invalid/v1"},
        ],
        "connection_roles": {
            "translation": "main", "auxiliary": "aux",
            "reviewer": "rev", "vision": "vis",
        },
        "connection_models": {
            "translation": "main-override", "auxiliary": "aux-override",
            "reviewer": "rev-override", "vision": "vis-override",
        },
    }


def _write_profile(data_dir: Path, profile: dict) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(
        json.dumps(profile, ensure_ascii=False), encoding="utf-8")


def _enable_privacy(data_dir: Path, enabled: bool = True) -> None:
    (data_dir / "privacy_mode.json").write_text(
        json.dumps({"enabled": enabled, "disable_id": ""}), encoding="utf-8")
    privacy_mode._CACHE["key"] = None


def test_role_resolution_honors_role_model_overrides_and_reports_all_roles():
    profile = _profile(remote_aux=True, remote_review=True, remote_vision=True)
    targets = role_resolution.resolve_targets(profile)
    assert targets["translation"]["model"] == "main-override"
    assert targets["reviewer"]["model"] == "rev-override"
    assert targets["auxiliary"]["model"] == "aux-override"
    assert targets["vision"]["model"] == "vis-override"
    assert targets["auxiliary"]["provider"] == "OpenAI"
    assert targets["reviewer"]["base_url"] == REMOTE_REVIEW

    standard = role_resolution.build_role_report(
        targets, source_kind="book.txt",
        features={"enable_review": False, "auto_term": True,
                  "enable_understanding": True, "knowledge_feedback": True,
                  "strict_terminology_governance": False})
    assert set(standard["roles"]) == {"translation", "reviewer", "auxiliary", "vision"}
    assert standard["enabled_roles"] == ["translation", "auxiliary"]
    assert standard["roles"]["reviewer"]["enabled"] is False
    assert standard["roles"]["reviewer"]["network_required"] is False
    assert standard["roles"]["vision"]["enabled"] is False
    assert standard["online"] is True
    assert standard["roles"]["auxiliary"]["egress"] == "external"
    assert standard["roles"]["auxiliary"]["base_url"] == REMOTE_AUX
    assert standard["roles"]["auxiliary"]["source"] == \
        "saved:connection_roles.auxiliary"
    # Secrets never enter the public report.
    text = json.dumps(standard, ensure_ascii=False)
    assert SECRET not in text

    precise = role_resolution.build_role_report(
        targets, source_kind="book.txt",
        features={"enable_review": True, "auto_term": True,
                  "enable_understanding": True, "knowledge_feedback": True,
                  "strict_terminology_governance": False})
    assert precise["roles"]["reviewer"]["enabled"] is True
    assert precise["roles"]["reviewer"]["model"] == "rev-override"
    assert precise["roles"]["reviewer"]["base_url"] == REMOTE_REVIEW
    assert "reviewer" in precise["online_roles"]

    # Vision/OCR is conditional: PDF enables it, plain text does not.
    pdf = role_resolution.build_role_report(
        targets, source_kind="scan.pdf",
        features={"enable_review": False, "auto_term": True,
                  "enable_understanding": True, "knowledge_feedback": True,
                  "strict_terminology_governance": False})
    assert pdf["roles"]["vision"]["enabled"] is True
    assert pdf["roles"]["vision"]["network_required"] is True
    assert standard["roles"]["vision"]["enabled"] is False
    assert standard["roles"]["vision"]["network_required"] is False
    assert standard["blocked_roles"] == []


def test_url_credentials_are_redacted_from_public_role_report():
    profile = _profile(remote_aux=True)
    profile["connections"][1]["base_url"] = (
        "https://alice:SECRETPW@aux.example.invalid/v1?api_key=SECRETQUERY")
    targets = role_resolution.resolve_targets(profile)
    report = role_resolution.build_role_report(
        targets, source_kind="book.txt",
        features={"enable_review": False, "auto_term": True,
                  "enable_understanding": True, "knowledge_feedback": True,
                  "strict_terminology_governance": False})
    text = json.dumps(report, ensure_ascii=False)
    assert "SECRETPW" not in text and "SECRETQUERY" not in text
    assert "alice" not in report["roles"]["auxiliary"]["base_url"]
    assert report["roles"]["auxiliary"]["base_url"] == REMOTE_AUX


def test_cli_dry_run_discloses_roles_and_preset_review_condition(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_profile(data_dir, _profile())
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    try:
        standard = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="standard",
            dry_run=True)["plan"]
        assert standard["online"] is True
        assert standard["blocked_roles"] == []
        assert standard["roles"]["translation"]["model"] == "main-override"
        assert standard["roles"]["auxiliary"]["model"] == "aux-override"
        assert standard["roles"]["reviewer"]["enabled"] is False
        assert standard["roles"]["reviewer"]["model"] == "rev-override"
        assert standard["roles"]["vision"]["enabled"] is False

        precise = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="precise",
            dry_run=True)["plan"]
        assert precise["roles"]["reviewer"]["enabled"] is True
        assert precise["roles"]["reviewer"]["model"] == "rev-override"
        assert precise["roles"]["reviewer"]["source"] == \
            "saved:connection_roles.reviewer"
        assert precise["online_roles"] == ["translation", "reviewer", "auxiliary"]
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_cli_role_connection_overrides_scope(tmp_path, monkeypatch):
    profile = _profile()
    profile["connections"].append({
        "id": "alt", "name": "alt", "provider": "Local Gateway",
        "model": "alt-base", "api_key": "", "base_url": "http://127.0.0.1:5555/v1",
    })
    data_dir = tmp_path / "data"
    _write_profile(data_dir, profile)
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    try:
        plan = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="precise",
            connection="alt", reviewer_connection="aux",
            auxiliary_connection="rev", vision_connection="alt",
            dry_run=True)["plan"]
        roles = plan["roles"]
        # --connection overrides only translation; reviewer/auxiliary keep
        # their saved roles unless their own role flag is given.
        assert roles["translation"]["connection"] == "alt"
        assert roles["translation"]["source"] == "cli:--connection"
        assert roles["translation"]["model"] == "main-override"
        assert roles["reviewer"]["connection"] == "aux"
        assert roles["reviewer"]["source"] == "cli:--reviewer-connection"
        assert roles["reviewer"]["model"] == "rev-override"
        assert roles["auxiliary"]["connection"] == "rev"
        assert roles["auxiliary"]["source"] == "cli:--auxiliary-connection"
        assert roles["auxiliary"]["model"] == "aux-override"
        assert roles["vision"]["connection"] == "alt"
        assert roles["vision"]["source"] == "cli:--vision-connection"
        assert roles["vision"]["model"] == "vis-override"
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_local_main_remote_aux_disclosed_blocked_and_zero_requests(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_profile(data_dir, _profile(remote_aux=True))
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    calls = []
    monkeypatch.setattr(core, "call_llm",
                        lambda *a, **k: calls.append((a, k)) or "")
    try:
        off = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="standard",
            dry_run=True)["plan"]
        assert off["online"] is True
        assert off["roles"]["auxiliary"]["egress"] == "external"
        assert off["privacy_blocked"] is False
        assert off["blocked_roles"] == []
        assert SECRET not in json.dumps(off, ensure_ascii=False)

        _enable_privacy(data_dir, True)
        # dry-run discloses the blocked role without writing a task.
        before = sorted(p.name for p in data_dir.iterdir())
        on = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="standard",
            dry_run=True)["plan"]
        assert on["privacy_blocked"] is True
        assert "auxiliary" in on["blocked_roles"]
        assert "auxiliary" in on["privacy_blocked_roles"]
        assert "辅助" in on["privacy_reason"]
        assert "reviewer" not in on["blocked_roles"]
        assert "vision" not in on["blocked_roles"]
        assert sorted(p.name for p in data_dir.iterdir()) == before

        # Actual run refuses with exit code 3 before any import/worker/model call.
        with pytest.raises(cli_run.CliCommandError) as blocked:
            cli_run.run_job(
                str(book), data_dir, target_lang="简体中文",
                preset="standard", dry_run=False)
        assert blocked.value.code == "privacy_blocked"
        assert blocked.value.exit_code == 3
        assert "辅助" in str(blocked.value)
        assert calls == []
        assert sorted(p.name for p in data_dir.iterdir()) == before

        # doctor uses the same resolution: reports blocked auxiliary, no requests.
        doc = cli_ops.doctor_report(data_dir)
        privacy = doc["checks"]["privacy"]
        assert doc["ok"] is False and privacy["blocked"] is True
        assert "auxiliary" in privacy["blocked_roles"]
        assert privacy["roles"]["auxiliary"]["egress"] == "external"
        assert SECRET not in json.dumps(doc, ensure_ascii=False)
        assert calls == []
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_precise_remote_reviewer_is_blocked_but_standard_is_not(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_profile(data_dir, _profile(remote_review=True))
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    _enable_privacy(data_dir, True)
    try:
        standard = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="standard",
            dry_run=True)["plan"]
        assert standard["roles"]["reviewer"]["enabled"] is False
        assert "reviewer" not in standard["blocked_roles"]
        precise = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="precise",
            dry_run=True)["plan"]
        assert precise["roles"]["reviewer"]["enabled"] is True
        assert "reviewer" in precise["blocked_roles"]
        assert "instruction" not in precise
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_cli_and_gui_resolve_same_role_models_and_worker_kwargs(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    profile = _profile()
    _write_profile(data_dir, profile)
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    captured = {}

    def fake_start(job_id, filename, file_bytes, kwargs, base_url=None):
        captured["kwargs"] = dict(kwargs)
        return True

    monkeypatch.setattr(core, "start_job_worker", fake_start)
    monkeypatch.setattr(cli_run, "_wait", lambda *a, **k: {"job_id": "x"})
    try:
        cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="precise",
            connection="main", dry_run=False)
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None

    kwargs = captured["kwargs"]
    assert kwargs["provider"] == "Local Gateway"
    assert kwargs["model"] == "main-override"
    assert kwargs["reviewer_provider"] == "Local Gateway"
    assert kwargs["reviewer_model"] == "rev-override"
    assert kwargs["reviewer_base_url"] == LOCAL_REVIEW
    assert kwargs["auxiliary_provider"] == "Local Gateway"
    assert kwargs["auxiliary_model"] == "aux-override"
    assert kwargs["auxiliary_base_url"] == LOCAL_AUX

    config = effective_config(
        EngineConfig(), profile["connections"], profile["connection_roles"])
    config.connection_models = dict(profile["connection_models"])
    config = effective_config(
        config, profile["connections"], profile["connection_roles"])
    gui_kwargs = adapter.pipeline_kwargs(config)
    for key in ("provider", "model", "reviewer_provider", "reviewer_model",
                "reviewer_base_url", "auxiliary_provider",
                "auxiliary_model", "auxiliary_base_url"):
        assert gui_kwargs.get(key) == kwargs.get(key), key


def test_resume_rechecks_role_privacy_before_worker(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_profile(data_dir, _profile(remote_review=True))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    monkeypatch.setattr(
        core, "save_source", lambda job_id, data: data_dir / f"{job_id}.txt")
    state = core.new_job_state("book.txt")
    state.update(
        p1_done=True, p2_done=False, target_lang="简体中文",
        paras=["Hello"], pairs=[],
        pipeline_config={"enable_review": True, "auto_term": True,
                         "enable_understanding": True, "knowledge_feedback": True},
    )
    core.save_job_state("resume-job", state)
    started = []
    monkeypatch.setattr(core, "start_job_worker",
                        lambda *a, **k: started.append(a) or True)
    monkeypatch.setattr(core, "resume_job",
                        lambda *a, **k: started.append(a) or True)
    _enable_privacy(data_dir, True)
    try:
        with pytest.raises(cli_run.CliCommandError) as blocked:
            cli_run.resume_job("resume-job", data_dir)
        assert blocked.value.code == "privacy_blocked"
        assert blocked.value.exit_code == 3
        assert "审校" in str(blocked.value)
        assert started == []
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_dry_run_and_doctor_do_not_write_or_make_requests(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_profile(data_dir, _profile())
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    monkeypatch.setattr(core, "call_llm",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("network/model call attempted")))
    privacy_mode.set_enabled(False)
    before = sorted(p.name for p in data_dir.iterdir())
    plan = cli_run.run_job(
        str(book), data_dir, target_lang="简体中文", preset="precise",
        dry_run=True)
    doc = cli_ops.doctor_report(data_dir)
    assert plan["plan"]["roles"]
    assert doc["checks"]["privacy"]["roles"]
    assert sorted(p.name for p in data_dir.iterdir()) == before


def test_disabled_auxiliary_and_conditional_vision_do_not_block(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_profile(data_dir, _profile(remote_aux=True, remote_vision=True))
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    _enable_privacy(data_dir, True)
    try:
        fast = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="fast",
            dry_run=True)["plan"]
        assert fast["roles"]["auxiliary"]["enabled"] is False
        assert "auxiliary" not in fast["blocked_roles"]
        assert fast["roles"]["vision"]["enabled"] is False
        assert "vision" not in fast["blocked_roles"]
        # Vision is conditional on a PDF/scanned source; plain text doesn't block.
        doc = cli_ops.doctor_report(data_dir)
        privacy = doc["checks"]["privacy"]
        assert privacy["blocked"] is True
        assert "auxiliary" in privacy["blocked_roles"]
        assert "vision" not in privacy["blocked_roles"]
        assert privacy["roles"]["vision"]["enabled"] is False
        assert privacy["roles"]["auxiliary"]["enabled"] is True
        assert privacy["roles"]["auxiliary"]["egress"] == "external"
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_desktop_start_job_uses_shared_role_privacy_for_remote_aux(
        tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    profile = _profile(remote_aux=True)
    config = effective_config(
        EngineConfig(), profile["connections"], profile["connection_roles"])
    config.connection_models = dict(profile["connection_models"])
    config = effective_config(
        config, profile["connections"], profile["connection_roles"])
    state = core.new_job_state("book.txt")
    state.update(p1_done=True, p2_done=False, paras=["Hello"], pairs=[])
    core.save_job_state("desktop-role-check", state)
    _enable_privacy(tmp_path, True)
    try:
        with pytest.raises(adapter.AdapterError) as blocked:
            adapter.start_job(
                "desktop-role-check", "book.txt", b"Hello", config)
        assert "辅助" in str(blocked.value)
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None
