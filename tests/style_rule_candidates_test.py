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
