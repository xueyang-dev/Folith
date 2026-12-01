"""#647 · 准备面板成本预估的按段批基准（零延迟 mock，调用数与批数）。

背景：`folith/qt/adapter.strategy_estimate` 的系数来自 P7（2026-10-15）那次
**按句组批**的实测（239 段 / 31,775 字符，三种模式各跑一次）。0.8.5 起桌面新
任务默认按自然段组批（#647），批次更大、调用更少，面板若继续用按句批的系数就会
把调用数与耗时估高。

这个脚本用同一份规模的合成书（239 段 / 31,775 字符，确定性生成）和同一套真实
流水线（`core.run_job_pipeline` + 零延迟 `OfflineProvider`）分别在按段、按句两种
组批下跑三种模式，记录：批次数、按角色的调用数、按角色的输入 token（按
``(len(system)+len(user)+3)//4`` 估），以及当前 `strategy_estimate` 的读数与误差。

原始 239 段 OECD 语料不在 git 里（见 `benchmark/translation-efficiency/README.md`），
所以这里用同规模、同字符量的确定性合成书，数值只用于**校准系数**，不代表任何
真实文档的绝对成本。

跑法：``venv/bin/python scripts/estimate_benchmark.py [--json out.json]``
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.application import task_setup  # noqa: E402
from folith.qt import adapter  # noqa: E402
from tests import offline_provider as _offline  # noqa: E402
from tests.offline_provider import OfflineProvider  # noqa: E402

#: 与 P7 基准同规模（239 段 / 31,775 字符）。
TARGET_SEGMENTS = 239
TARGET_CHARS = 31_775

_SUBJECTS = ("The committee", "Regional planners", "The ministry", "Local firms",
             "Researchers at the institute", "The central bank", "Most households")
_VERBS = ("reviewed", "questioned", "expanded", "postponed", "funded", "measured")
_OBJECTS = ("the energy transition plan", "public transport subsidies",
            "the skills programme", "water infrastructure", "digital services",
            "the housing strategy")
_SURNAMES = ("Cordell", "Ashby", "Meridian", "Halden", "Vessey", "Norwood",
             "Pargeter", "Lydgate")

#: OfflineProvider 的调用计数 → 面板预估的三类。
_ROLE_GROUPS = {
    "translation": ("translate", "repair"),
    "auxiliary": ("profile", "digest", "synopsis", "terms", "knowledge"),
    "review": ("review",),
}


def _segment(index: int, length: int) -> str:
    """一段 = 一个句子（按句切分只会得到一段；按段组批同理）。"""
    clauses = [
        f"{_SUBJECTS[index % 7]} {_VERBS[index % 6]} {_OBJECTS[(index * 5) % 6]} "
        f"in {2010 + index % 14}",
        # 每段一个不同的机构名：P7 基准（OECD 长文）几乎每批都会出现新专名，
        # 知识反馈因此频繁触发；没有专名的合成文本会让辅助调用被系统性低估。
        f"a point the {_SURNAMES[index % len(_SURNAMES)]}{index + 1} Institute "
        f"repeated in its evidence note",
        f"paragraph {index + 1} notes that results varied by region and by sector",
        "the second quarter carried most of the change while the first stayed flat",
        "planners asked for a fuller account before the next review",
    ]
    text = clauses[0]
    position = 0
    while len(text) + 2 + len(clauses[(position + 1) % len(clauses)]) <= length:
        position += 1
        text += ", " + clauses[position % len(clauses)]
    text += "."
    # 差几个字符时补一个短从句，保证总字符量可控。
    if len(text) < length:
        text = text[:-1] + " as expected."
    return text


def build_book(segments: int = TARGET_SEGMENTS, chars: int = TARGET_CHARS) -> list[str]:
    """确定性合成书：`segments` 段、合计 `chars` 字符。"""
    average = chars // segments
    texts = [_segment(index, average) for index in range(segments)]
    # 差额只落在最后一段（保持前面各段等长，批次划分更可复现）。
    missing = chars - sum(len(text) for text in texts)
    if missing > 0:
        texts[-1] = _segment(segments - 1, len(texts[-1]) + missing)
        missing = chars - sum(len(text) for text in texts)
    while missing < 0:
        texts[-1] = texts[-1][:-1]
        missing = chars - sum(len(text) for text in texts)
    return texts


_NUMERAL_RE = re.compile(r"\d+(?:[.,]\d+)*")


class _CleanProvider(OfflineProvider):
    """把原文的数字与专名带进译文。

    基类译出的中文里没有数字，确定性检查会给几乎每一段记 ``numeric_integrity``，
    知识反馈于是把所有批次都判成 ``no_accepted_segments``——测出来的辅助调用数
    会比真实任务低一个量级。这个子类只改译文构造，别的一律沿用基类。
    """

    def _sentence(self, sentence: str, index: int) -> str:  # noqa: D401 - 说明见类注释
        # 只回填数字（numeric_integrity 要求），不回填英文专名：中文译文里留下
        # 英文单词会被判成「源语残留」，每个批次都触发一轮修复，调用数就失真了。
        numerals = list(dict.fromkeys(_NUMERAL_RE.findall(sentence or "")))
        if numerals:
            return f"本句提到 {'、'.join(numerals)} 这几个数字，并说明区域与行业的差异。"
        return "本句说明区域与行业的差异。"


def _role_of(system: str, user: str) -> str:
    """按提示词把一次调用归到 OfflineProvider 的角色（与它的分发顺序一致）。"""
    system, user = system or "", user or ""
    if _offline._MARK_TRANSLATOR in system:
        return "repair" if _offline._MARK_REPAIR in user else "translate"
    if _offline._MARK_REVIEWER in system:
        return "review"
    if _offline._MARK_KNOWLEDGE in system:
        return "knowledge"
    if _offline._MARK_PROFILE in system:
        return "profile"
    if _offline._MARK_DIGEST in system:
        return "digest"
    if _offline._MARK_SYNOPSIS in system:
        return "synopsis"
    if _offline._MARK_TERMS in system:
        return "terms"
    return "other"


class CountingProvider:
    """零延迟、确定性的 provider，记录每次调用的角色与提示词 token 估算。"""

    def __init__(self) -> None:
        self.inner = _CleanProvider()
        self.calls: list[dict] = []

    def __call__(self, provider, api_key, model, system_prompt, user_prompt,
                 temperature=0.1, **kwargs):
        reply = self.inner(provider, api_key, model, system_prompt, user_prompt,
                           temperature=temperature, **kwargs)
        prompt_chars = len(system_prompt or "") + len(user_prompt or "")
        self.calls.append({"role": _role_of(system_prompt, user_prompt),
                           "prompt_chars": prompt_chars,
                           "tokens": (prompt_chars + 3) // 4})
        return reply


def _grouped(counts: dict) -> dict:
    return {group: sum(counts.get(name, 0) for name in names)
            for group, names in _ROLE_GROUPS.items()}


def run_preset(preset: str, batch_strategy: str, *, book: list[str]) -> dict:
    """跑一次真实流水线，返回批次、调用与 token 的实测。"""
    text = "\n".join(book) + "\n"
    output_dir = Path(tempfile.mkdtemp(prefix=f"folith-est-{preset}-{batch_strategy}-"))
    previous_output, previous_call = core.OUTPUT_DIR, core.call_llm
    core.OUTPUT_DIR = output_dir
    provider = CountingProvider()
    core.call_llm = provider
    job_id = f"estimate-{batch_strategy}-{abs(hash(preset)) % 10**8}"
    try:
        state = core.new_job_state("estimate-book.txt")
        core.save_job_state(job_id, state)
        core.save_source(job_id, text.encode("utf-8"))
        config = adapter.EngineConfig(provider="自定义中转站", model="m", api_key="k",
                                      base_url="http://127.0.0.1:9/v1",
                                      target_lang="简体中文")
        setup = dict(adapter.task_setup_view(config, job_id))
        setup["strategy"] = dict(task_setup.STRATEGY_PRESETS[preset])
        setup["strategy_preset"] = preset
        setup["delivery"] = dict(task_setup.DELIVERY_PRESET_CONFIGS["standard"])
        adapter.apply_task_setup(config, job_id, setup)
        saved = adapter.load_state(job_id)
        saved.setdefault("pipeline_config", {})["batch_strategy"] = batch_strategy
        core.save_job_state(job_id, saved)
        kwargs = adapter.pipeline_kwargs(config, adapter.load_state(job_id))
        result = core.run_job_pipeline(job_id, "estimate-book.txt", None, **kwargs)
    finally:
        core.OUTPUT_DIR, core.call_llm = previous_output, previous_call

    counts: dict = {}
    tokens: dict = {}
    for call in provider.calls:
        role = call["role"]
        counts[role] = counts.get(role, 0) + 1
        tokens[role] = tokens.get(role, 0) + call["tokens"]
    by_role = _grouped(counts)
    tokens_by_role = {
        group: sum(tokens.get(name, 0) for name in names)
        for group, names in _ROLE_GROUPS.items()}
    total_tokens = sum(tokens.values())
    batch_plan = result.get("batch_plan") or {}
    return {
        "preset": preset,
        "batch_strategy": batch_strategy,
        "segments": len(book),
        "chars": sum(len(text) for text in book),
        "batches": batch_plan.get("batch_count"),
        "plan_batch_size": batch_plan.get("batch_size"),
        "plan_max_batch_chars": batch_plan.get("max_batch_chars"),
        "calls_by_role": by_role,
        "raw_calls": counts,
        "raw_tokens": tokens,
        "tokens_by_role": tokens_by_role,
        "calls": sum(by_role.values()),
        "input_tokens": total_tokens,
        "pairs": len(result.get("pairs") or []),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--presets", default=",".join(task_setup.STRATEGY_PRESETS))
    parser.add_argument("--strategies", default="paragraph,sentence")
    args = parser.parse_args()

    book = build_book()
    presets = [item for item in args.presets.split(",") if item]
    strategies = [item for item in args.strategies.split(",") if item]
    rows = []
    for strategy in strategies:
        for preset in presets:
            row = run_preset(preset, strategy, book=book)
            size = {"segments": row["segments"], "chars": row["chars"]}
            estimated = adapter.strategy_estimate(
                dict(task_setup.STRATEGY_PRESETS[preset], batch_strategy=strategy),
                size["segments"], size["chars"])
            row["estimate"] = estimated
            row["calls_error"] = round(
                (estimated["calls"] - row["calls"]) / max(1, row["calls"]), 3)
            row["tokens_error"] = round(
                (estimated["input_tokens"] - row["input_tokens"])
                / max(1, row["input_tokens"]), 3)
            rows.append(row)
            print(f"{strategy:>9} {preset:>6} | 批次 {row['batches']:>3} "
                  f"({row['plan_batch_size']}/{row['plan_max_batch_chars']}) | "
                  f"调用 实测 {row['calls']:>4} / 预估 {estimated['calls']:>4} "
                  f"({row['calls_error']:+.0%}) | token 实测 {row['input_tokens']:>6} "
                  f"/ 预估 {estimated['input_tokens']:>6} ({row['tokens_error']:+.0%})")

    payload = {"book": {"segments": len(book),
                        "chars": sum(len(text) for text in book)},
               "rows": rows}
    if args.json:
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
