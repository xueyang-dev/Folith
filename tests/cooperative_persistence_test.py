"""Persistence work that runs beside the GUI must not change what is written.

* ``job_repository.encode_state`` encodes the state in pieces off the main
  thread. Legacy readers must recover the same values, including for inputs
  the accelerated codec cannot represent.
* ``epub.bind_source_references`` remembers inputs it could not bind, so a
  saved edit does not re-segment the whole document; any changed input must be
  evaluated again.
"""
from __future__ import annotations

import json
import math
import random
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from folith import epub  # noqa: E402
from folith.storage import job_repository as repository  # noqa: E402
from folith.storage import json_codec  # noqa: E402


def _on_worker(fn, *args):
    result = {}

    def run():
        result["value"] = fn(*args)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    return result["value"]


def _value(rng: random.Random, depth: int):
    roll = rng.random()
    if depth > 3 or roll < 0.3:
        return rng.choice([0, -3, 1.5, float("nan"), float("inf"), True, False, None,
                           "", "中文「引号」", "emoji 😀", "a\"b\\c\n", " "])
    if roll < 0.65:
        # Long lists (sliced by the encoder) only near the top, so the data stays small.
        sizes = [0, 1, 3, 300, 700] if depth < 2 else [0, 1, 3]
        return [_value(rng, depth + 2 if len(sizes) > 3 else depth + 1)
                for _ in range(rng.choice(sizes))]
    keys = ["k", "键", 1, 2.5, True, None, "z" * 3]
    return {rng.choice(keys) if rng.random() < 0.3 else f"key{n}": _value(rng, depth + 1)
            for n in range(rng.choice([0, 1, 4, 9]))}


@pytest.mark.parametrize("seed", range(60))
def test_worker_encoding_matches_json_dumps(seed):
    rng = random.Random(seed)
    state = {f"top{n}": _value(rng, 0) for n in range(rng.randint(1, 12))}
    if seed % 5 == 0:
        state[7] = "non-string top-level key"
    assert _on_worker(repository.encode_state, state) == \
        json.dumps(state, **repository.COMPACT_JSON)


def test_main_thread_and_non_dict_states_use_the_plain_encoder():
    for value in ({"a": [1] * 1000}, [1, 2], "x"):
        assert repository.encode_state(value) == json.dumps(value, **repository.COMPACT_JSON)


@pytest.mark.parametrize("accelerated", [False, True])
def test_snapshot_codec_preserves_legacy_values(monkeypatch, accelerated):
    if accelerated:
        pytest.importorskip("orjson")
    else:
        monkeypatch.setattr(json_codec, "orjson", None)
    state = {
        "segments": [{"source": "汉字 😀 \t\n", "target": "AR النص العربي"}] * 300,
        "numbers": [1e-5, 1e-7, -0.0, 2**70, None, float("nan"), float("inf"), -float("inf")],
        "geometry": {"bbox": [1e-5, 1e-7, -0.0, 2.5]},
        "legacy_keys": {1: "first", None: "unlocated"},
    }
    legacy = json.dumps(state, **repository.COMPACT_JSON).encode("utf-8")
    candidate = _on_worker(repository.encode_state_bytes, state)
    for payload in (legacy, candidate):
        decoded = json_codec.loads(payload, utf8_only=True)
        old_reader = json.loads(payload)
        for output in (decoded, old_reader):
            assert output["segments"] == state["segments"]
            assert output["geometry"]["bbox"] == state["geometry"]["bbox"]
            assert math.copysign(1, output["geometry"]["bbox"][2]) == -1
            assert output["numbers"][:5] == state["numbers"][:5]
            assert type(output["numbers"][3]) is int
            assert math.isnan(output["numbers"][5])
            assert output["numbers"][6:] == state["numbers"][6:]
            assert output["legacy_keys"] == {"1": "first", "null": "unlocated"}
    if not accelerated:
        assert candidate == legacy


def test_codec_keeps_wide_integers_across_scan_boundaries():
    pytest.importorskip("orjson")
    wide = -2**63 - 1
    payload = b" " * (json_codec._SCAN_BYTES - 6) + str(wide).encode()
    loaded = json_codec.loads(payload)
    assert type(loaded) is int and loaded == wide


def test_orjson_handles_the_ordinary_compact_fast_path(monkeypatch):
    pytest.importorskip("orjson")
    state = {"paras": ["中文", "العربية", "emoji 😀"], "count": 3}
    expected = json.dumps(state, **json_codec.COMPACT_JSON).encode("utf-8")

    def unexpected(*args, **kwargs):
        pytest.fail("plain document JSON unexpectedly went through the stdlib codec")

    monkeypatch.setattr(json_codec.json, "loads", unexpected)
    monkeypatch.setattr(json_codec.json, "dumps", unexpected)
    assert json_codec.dumps(state) == expected
    assert json_codec.loads(expected) == state


def _unbindable_state():
    paragraphs = ["First paragraph. It has two sentences.", "Second one."]
    return {"source_paras": list(paragraphs), "segmentation": {"mode": "sentence"},
            "pairs": [{"source": "Something the segmenter never produced."}]}


def test_a_refused_binding_is_remembered_but_recomputed_when_inputs_change(monkeypatch):
    epub._UNBINDABLE.clear()
    calls = []
    real = epub.segmentation.segment_paragraphs

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(epub.segmentation, "segment_paragraphs", counting)
    state = _unbindable_state()
    assert epub.bind_source_references(state) is False
    assert epub.bind_source_references(state) is False
    assert len(calls) == 1, "same inputs must not re-segment the document"

    state["pairs"][0]["source"] = "First paragraph."
    epub.bind_source_references(state)
    assert len(calls) == 2, "a changed input must be evaluated again"
