"""#1051: unified GUI/CLI role-model resolution and complete online disclosure."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

import core
from folith import llm_transport, privacy_mode, role_resolution
from folith.application import cli_ops, cli_run
from folith.application import commands as app_commands
from folith.model_connections import effective_config
from folith.qt import adapter
from folith.qt.engine_config import EngineConfig
from scripts.d0_fake_llm_server import build_content
from scripts.local_http_server import LocalThreadingHTTPServer as ThreadingHTTPServer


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


def test_a_connection_named_on_the_command_line_brings_its_own_model():
    """The saved role model belongs to the saved connection, not to the one named instead."""
    names = {"translation": "rev", "reviewer": "main", "auxiliary": "vis", "vision": "aux"}
    targets = role_resolution.resolve_targets(_profile(), overrides=names)
    assert {role: targets[role]["model"] for role in names} == {
        "translation": "rev-base", "reviewer": "main-base",
        "auxiliary": "vis-base", "vision": "aux-base"}

    # Naming the connection that is already saved for the role keeps its model.
    same = {"translation": "main", "reviewer": "rev", "auxiliary": "aux", "vision": "vis"}
    targets = role_resolution.resolve_targets(_profile(), overrides=same)
    assert {role: targets[role]["model"] for role in same} == {
        role: f"{name}-override" for role, name in same.items()}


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


def test_translation_connection_override_keeps_connection_reasoning_effort():
    profile = _profile()
    profile["reasoning_effort"] = "low"
    profile["connections"][0]["reasoning_effort"] = "high"
    targets = role_resolution.resolve_targets(
        profile, overrides={"translation": "main"})
    assert targets["translation"]["reasoning_effort"] == "high"
    profile["connections"][0].pop("reasoning_effort")
    targets = role_resolution.resolve_targets(
        profile, overrides={"translation": "main"})
    assert targets["translation"]["reasoning_effort"] == "low"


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
        assert roles["translation"]["model"] == "alt-base"
        assert roles["reviewer"]["connection"] == "aux"
        assert roles["reviewer"]["source"] == "cli:--reviewer-connection"
        assert roles["reviewer"]["model"] == "aux-base"
        assert roles["auxiliary"]["connection"] == "rev"
        assert roles["auxiliary"]["source"] == "cli:--auxiliary-connection"
        assert roles["auxiliary"]["model"] == "rev-base"
        assert roles["vision"]["connection"] == "alt"
        assert roles["vision"]["source"] == "cli:--vision-connection"
        assert roles["vision"]["model"] == "alt-base"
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


def _start_mock_service(calls: list[dict]) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            content, kind = build_content(body)
            messages = body.get("messages") or []
            calls.append({
                "model": body.get("model"),
                "kind": kind,
                "system": "\n".join(str(m.get("content") or "") for m in messages
                                    if m.get("role") == "system"),
                "auth": self.headers.get("Authorization"),
            })
            encoded = json.dumps({
                "id": "role-mock",
                "object": "chat.completion",
                "model": body.get("model") or "role-mock",
                "choices": [{
                    "index": 0, "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            encoded = b'{"object":"list","data":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.request_queue_size = 128
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}/v1"


@pytest.fixture
def mock_role_services():
    calls = {"main": [], "aux": []}
    main_server, main_url = _start_mock_service(calls["main"])
    aux_server, aux_url = _start_mock_service(calls["aux"])
    try:
        yield {"calls": calls, "main_url": main_url, "aux_url": aux_url}
    finally:
        for server in (main_server, aux_server):
            server.shutdown()
            server.server_close()
        llm_transport.close_all_clients()
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def _service_profile(main_url: str, aux_url: str) -> dict:
    return {
        "provider": "Local Gateway", "model": "main-base", "api_key": "",
        "base_url": main_url,
        "connections": [
            {"id": "main", "name": "main", "provider": "Local Gateway",
             "model": "main-base", "api_key": "", "base_url": main_url},
            {"id": "aux", "name": "aux", "provider": "Local Gateway",
             "model": "aux-base", "api_key": "", "base_url": aux_url},
            {"id": "rev", "name": "rev", "provider": "Local Gateway",
             "model": "rev-base", "api_key": "", "base_url": aux_url},
            {"id": "vis", "name": "vis", "provider": "Local Gateway",
             "model": "vis-base", "api_key": "", "base_url": aux_url},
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


def _role_config(profile: dict, *, enable_review: bool) -> EngineConfig:
    config = effective_config(
        EngineConfig(enable_review=enable_review, target_lang="简体中文",
                     auto_term=True, enable_understanding=True,
                     enable_source_cleanup=False),
        profile["connections"], profile["connection_roles"])
    config.connection_models = dict(profile["connection_models"])
    return effective_config(
        config, profile["connections"], profile["connection_roles"])


def _wait_for_job_done(job_id: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = core.load_job_state(job_id) or {}
        if state.get("p2_done") and not core.is_job_worker_alive(job_id):
            return
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish")


def _book(tmp_path: Path) -> Path:
    book = tmp_path / "book.txt"
    book.write_text(
        "Ecological succession shapes the first paragraph.\n\n"
        "The second paragraph cites the protocol [12] and keeps it readable.\n\n"
        "The third paragraph discusses monitoring and repeats the term.\n",
        encoding="utf-8")
    return book


def _run_cli(args: list[str], *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(root) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env["FOLITH_OUTPUT_DIR"] = str(data_dir)
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args], cwd=str(root), env=env,
        capture_output=True, text=True, encoding="utf-8", check=False)


def test_actual_calls_honor_role_model_overrides_for_standard_and_precise(
        tmp_path, monkeypatch, mock_role_services):
    book = _book(tmp_path)
    profile = _service_profile(
        mock_role_services["main_url"], mock_role_services["aux_url"])
    calls = mock_role_services["calls"]
    for preset in ("standard", "precise"):
        for bucket in calls.values():
            bucket.clear()
        data_dir = tmp_path / f"cli-{preset}"
        _write_profile(data_dir, profile)
        monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None

        # Dry-run discloses the exact resolved roles without touching the endpoints.
        plan = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset=preset,
            dry_run=True)["plan"]
        assert plan["roles"]["translation"]["model"] == "main-override"
        assert plan["roles"]["auxiliary"]["model"] == "aux-override"
        assert plan["roles"]["reviewer"]["model"] == "rev-override"
        assert plan["roles"]["auxiliary"]["base_url"] == mock_role_services["aux_url"]
        assert calls["main"] == [] and calls["aux"] == []

        if preset == "precise":
            monkeypatch.setattr(
                core._review_gate, "should_run_independent_review",
                lambda _signals: (True, "forced_test"))
        result = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset=preset,
            dry_run=False)
        assert result["status"] == "completed"
        assert calls["main"], preset
        assert {call["model"] for call in calls["main"]} == {"main-override"}
        assert {call["model"] for call in calls["aux"]} >= {"aux-override"}
        review_calls = [call for call in calls["aux"]
                        if "独立的翻译审校专家" in call["system"]]
        if preset == "precise":
            assert review_calls and {call["model"] for call in review_calls} == {
                "rev-override"}
            assert any(call["model"] == "rev-override" for call in calls["aux"])
        else:
            assert not review_calls
            assert all(call["model"] != "rev-override" for call in calls["aux"])

        state = core.load_job_state(result["job_id"])
        assert state["pipeline_config"]["translator"]["model"] == "main-override"
        assert state["pipeline_config"]["reviewer"]["model"] == "rev-override"
        assert state["reviewer_config"]["model"] == "rev-override"
        assert state["auxiliary_config"]["model"] == "aux-override"
        assert state["auxiliary_config"]["base_url"] == mock_role_services["aux_url"]


def test_gui_start_uses_same_role_models_on_actual_calls_and_saved_state(
        tmp_path, monkeypatch, mock_role_services):
    book = _book(tmp_path)
    profile = _service_profile(
        mock_role_services["main_url"], mock_role_services["aux_url"])
    calls = mock_role_services["calls"]
    for preset, enable_review in (("standard", False), ("precise", True)):
        for bucket in calls.values():
            bucket.clear()
        data_dir = tmp_path / f"gui-{preset}"
        _write_profile(data_dir, profile)
        monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None
        config = _role_config(profile, enable_review=enable_review)
        imported = adapter.import_documents([str(book)], config)
        job_id = imported[0].job_id
        if enable_review:
            monkeypatch.setattr(
                core._review_gate, "should_run_independent_review",
                lambda _signals: (True, "forced_test"))
        assert adapter.start_job(job_id, book.name, book.read_bytes(), config)
        _wait_for_job_done(job_id)
        assert calls["main"] and {
            call["model"] for call in calls["main"]} == {"main-override"}
        review_calls = [call for call in calls["aux"]
                        if "独立的翻译审校专家" in call["system"]]
        if enable_review:
            assert review_calls and {
                call["model"] for call in review_calls} == {"rev-override"}
        else:
            assert not review_calls
        state = core.load_job_state(job_id)
        assert state["pipeline_config"]["translator"]["model"] == "main-override"
        assert state["pipeline_config"]["reviewer"]["model"] == "rev-override"
        assert state["auxiliary_config"]["model"] == "aux-override"
        assert state["auxiliary_config"]["base_url"] == mock_role_services["aux_url"]


def test_role_connection_overrides_do_not_inherit_saved_forwarding_marker(
        tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    profile = _profile()
    profile["connections"].extend([
        {"id": "marked", "name": "marked", "provider": "Local Gateway",
         "model": "marked-base", "api_key": "", "base_url": LOCAL_MAIN,
         "may_forward": True},
        {"id": "plain", "name": "plain", "provider": "Local Gateway",
         "model": "plain-base", "api_key": "", "base_url": LOCAL_AUX},
    ])
    profile["connection_roles"] = {
        "translation": "marked", "auxiliary": "marked",
        "reviewer": "marked", "vision": "marked",
    }
    _write_profile(data_dir, profile)
    _enable_privacy(data_dir, True)
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    try:
        overridden = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="precise",
            connection="plain", reviewer_connection="plain",
            auxiliary_connection="plain", vision_connection="plain",
            dry_run=True)["plan"]
        assert overridden["blocked_roles"] == []
        assert overridden["roles"]["translation"]["privacy_blocked"] is False
        assert overridden["roles"]["reviewer"]["privacy_blocked"] is False
        assert overridden["roles"]["auxiliary"]["privacy_blocked"] is False

        saved = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文", preset="precise",
            dry_run=True)["plan"]
        assert set(saved["blocked_roles"]) >= {
            "translation", "reviewer", "auxiliary"}
        assert saved["egress"] == "local_declared_forwarding"
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_desktop_continue_rechecks_role_privacy_before_worker(tmp_path, monkeypatch):
    profile = _profile(remote_aux=True)
    config = _role_config(profile, enable_review=False)
    state = core.new_job_state("book.txt")
    state.update(p1_done=True, p2_done=False, paras=["Hello"], pairs=[])
    core.save_job_state("desktop-continue-check", state)
    _enable_privacy(tmp_path, True)
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    started = []
    monkeypatch.setattr(adapter._commands, "continue_job",
                        lambda *a, **k: started.append(a) or True)
    try:
        with pytest.raises(adapter.AdapterError) as blocked:
            adapter.continue_job("desktop-continue-check", config)
        assert "辅助" in str(blocked.value)
        assert started == []
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_application_continue_forwards_role_auxiliary_kwargs(monkeypatch):
    state = core.new_job_state("book.txt")
    monkeypatch.setattr(core, "load_job_state", lambda job: dict(state))
    monkeypatch.setattr(core, "save_job_state", lambda *a, **k: None)
    captured = {}

    def fake_continue(job_id, *, restart_kwargs=None, base_url=None, filename=None):
        captured.update(job_id=job_id, kwargs=restart_kwargs)
        return True

    monkeypatch.setattr(core, "continue_job", fake_continue)
    ok = app_commands.continue_job("job", {
        "provider": "Local Gateway", "model": "main", "api_key": "",
        "translator_base_url": LOCAL_MAIN,
        "auxiliary_provider": "Local Gateway", "auxiliary_model": "aux-override",
        "auxiliary_api_key": "", "auxiliary_base_url": LOCAL_AUX,
    })
    assert ok is True
    assert captured["kwargs"]["auxiliary_model"] == "aux-override"
    assert captured["kwargs"]["auxiliary_base_url"] == LOCAL_AUX


def test_cli_dry_run_doctor_and_errors_never_leak_keys_or_url_credentials(
        tmp_path):
    data_dir = tmp_path / "data"
    key = SECRET + "-key"
    url_user = "relayuser1051"
    url_password = "URLPASSWORD1051"
    url_query = "URLQUERY1051"
    profile = _profile(remote_aux=True)
    profile["connections"][1].update({
        "api_key": key,
        "base_url": (f"https://{url_user}:{url_password}@aux.example.invalid/v1"
                     f"?api_key={url_query}"),
    })
    _write_profile(data_dir, profile)
    book = tmp_path / "book.txt"
    book.write_text(
        "Private source sentence 1051.\n", encoding="utf-8")
    tokens = (key, url_user, url_password, url_query)

    dry_json = _run_cli([
        "run", str(book), "--target", "简体中文", "--dry-run", "--json",
        "--events", "jsonl", "--data-dir", str(data_dir),
    ], data_dir=data_dir)
    assert dry_json.returncode == 0, (dry_json.stdout, dry_json.stderr)
    payload = json.loads(dry_json.stdout)
    aux_role = payload["plan"]["roles"]["auxiliary"]
    assert aux_role["base_url"] == "https://aux.example.invalid/v1"
    assert aux_role["source"] == "saved:connection_roles.auxiliary"
    for token in tokens:
        assert token not in dry_json.stdout + dry_json.stderr

    dry_text = _run_cli([
        "run", str(book), "--target", "简体中文", "--dry-run",
        "--data-dir", str(data_dir),
    ], data_dir=data_dir)
    assert dry_text.returncode == 0, (dry_text.stdout, dry_text.stderr)
    assert "角色 辅助" in dry_text.stdout
    for token in tokens:
        assert token not in dry_text.stdout + dry_text.stderr

    for args in (
        ["doctor", "--json", "--data-dir", str(data_dir)],
        ["doctor", "--data-dir", str(data_dir)],
    ):
        doctor = _run_cli(args, data_dir=data_dir)
        assert doctor.returncode in (0, 1), (doctor.stdout, doctor.stderr)
        assert "辅助" in doctor.stdout
        for token in tokens:
            assert token not in doctor.stdout + doctor.stderr

    _enable_privacy(data_dir, True)
    before = sorted(path.name for path in data_dir.iterdir())
    blocked = _run_cli([
        "run", str(book), "--target", "简体中文", "--json",
        "--events", "jsonl", "--data-dir", str(data_dir),
    ], data_dir=data_dir)
    assert blocked.returncode == 3, (blocked.stdout, blocked.stderr)
    error = json.loads(blocked.stdout)["error"]
    assert error["code"] == "privacy_blocked" and "辅助" in error["message"]
    for token in tokens:
        assert token not in blocked.stdout + blocked.stderr
    assert sorted(path.name for path in data_dir.iterdir()) == before
