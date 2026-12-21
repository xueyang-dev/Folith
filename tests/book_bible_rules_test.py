"""#944 step 2: pure in-memory address-rule resolution (no persistence/UI)."""
from __future__ import annotations

import pytest

from folith.book_bible_rules import (
    AddressException,
    AddressRule,
    HardConstraint,
    RelationFact,
    Resolution,
    RuleScope,
    RuleSet,
    SegmentPos,
    resolve,
)


def _pos(chapter: int | None = 7, paragraph: int | None = 1,
         occurrence: int | None = 0) -> SegmentPos:
    return SegmentPos(chapter=chapter, paragraph=paragraph, occurrence=occurrence)


def _demo_relations() -> list[RelationFact]:
    return [
        RelationFact(
            "周衡", "林岚", "哥哥", "older_brother",
            status="approved", version=2, segment=18,
            quote="周衡是林岚的哥哥。",
        ),
        RelationFact(
            "林知夏", "林岚", "妹妹", "younger_sister",
            status="approved", version=1, segment=20,
            quote="林知夏是林岚的妹妹。",
        ),
    ]


def _demo_ruleset(transition_chapter: int) -> RuleSet:
    rules = (
        # 周衡对林岚：全书默认正式称呼；第八章起（或移动前的第七章起）
        # 在哥哥关系中改口为“阿岚”。
        AddressRule(
            status="approved", version=2, addressee="林岚", speaker="周衡",
            usage="address", scope=RuleScope.book(), rendering="林小姐",
            source_segment=18,
        ),
        AddressRule(
            status="approved", version=2, addressee="林岚", speaker="周衡",
            usage="address", relation="哥哥",
            scope=RuleScope.from_chapter(transition_chapter),
            rendering="阿岚", source_segment=21,
        ),
        # 妹妹称呼始终是“姐姐”，不受周衡称谓转折点影响。
        AddressRule(
            status="approved", version=1, addressee="林岚", speaker="林知夏",
            usage="address", relation="妹妹", scope=RuleScope.book(),
            rendering="姐姐", source_segment=20,
        ),
        # 旁白姓名使用“林岚”，与对白称呼 usage 分离。
        AddressRule(
            status="approved", version=1, addressee="林岚", speaker="*",
            usage="narration", scope=RuleScope.book(), rendering="林岚",
            source_segment=2,
        ),
    )
    return RuleSet(rules=rules, relations=tuple(_demo_relations()))


def _would_change(original_text: str, decision: Resolution) -> bool:
    """A sentence is a rewrite suggestion when the production decision differs."""
    return decision.needs_review or decision.rendering != original_text


def test_demo_turning_point_moved_from_chapter_seven_to_eight():
    before = _demo_ruleset(transition_chapter=7)
    after = _demo_ruleset(transition_chapter=8)
    chapter7 = _pos(chapter=7, paragraph=70, occurrence=0)
    chapter8 = _pos(chapter=8, paragraph=90, occurrence=0)

    # 移动前，周衡在第七章已改口；移动后第七章按全书默认应仍是“林小姐”。
    old_c7 = resolve(before, "周衡", "林岚", "address", chapter7)
    assert old_c7.resolved and old_c7.rendering == "阿岚"
    new_c7 = resolve(after, "周衡", "林岚", "address", chapter7)
    assert new_c7.resolved and new_c7.rendering == "林小姐"
    assert new_c7.scope_level == "book"
    assert new_c7.status == "resolved"
    # 原稿第七章写的是旧的“阿岚”，因此该处周衡的称呼变为待改。
    assert _would_change("阿岚", new_c7)
    assert not _would_change("林小姐", new_c7)
    assert new_c7.production_constraint["rendering"] == "林小姐"
    assert new_c7.production_constraint["status"] == "approved"
    assert new_c7.source_segment == 18

    # 第八章对白在移动前后都保持“阿岚”。
    old_c8 = resolve(before, "周衡", "林岚", "address", chapter8)
    new_c8 = resolve(after, "周衡", "林岚", "address", chapter8)
    assert old_c8.rendering == new_c8.rendering == "阿岚"
    assert new_c8.scope_level == "relation_scope"
    assert not _would_change("阿岚", new_c8)

    # 妹妹的称呼与旁白姓名在移动前后、第七/八章都不变。
    for decision in (
        resolve(before, "林知夏", "林岚", "address", chapter7),
        resolve(after, "林知夏", "林岚", "address", chapter7),
        resolve(before, "林知夏", "林岚", "address", chapter8),
        resolve(after, "林知夏", "林岚", "address", chapter8),
    ):
        assert decision.resolved and decision.rendering == "姐姐"
        assert decision.source_segment == 20
        assert not _would_change("姐姐", decision)

    for decision in (
        resolve(before, "旁白", "林岚", "narration", chapter7),
        resolve(after, "旁白", "林岚", "narration", chapter7),
        resolve(before, "旁白", "林岚", "narration", chapter8),
        resolve(after, "旁白", "林岚", "narration", chapter8),
    ):
        assert decision.resolved and decision.rendering == "林岚"
        assert decision.scope_level == "book"
        assert not _would_change("林岚", decision)

    # 未知说话人 / 未知对象 / 缺失用法都待核，不用旁白或默认掩盖。
    for unknown in (None, "", "未知", "unknown"):
        decision = resolve(after, unknown, "林岚", "address", chapter7)
        assert decision.status == "needs_review"
        assert decision.needs_review
        assert decision.rendering is None
        assert decision.production_constraint is None
        assert decision.reason == "missing_speaker"
    assert resolve(after, "周衡", None, "address", chapter7).reason == "missing_addressee"
    assert resolve(after, "周衡", "林岚", "", chapter7).reason == "missing_usage"


def test_scope_precedence_occurrence_paragraph_relation_chapter_book():
    facts = tuple(_demo_relations())
    occurrence = SegmentPos(chapter=8, paragraph=42, occurrence=1)
    rules = [
        AddressRule(
            status="approved", version=2, addressee="林岚", speaker="周衡",
            usage="address", scope=RuleScope.book(), rendering="全书默认",
        ),
        AddressRule(
            status="approved", version=2, addressee="林岚", speaker="周衡",
            usage="address", scope=RuleScope.chapter(8), rendering="章节",
        ),
        AddressRule(
            status="approved", version=2, addressee="林岚", speaker="周衡",
            usage="address", relation="哥哥",
            scope=RuleScope.from_chapter(8), rendering="关系与范围",
        ),
        AddressRule(
            status="approved", version=2, addressee="林岚", speaker="周衡",
            usage="address", scope=RuleScope.paragraph(42), rendering="段落",
        ),
        AddressRule(
            status="approved", version=2, addressee="林岚", speaker="周衡",
            usage="address", scope=RuleScope.occurrence(at=occurrence),
            rendering="单次出现",
        ),
    ]
    ruleset = RuleSet(rules=tuple(rules), relations=facts)

    assert resolve(ruleset, "周衡", "林岚", "address", occurrence).rendering == "单次出现"
    assert resolve(ruleset, "周衡", "林岚", "address", occurrence).scope_level == "occurrence"

    paragraph_pos = SegmentPos(chapter=8, paragraph=42, occurrence=0)
    paragraph = resolve(ruleset, "周衡", "林岚", "address", paragraph_pos)
    assert paragraph.rendering == "段落"
    assert paragraph.scope_level == "paragraph"

    relation_pos = SegmentPos(chapter=8, paragraph=43, occurrence=0)
    relation = resolve(ruleset, "周衡", "林岚", "address", relation_pos)
    assert relation.rendering == "关系与范围"
    assert relation.scope_level == "relation_scope"

    # 没有关系规则时，章节规则压过全书默认。
    chapter_only = RuleSet(rules=tuple(rules[:2]))
    chapter = resolve(chapter_only, "周衡", "林岚", "address", relation_pos)
    assert chapter.rendering == "章节" and chapter.scope_level == "chapter"
    book = resolve(chapter_only, "周衡", "林岚", "address", _pos(7, 43, 0))
    assert book.rendering == "全书默认" and book.scope_level == "book"

    # 关系规则存在但关系事实缺失/未批准 -> 待核，不回退到更宽泛的章节/默认。
    relation_without_fact = resolve(
        RuleSet(rules=tuple(rules)), "周衡", "林岚", "address", relation_pos)
    assert relation_without_fact.needs_review
    assert relation_without_fact.reason == "missing_relation"
    assert relation_without_fact.rendering is None

    # 位置缺少章号无法判断章节规则是否适用 -> 待核，不让全书默认掩盖。
    unknown_position = resolve(
        chapter_only, "周衡", "林岚", "address", SegmentPos(paragraph=43))
    assert unknown_position.needs_review
    assert unknown_position.reason == "unknown_position"


def test_proposed_rules_never_enter_production_constraint():
    approved_default = AddressRule(
        status="approved", version=2, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.book(), rendering="林小姐",
        source_segment=18,
    )
    proposed_chapter8 = AddressRule(
        status="proposed", version=3, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.chapter(8), rendering="阿岚",
        source_segment=32,
    )
    rules = RuleSet(
        rules=(approved_default, proposed_chapter8),
        relations=tuple(_demo_relations()),
    )
    pos8 = _pos(8, 90, 0)
    decision = resolve(rules, "周衡", "林岚", "address", pos8)
    assert decision.resolved
    assert decision.rendering == "林小姐"
    assert decision.production_constraint["rendering"] == "林小姐"
    assert decision.production_constraint["status"] == "approved"
    assert decision.production_constraint["rule_id"] == approved_default.id
    assert decision.production_constraint["version"] == 2
    assert any(row["status"] == "proposed"
               and row["rendering"] == "阿岚"
               for row in decision.proposed_rules)
    assert all(row["status"] == "proposed"
               for row in decision.proposed_rules)
    assert "阿岚" not in decision.production_constraint["rendering"]

    # 只有 proposed 时没有生产约束，必须待核。
    only_proposed = resolve(RuleSet(rules=(proposed_chapter8,)),
                            "周衡", "林岚", "address", pos8)
    assert only_proposed.needs_review
    assert only_proposed.reason == "no_approved_rule"
    assert only_proposed.rendering is None
    assert only_proposed.production_constraint is None
    assert only_proposed.proposed_rules


def test_versions_and_approved_rule_supersede_older_and_ignore_proposed():
    v1 = AddressRule(
        id="address-zhou-lin", status="approved", version=1,
        addressee="林岚", speaker="周衡", usage="address",
        scope=RuleScope.book(), rendering="林小姐",
    )
    v2 = AddressRule(
        id="address-zhou-lin", status="approved", version=2,
        addressee="林岚", speaker="周衡", usage="address",
        scope=RuleScope.book(), rendering="阿岚",
    )
    proposed_v3 = AddressRule(
        id="address-zhou-lin", status="proposed", version=3,
        addressee="林岚", speaker="周衡", usage="address",
        scope=RuleScope.book(), rendering="岚岚",
    )
    decision = resolve((v1, v2, proposed_v3), "周衡", "林岚", "address", _pos(3))
    assert decision.resolved
    assert decision.rendering == "阿岚"
    assert decision.version == 2
    assert decision.rule_id == "address-zhou-lin"
    assert [row["version"] for row in decision.proposed_rules] == [3]

    # 即使没有显式 id，同组合/范围的更高版本也取代旧版本。
    implicit_v1 = AddressRule(
        status="approved", version=1, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.chapter(8), rendering="旧",
    )
    implicit_v2 = AddressRule(
        status="approved", version=2, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.chapter(8), rendering="新",
    )
    implicit = resolve((implicit_v1, implicit_v2), "周衡", "林岚", "address", _pos(8))
    assert implicit.resolved and implicit.rendering == "新" and implicit.version == 2


def test_same_level_conflict_returns_needs_review():
    base = dict(
        status="approved", version=1, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.chapter(8),
    )
    first = AddressRule(**base, rendering="阿岚", source_segment=1)
    second = AddressRule(**base, rendering="岚岚", source_segment=2)
    decision = resolve((first, second), "周衡", "林岚", "address", _pos(8))
    assert decision.needs_review
    assert decision.reason == "same_level_conflict"
    assert decision.rendering is None
    assert decision.production_constraint is None
    assert {row["rendering"] for row in decision.conflicts} == {"阿岚", "岚岚"}
    assert {row["source_segment"] for row in decision.conflicts} == {1, 2}

    # 同级但同一译法不算冲突，仍可解析并保留全部候选。
    duplicate = AddressRule(**base, rendering="阿岚", source_segment=3)
    same = resolve((first, duplicate), "周衡", "林岚", "address", _pos(8))
    assert same.resolved and same.rendering == "阿岚"
    assert len(same.candidates) == 2


def test_missing_rule_key_role_is_not_hidden_by_book_default():
    default = AddressRule(
        status="approved", version=1, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.book(), rendering="林小姐",
    )
    incomplete = AddressRule(
        status="approved", version=1, addressee="林岚", speaker=None,
        usage="address", scope=RuleScope.chapter(8), rendering="阿岚",
    )
    decision = resolve((default, incomplete), "周衡", "林岚", "address", _pos(8))
    assert decision.needs_review
    assert decision.reason == "missing_key_role"
    assert decision.rendering is None
    assert decision.production_constraint is None


def test_hard_constraint_conflict_and_non_conflict():
    rule = AddressRule(
        status="approved", version=2, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.chapter(8), rendering="阿岚",
        source_segment=6,
    )
    required_other = HardConstraint(
        rendering="林小姐", speaker="周衡", addressee="林岚",
        usage="address", scope=RuleScope.chapter(8),
        reason="正式场合必须用尊称", source_segment=3,
    )
    conflict = resolve(
        RuleSet(rules=(rule,), hard_constraints=(required_other,)),
        "周衡", "林岚", "address", _pos(8))
    assert conflict.needs_review
    assert conflict.reason == "hard_constraint_conflict"
    assert conflict.rendering is None
    assert conflict.production_constraint is None
    assert any(row.get("id") == required_other.id
               for row in conflict.conflicts)

    forbidden = HardConstraint(
        forbidden=("阿岚",), speaker="周衡", addressee="林岚",
        usage="address", scope=RuleScope.chapter(8),
    )
    forbidden_result = resolve(
        RuleSet(rules=(rule,), hard_constraints=(forbidden,)),
        "周衡", "林岚", "address", _pos(8))
    assert forbidden_result.needs_review
    assert forbidden_result.reason == "hard_constraint_conflict"

    # 非匹配范围/用法、未批准的硬约束、被例外排除的硬约束都不冲突。
    non_matching = HardConstraint(
        rendering="林小姐", speaker="周衡", addressee="林岚",
        usage="narration", scope=RuleScope.chapter(8),
    )
    proposed_constraint = HardConstraint(
        rendering="林小姐", speaker="周衡", addressee="林岚",
        usage="address", scope=RuleScope.chapter(8), status="proposed",
    )
    excepted = HardConstraint(
        rendering="林小姐", speaker="周衡", addressee="林岚",
        usage="address", scope=RuleScope.chapter(8),
        exceptions=(AddressException(scope=RuleScope.paragraph(5)),),
    )
    ok = resolve(
        RuleSet(rules=(rule,),
                hard_constraints=(non_matching, proposed_constraint)),
        "周衡", "林岚", "address", _pos(8))
    assert ok.resolved and ok.rendering == "阿岚"
    assert ok.production_constraint["rendering"] == "阿岚"
    # 被例外排除的硬约束在第 5 段不适用（不冲突），其余段落仍冲突。
    assert resolve(
        RuleSet(rules=(rule,), hard_constraints=(excepted,)),
        "周衡", "林岚", "address", _pos(8, 5)).resolved
    still_conflict = resolve(
        RuleSet(rules=(rule,), hard_constraints=(excepted,)),
        "周衡", "林岚", "address", _pos(8, 6))
    assert still_conflict.needs_review
    assert still_conflict.reason == "hard_constraint_conflict"


def test_relation_fact_scope_status_and_hard_relation_conflict():
    rule = AddressRule(
        status="approved", version=1, addressee="林岚", speaker="周衡",
        usage="address", relation="哥哥", scope=RuleScope.chapter(8),
        rendering="阿岚",
    )
    proposed_fact = RelationFact(
        "周衡", "林岚", "哥哥", "older_brother",
        status="proposed", version=1, segment=18,
    )
    missing = resolve(RuleSet(rules=(rule,), relations=(proposed_fact,)),
                      "周衡", "林岚", "address", _pos(8))
    assert missing.needs_review and missing.reason == "missing_relation"

    fact_other_chapter = RelationFact(
        "周衡", "林岚", "哥哥", "older_brother",
        status="approved", version=1, segment=18,
        scope=RuleScope.chapter(7),
    )
    scoped = resolve(RuleSet(rules=(rule,), relations=(fact_other_chapter,)),
                     "周衡", "林岚", "address", _pos(8))
    assert scoped.needs_review and scoped.reason == "missing_relation"

    matching_fact = RelationFact(
        "周衡", "林岚", "哥哥", "older_brother",
        status="approved", version=2, segment=18,
    )
    wrong_relation_fact = RelationFact(
        "周衡", "林岚", "弟弟", "younger_brother",
        status="approved", version=1, segment=19, hard=True,
    )
    conflict = resolve(
        RuleSet(rules=(rule,), relations=(matching_fact, wrong_relation_fact)),
        "周衡", "林岚", "address", _pos(8))
    assert conflict.needs_review
    assert conflict.reason == "hard_constraint_conflict"
    assert conflict.rendering is None

    # 关系事实方向相反时不能拿来做正向依据。
    reversed_fact = RelationFact(
        "林岚", "周衡", "哥哥", "older_brother",
        status="approved", version=1, segment=18,
    )
    reversed_result = resolve(
        RuleSet(rules=(rule,), relations=(reversed_fact,)),
        "周衡", "林岚", "address", _pos(8))
    assert reversed_result.needs_review
    assert reversed_result.reason == "missing_relation"


def test_address_exceptions_override_exclude_and_conflict():
    default = AddressRule(
        status="approved", version=1, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.book(), rendering="林小姐",
    )
    rule = AddressRule(
        status="approved", version=2, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.from_chapter(8), rendering="阿岚",
        exceptions=(
            AddressException(scope=RuleScope.paragraph(5), rendering="林小姐",
                             reason="正式场合"),
            AddressException(scope=RuleScope.chapter(9)),
        ),
    )
    rules = (default, rule)
    override = resolve(rules, "周衡", "林岚", "address", _pos(8, 5))
    assert override.resolved and override.rendering == "林小姐"
    assert override.exception is not None
    assert override.exception["rendering"] == "林小姐"
    assert override.production_constraint["exception"]["reason"] == "正式场合"

    normal = resolve(rules, "周衡", "林岚", "address", _pos(8, 6))
    assert normal.resolved and normal.rendering == "阿岚"
    assert normal.exception is None

    # 第 9 章匹配无替代译法的例外 -> 该规则被排除，退回已批准全书默认。
    excluded = resolve(rules, "周衡", "林岚", "address", _pos(9, 1))
    assert excluded.resolved and excluded.rendering == "林小姐"
    assert excluded.scope_level == "book"

    conflicting_rule = AddressRule(
        status="approved", version=3, addressee="林岚", speaker="周衡",
        usage="address", scope=RuleScope.chapter(10), rendering="阿岚",
        exceptions=(
            AddressException(scope=RuleScope.chapter(10), rendering="甲"),
            AddressException(scope=RuleScope.chapter(10), rendering="乙"),
        ),
    )
    conflict = resolve((conflicting_rule,), "周衡", "林岚", "address", _pos(10))
    assert conflict.needs_review and conflict.reason == "exception_conflict"


def test_mapping_coercion_aliases_purity_and_validation():
    # 纯逻辑：字典可表达完整规则集，位置也可用字典表示；resolve 不改输入。
    rules_input = {
        "rules": [
            {
                "status": "approved", "version": 2,
                "object": "林岚", "speaker": "周衡", "usage": "address",
                "scope": {"chapter": 8}, "form": "阿岚",
                "source_segment": 21, "relation": "哥哥",
            },
            {
                "status": "approved", "version": 1,
                "object": "林岚", "speaker": "周衡", "usage": "address",
                "scope": "book", "form": "林小姐", "source_segment": 18,
            },
        ],
        "relations": [
            {
                "subject": "周衡", "object": "林岚", "relation": "哥哥",
                "relation_key": "older_brother", "status": "approved",
                "segment": 18,
            },
        ],
        "hard_constraints": [
            {
                "rendering": "阿岚", "speaker": "周衡", "addressee": "林岚",
                "usage": "address", "scope": {"chapter": 8},
            },
        ],
    }
    before = repr(rules_input)
    decision = resolve(
        rules_input, "周衡", "林岚", "address",
        {"chapter": 8, "paragraph": 90, "occurrence": 0},
    )
    assert repr(rules_input) == before
    assert decision.resolved and decision.rendering == "阿岚"
    assert decision.scope_level == "relation_scope"
    assert decision["status"] == "resolved"
    assert decision.get("rendering") == "阿岚"
    assert decision.production_constraint["source_segment"] == 21
    assert decision.production_constraint["status"] == "approved"
    assert decision.evidence_segments == (21, 18)

    # 简单位置/范围文本解析。
    assert resolve(rules_input, "周衡", "林岚", "address",
                   SegmentPos(chapter=8, paragraph=90)).rendering == "阿岚"
    with pytest.raises(ValueError):
        AddressRule(status="unknown", speaker="周衡", addressee="林岚",
                    usage="address", scope="book", rendering="阿岚")
    with pytest.raises(ValueError):
        AddressRule(status="approved", speaker="周衡", addressee="林岚",
                    usage="address", scope="book", rendering=" ")
    with pytest.raises(ValueError):
        resolve((AddressRule(status="approved", speaker="周衡", addressee="林岚",
                             usage="address", scope="no-such-scope",
                             rendering="阿岚"),),
                "周衡", "林岚", "address", _pos(8))

    # 位置对象与用途错误不会误用其他 usage 的规则。
    assert resolve(rules_input, "周衡", "林岚", "narration", _pos(8)).needs_review
