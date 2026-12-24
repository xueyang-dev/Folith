"""自定义批次大小：取值格式、折算成引擎参数、以及「需要多大上下文的模型」的估算。

任务里仍然只有一个字段 ``batch_profile``：三个预设存预设名（保守 / 均衡 / 快速），
自定义存 ``custom:<字符数>``。单一字段不会出现「档位说一套、字符数说另一套」；
旧版本读到不认识的值会退回「保守」，任务照样能打开。

本模块不依赖任何界面库，也不导入 core。
"""
from __future__ import annotations

from typing import Any, Mapping, Tuple

#: 滑块范围。上限取 8000：翻译请求不是流式的，单次最多等 180 秒
#: （``llm_transport.OPENAI_TIMEOUT``），再大时带思考的模型容易超时整批重来。
MIN_CHARS = 1200
MAX_CHARS = 8000
STEP_CHARS = 400

CUSTOM_PREFIX = "custom:"

#: 每多少字符折一段：与预设 均衡 4800/6、快速 6400/8 同一比例。
_CHARS_PER_ITEM = 800
_MIN_ITEMS = 4

#: 一次请求里原文以外的输入（指令、术语、前后文），按上限折成 token。
_OVERHEAD_TOKENS = 5000
#: 译文 token 相对原文 token 的倍数，以及思考内容相对译文的倍数。
#: 实测开思考时约八成输出是思考内容，所以留四倍余量。
_OUTPUT_RATIO = 1.3
_THINKING_RATIO = 4.0

#: 原文每个 token 大约几个字符，键是 ISO 639-2 代码（``source_languages.ocr_code`` 的前三位）。
#: 没列出的语言按拉丁字母算。
_CHARS_PER_TOKEN = {
    "chi": 1.0, "jpn": 1.0, "kor": 1.0,
    "ara": 2.5, "fas": 2.5, "heb": 2.5, "rus": 2.5, "uig": 2.5, "ukr": 2.5, "urd": 2.5,
}
_LATIN_CHARS_PER_TOKEN = 4.0

_CONTEXT_STEPS_K = (16, 32, 64, 128, 200)


def clamp_chars(value: Any) -> int:
    """落到滑块的刻度上；读不懂的值按最小档。"""
    try:
        chars = int(value)
    except (TypeError, ValueError):
        return MIN_CHARS
    steps = round((chars - MIN_CHARS) / STEP_CHARS)
    return max(MIN_CHARS, min(MAX_CHARS, MIN_CHARS + steps * STEP_CHARS))


def custom_profile(chars: Any) -> str:
    return f"{CUSTOM_PREFIX}{clamp_chars(chars)}"


def custom_chars(profile: Any) -> int | None:
    """``custom:3600`` → 3600；预设名或坏值 → ``None``。"""
    text = str(profile or "").strip()
    raw = text[len(CUSTOM_PREFIX):] if text.startswith(CUSTOM_PREFIX) else ""
    return clamp_chars(raw) if raw.isascii() and raw.isdigit() else None


def params_for(profile: Any, presets: Mapping[str, Mapping[str, Any]]) -> Tuple[int, int] | None:
    """``(batch_size, max_batch_chars)``；既不是预设也不是合法自定义值时 ``None``。"""
    preset = presets.get(str(profile or "").strip())
    if preset:
        return int(preset["batch_size"]), int(preset["max_batch_chars"])
    chars = custom_chars(profile)
    if chars is None:
        return None
    return max(_MIN_ITEMS, round(chars / _CHARS_PER_ITEM)), chars


def profile_for_chars(chars: Any, presets: Mapping[str, Mapping[str, Any]]) -> str:
    """滑到某个预设的字符数上就是那个预设，否则是自定义值。"""
    chars = clamp_chars(chars)
    for key, preset in presets.items():
        if int(preset["max_batch_chars"]) == chars:
            return key
    return custom_profile(chars)


def recommended_context_k(chars: int, language_code: str = "") -> int:
    """一次请求大约需要多大上下文的模型（单位 K，向上取到常见规格）。

    是估算：原文 + 固定输入 + 译文 + 思考余量。
    """
    code = str(language_code or "").lower()[:3]
    source = int(chars) / _CHARS_PER_TOKEN.get(code, _LATIN_CHARS_PER_TOKEN)
    # 中日韩原文已经按一字一个 token 算，译文不再放大。
    output = source * (1.0 if _CHARS_PER_TOKEN.get(code) == 1.0 else _OUTPUT_RATIO)
    need = _OVERHEAD_TOKENS + source + output * (1 + _THINKING_RATIO)
    for step in _CONTEXT_STEPS_K:
        if need <= step * 1000:
            return step
    return _CONTEXT_STEPS_K[-1]
