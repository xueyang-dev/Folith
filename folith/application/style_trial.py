"""试译对比：同一段原文译两遍，一版用学到的文风，一版不用（#1223）。

两版的模型、术语和自定规则完全相同，只差文风。译文只显示，不写进任务、
翻译记忆或项目设置。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Sequence

import core
from folith import project as project_core, project_style, style_profile, terminology
from folith.application.settings import DEFAULT_STYLE_RULES
from folith.engine import projects
from folith.learned_style import measures, prompt, store, traits

MAX_SOURCE_CHARS = 2000
MAX_DIFFERENCES = 3


@dataclass(frozen=True)
class Trial:
    """``styled`` / ``plain`` 是两版译文；``differences`` 是数得出差别的特点。"""

    source: str
    styled: str
    plain: str
    trait_key: str = ""
    differences: Sequence[Mapping[str, Any]] = field(default_factory=tuple)


def paragraphs(source: Any) -> List[str]:
    return [" ".join(line.split()) for line in str(source or "").splitlines() if line.strip()]


def _base_rules(genre: str, direction: Mapping[str, str], config: Any) -> str:
    """和新任务一样：默认风格按文本类型换成小说或论文的写法，用户改过的默认风格原样使用。"""
    chosen = str(getattr(config, "style_rules", "") or DEFAULT_STYLE_RULES)
    profile = {measures.FICTION: "literary", measures.ACADEMIC: "academic"}.get(genre)
    if profile and chosen.strip() == DEFAULT_STYLE_RULES.strip():
        return style_profile.profile_to_rules({"selected": profile}, target_lang=direction["target_lang"],
                                              source_lang=direction["source_lang"])
    return chosen


def _genre(index: Mapping[str, Any]) -> str:
    """参考资料里字数最多的文本类型。"""
    sizes: Dict[str, int] = {}
    for source in index["sources"]:
        if source["enabled"]:
            analysis = source["analysis"]
            sizes[analysis["genre"]] = sizes.get(analysis["genre"], 0) + analysis["units"]
    return max(sizes, key=sizes.__getitem__) if sizes else measures.GENERAL


def _terms(project: Mapping[str, Any], text: str) -> str:
    entries = [dict(entry, status=project_core.INJECTED_STATUS) for entry in project["glossary"]
               if terminology.term_matches(str(entry.get("source") or ""), text)]
    return core.glossary_block(core.normalize_glossary(entries)) if entries else ""


def _translate(texts: List[str], rules: str, reference: str, terms: str, target: str, config: Any) -> str:
    previous = (getattr(core._LLM_CTX, "base_url", None), getattr(core._LLM_CTX, "reasoning_effort", None))
    try:
        core.set_llm_base_url(config.translator_base_url() or None)
        core.set_llm_reasoning_effort(getattr(config, "reasoning_effort", "") or None)
        rows = core.translate_batch(texts, [], [], terms, rules, target, config.provider, config.api_key,
                                    config.model, style_reference=reference)
    finally:
        core._LLM_CTX.base_url, core._LLM_CTX.reasoning_effort = previous
    return "\n".join(core.clean_xml_chars(str(row or "")).strip() for row in rows)


def run(project_id: str, source: str, config: Any, trait_key: str = "") -> Trial:
    """译两遍。``trait_key`` 不为空时，两版只差这一条特点，其余启用的特点两版都用。"""
    problem = config.connection_problem()
    if problem:
        raise ValueError(problem)
    texts = paragraphs(source)
    if not texts:
        raise ValueError("请先选一段原文。")
    if sum(map(len, texts)) > MAX_SOURCE_CHARS:
        raise ValueError(f"试译的原文最多 {MAX_SOURCE_CHARS:,} 个字符，请选短一些的段落。")
    project = project_core.normalize_project(projects.require_project(project_id))
    directory = project_core.project_dir(core.OUTPUT_DIR, project["project_id"])
    direction = projects.project_direction(project)
    target = direction["target_lang"]
    index = store.load(directory)
    prompt.refresh(directory, index, target)
    rows = prompt.trait_rows(index, target, [s for s in index["sources"] if s["enabled"]])
    styled_rows = [row for row in rows if row["enabled"] or row["key"] == trait_key]
    plain_rows = [row for row in styled_rows if row["key"] != trait_key] if trait_key else []
    if not styled_rows or (trait_key and len(plain_rows) == len(styled_rows)):
        raise ValueError("没有启用的特点，两版译文不会有区别。")
    genre = _genre(index)
    base = style_profile.merge_user_style_rules(
        _base_rules(genre, direction, config), project_style.bounded_style_rules(
            project_core.confirmed_style_rules_text(project), project_core.active_style_guide(project)))
    terms = _terms(project, "\n".join(texts))

    def version(chosen: Sequence[Mapping[str, Any]]) -> str:
        rules = style_profile.merge_user_style_rules(base, prompt.requirements_block(chosen))
        return _translate(texts, rules, prompt.reference_block(directory, chosen), terms, target, config)
    with ThreadPoolExecutor(max_workers=2) as pool:
        styled, plain = pool.map(version, (styled_rows, plain_rows))
    wanted = [row for row in styled_rows if not trait_key or row["key"] == trait_key]
    return Trial(source="\n".join(texts), styled=styled, plain=plain, trait_key=trait_key,
                 differences=tuple(differences(styled, plain, wanted, target, genre)))


def differences(styled: str, plain: str, rows: Sequence[Mapping[str, Any]], language: str,
                genre: str) -> List[Dict[str, Any]]:
    """两版里数得出差别、而且用了文风的那版更符合要求的特点，差别大的在前。

    ``styled`` / ``plain`` 是要标出的位置 ``[[起, 止], …]``；平均值类（句长）没有位置可标。
    """
    versions = [measures.analyse([text], language, genre)["measures"] for text in (styled, plain)]
    found = []
    for row in rows:
        base, _, direction = row["key"].rpartition(".")
        parts = [version.get(base) for version in versions]
        if not all(parts):
            continue
        with_style, without = (traits.value_of(p["kind"], p["hits"], p["total"]) for p in parts)
        if with_style == without or not all(p["total"] for p in parts) or (with_style > without) != (direction == "high"):
            continue
        # 比例类特点在“低”方向上，符合要求的是另一半；频率类标出出现的地方。
        inverse = direction == "low" and parts[0]["kind"] == "ratio"
        spans = [measures.occurrences(text, base, language, other=inverse) for text in (styled, plain)]
        found.append({"key": row["key"], "title": row["title"], "styled": spans[0], "plain": spans[1],
                      "gap": abs(with_style - without) / max(with_style, without)})
    return sorted(found, key=lambda item: -item["gap"])[:MAX_DIFFERENCES]


def task_passages(job_id: str) -> Dict[str, Any]:
    """从任务里选段用：``{"name", "passages"}``，只读。"""
    state = core.load_job_state(job_id) or {}
    rows = [str(pair.get("source") or "") for pair in state.get("pairs") or [] if isinstance(pair, dict)]
    rows = rows or [str(text or "") for text in state.get("paras") or []]
    return {"name": str(state.get("filename") or ""),
            "passages": [row for row in rows if 20 <= len(row.strip()) <= MAX_SOURCE_CHARS]}
