"""#650 · 精细（学术增强）预设的审校语义：文案与运行态一致。

问题：预设把「审校」写成了「每一段再由模型独立审校」，而运行态默认是
`risk_selective`——规则检查通过、没被判为风险的批次会以 `skipped_low_risk`
跳过独立审校。用户按文案理解，会以为每一段都被审过。

本版采用 issue 给的第二条路：把文案改成「被判为有风险的批次」，并在文档里写明
如何要求全量审校（`review_mode = "always"`）。用例钉三件事：

1. 预设摘要不再承诺逐段审校，且七套语言目录都有这条文案；
2. 运行态的解析优先级与默认值（显式 > pipeline_config > state > 默认 risk_selective）；
3. 预设的 `enable_review` 与解析出来的 mode 组合是「开启审校、风险路由」，文案如实描述。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith import review_gate  # noqa: E402
from folith.application import task_setup  # noqa: E402

LOCALES = sorted((ROOT / "folith" / "resources" / "locales").glob("qt-*.json"))
THOROUGH = "学术增强"

#: 这些用例要钉的是真实默认值；conftest 把 DEFAULT_REVIEW_MODE 固定成 always
#: 供旧流水线用例使用，这里显式选回真实默认（与 review_gate_test 同一做法）。
pytestmark = pytest.mark.default_review_mode


def test_the_thorough_summary_describes_risk_routed_review():
    summary = task_setup.STRATEGY_PRESET_SUMMARIES[THOROUGH]
    assert "风险" in summary, summary
    assert "每一段" not in summary, "预设摘要不得再承诺逐段审校"
    assert "Every segment" not in summary


def test_every_locale_carries_the_new_summary_and_drops_the_old_claim():
    summary = task_setup.STRATEGY_PRESET_SUMMARIES[THOROUGH]
    old_claim = "每一段再由模型独立审校，并锁定已确认术语"
    missing = []
    for path in LOCALES:
        data = json.loads(path.read_text(encoding="utf-8"))
        if summary not in data:
            missing.append(path.name)
        assert old_claim not in data, f"{path.name} 还留着旧文案"
    assert not missing, missing


def test_the_runtime_default_is_risk_selective():
    assert review_gate.DEFAULT_REVIEW_MODE == review_gate.REVIEW_MODE_RISK_SELECTIVE
    assert review_gate.resolve_review_mode() == review_gate.REVIEW_MODE_RISK_SELECTIVE


@pytest.mark.parametrize("explicit,pipeline,state,expected", [
    ("always", None, None, "always"),
    ("always", {"review_mode": "risk_selective"}, {"review_mode": "risk_selective"}, "always"),
    (None, {"review_mode": "always"}, {"review_mode": "risk_selective"}, "always"),
    (None, None, {"review_mode": "always"}, "always"),
    (None, None, {"review_mode": "risk_selective"}, "risk_selective"),
    ("nonsense", None, None, "risk_selective"),
])
def test_resolution_precedence(explicit, pipeline, state, expected):
    assert review_gate.resolve_review_mode(explicit, pipeline, state) == expected


def test_the_preset_enables_review_but_stays_risk_routed():
    """预设开审校，但模式仍是风险路由——这正是文案必须写「风险批次」的原因。"""
    preset = task_setup.STRATEGY_PRESETS[THOROUGH]
    assert preset["enable_review"] is True
    assert review_gate.resolve_review_mode(None, {}, {"strategy_preset": THOROUGH}) \
        == review_gate.REVIEW_MODE_RISK_SELECTIVE
