"""#656 · ``ProvenanceLedger`` must be a drop-in for ``select_target_context``.

``core._runtime_review_context`` used to walk the whole committed prefix on every
batch (``Theta(n^2)`` over a document) because only the top provenance level may
stop the backward scan.  ``ProvenanceLedger`` classifies each pair once, forward,
and answers the same question from per-level buckets.

The contract that matters is *identity*, so these tests are differential: the
reference implementation is called on the same input and the outputs are
compared, including the level-priority truncation the caller's filtered view
depends on (a ``generated`` entry can occupy one of the two slots and then be
dropped by the caller).
"""
from __future__ import annotations

import random

import pytest

from folith import context as _context

LEVELS = _context.TARGET_CONTEXT_LEVELS


def _pair(index, rng):
    """One pair with a random provenance shape, including empty targets."""
    shape = rng.randrange(0, 9)
    source = f"source-{index}"
    if shape == 0:
        return {"source": source, "target": "", "accepted_target": ""}
    if shape == 1:
        return {"source": source, "target": f"target-{index}"}
    if shape == 2:
        return {"source": source, "target": f"target-{index}", "reviewed": True}
    if shape == 3:
        return {"source": source, "target": f"target-{index}", "reviewed": True,
                "from_tm": True}
    if shape == 4:
        return {"source": source, "target": f"target-{index}",
                "target_provenance": "reviewed"}
    if shape == 5:
        return {"source": source, "target": f"target-{index}", "human_accepted": True}
    if shape == 6:
        return {"source": source, "target": f"target-{index}",
                "target_provenance": "human_accepted"}
    if shape == 7:
        return {"source": source, "target": f"target-{index}",
                "accepted_target": f"accepted-{index}", "reviewed": True,
                "target_provenance": "tm_approved"}
    return {"source": source, "target": f"target-{index}",
            "target_provenance": "human_edit"}


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_ledger_matches_the_reference_for_increasing_offsets(limit):
    rng = random.Random(20261130 + limit)
    for _ in range(25):
        pairs = [_pair(index, rng) for index in range(rng.randrange(0, 60))]
        ledger = _context.ProvenanceLedger(pairs)
        for offset in range(0, len(pairs) + 1):
            assert ledger.select(offset, limit) == _context.select_target_context(
                pairs, offset, limit=limit), offset


def test_ledger_matches_the_reference_for_a_single_jump():
    """A resume starts at a non-zero offset; the first select must still be exact."""
    rng = random.Random(99)
    pairs = [_pair(index, rng) for index in range(80)]
    ledger = _context.ProvenanceLedger(pairs)
    assert ledger.select(57, 2) == _context.select_target_context(pairs, 57, limit=2)


def test_ledger_matches_the_reference_when_the_offset_goes_backwards():
    rng = random.Random(4)
    pairs = [_pair(index, rng) for index in range(40)]
    ledger = _context.ProvenanceLedger(pairs)
    assert ledger.select(30, 2) == _context.select_target_context(pairs, 30, limit=2)
    assert ledger.select(12, 2) == _context.select_target_context(pairs, 12, limit=2)


def test_ledger_matches_the_reference_across_appends():
    """The pipeline appends one batch, then asks for the next batch's context."""
    rng = random.Random(5)
    pairs = []
    ledger = _context.ProvenanceLedger(pairs)
    for _ in range(20):
        for _ in range(rng.randrange(1, 5)):
            pairs.append(_pair(len(pairs), rng))
        offset = len(pairs)
        assert ledger.select(offset, 2) == _context.select_target_context(
            pairs, offset, limit=2)


def test_ledger_rebuilds_after_a_declared_mutation():
    rng = random.Random(6)
    pairs = [_pair(index, rng) for index in range(30)]
    ledger = _context.ProvenanceLedger(pairs)
    ledger.select(20, 2)
    # A human accepts a segment the ledger has already classified as generated.
    pairs[5]["target_provenance"] = "human_accepted"
    pairs[5]["human_accepted"] = True
    ledger.note_mutation(5)
    assert ledger.select(20, 2) == _context.select_target_context(pairs, 20, limit=2)


def test_ledger_detects_an_undeclared_mutation_of_a_tracked_entry():
    """Second line of defence: tracked buckets are re-verified on every select."""
    pairs = [
        {"source": "a", "target": "t0", "reviewed": True},
        {"source": "b", "target": "t1", "reviewed": True},
        {"source": "c", "target": "t2", "reviewed": True},
    ]
    ledger = _context.ProvenanceLedger(pairs)
    assert ledger.select(3, 2) == _context.select_target_context(pairs, 3, limit=2)
    # Mutated without note_mutation(): the tracked entry's level changed.
    pairs[2]["human_accepted"] = True
    assert ledger.select(3, 2) == _context.select_target_context(pairs, 3, limit=2)


def test_ledger_declines_a_limit_it_does_not_track():
    pairs = [{"source": "a", "target": "t0"}]
    ledger = _context.ProvenanceLedger(pairs, capacity=2)
    assert ledger.select(1, 3) is None
    assert ledger.select(1, 2) == _context.select_target_context(pairs, 1, limit=2)


def test_ledger_handles_an_offset_past_the_end():
    pairs = [{"source": "a", "target": "t0"}]
    ledger = _context.ProvenanceLedger(pairs)
    assert ledger.select(99, 2) == _context.select_target_context(pairs, 99, limit=2)


def test_ledger_zero_limit_is_empty():
    pairs = [{"source": "a", "target": "t0"}]
    ledger = _context.ProvenanceLedger(pairs)
    assert ledger.select(1, 0) == []


def test_ledger_reports_its_own_scan_window():
    """The phase metric must show the increment, not the document."""
    pairs = [_pair(index, random.Random(index)) for index in range(200)]
    ledger = _context.ProvenanceLedger(pairs)
    ledger.select(100, 2)
    assert ledger.last_scanned == 100
    ledger.select(104, 2)
    assert ledger.last_scanned == 4
