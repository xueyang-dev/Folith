"""OC-406: 合并匹配优化与改前实现的逐条差分对照（固定种子）。"""
from __future__ import annotations

import copy
import json
import random
import re
from typing import Iterable, List, Optional, Tuple

from folith import models
from folith import terminology as T
from folith import finalization as _finalization
from folith.engine import glossary_ops
from folith.engine._link import core as _c
from folith.engine.glossary_checks import normalize_glossary
from folith.engine.tm_store import state_target_lang


def _legacy_pattern_morph_spans(pattern: "re.Pattern[str]", term: str, text: str,
                                exact_forms: Optional[Iterable[str]] = None
                                ) -> List[Tuple[int, int]]:
    """改前 `_pattern_morph_spans` 原文。"""
    term_key = str(term or "").strip().casefold()
    exact = ({str(form).strip().casefold() for form in exact_forms or ()
              if str(form or "").strip()} if exact_forms else set())
    spans: List[Tuple[int, int]] = []
    for match in pattern.finditer(text):
        matched_key = match.group(0).casefold()
        if exact and matched_key != term_key and matched_key in exact:
            continue
        spans.append((match.start(), match.end()))
    return spans


def _legacy_refresh_segment_term_conflicts(state, *, reopen=False, indexes=None):
    """改前 `_refresh_segment_term_conflicts` 原文（仍走逐条匹配路径）。"""
    from folith import delivery, terminology
    from folith.dynamic_context import section_for_segment
    entries = normalize_glossary(state.get('glossary') or [])
    matcher = terminology.compiled_glossary(entries)
    profile = state.get('document_profile') or {}
    findings = state.setdefault('findings', [])
    detected = {}
    selected = None if indexes is None else set(indexes)
    pairs = list(state.get('pairs') or [])
    for index, pair in enumerate(pairs):
        if selected is not None and index not in selected:
            continue
        target = str(pair.get('target') or '')
        if _c.is_excluded(pair) or not target.strip():
            continue
        section = section_for_segment(profile, index)
        for item in terminology.check_glossary_compliance(
                str(pair.get('source') or ''), target, entries, segment_id=index,
                section_profile={'section_id': section} if section else None,
                entries=entries, matcher=matcher,
                target_lang=state_target_lang(state),
                concept_decisions=state.get("concept_decisions")):
            item['segment_index'] = index
            detected[delivery.finding_id(item)] = item
    # #863：同一源术语多种译法也要在人工修订/重验后同步（不只在翻译阶段扫描）。
    safe_pairs = [
        {"source": "", "target": ""} if _c.is_excluded(pair)
        else {"source": str(pair.get('source') or ''),
              "target": str(pair.get('target') or '')}
        for pair in pairs
    ]
    conflict_entries = entries
    if selected is not None:
        selected_sources = [
            str(pairs[index].get('source') or '') for index in selected
            if 0 <= index < len(pairs)]
        conflict_entries = [
            entry for entry in entries
            if any(terminology.entry_source_hit(entry, source, matcher)
                   for source in selected_sources)]
    conflict_ids = {entry['id'] for entry in conflict_entries}
    sections = profile.get('sections') or []
    for item in terminology.detect_glossary_conflicts(
            safe_pairs, conflict_entries, sections=sections or None,
            concept_decisions=state.get("concept_decisions")):
        index = item.get('segment_id')
        item['segment_index'] = index
        detected[delivery.finding_id(item)] = item
    existing = {}
    existing_conflicts = {}
    for item in findings:
        if (isinstance(item, dict) and item.get('type') == 'glossary'
                and item.get('detector') == 'Terminology QA'
                and not item.get('review_event_id') and not item.get('input_fingerprint')):
            if item.get('conflict'):
                if selected is None or item.get('entry_id') in conflict_ids:
                    existing_conflicts[delivery.finding_id(item)] = item
            elif (selected is None
                  or item.get('segment_index', item.get('segment_id')) in selected):
                existing[delivery.finding_id(item)] = item
    changed = False
    for fid, old in {**existing, **existing_conflicts}.items():
        if fid not in detected and not old.get('resolved'):
            old['resolved'] = True
            old['resolution'] = {'action': 'terminology_revalidated', 'actor': 'system',
                                 'note': '当前译文不再触发该术语规则',
                                 'timestamp': _finalization.now_iso()}
            changed = True
    for fid, item in detected.items():
        old = existing.get(fid) or existing_conflicts.get(fid)
        if old is None:
            findings.append(item)
            changed = True
        elif reopen and old.get('resolved'):
            old.pop('resolved', None)
            old.pop('resolution', None)
            changed = True
    if changed:
        if detected and (state.get('delivery_approved_by_human')
                         or state.get('delivery_status') in ('approved', 'final')):
            _c._invalidate_final_delivery_state(state)
        state['delivery_status'] = delivery.compute_delivery_status(state)
    return changed


def _legacy_refresh_duplicate_term_conflicts(state, *, reopen=False):
    """改前 `_refresh_duplicate_term_conflicts` 原文。"""
    from folith import delivery, terminology
    from folith.workspace_presentation import terminology_duplicates
    entries = normalize_glossary(state.get('glossary') or [])
    by_id = {e['id']: e for e in entries}
    detected = {}
    for candidate in terminology_duplicates(entries):
        left = by_id.get(candidate['left_id'])
        right = by_id.get(candidate['right_id'])
        if not left or not right or left is right or left['behavior'] != 'translate' or right['behavior'] != 'translate':
            continue
        scope = lambda e: 'document' if e.get('scope') in ('', 'global', 'document') else e.get('scope')
        if scope(left) != scope(right) or left['source'].casefold() == right['source'].casefold():
            continue
        if not left['preferred'] or not right['preferred'] or left['preferred'].casefold() == right['preferred'].casefold():
            continue
        identity = json.dumps(sorted((e['id'], e['preferred']) for e in (left, right)), ensure_ascii=False)
        fid = 'term-duplicate-conflict:' + identity
        segment = next((i for i, pair in enumerate(state.get('pairs') or [])
                        if not _c.is_excluded(pair) and any(terminology.entry_matches(e, str(pair.get('source') or '')) for e in (left, right))), None)
        classification = ('规范化后相同' if candidate['kind'] == 'normalized'
                          else '推测相似，仅供人工确认')
        detected[fid] = {
            'finding_id': fid, 'type': 'glossary_duplicate_conflict',
            'severity': 'informational', 'category': 'terminology_consistency',
            'entry_id': left['id'], 'entry_ids': [left['id'], right['id']],
            'segment_index': segment, 'source_span': left['source'],
            'preferred_target': f'{left["preferred"]} / {right["preferred"]}',
            'summary': f'潜在重复术语的译名不同：{left["source"]} / {right["source"]}',
            'explanation': f'源形式{classification}；首选译名分别为「{left["preferred"]}」和「{right["preferred"]}」。相似不代表含义相同。',
            'recommendation': '检查上下文；仅在确认含义相同时合并或统一译名。',
            'reason': f'潜在重复术语「{left["source"]}」和「{right["source"]}」的译名不同',
            'detector': 'Terminology QA', 'diagnostic_version': 1,
        }
    findings = state.setdefault('findings', [])
    existing = {f.get('finding_id'): f for f in findings
                if isinstance(f, dict) and f.get('type') == 'glossary_duplicate_conflict'}
    changed = False
    for fid, old in existing.items():
        if fid not in detected and not old.get('resolved'):
            old['resolved'] = True
            old['resolution'] = {'action': 'terminology_revalidated', 'actor': 'system',
                                 'note': '当前术语表不再出现该候选冲突',
                                 'timestamp': _finalization.now_iso()}
            changed = True
    for fid, item in detected.items():
        old = existing.get(fid)
        if old is None:
            findings.append(item)
            changed = True
        else:
            if old.get('segment_index') != item['segment_index']:
                old['segment_index'] = item['segment_index']
                changed = True
            if reopen and old.get('resolved'):
                old.pop('resolved', None)
                old.pop('resolution', None)
                changed = True
    if changed:
        state['delivery_status'] = delivery.compute_delivery_status(state)
    return changed


def test_pattern_morph_spans_lazy_exact_matches_legacy():
    rng = random.Random(406)
    terms = ["Bennet", "Violet", "City", "AI", "Poetry", "Long Now",
             "Smith's", "模型", "咖啡馆", "York"]
    fillers = ["the", "a", "of", "to", "and", "Bennets", "Bennet's",
               "Bennet’s", "BENNET", "bennet", "Violets", "Violet's",
               "violet's", "poetry", "POETRY", "Poetry", "Smiths",
               "Smith's", "SMITH'S", "Cities", "city", "models", "模型",
               "大模型", "咖啡馆里"]
    for _ in range(120):
        term = rng.choice(terms)
        exact_forms = rng.sample(
            terms + fillers + ["Bennet", "Bennets", "Poetry", "poetry"],
            rng.randint(0, 5))
        if rng.random() < 0.2:
            exact_forms = None
        text = " ".join(rng.choice(fillers) for _ in range(rng.randint(0, 12)))
        pattern = T._term_morph_pattern(term)
        legacy = _legacy_pattern_morph_spans(pattern, term, text, exact_forms)
        assert T._pattern_morph_spans(
            pattern, term, text, exact_forms) == legacy


def _entry(eid, source, target, aliases=(), forbidden=(),
           status="locked", behavior="translate", scope=""):
    return models.normalize_glossary_entry({
        "id": eid, "source": source, "target": target,
        "preferred": target, "status": status, "behavior": behavior,
        "scope": scope, "source_aliases": list(aliases),
        "forbidden": list(forbidden),
    })


def _random_segment_state(rng):
    source_pool = ["Bennet", "Mr. Bennet", "Mrs. Bennet", "Miss Bennet",
                   "Elizabeth", "Violet", "City", "Poetry", "Long Now",
                   "AI", "C#", "Model", "York", "Smith", "咖啡馆",
                   "模型", "大模型", "术语"]
    target_pool = ["贝内特", "先生", "女士", "班纳特", "伊丽莎白",
                   "紫罗兰", "城市", "诗", "长久", "模型", "咖啡馆",
                   "术语", "甲", "乙", "丙", "丁"]
    source_words = source_pool + [
        "Bennets", "Bennet's", "Bennet’s", "BENNET", "Mr. Bennet's",
        "Mrs. Bennet", "Miss Bennet's", "Violets", "Violet's",
        "violet", "POETRY", "poetry", "Cities", "city", "Smiths",
        "Smith's", "Smith’s", "C", "Models", "model", "York's",
        "New York", "咖啡馆里", "模型们", "the", "and", "of",
        "in", "to", "a", "said", "very", "little", "man",
    ]
    entries = []
    for index in range(rng.randint(1, 9)):
        source = rng.choice(source_pool)
        alias_pool = [item for item in source_pool if item != source]
        aliases = rng.sample(alias_pool, rng.randint(0, 2))
        forbidden = rng.sample(target_pool, rng.randint(0, 2))
        entries.append(_entry(
            f"e{index}", source, rng.choice(target_pool),
            aliases=aliases, forbidden=forbidden,
            status=rng.choice(["locked", "locked", "locked",
                               "provisional", "rejected", "candidate"]),
            behavior=rng.choice(["translate", "translate",
                                 "translate", "preserve"]),
            scope=rng.choice(["", "global", "document", "section:s1",
                              "segment:1"])))
    pairs = []
    for _ in range(rng.randint(1, 5)):
        pieces = [rng.choice(source_words)
                  for _ in range(rng.randint(1, 8))]
        source = " ".join(pieces)
        choice = rng.random()
        if choice < 0.15:
            target = ""
        elif choice < 0.35:
            target = rng.choice(source_pool)
        else:
            target = "".join(rng.choice(target_pool)
                             for _ in range(rng.randint(0, 4)))
        pair = {"source": source, "target": target}
        if rng.random() < 0.1:
            pair["excluded"] = True
        pairs.append(pair)
    sections = [{"section_id": "s1", "start_segment": 0,
                 "end_segment": max(0, len(pairs) - 1)}] \
        if rng.random() < 0.6 else []
    return {
        "glossary": entries,
        "pairs": pairs,
        "findings": [],
        "delivery_status": "draft",
        "document_profile": {"sections": sections},
    }


def _refresh_pair(state, *, indexes=None, reopen=False):
    legacy_state = copy.deepcopy(state)
    new_state = copy.deepcopy(state)
    legacy_changed = _legacy_refresh_segment_term_conflicts(
        legacy_state, reopen=reopen, indexes=indexes)
    new_changed = glossary_ops._refresh_segment_term_conflicts(
        new_state, reopen=reopen, indexes=indexes)
    assert new_changed == legacy_changed
    assert new_state["findings"] == legacy_state["findings"]
    assert new_state.get("delivery_status") == legacy_state.get("delivery_status")


def test_refresh_segment_term_conflicts_matches_legacy(monkeypatch):
    monkeypatch.setattr(
        _finalization, "now_iso",
        lambda: "2026-01-01T00:00:00+00:00")
    rng = random.Random(4061)
    for _ in range(80):
        state = _random_segment_state(rng)
        _refresh_pair(state)
        seeded = copy.deepcopy(state)
        if seeded["findings"] and rng.random() < 0.5:
            rng.choice(seeded["findings"])["resolved"] = True
        if rng.random() < 0.5:
            if seeded["pairs"]:
                rng.choice(seeded["pairs"])["target"] = ""
        indexes = None
        if rng.random() < 0.35 and seeded["pairs"]:
            indexes = rng.sample(range(len(seeded["pairs"]) + 1),
                                 rng.randint(0, len(seeded["pairs"])))
        _refresh_pair(seeded, indexes=indexes, reopen=rng.random() < 0.5)


def _random_duplicate_state(rng):
    source_pool = ["Bennet", "bennet", "Bennet!", "Bennet ", "Bennnet",
                   "Bennetx", "Mr. Bennet", "MR. Bennet", "Model",
                   "model", "模 型", "模型", "Smith", "Smith's",
                   "New York", "New-York", "Poetry", "poetry", "C#",
                   "C＃", "AI", "A.I."]
    target_pool = ["贝内特", "班纳特", "模型", "诗", "甲", "乙"]
    entries = []
    for index in range(rng.randint(2, 8)):
        entries.append(_entry(
            f"d{index}", rng.choice(source_pool), rng.choice(target_pool),
            status=rng.choice(["locked", "locked", "provisional",
                               "rejected"]),
            behavior=rng.choice(["translate", "translate", "preserve"]),
            scope=rng.choice(["", "global", "document", "section:s1"])))
    pairs = []
    for _ in range(rng.randint(0, 5)):
        pieces = [rng.choice(source_pool + ["the", "and", "said"])
                  for _ in range(rng.randint(1, 4))]
        pair = {"source": " ".join(pieces),
                "target": rng.choice(target_pool)}
        if rng.random() < 0.1:
            pair["excluded"] = True
        pairs.append(pair)
    return {
        "glossary": entries,
        "pairs": pairs,
        "findings": [],
        "delivery_status": "draft",
    }


def test_refresh_duplicate_term_conflicts_matches_legacy(monkeypatch):
    monkeypatch.setattr(
        _finalization, "now_iso",
        lambda: "2026-01-01T00:00:00+00:00")
    rng = random.Random(4062)
    for _ in range(80):
        state = _random_duplicate_state(rng)
        legacy_state = copy.deepcopy(state)
        new_state = copy.deepcopy(state)
        legacy_changed = _legacy_refresh_duplicate_term_conflicts(legacy_state)
        new_changed = glossary_ops._refresh_duplicate_term_conflicts(new_state)
        assert new_changed == legacy_changed
        assert new_state["findings"] == legacy_state["findings"]
        seeded = copy.deepcopy(legacy_state)
        if seeded["findings"] and rng.random() < 0.5:
            rng.choice(seeded["findings"])["resolved"] = True
        if seeded["pairs"] and rng.random() < 0.5:
            rng.choice(seeded["pairs"])["source"] = "unrelated filler"
        legacy_again = copy.deepcopy(seeded)
        new_again = copy.deepcopy(seeded)
        reopen = rng.random() < 0.5
        legacy_changed = _legacy_refresh_duplicate_term_conflicts(
            legacy_again, reopen=reopen)
        new_changed = glossary_ops._refresh_duplicate_term_conflicts(
            new_again, reopen=reopen)
        assert new_changed == legacy_changed
        assert new_again["findings"] == legacy_again["findings"]
