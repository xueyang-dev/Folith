"""F-6: the B-131 nightly state-machine sample is schedule-only.

The property test in ``tests/state_journal_statemachine_test.py`` reads
``FOLITH_STATE_MACHINE_SEEDS`` / ``_STEPS``; the PR tier defaults to 16 × 10.
``full-regression.yml`` must set the large sample only for the nightly
``schedule`` event, and its summary must say how many seeds ran.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "full-regression.yml"
STATEMACHINE_TEST = ROOT / "tests" / "state_journal_statemachine_test.py"


def _workflow() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _env_block() -> str:
    text = _workflow()
    match = re.search(r"(?ms)^env:\n(.*?)(?=^concurrency:)", text)
    assert match, "workflow has no top-level env block before concurrency"
    return match.group(1)


def _env_expression(name: str) -> str:
    match = re.search(rf"^\s*{name}:\s*(.+)$", _env_block(), re.M)
    assert match, f"{name} is not defined in the top-level env block"
    return match.group(1).strip()


def _expr_value(expression: str, event: str) -> str:
    """Evaluate the shape used here: ``event == 'schedule' && 'N' || ''``."""
    if "github.event_name == 'schedule'" not in expression:
        raise AssertionError(f"expression is not schedule-gated: {expression}")
    values = re.findall(r"&&\s*'([^']*)'", expression)
    return values[0] if event == "schedule" else ""


def test_the_nightly_schedule_still_exists():
    text = _workflow()
    assert re.search(r"(?m)^\s{2}schedule:\s*$", text)
    assert '- cron: "10 3 * * *"' in text


def test_the_switch_is_defined_once_at_workflow_level():
    text = _workflow()
    for name in ("FOLITH_STATE_MACHINE_SEEDS", "FOLITH_STATE_MACHINE_STEPS"):
        # Only the top-level definition, not the shell `${VAR:-default}` fallback.
        assert len(re.findall(rf"(?m)^\s*{name}:\s", text)) == 1, name
    assert text.index("env:") < text.index("jobs:")


def test_schedule_gets_100_seeds_by_30_steps():
    assert _expr_value(_env_expression("FOLITH_STATE_MACHINE_SEEDS"),
                       "schedule") == "100"
    assert _expr_value(_env_expression("FOLITH_STATE_MACHINE_STEPS"),
                       "schedule") == "30"


def test_push_dispatch_and_call_keep_the_pr_default():
    for event in ("push", "workflow_dispatch", "workflow_call"):
        assert _expr_value(_env_expression("FOLITH_STATE_MACHINE_SEEDS"),
                           event) == ""
        assert _expr_value(_env_expression("FOLITH_STATE_MACHINE_STEPS"),
                           event) == ""


def test_summary_prints_the_sample_size():
    text = _workflow()
    assert "Report the state-machine sample size" in text
    assert "GITHUB_STEP_SUMMARY" in text
    assert "FOLITH_STATE_MACHINE_SEEDS:-16" in text
    assert "FOLITH_STATE_MACHINE_STEPS:-10" in text
    assert "- seeds: **${SEEDS}**" in text
    assert "- steps: **${STEPS}**" in text
    assert 'event: ${{ github.event_name }}' in text


def test_the_property_test_uses_the_same_names_and_pr_defaults():
    text = STATEMACHINE_TEST.read_text(encoding="utf-8")
    assert 'SEEDS_ENV = "FOLITH_STATE_MACHINE_SEEDS"' in text
    assert 'STEPS_ENV = "FOLITH_STATE_MACHINE_STEPS"' in text
    assert "PR_SEEDS = 16" in text
    assert "PR_STEPS = 10" in text
