from __future__ import annotations

import os
import shlex
import subprocess

import pytest

from folith.command_line import format_cli, shell_token


@pytest.mark.parametrize("path", [
    r"C:\Work 数据\folio thread\data",
    r"C:\工作区\张三\数据 目录",
    r"C:\Program Files\FolioThread\data",
])
def test_windows_shell_token_uses_list2cmdline_and_keeps_backslashes(path):
    token = shell_token(path, platform="nt")
    assert token == subprocess.list2cmdline([path])
    assert "\\" in token
    assert token == path or token.startswith('"') and token.endswith('"')


def test_windows_format_cli_quotes_data_dir_for_copy_paste():
    data_dir = r"C:\工作区\张三\数据 目录"
    command = format_cli("connections", "test", "--json", data_dir=data_dir,
                         platform="nt")
    assert command == (
        'folith connections test --json --data-dir "C:\\工作区\\张三\\数据 目录"'
    )
    assert command.split(" --data-dir ", 1)[1] == subprocess.list2cmdline([data_dir])


@pytest.mark.parametrize("value", [
    "/tmp/数据 目录",
    "/tmp/it's data",
    "plain",
])
def test_posix_shell_token_output_is_unchanged(value):
    token = shell_token(value, platform="posix")
    assert token == shlex.quote(value)
    assert format_cli("status", "job 1", "--json", data_dir=value,
                      platform="posix") == " ".join([
                          "folith", "status", shlex.quote("job 1"), "--json",
                          "--data-dir", shlex.quote(value),
                      ])


def test_shell_token_defaults_to_active_platform(monkeypatch):
    path = r"C:\工作区\张三\数据 目录"
    if os.name == "nt":
        assert shell_token(path) == subprocess.list2cmdline([path])
    else:
        assert shell_token(path) == shlex.quote(path)
    monkeypatch.setattr(os, "name", "nt")
    assert shell_token(path) == subprocess.list2cmdline([path])
    monkeypatch.setattr(os, "name", "posix")
    assert shell_token(path) == shlex.quote(path)
