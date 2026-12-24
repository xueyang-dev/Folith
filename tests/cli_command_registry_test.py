"""OC-367 / #1062: CLI commands register once outside entry/schema."""
from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

from folith.cli import entry, init_command, registry
from folith.cli.schema import COMMANDS, command_entries


def test_init_is_registered_and_drives_schema_and_parser():
    assert registry.COMMAND_MODULES["init"] == "folith.cli.init_command"
    assert registry.REGISTERED_COMMANDS["init"] is init_command
    assert init_command.COMMAND == registry.command_schemas()["init"]
    assert COMMANDS["init"] == init_command.COMMAND
    assert command_entries("init") == [{
        "name": "init",
        **init_command.COMMAND,
    }]
    parsed = entry.build_parser().parse_args(["init", "--json"])
    assert parsed.command == "init" and parsed.json is True
    assert "init" in entry.IMPLEMENTED_COMMANDS


def test_entry_dispatches_registered_command_through_registry(monkeypatch):
    calls = []

    def fake_dispatch(ns, json_mode, events=None):
        calls.append((ns.command, json_mode, events))
        return 7

    monkeypatch.setattr(init_command, "dispatch", fake_dispatch)
    ns = argparse.Namespace(command="init", json=True)
    assert entry._dispatch_impl(ns, "init", True, None) == 7
    assert calls == [("init", True, None)]


def test_registry_helpers_delegate_to_registered_module(monkeypatch):
    seen = []
    fake = SimpleNamespace(
        COMMAND={
            "summary": "demo",
            "arguments": [{"name": "--demo", "type": "string"}],
            "result_schema": {"type": "object"},
        },
        add_arguments=lambda child: seen.append(child),
        dispatch=lambda ns, json_mode, events=None: 3,
    )
    monkeypatch.setitem(registry.REGISTERED_COMMANDS, "demo", fake)
    try:
        assert registry.command_schemas()["demo"] == fake.COMMAND
        child = object()
        registry.add_arguments("demo", child)
        assert seen == [child]
        assert registry.add_arguments("init", child) is None
        assert registry.dispatch("demo", object(), True, None) == 3
    finally:
        registry.REGISTERED_COMMANDS.pop("demo", None)


def test_cli_init_json_contract_is_unchanged(tmp_path, capsys):
    data_dir = tmp_path / "registry-init"
    assert entry.main(["init", "--data-dir", str(data_dir), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "init"
    assert payload["data_dir"] == str(data_dir)
    assert payload["created"] is True
