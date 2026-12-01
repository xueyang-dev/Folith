"""文档画像：确定性分布式采样 + LLM 结构化画像 + 校验与降级。

规约（目标文档）：
- 使用全文的分布式样本（长文至少覆盖开头、中部、结尾），不只取开头；
- 模型输出必须是结构化 JSON 并经过 validate；
- 失败时保留 warning 并允许人工填写，绝不静默伪造画像结果；
- 不阻断翻译（快速模式下失败也可继续）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import models
from .request_control import get_request_controller as _get_request_controller

MIN_PARAS_FOR_WINDOWS = 3
DEFAULT_WINDOWS = 3
DEFAULT_CHARS_PER_WINDOW = 2500


def distributed_sample(
    paragraphs: List[str],
    n_windows: int = DEFAULT_WINDOWS,
    chars_per_window: int = DEFAULT_CHARS_PER_WINDOW,
) -> List[Dict[str, Any]]:
    """分布式采样：返回覆盖首、中、尾的窗口。

    每项：{"window": i, "start_segment": s, "end_segment": e, "text": str}。
    段落很少（< n_windows）时退化为全量采样，但窗口字段仍如实标注。
    """
    if not paragraphs:
        return []
    n = len(paragraphs)
    if n < MIN_PARAS_FOR_WINDOWS:
        return [{"window": 0, "start_segment": 0, "end_segment": n - 1,
                 "text": "\n".join(paragraphs)}]

    windows = []
    # 均匀切分段落空间，保证首/中/尾都被覆盖。窗口起点仍是原公式
    # ``round(i * (n - 1) / (k - 1))``，所以首窗在 0、中窗在书的中部、末窗的
    # 起点恰好是 n - 1 —— 但末窗改为**从书末往前收**：旧实现从起点往后收，
    # 起点与终点都等于 n - 1，尾窗只采到 1 段，而不是一个满预算的尾窗（#672 第 4 点）。
    edges = sorted({round(i * (n - 1) / max(1, n_windows - 1))
                    for i in range(max(1, n_windows))})
    previous_end = -1
    for i, start in enumerate(edges):
        # 只有"多个窗口里的最后一个"锚到书末；单窗口保持历史上"从开头取"的形状。
        last = i + 1 >= len(edges) and len(edges) > 1
        if last:
            # 下界卡在上一窗结束之后，两个窗口不重叠；从末尾往前收，既覆盖到
            # 真正的结尾，也能凑满字符预算。
            lower = previous_end + 1
            if lower > n - 1:
                lower = n - 1
            text_parts, chars, seg_start, j = [], 0, n - 1, n - 1
            while j >= lower:
                text_parts.append(paragraphs[j])
                chars += len(paragraphs[j])
                seg_start = j
                j -= 1
                if chars >= chars_per_window:
                    break
            if not text_parts:
                seg_start = n - 1
                text_parts = [paragraphs[n - 1]]
            text_parts.reverse()
            seg_end = n - 1
            previous_end = seg_end
        else:
            next_edge = edges[i + 1] if i + 1 < len(edges) else n
            end = max(next_edge - 1, start)
            # 从 start 起收集段落，直到字符上限
            text_parts, chars = [], 0
            seg_start, seg_end = start, start
            for j in range(start, end + 1):
                text_parts.append(paragraphs[j])
                chars += len(paragraphs[j])
                seg_end = j
                if chars >= chars_per_window:
                    break
            previous_end = seg_end
        windows.append({
            "window": i,
            "start_segment": seg_start,
            "end_segment": seg_end,
            "text": "\n".join(text_parts),
        })
    return windows


def _parse_profile_json(text: str) -> Optional[Dict[str, Any]]:
    """宽容解析画像 JSON：剥离 Markdown 代码块与前后解释文字。"""
    if not isinstance(text, str) or not text.strip():
        return None
    candidate = text.strip()
    candidate = re.sub(r"^```(?:json)?\s*", "", candidate, flags=re.DOTALL)
    candidate = re.sub(r"\s*```$", "", candidate, flags=re.DOTALL).strip()
    try:
        obj = json.loads(candidate)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", candidate):
        try:
            obj, _ = decoder.raw_decode(candidate[m.start():])
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _profile_system_prompt(target_lang: str = "") -> str:
    lang_hint = f"（目标语言：{target_lang}）" if target_lang else ""
    return (
        "你是一位严谨的文本分析专家。请对用户提供的文档样本做【文档画像】"
        f"{lang_hint}，输出结构化 JSON，字段如下：\n"
        '{"domain": "学科领域（如 生物学/历史学/计算机科学）",\n'
        ' "subdomain": "细分领域",\n'
        ' "genre": "文本类型（如 学术专著/回忆录/教材/论文）",\n'
        ' "audience": "目标读者",\n'
        ' "register": "语域（如 正式书面语/半正式/口语化）",\n'
        ' "style_constraints": "文体与风格约束（翻译时需要遵守的要点）",\n'
        ' "confidence": 0.0-1.0 之间的置信度数字,\n'
        ' "sections": [{"section_id": "唯一ID", "start_segment": 起始段序号, '
        '"end_segment": 结束段序号, "topic": "主题", "domain": "领域", '
        '"style": "文体"}]}\n'
        "要求：\n"
        "1. 只依据样本中的真实文本，不要臆造；不确定的字段留空字符串，"
        "不要编造具体名词。\n"
        "2. sections 可选：如果样本能可靠看出分节才给出，start/end 必须是"
        "样本中标注的段落序号（从 0 开始）；看不出分节时返回空数组 []。\n"
        "3. 严格输出合法 JSON 对象，不要包含任何解释文字。"
    )


def profile_document(
    paragraphs: List[str],
    provider: str,
    api_key: str,
    model: str,
    target_lang: str = "",
    call_llm: Optional[Callable] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[Optional[models.DocumentProfile], List[str]]:
    """生成文档画像。返回 (profile, warnings)。

    失败/校验不过时返回 (None, [warning...])，由调用方决定降级策略；
    绝不返回伪造的“成功”画像。
    """
    warnings: List[str] = []
    samples = distributed_sample(paragraphs)
    if not samples:
        return None, ["文档画像失败：无文本样本"]

    # 拼样本时明确标注窗口与段落区间，便于模型给出可校验的 section 边界
    sample_text = "\n\n".join(
        f"【样本 {w['window'] + 1}，段落 {w['start_segment']}-{w['end_segment']}】\n{w['text']}"
        for w in samples
    )
    sys_prompt = _profile_system_prompt(target_lang)
    if call_llm is None:
        import core
        call_llm = core.call_llm

    # 限流走全进程共享的 provider 闸门。这条路径以前是自己 `sleep(10)`，
    # 那是同一限流问题的第二套实现：它既不知道正文翻译刚刚被限流，
    # 也不会把自己的限流告诉别人，于是同一个 provider 被反复同时冲击。
    controller = _get_request_controller(provider, model)

    last_err = "模型未返回内容"
    request_text = sample_text
    for _attempt in range(3):
        try:
            controller.acquire(cancel_check)
            res = call_llm(provider, api_key, model, sys_prompt, request_text, temperature=0.1)
            controller.note_success()
            raw = _parse_profile_json(res)
            if raw is None:
                last_err = "返回内容不是合法 JSON 对象"
                request_text = sample_text + "\n\n上次输出不是合法 JSON 对象。请重新分析样本，只输出完整 JSON 对象，不要解释。"
                continue
            profile = models.normalize_document_profile(raw)
            problems = models.validate_document_profile(profile)
            if problems and not profile.get("domain"):
                # 关键字段缺失视为画像失败（不静默伪造）
                last_err = "画像缺少关键字段：" + "；".join(problems)
                request_text = sample_text + "\n\n上次画像校验失败：" + last_err + "。请根据样本重新输出完整 JSON 对象。"
                continue
            for p in problems:
                warnings.append(f"文档画像提示：{p}")
            return profile, warnings
        except Exception as e:
            from .workflow_errors import raise_if_fatal
            raise_if_fatal(e)
            raw_error = str(e)
            if "任务已请求取消" in raw_error or "请求取消" in raw_error:
                raise RuntimeError("任务已请求取消") from e
            provider_status = {"status": "unknown"}
            try:
                from folith.engine.llm_provider import (
                    persisted_auxiliary_failure, provider_error_status)
                provider_status = provider_error_status(e)
                # 未分类的远端回包不再把原文写进画像警告。限流/额度仍用分类文案。
                last_err = persisted_auxiliary_failure(
                    e, api_key=api_key, stage="document_profile")
            except Exception:  # pragma: no cover - defensive import fallback
                last_err = f"诊断未能生成（{type(e).__name__}）"
            if provider_status.get("status") == "quota_exhausted":
                # 额度用尽不是限流：等多久都不会恢复，再试只会把同一份额度再撞一次，
                # 还把失败推迟到更晚（#49 的真实原因就是这个）。直接如实降级。
                break
            if (provider_status.get("status") == "rate_limited"
                    or "429" in raw_error or "RESOURCE_EXHAUSTED" in raw_error
                    or "rate limit" in raw_error.lower()):
                controller.note_rate_limited()
                continue
            break
    warnings.append(f"文档画像失败（{last_err[:160]}），已跳过；可在 UI 中人工填写。")
    return None, warnings
