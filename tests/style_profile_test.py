"""Style Profile 模块测试：预定义风格、结构化推荐降级、规则生成与版本 ID。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from folith import models
from folith import style_profile


def test_profiles_are_predefined_and_closed():
    assert set(style_profile.STYLE_PROFILES) == {
        "academic", "technical", "professional", "literary",
        "legal", "publicity", "general"}
    for pid, meta in style_profile.STYLE_PROFILES.items():
        assert meta["name"] and meta["summary"] and meta["rules"]
        assert "params" in meta


def test_recommendation_normalization_clamps_unknown_style():
    rec = style_profile._normalize_style_recommendation({
        "recommended_style": "not-a-profile",
        "confidence": 5.0,
        "reasons": ["  a  ", "", "b"],
    })
    assert rec["recommended_style"] == "general"
    assert rec["confidence"] == 1.0
    assert rec["reasons"] == ["a", "b"]


def test_quick_profile_falls_back_deterministically():
    paragraphs = ["一段样本。" * 20] * 12

    def broken_llm(*args, **kwargs):
        raise RuntimeError("no llm")

    doc, rec, warnings = style_profile.quick_profile(
        paragraphs, "deepseek", "k", "m", call_llm=broken_llm)
    assert rec["recommended_style"] == "general"
    assert rec["confidence"] == 0.0
    assert any("快速画像失败" in w for w in warnings)
    assert doc == models.default_document_profile()


def test_quick_profile_empty_sample():
    doc, rec, warnings = style_profile.quick_profile(
        [], "deepseek", "k", "m")
    assert rec["recommended_style"] == "general"
    assert any("无可用的文本样本" in w for w in warnings)


def test_quick_profile_explains_insufficient_balance():
    paragraphs = ["一段样本。" * 20] * 12

    def balance_error(*args, **kwargs):
        raise RuntimeError(
            "Error code: 403 - {'code': 'INSUFFICIENT_BALANCE', 'message': '余额不足'}")

    _, _, warnings = style_profile.quick_profile(
        paragraphs, "custom", "k", "m", call_llm=balance_error)
    assert any("余额不足" in warning for warning in warnings)
    assert not any("INSUFFICIENT_BALANCE" in warning for warning in warnings)


def test_profile_to_rules_and_id():
    sel = {"selected": "academic", "adjustments": {"formality": 80}}
    rules = style_profile.profile_to_rules(sel)
    assert "保持正式、克制、客观" in rules
    assert "表达正式度：80/100" in rules
    assert style_profile.style_profile_id(sel) == \
        style_profile.style_profile_id(sel)
    assert style_profile.style_profile_id(sel) != \
        style_profile.style_profile_id({**sel, "selected": "technical"})


def test_general_style_no_longer_contradicts_the_translator_system_prompt():
    """#672 第 5 点：通用风格不再要求「专有名词保留原文」。

    译者系统提示（#648 的 genre-neutral 基线）说的是：专名按术语表/实体提示/
    前文既定译法走，只有明确要求保留的词条才原样保留。通用风格原来那条
    「专有名词、数字、引用标注与 URL 保留原文」与它正面冲突，模型只能二选一。
    """
    general = style_profile.STYLE_PROFILES["general"]
    rules = "；".join(general["rules"])
    assert "专有名词、数字、引用标注与 URL 保留原文" not in rules
    assert "保留原文" not in rules.replace("保留原样", "")
    assert "通行译法" in rules
    # 数字/引用/URL 仍然是「保留原样」，不要连带删掉。
    assert "数字、引用标注与 URL 保留原样" in rules
    rendered = style_profile.profile_to_rules({"selected": "general"})
    assert "专有名词采用通行译法" in rendered
    assert "专有名词、数字、引用标注与 URL 保留原文" not in rendered


def test_profile_to_rules_keeps_recommended_rules():
    """#672 第 5 点：智能画像给的 ``recommended_rules`` 不再被丢掉。"""
    plain = style_profile.profile_to_rules({"selected": "academic"})
    with_list = style_profile.profile_to_rules({
        "selected": "academic",
        "recommended_rules": ["术语统一使用中文全称，首次出现括注英文",
                              "脚注编号跟随原书，不重新编号"],
    })
    assert "术语统一使用中文全称，首次出现括注英文" in with_list
    assert "脚注编号跟随原书，不重新编号" in with_list
    assert with_list.startswith(plain.rstrip("。")), "推荐规则追加在模板规则之后"

    # 结构化形状（``{"rules": [...]}``）同样保留。
    nested = style_profile.profile_to_rules({
        "selected": "academic",
        "recommended_rules": {"rules": ["保留公式编号"], "register": "formal"},
    })
    assert "保留公式编号" in nested
    # 结构化参数不是规则句子，不拼进中文提示。
    assert "register" not in nested

    # 重复、空串、非字符串、超长都不进规则。
    messy = style_profile.profile_to_rules({
        "selected": "general",
        "recommended_rules": ["保留公式编号", "  保留公式编号 ", "", 42,
                              "长" * 500],
    })
    assert messy.count("保留公式编号") == 1
    assert "长" * 500 not in messy


def test_core_write_profile_artifacts(tmp_path):
    import core
    old_dir = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    job_id = "sp000000000000001"
    sel = {"selected": "academic", "source": "accepted", "adjustments": {}}
    try:
        pid = core.write_profile_artifacts(
            job_id, {"domain": "传播学", "confidence": 0.8}, sel)
        assert pid
        root = core.job_dir(job_id)
        assert (root / "document_profile.json").exists()
        style_artifact = (root / "style_profile.json").read_text(encoding="utf-8")
        assert f'"style_profile_id": "{pid}"' in style_artifact
        assert "academic" in style_artifact
    finally:
        core.OUTPUT_DIR = old_dir


def main():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        test_profiles_are_predefined_and_closed()
        test_recommendation_normalization_clamps_unknown_style()
        test_quick_profile_falls_back_deterministically()
        test_quick_profile_empty_sample()
        test_quick_profile_explains_insufficient_balance()
        test_profile_to_rules_and_id()
        test_general_style_no_longer_contradicts_the_translator_system_prompt()
        test_profile_to_rules_keeps_recommended_rules()
        test_core_write_profile_artifacts(Path(tmp))
    print("Style Profile 测试通过 ✅")


if __name__ == "__main__":
    main()
