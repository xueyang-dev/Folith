"""#507：journal 回放与任务生命周期的确定性状态机属性测试（B-131）。

Hypothesis 不在测试依赖里（`pyproject.toml` 的 `[project.optional-dependencies].test`
只有 pytest / pikepdf），按监工 2026-12-01 的裁定，这里用**纯 Python** 实现同一件事：
`random.Random(固定 seed)` 生成一条动作序列，每步之后检查不变量；失败时打印 seed 与
整条序列，按打印出来的序列可以原样贴成一个普通回归用例（见文末示例）。

动作（#507 要求的随机序列，括号里是它在本产品里的落地形态）
    start              建一个合成任务并写下第一份快照
    translate(k)       跑到第 k 个翻译批次时进程被杀，同时快照写盘失败——即
                       「批次已进 journal、快照落后」这一类崩溃（暂停/中断也走这条）
    restart            丢掉内存状态，从磁盘重新打开（快照 + journal 回放）
    resume             把还没翻的段落翻完（续跑；会写快照并 retire 已覆盖的 journal）
    edit(i)            人工改写第 i 段并保存（保存=快照 + retire）
    edit_unsaved(i)    人工改写但还没保存（允许随崩溃丢失）
    save               只保存当前内存状态（用户手动保存/自动保存）；生产里
                       `save_job_state` 写完快照后用同一份 state 调 rotate_if_applied，
                       所以「覆盖了才轮换」也在这条动作里查
    refuse_rotation    拿一份 cursor=0 的壳状态调 rotate_if_applied：必须拒绝、不许丢记录

    注意：`rotate_if_applied` 的契约是「调用者刚刚把这份 state 写成快照」。拿一份**只回放过、
    没写盘**的状态去调它，会让它按内存 cursor 判定覆盖、把快照里其实没有的记录删掉——那是
    调用方违约，不是产品缺陷。本文件因此不走那条路：轮换只在 `save` 的真实调用形状里查。

不变量（每一步之后都查，清单取自 #470 里能落回 journal 回放的条目）
    I1 人工译文不被覆盖：任何保存过的人工译文，之后的重启/续跑/回放都必须原样保留。
    I2 已提交/人工段落只读：续跑时模型不能再被要求翻这些段（按提示里带编号的段落核对）。
    I3 回放等价：每次 `append_mutation` 时见证过的「位置 -> 译文」，重启后必须原样出现；
       `pairs[i]["source"]` 也必须仍然等于第 i 段原文（防止整批错位）。
    I4 回放幂等 + cursor 单调：连续两次从磁盘打开得到同一份事实；cursor 不回退。
    I5 轮换只在快照覆盖全部记录时发生；被拒绝的轮换不删任何记录。

规模与确定性
    PR 档：16 个固定 seed × 10 步（本机整文件 <1 s；CI 上按机器慢几倍仍远低于 60 s）。
    没有墙钟触发、没有并发、模型是确定性桩，所以同一 seed 每次都得到同一条序列。
    夜间大样本：`FOLITH_STATE_MACHINE_SEEDS=<n> FOLITH_STATE_MACHINE_STEPS=<n>`
    （2026-12-01 本机跑过 200 × 40，见 docs/evidence/0.8.5-b131-journal-state-machine.md）。
    单条复现：`FOLITH_STATE_MACHINE_SEED=<失败打印的 seed>` 只跑那一条。

失败序列转成普通用例（把打印出来的序列贴进去即可）::

    def test_reported_sequence_regression(machine):
        machine.run_sequence(["start", "translate(k=2)", "edit(i=0)",
                              "resume", "restart"])
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

import core
from folith import persistence_profiler
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal

TARGET_LANG = "简体中文"
#: 合成文档：6 段、每批 2 段 = 3 个翻译批次，够跑出「翻到一半断掉」。
SEGMENTS = 6
BATCH = 2
SOURCE = "Sentence {i} records the northern archive."
DEFAULT_SNAPSHOT_INTERVAL = "3600"
TRUTH_FIELDS = (
    "source", "initial_target", "target", "accepted_target",
    "reviewed", "review_status", "target_provenance",
)

PR_SEEDS = 16
PR_STEPS = 10
#: Every action must be reached by the PR tier; a suite that only saves is vacuous.
ACTION_NAMES = (
    "start", "translate", "restart", "resume", "edit", "edit_unsaved", "save",
    "refuse_rotation",
)
SEED_ENV = "FOLITH_STATE_MACHINE_SEED"
SEEDS_ENV = "FOLITH_STATE_MACHINE_SEEDS"
STEPS_ENV = "FOLITH_STATE_MACHINE_STEPS"


def _env_count(name: str, default: int) -> int:
    raw = str(os.environ.get(name, "")).strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else default


SEEDS = _env_count(SEEDS_ENV, PR_SEEDS)
STEPS = _env_count(STEPS_ENV, PR_STEPS)


class _ProcessKilled(BaseException):
    """进程被杀：`BaseException` 是为了让流水线里任何 `except Exception` 都吞不掉它。"""


def _digest(state: Dict[str, Any]) -> str:
    payload = json.dumps(
        [{key: pair.get(key) for key in TRUTH_FIELDS}
         for pair in state.get("pairs") or []],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class _JournalStateMachine:
    """一条确定性的 journal 生命周期动作序列 + 每步的不变量检查。"""

    def __init__(self, tmp_path: Path, seed: int) -> None:
        self.tmp_path = tmp_path
        self.seed = seed
        self.job_id = f"state-machine-{seed:04d}"
        self.paragraphs = [SOURCE.format(i=i) for i in range(SEGMENTS)]
        self.rng = random.Random(seed)
        self.started = False
        self.live: Optional[Dict[str, Any]] = None
        #: 已经保存到磁盘的人工译文：index -> text
        self.human_saved: Dict[int, str] = {}
        #: 只存在于内存的人工译文（下一次保存才会落盘）
        self.human_pending: Dict[int, str] = {}
        #: append 时的独立见证：(seq, [(segment_index, target), ...])
        self.witness: List[Tuple[int, List[Tuple[int, str]]]] = []
        #: 本次 run 里模型被要求翻译的段落（按提示里带编号的原文解析）
        self.requested: List[int] = []
        self.cursor_floor = 0
        self.sequence: List[str] = []
        self._kill_at: Optional[int] = None
        self._calls = 0
        self._human_serial = 0
        self._real_llm = None
        self._real_append = None
        self._old_output = None

    # ------------------------------------------------------------- fixtures
    def install(self, monkeypatch) -> None:
        self._old_output = core.OUTPUT_DIR
        core.OUTPUT_DIR = self.tmp_path
        repo.invalidate_cache()
        repo.reset_cache_stats()
        journal.reset_dir_cache()
        persistence_profiler.disable()
        persistence_profiler.reset()
        monkeypatch.setenv("FOLIOTHREAD_STATE_SNAPSHOT_INTERVAL_S",
                           DEFAULT_SNAPSHOT_INTERVAL)
        monkeypatch.delenv("FOLIOTHREAD_STATE_SNAPSHOT_EVERY", raising=False)
        monkeypatch.delenv("FOLITH_STATE_JOURNAL", raising=False)
        monkeypatch.delenv("FOLIOTHREAD_STATE_JOURNAL", raising=False)
        self._real_llm = core.call_llm
        self._real_append = journal.append_mutation
        core.call_llm = self._fake_llm
        journal.append_mutation = self._spy_append

    def uninstall(self) -> None:
        if self._real_llm is not None:
            core.call_llm = self._real_llm
        if self._real_append is not None:
            journal.append_mutation = self._real_append
        if self._old_output is not None:
            core.OUTPUT_DIR = self._old_output
        repo.invalidate_cache()
        journal.reset_dir_cache()
        persistence_profiler.disable()
        persistence_profiler.reset()

    # ---------------------------------------------------------------- model
    def _fake_llm(self, _provider, _key, _model, system_prompt, user_prompt, **_kwargs):
        """Deterministic stand-in for every prompt this path sends.

        Translation: one line per numbered source line, keeping the source's own
        digits so the deterministic number check (#101) does not force a repair
        round.  Review and knowledge extraction answer empty, which is the
        product's "nothing to add" answer.
        """
        system = str(system_prompt or "")
        if "翻译流知识抽取器" in system:
            return "[]"
        if "独立的翻译审校专家" in system:
            return json.dumps({"findings": [], "evidence_requests": []},
                              ensure_ascii=False)
        assert "专业翻译人员" in system, f"unexpected model call: {system[:80]}"
        numbered = re.findall(r"(?m)^【(?:条目|待译条目|待译项|ITEM-TAG)\s*(\d+)】\nSentence (\d+) ",
                              str(user_prompt or ""))
        if not numbered:
            numbered = re.findall(r"(?m)^\s*(\d+)\.\s*Sentence (\d+) ",
                                  str(user_prompt or ""))
        assert numbered, "a translation prompt without numbered source lines"
        indexes = [int(segment) for _ordinal, segment in numbered]
        self.requested.extend(indexes)
        self._calls += 1
        if self._kill_at is not None and self._calls >= self._kill_at:
            raise _ProcessKilled(f"simulated process death on translation call {self._calls}")
        out = []
        for ordinal, segment in numbered:
            numbers = re.findall(r"\d+", self.paragraphs[int(segment)])
            kept = "、".join(dict.fromkeys([ordinal] + numbers)) or ordinal
            out.append(f"第{ordinal}段，保留数字 {kept} 的译文。")
        return json.dumps(out, ensure_ascii=False)

    def _spy_append(self, job_id, record, *args, **kwargs):
        """Independent witness of what the writer committed, before applying it."""
        entries = [(int(record.get("offset", 0)) + index, str(pair.get("target") or ""))
                   for index, pair in enumerate(record.get("pairs") or [])]
        result = self._real_append(job_id, record, *args, **kwargs)
        self.witness.append((int(record.get("seq") or 0), entries))
        return result

    # -------------------------------------------------------------- actions
    def _translate(self, state):
        return core.translate_stage(
            state, self.job_id, glossary=[], provider="DeepSeek", api_key="k",
            model="m", target_lang=TARGET_LANG, style_rules="",
            enable_review=True, use_tm=True, batch_size=BATCH,
            translation_concurrency=1,
            # The caches outlive a single run.  A cache hit would answer a
            # request the test wants to observe, and a suite that shares one
            # output directory across seeds would leak translations into the
            # next seed's job -- which is not what these invariants are about.
            use_translation_cache=False, use_knowledge_cache=False)

    def _disk_truth(self) -> Dict[str, Any]:
        """Durable truth: a fresh read of snapshot + journal replay."""
        repo.invalidate_cache()
        return core.load_job_state(self.job_id)

    def _pairs(self) -> List[Dict[str, Any]]:
        return list((self.live or {}).get("pairs") or [])

    def _translated(self) -> List[int]:
        pairs = self._pairs()
        return [index for index, pair in enumerate(pairs)
                if str(pair.get("target") or "").strip()]

    def _untranslated(self) -> List[int]:
        """Paragraphs with no committed target yet.

        ``pairs`` only grows when a batch commits, so a target that does not
        exist yet is "not in the list", not "in the list and empty".
        """
        pairs = self._pairs()
        return [index for index in range(len(self.paragraphs))
                if index >= len(pairs)
                or not str(pairs[index].get("target") or "").strip()]

    def next_action(self):
        """Pick the next action.  Preconditions live here, not in the checker."""
        rng = self.rng
        if not self.started:
            return "start", None
        if self.live is None:
            return "restart", None
        options = ["restart", "save"]
        untranslated = self._untranslated()
        if untranslated:
            options += ["translate", "resume"]
        translated = self._translated()
        if translated:
            options.append("edit")
            if not self.human_pending:
                options.append("edit_unsaved")
        if journal.max_seq(self.job_id) > 0:
            options.append("refuse_rotation")
        name = rng.choice(options)
        if name == "translate":
            batches = max(1, -(-len(untranslated) // BATCH))
            return name, {"k": rng.randint(1, batches)}
        if name in {"edit", "edit_unsaved"}:
            return name, {"i": rng.choice(translated)}
        return name, None

    @staticmethod
    def _parse(text: str):
        """``"translate(k=2)"`` -> ``("translate", {"k": 2})``."""
        name, _, rest = text.partition("(")
        rest = rest.rstrip(")")
        payload = {}
        for item in filter(None, (part.strip() for part in rest.split(","))):
            key, _sep, value = item.partition("=")
            payload[key] = int(value) if value.lstrip("-").isdigit() else value
        return name, payload or None

    def run_sequence(self, sequence: Sequence[str]) -> None:
        """Apply an explicit sequence (used when a reported failure is pinned)."""
        for text in sequence:
            self.apply(self._parse(text))
            self.check_invariants()

    def apply(self, action) -> None:
        name, payload = action
        self.sequence.append(f"{name}({', '.join(f'{k}={v}' for k, v in payload.items())})"
                             if payload else name)
        getattr(self, f"_do_{name}")(payload or {})

    # -- the actions -------------------------------------------------------
    def _do_start(self, _payload) -> None:
        state = core.new_job_state("doc.txt")
        state["paras"] = list(self.paragraphs)
        core.save_job_state(self.job_id, state)
        self.live = state
        self.started = True

    def _do_translate(self, payload) -> None:
        """Kill the process at the k-th translation call, then reopen from disk.

        Snapshots stay writable until the kill point, so the run really reaches
        that batch; from the kill on every snapshot write fails, like a disk
        that went away with the process.  A kill raised inside a batch runs on
        that batch's worker thread, where the pipeline records it as a failed
        batch and carries on -- so "the run raised" and "every batch after the
        kill failed and the loop-exit save had nothing to write" are both
        faithful outcomes.  What must hold either way: no batch after the kill
        is committed.
        """
        kill_at = int(payload["k"])
        # The run takes a baseline snapshot before its first batch, and that
        # snapshot writes the whole in-memory state -- so an un-saved edit is
        # durable from here on, even if the process dies at batch k.
        self.human_saved.update(self.human_pending)
        self.human_pending.clear()
        self._kill_at = kill_at
        self._calls = 0
        self.requested = []
        before = set(self._translated())
        real_save = core.save_job_state

        def failing_save(job_id, state):
            if self._calls >= kill_at:
                raise OSError("simulated crash: the snapshot write failed")
            return real_save(job_id, state)

        core.save_job_state = failing_save
        try:
            self._translate(self.live)
            returned = True
        except (_ProcessKilled, OSError):
            returned = False
        finally:
            core.save_job_state = real_save
            self._kill_at = None
        assert self._calls >= kill_at, "the kill point was never reached"
        self._assert_only_untranslated_requested(before)
        if returned:
            # Nothing was committed after the kill, so the loop-exit save had
            # nothing to write and the run ended cleanly: its state is durable.
            self.live = self._disk_truth()
            self.human_saved.update(self.human_pending)
            self.human_pending.clear()
            return
        # The process is gone: in-memory state and un-saved edits with it.
        self.live = None
        self.human_pending.clear()
        self._do_restart({})

    def _do_resume(self, _payload) -> None:
        before = set(self._translated())
        self.requested = []
        self._kill_at = None
        self._calls = 0
        result = self._translate(self.live)
        self._assert_only_untranslated_requested(before)
        self.live = result
        # translate_stage writes a snapshot at loop exit, so an un-saved edit is
        # durable from here on.
        self.human_saved.update(self.human_pending)
        self.human_pending.clear()
        # The run's own save must leave the same truth the writer committed.
        assert _digest(self._disk_truth()) == _digest(self.live), (
            "the completed run's snapshot is not the state it returned")

    def _do_restart(self, _payload) -> None:
        self.live = self._disk_truth()
        self.human_pending.clear()

    def _do_save(self, _payload) -> None:
        if self.human_pending:
            self.human_saved.update(self.human_pending)
            self.human_pending.clear()
        newest = journal.max_seq(self.job_id)
        covered = journal.cursor(self.live) >= newest
        core.save_job_state(self.job_id, self.live)
        # `save_job_state` writes first, then retires the journal with the state
        # it just wrote.  A snapshot that covers every record must leave nothing
        # behind; one that does not must keep the journal for the next replay.
        if covered:
            assert journal.max_seq(self.job_id) == 0, (
                "the snapshot covered every record but the journal survived")
        else:
            assert journal.max_seq(self.job_id) == newest, (
                "a snapshot that does not cover the journal lost records")

    def _do_edit(self, payload) -> None:
        index = int(payload["i"])
        self._human_serial += 1
        text = f"人工修订第{index}段第{self._human_serial}版。"
        self._pairs()[index]["target"] = text
        core._mark_translation_truth_changed(
            self.job_id, self.live, [index], "用户人工修订该段译文",
            actor="user", action="translation_edit")
        core.save_job_state(self.job_id, self.live)
        # A save writes the whole in-memory state, so it also makes any earlier
        # un-saved edit durable -- not only the one this action touched.
        self.human_saved.update(self.human_pending)
        self.human_pending.clear()
        self.human_saved[index] = text

    def _do_edit_unsaved(self, payload) -> None:
        index = int(payload["i"])
        self._human_serial += 1
        text = f"人工修订第{index}段第{self._human_serial}版。"
        self._pairs()[index]["target"] = text
        core._mark_translation_truth_changed(
            self.job_id, self.live, [index], "用户人工修订该段译文",
            actor="user", action="translation_edit")
        self.human_pending[index] = text

    def _do_refuse_rotation(self, _payload) -> None:
        """I5: a state whose cursor is behind the journal must not retire it."""
        newest = journal.max_seq(self.job_id)
        assert newest > 0, "this action needs records on disk"
        shell = core.new_job_state("doc.txt")
        assert journal.cursor(shell) == 0
        assert journal.rotate_if_applied(self.job_id, shell) is False, (
            "rotate_if_applied retired a journal the snapshot does not cover")
        assert journal.max_seq(self.job_id) == newest, "a refused rotation lost records"

    # ------------------------------------------------------------ invariants
    def _assert_only_untranslated_requested(self, before: set) -> None:
        """I2: a committed/human segment is never sent to the model again."""
        overlap = sorted(before.intersection(self.requested))
        assert overlap == [], (
            f"segments {overlap} already had a target but were requested again")

    def check_invariants(self) -> None:
        disk = self._disk_truth()
        pairs = list(disk.get("pairs") or [])

        # I3: replay reproduces exactly what the writer committed, at the offset
        # it committed it to, and never shifts a paragraph.
        assert len(pairs) <= len(self.paragraphs)
        for index, pair in enumerate(pairs):
            assert pair.get("source") == self.paragraphs[index], (
                f"pair {index} holds {pair.get('source')!r}: replay shifted the document")
        for _seq, entries in self.witness:
            for index, target in entries:
                assert index < len(pairs), f"witness for segment {index} is missing"
                if index in self.human_saved:
                    continue  # a saved human edit is the authority; I1 checks it
                assert pairs[index].get("target") == target, (
                    f"segment {index} replayed as {pairs[index].get('target')!r}, "
                    f"the writer committed {target!r}")

        # I1: a saved human edit survives every later crash/restart/resume.
        for index, text in sorted(self.human_saved.items()):
            assert index < len(pairs), f"human edit on segment {index} vanished"
            assert pairs[index].get("target") == text, (
                f"human edit on segment {index} was overwritten by "
                f"{pairs[index].get('target')!r}")

        # I4: replay is a pure function of (snapshot, journal).
        assert _digest(self._disk_truth()) == _digest(disk), "replay is not idempotent"
        cursor = journal.cursor(disk)
        assert cursor >= self.cursor_floor, f"cursor went backwards: {cursor}"
        self.cursor_floor = cursor

        # Un-saved edits must still be in memory, and must not have leaked out.
        if self.live is not None:
            live_pairs = self._pairs()
            for index, text in self.human_pending.items():
                assert live_pairs[index].get("target") == text, (
                    f"un-saved edit on segment {index} was lost while the process lived")
                if index not in self.human_saved:
                    assert pairs[index].get("target") != text, (
                        f"un-saved edit on segment {index} reached the disk")


def _machine(tmp_path, seed):
    return _JournalStateMachine(tmp_path, seed)


@pytest.fixture
def machine(tmp_path, monkeypatch):
    harness = _machine(tmp_path, seed=int(os.environ.get(SEED_ENV, "0")))
    harness.install(monkeypatch)
    try:
        yield harness
    finally:
        harness.uninstall()


def _seeds() -> List[int]:
    raw = str(os.environ.get(SEED_ENV, "")).strip()
    if raw.isdigit():
        return [int(raw)]
    return list(range(SEEDS))


def test_the_pr_tier_stays_within_its_time_budget() -> None:
    """规模是契约的一部分：PR 档 ≤60 s，夜间才放大。"""
    if os.environ.get(SEEDS_ENV) or os.environ.get(STEPS_ENV):
        pytest.skip("nightly size: the PR-tier budget is asserted on the defaults")
    assert PR_SEEDS * PR_STEPS <= 200, "raise the nightly env vars, not the PR defaults"


def test_the_pr_tier_reaches_every_action(tmp_path, monkeypatch) -> None:
    """规模小也要有覆盖面：每个动作在 PR 档的 seed 里至少出现一次。"""
    if os.environ.get(SEED_ENV):
        pytest.skip("a single seed cannot cover every action; drop FOLITH_STATE_MACHINE_SEED")
    seen = set()
    for seed in _seeds():
        # One output directory per seed: job state, TM and caches stay isolated.
        harness = _machine(tmp_path / f"seed-{seed:03d}", seed)
        harness.install(monkeypatch)
        try:
            for _step in range(STEPS):
                harness.apply(harness.next_action())
                harness.check_invariants()
                seen.add(harness.sequence[-1].split("(")[0])
        finally:
            harness.uninstall()
    assert seen == set(ACTION_NAMES), f"the PR tier never reached: {sorted(set(ACTION_NAMES) - seen)}"


@pytest.mark.parametrize("seed", _seeds())
def test_journal_lifecycle_state_machine(tmp_path, monkeypatch, seed) -> None:
    harness = _machine(tmp_path, seed)
    harness.install(monkeypatch)
    try:
        for step in range(STEPS):
            action = harness.next_action()
            try:
                harness.apply(action)
                harness.check_invariants()
            except BaseException:
                print(f"\nFOLITH_STATE_MACHINE_SEED={seed} failed at step {step}\n"
                      f"sequence = {json.dumps(harness.sequence, ensure_ascii=False)}\n")
                raise
    finally:
        harness.uninstall()


def test_a_sequence_can_be_replayed_verbatim(machine) -> None:
    """回归入口：把失败打印的序列贴成 `run_sequence([...])` 就是一个普通用例。"""
    machine.run_sequence([
        "start",
        "translate(k=2)",
        "edit(i=0)",
        "resume",
        "restart",
    ])
    pairs = machine._disk_truth().get("pairs") or []
    assert len(pairs) == SEGMENTS
    assert all(str(pair.get("target") or "").strip() for pair in pairs)
    assert pairs[0]["target"].startswith("人工修订第0段")
