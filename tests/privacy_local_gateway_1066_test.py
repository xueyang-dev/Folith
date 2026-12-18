"""#1066: local-gateway forwarding must never be reported as no external egress."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import core
from folith import privacy_mode
from folith.application import cli_run
from folith.model_connections import connection_may_forward, effective_config
from folith.qt import adapter
from folith.qt.engine_config import EngineConfig


LOOPBACK = "http://127.0.0.1:3425/v1"


def _write_gateway(data_dir: Path, *, may_forward=False, base_url=LOOPBACK,
                   marker_key: str = "may_forward") -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    profile = {
        "id": "magpie", "name": "magpie", "provider": "Local Gateway",
        "model": "gateway-model", "api_key": "", "base_url": base_url,
    }
    if may_forward:
        profile[marker_key] = True
    payload = {
        "provider": "Local Gateway", "model": "gateway-model", "api_key": "",
        "base_url": base_url,
        "connections": [profile],
        "connection_roles": {"translation": "magpie"},
        "connection_models": {"translation": "gateway-model"},
    }
    (data_dir / "provider_config.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def _enable_privacy(data_dir: Path, enabled: bool = True) -> None:
    (data_dir / "privacy_mode.json").write_text(
        json.dumps({"enabled": enabled, "disable_id": ""}), encoding="utf-8")
    privacy_mode._CACHE["key"] = None


def test_egress_assessment_is_strict_and_reports_unconfirmed_local_egress():
    local = privacy_mode.egress_assessment("Local Gateway", LOOPBACK)
    assert local["endpoint_local"] is True
    assert local["online"] is True
    assert local["may_forward"] is True
    assert local["forwards_to_cloud"] is False
    assert local["egress"] == "local_endpoint_unconfirmed"
    assert "无法确认" in local["egress_note"]
    assert "不会外发" in local["egress_note"]

    marked = privacy_mode.egress_assessment(
        "Local Gateway", LOOPBACK, may_forward=True)
    assert marked["endpoint_local"] is True
    assert marked["online"] is True
    assert marked["forwards_to_cloud"] is True
    assert marked["egress"] == "local_declared_forwarding"

    # Provider name never makes a non-loopback address local.
    for url in ("http://gateway.example.invalid/v1",
                "http://192.168.1.50:11434/v1",
                "http://localhost.example.invalid/v1",
                "http://127.0.0.1.nip.io/v1"):
        external = privacy_mode.egress_assessment("Local Gateway", url)
        assert external["endpoint_local"] is False, url
        assert external["online"] is True
        assert external["egress"] == "external"
        assert privacy_mode.is_loopback_url(url) is False


def test_privacy_mode_blocks_marked_forwarding_and_keeps_unmarked_local(tmp_path,
                                                                       monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    _write_gateway(tmp_path, may_forward=False)
    _enable_privacy(tmp_path, True)
    try:
        assert privacy_mode.privacy_mode_blocks(
            "translation", provider="Local Gateway", base_url=LOOPBACK) == ""
        assert privacy_mode.privacy_mode_blocks(
            "translation", provider="Local Gateway", base_url=LOOPBACK,
            may_forward=True)
        # External hostnames/LAN never bypass Privacy Mode.
        assert privacy_mode.privacy_mode_blocks(
            "translation", provider="Local Gateway",
            base_url="http://192.168.1.50:11434/v1")
        assert privacy_mode.privacy_mode_blocks(
            "translation", provider="Local Gateway",
            base_url="http://gateway.example.invalid/v1")
        # Reading the configured connection marker works without explicit args.
        assert privacy_mode.privacy_mode_blocks("translation") == ""

        _write_gateway(tmp_path, may_forward=True)
        assert privacy_mode.privacy_mode_blocks("translation")
        assert privacy_mode._configured_may_forward_for_purpose("translation") is True
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_connection_marker_accepts_legacy_alias():
    assert connection_may_forward({"may_forward": True}) is True
    assert connection_may_forward({"forwards_to_cloud": True}) is True
    assert connection_may_forward({"forward_to_cloud": "true"}) is True
    assert connection_may_forward({"may_forward": False}) is False
    assert connection_may_forward({}) is False


def test_cli_local_gateway_dry_run_never_claims_no_external_egress(tmp_path):
    data_dir = tmp_path / "data"
    _write_gateway(data_dir, may_forward=False)
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    old_output = core.OUTPUT_DIR
    try:
        core.OUTPUT_DIR = data_dir
        unmarked = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文",
            connection="magpie", dry_run=True)
        plan = unmarked["plan"]
        assert plan["online"] is True
        assert plan["endpoint_local"] is True
        assert plan["may_forward"] is True
        assert plan["forwards_to_cloud"] is False
        assert plan["egress"] == "local_endpoint_unconfirmed"
        assert "无法确认" in plan["egress_note"]
        assert plan["privacy_blocked"] is False

        _write_gateway(data_dir, may_forward=True)
        _enable_privacy(data_dir, True)
        marked = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文",
            connection="magpie", dry_run=True)
        plan = marked["plan"]
        assert plan["online"] is True
        assert plan["endpoint_local"] is True
        assert plan["forwards_to_cloud"] is True
        assert plan["egress"] == "local_declared_forwarding"
        assert plan["privacy_blocked"] is True

        with pytest.raises(cli_run.CliCommandError) as blocked:
            cli_run.run_job(
                str(book), data_dir, target_lang="简体中文",
                connection="magpie", dry_run=False)
        assert blocked.value.code == "privacy_blocked"
        assert "本机网关" in str(blocked.value) or "转发" in str(blocked.value)
    finally:
        core.OUTPUT_DIR = old_output
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None


def test_cli_local_gateway_external_url_is_external_even_with_provider_name(tmp_path):
    data_dir = tmp_path / "data"
    _write_gateway(data_dir, base_url="http://gateway.example.invalid/v1")
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    old_output = core.OUTPUT_DIR
    try:
        core.OUTPUT_DIR = data_dir
        result = cli_run.run_job(
            str(book), data_dir, target_lang="简体中文",
            connection="magpie", dry_run=True)
        plan = result["plan"]
        assert plan["online"] is True
        assert plan["endpoint_local"] is False
        assert plan["egress"] == "external"
    finally:
        core.OUTPUT_DIR = old_output


def test_cli_connections_add_may_forward_and_desktop_effective_config(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    old_output = core.OUTPUT_DIR
    try:
        core.OUTPUT_DIR = data_dir
        added = cli_run.add_connection(
            data_dir, name="magpie", provider="Local Gateway",
            model="gateway-model", base_url=LOOPBACK, may_forward=True)
        assert added["may_forward"] is True
        rows = cli_run.list_connections(data_dir)
        assert rows[0]["may_forward"] is True
        saved = json.loads((data_dir / "provider_config.json").read_text(
            encoding="utf-8"))
        assert saved["connections"][0]["may_forward"] is True
        config = effective_config(
            EngineConfig(),
            saved["connections"],
            {"translation": saved["connections"][0]["id"]})
        assert config.may_forward is True
    finally:
        core.OUTPUT_DIR = old_output


def test_desktop_start_job_blocks_forwarding_local_gateway(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("book.txt")
    state.update(p1_done=True, p2_done=False, paras=["Hello"], pairs=[])
    core.save_job_state("desktop-gateway", state)
    config = EngineConfig(
        provider="Local Gateway", model="gateway-model", api_key="",
        base_url=LOOPBACK, may_forward=True)
    _enable_privacy(tmp_path, True)
    try:
        with pytest.raises(adapter.AdapterError) as blocked:
            adapter.start_job("desktop-gateway", "book.txt", b"Hello", config)
        assert "本机网关" in str(blocked.value) or "转发" in str(blocked.value)
    finally:
        privacy_mode.set_enabled(False)
        privacy_mode._CACHE["key"] = None
