"""#473: model-family detection and the non-blocking review-family hint."""

from types import SimpleNamespace

import pytest

from folith import model_family


@pytest.mark.parametrize("provider,model,expected", [
    ("DeepSeek", "deepseek-chat", "deepseek"),
    ("OpenCode Go", "opencode-go/deepseek-v4.1-flash", "deepseek"),
    ("DEEPSEEK", "DeepSeek-V4.1-Flash", "deepseek"),
    ("Custom Relay", "deep-seek-r1", "deepseek"),
    ("Qwen", "qwen2.5-72b-instruct", "qwen"),
    ("Alibaba", "qwen-max", "qwen"),
    ("DashScope", "qwq-32b", "qwen"),
    ("OpenAI", "gpt-4o", "openai"),
    ("Azure OpenAI", "gpt-4.1-mini", "openai"),
    ("OpenAI", "o3-mini", "openai"),
    ("OpenAI", "o1", "openai"),
    ("Anthropic", "claude-3-5-sonnet", "anthropic"),
    ("openrouter", "anthropic/claude-sonnet-4", "anthropic"),
    ("Google", "gemini-2.0-flash", "google"),
    ("Google", "GEMINI-1.5-Pro", "google"),
    ("Zhipu", "glm-4-plus", "zhipu"),
    ("BigModel", "chatglm3", "zhipu"),
    ("Moonshot", "kimi-k2", "moonshot"),
    ("Local Gateway", "llama3.1:8b", "meta"),
    ("Local Gateway", "qwen2.5-coder:7b", "qwen"),
    ("xAI", "grok-3", "xai"),
    ("Baidu", "ernie-4.0", "baidu"),
    ("ByteDance", "doubao-pro", "bytedance"),
    ("MiniMax", "abab6.5", "minimax"),
    ("Tencent", "hunyuan-pro", "tencent"),
    ("Mistral", "mixtral-8x7b", "mistral"),
])
def test_model_family_is_table_driven(provider, model, expected):
    assert model_family.model_family(provider, model) == expected


def test_unknown_family_is_empty_so_no_hint_fires():
    assert model_family.model_family("Custom Relay", "house-model-v1") == ""
    assert model_family.model_family("", "") == ""


def test_same_family_handles_versions_prefixes_and_case():
    assert model_family.same_family(
        {"provider": "DeepSeek", "model": "deepseek-v4.1-flash"},
        {"provider": "OpenCode Go",
         "model": "opencode-go/deepseek-v4.1-flash"})
    assert model_family.same_family(
        {"provider": "OpenAI", "model": "gpt-4o"},
        {"provider": "OpenAI", "model": "o3-mini"})
    assert not model_family.same_family(
        {"provider": "DeepSeek", "model": "deepseek-v3"},
        {"provider": "Qwen", "model": "qwen-max"})
    assert not model_family.same_family(
        {"provider": "Custom", "model": "house-model"},
        {"provider": "Custom", "model": "house-model"})


def _candidate(provider, model, label, family_expected=""):
    return {"provider": provider, "model": model, "label": label,
            "base_url": ""}


def test_cross_family_suggestion_uses_only_configured_models():
    candidates = [
        _candidate("DeepSeek", "deepseek-chat", "Translation (DeepSeek)"),
        _candidate("Qwen", "qwen-max", "B. Qwen connection"),
        _candidate("Anthropic", "claude-3-5-sonnet", "A. Claude connection"),
        _candidate("Custom", "house-model", "Unknown family"),
    ]
    suggestion = model_family.cross_family_suggestion("deepseek", candidates)
    assert suggestion["model"] == "claude-3-5-sonnet"
    assert suggestion["family"] == "anthropic"
    assert suggestion["label"] == "A. Claude connection"


def test_cross_family_suggestion_returns_none_without_an_alternative():
    same = [_candidate("DeepSeek", "deepseek-chat", "DeepSeek")]
    assert model_family.cross_family_suggestion("deepseek", same) is None
    unknown = [_candidate("Custom", "house-model", "House")]
    assert model_family.cross_family_suggestion("deepseek", unknown) is None


def test_hint_shows_family_and_cross_family_suggestion():
    translator = {"provider": "DeepSeek", "model": "deepseek-v4.1-flash"}
    reviewer = {"provider": "DeepSeek", "model": "deepseek-chat"}
    candidates = [_candidate("Qwen", "qwen-max", "Qwen connection")]
    hint = model_family.review_family_hint(translator, reviewer, candidates)
    assert hint["show"] is True
    assert hint["family"] == "deepseek"
    assert hint["family_label"] == "DeepSeek"
    assert hint["suggestion"]["model"] == "qwen-max"


def test_hint_explains_when_no_cross_family_model_is_configured():
    translator = {"provider": "DeepSeek", "model": "deepseek-v4.1-flash"}
    reviewer = {"provider": "DeepSeek", "model": "deepseek-chat"}
    hint = model_family.review_family_hint(
        translator, reviewer,
        [_candidate("DeepSeek", "deepseek-chat", "DeepSeek")])
    assert hint["show"] is True
    assert hint["suggestion"] is None


def test_unknown_family_never_shows_the_hint():
    hint = model_family.review_family_hint(
        {"provider": "Custom", "model": "house-model"},
        {"provider": "Custom", "model": "house-model"},
        [_candidate("Qwen", "qwen-max", "Qwen")])
    assert hint["show"] is False
    assert hint["suggestion"] is None


def test_hint_for_config_reads_connections_and_inheritance():
    config = SimpleNamespace(
        provider="DeepSeek", model="deepseek-v4.1-flash", base_url="",
        reviewer_mode="separate", reviewer_provider="OpenCode Go",
        reviewer_model="opencode-go/deepseek-v4.1-flash",
        reviewer_base_url="",
        connections=[
            {"provider": "Qwen", "model": "qwen-max",
             "models": ["qwen-plus"], "name": "Qwen connection"},
        ])
    hint = model_family.hint_for_config(config)
    assert hint["show"] is True
    assert hint["reviewer_inherited"] is False
    assert hint["suggestion"]["model"] == "qwen-max"

    config.reviewer_mode = "same"
    config.reviewer_provider = ""
    config.reviewer_model = ""
    inherited = model_family.hint_for_config(config)
    assert inherited["show"] is True
    assert inherited["reviewer_inherited"] is True
    assert inherited["suggestion"]["model"] == "qwen-max"
