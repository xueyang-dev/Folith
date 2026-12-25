"""#478 D1：从人工修改里归纳风格规则候选。"""
from folith.style_rule_candidates import find_style_candidates


def _pair(old, new, **extra):
    return {"target": new, "human_edited": True,
            "_translation_edit_restore": {"target": old}, **extra}


def _address():
    return [_pair(f"请问您{x}吗？", f"请问你{x}吗？") for x in ("来了", "吃了", "看过")]


def test_same_change_in_three_segments_is_a_candidate():
    found = find_style_candidates(_address())
    assert [(c.kind, c.before, c.after, c.segments) for c in found] == [
        ("wording", "您", "你", (0, 1, 2))]
    assert find_style_candidates(_address()[:2]) == []


def test_punctuation_and_number_styles():
    punct = [_pair(f"他说\"{x}\"。", f"他说「{x}」。") for x in ("好", "不", "走")]
    assert {(c.before, c.after) for c in find_style_candidates(punct)} == {
        ('"', "「"), ('"', "」")}
    numbers = [_pair(f"一共有{n}个人到场。", f"一共有{c}个人到场。")
               for n, c in (("3", "三"), ("5", "五"), ("8", "八"))]
    assert [(c.kind, c.before, c.after) for c in find_style_candidates(numbers)] == [
        ("number", "arabic", "chinese")]


def test_too_many_confirmed_counter_examples():
    kept = {"target": "您好。", "human_accepted": True}
    assert find_style_candidates(_address() + [kept]) == []
    # 机器译文里还有旧写法不算反例。
    assert find_style_candidates(_address() + [{"target": "您好。"}])


def test_rewrite_and_terminology_changes_are_ignored():
    rewrite = [_pair("天气很好我们出门吧", "阳光正合适，不如走走") for _ in range(3)]
    assert find_style_candidates(rewrite) == []
    renamed = [_pair(f"港口大钟{x}敲响了。", f"码头大钟{x}敲响了。") for x in "又再才"]
    assert find_style_candidates(renamed)
    assert find_style_candidates(renamed, terms=["harbour clock", "码头大钟"]) == []


def test_proper_nouns_and_unedited_segments_are_ignored():
    names = [_pair(f"Then Anna {x} home.", f"Then Hanna {x} home.") for x in ("went", "ran", "came")]
    assert find_style_candidates(names) == []
    assert find_style_candidates([{**p, "human_edited": False} for p in _address()]) == []


def test_deletion_only_edits_find_wording_candidates():
    zh = [_pair(f"对{x}进行分析。", f"对{x}分析。") for x in ("数据", "方案", "结果")]
    found_zh = find_style_candidates(zh)
    assert [(c.kind, c.before, c.after, c.segments) for c in found_zh] == [
        ("wording", "进行", "", (0, 1, 2))]

    en = [_pair(f"This is really {x}.", f"This is {x}.")
          for x in ("clear", "useful", "fast")]
    found_en = find_style_candidates(en)
    assert [(c.kind, c.before, c.after, c.segments) for c in found_en] == [
        ("wording", "really", "", (0, 1, 2))]

    # Confirmed counter-examples still suppress deletion candidates; unaccepted MT does not.
    assert find_style_candidates(zh + [{"target": "需要进行复核。", "human_accepted": True}]) == []
    assert find_style_candidates(zh + [{"target": "需要进行复核。"}])

    # Terminology, proper nouns, and pure wording insertions stay filtered out.
    assert find_style_candidates(zh, terms=["进行"]) == []
    proper = [_pair(f"Then Anna {x} home.", f"Then {x} home.")
              for x in ("went", "ran", "came")]
    assert find_style_candidates(proper) == []
    insert_only = [_pair(f"他{x}了。", f"其实他{x}了。") for x in ("来", "走", "说")]
    assert find_style_candidates(insert_only) == []
