"""Keep the operator guide executable without starting a translation."""
import re
import shlex
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from folith.cli import build_parser, main  # noqa: E402


def test_cli_skill_examples(capsys):
    guide = ROOT / "skills/folith-cli/SKILL.md"
    examples = re.findall(r"^folith (.+)$", guide.read_text(encoding="utf-8"), re.MULTILINE)
    parser = build_parser()
    commands = set()
    for example in examples:
        args = shlex.split(example)
        # --help exits early, so also parse the complete example to catch stale flags.
        parsed = parser.parse_args(args)
        assert parsed.json, example
        commands.add(parsed.command)
        with pytest.raises(SystemExit) as stopped:
            main([*args, "--help"])
        assert stopped.value.code == 0, example
        assert "--json" in capsys.readouterr().out
    assert {"run", "jobs", "status", "resume", "export", "wait", "doctor"} <= commands
