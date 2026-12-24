"""Per-task usage caps (#468): the gate, the pause, and resuming."""
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import core
from folith import usage, usage_caps
from tests import engine_host_subprocess_test as host_harness

JOB = "capjob000000001"


@pytest.fixture()
def task(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("cap.docx")
    state.update(paras=["A sentence."], pairs=[{"source": "A sentence.", "target": "一句。"}],
                 p1_done=True, p2_done=True, target_lang="简体中文", use_tm=False)
    core.save_job_state(JOB, state)
    core._RUNTIME_CTX.job_id = JOB
    yield tmp_path
    core._RUNTIME_CTX.job_id = None
    core._workflow_errors.reset(JOB)


def _call(sent, ledger=None, reply="ok"):
    def fake(*args, **kwargs):
        sent.append(1)
        return reply
    tracked = usage.tracked_call(fake, {} if ledger is None else ledger, role="translation")
    return lambda: tracked("p", "k", "m", "system", "user")


def test_without_a_cap_nothing_is_written(task):
    sent = []
    call = _call(sent)
    for _ in range(5):
        call()
    assert len(sent) == 5
    assert usage_caps.status(JOB) is None
    assert not (core.job_dir(JOB) / usage_caps.COUNTER_FILE).exists()


def test_concurrent_requests_cannot_pass_the_call_cap(task):
    usage_caps.set_caps(JOB, max_calls=10)
    release, sent, refused = threading.Event(), [], []

    def fake(*args, **kwargs):
        sent.append(1)
        release.wait(5)
        return "ok"

    tracked = usage.tracked_call(fake, {}, role="translation")

    def one(_):
        core._RUNTIME_CTX.job_id = JOB
        try:
            tracked("p", "k", "m", "s", "u")
        except usage_caps.UsageCapReachedError:
            refused.append(1)
            if len(refused) == 30:
                release.set()

    with ThreadPoolExecutor(8) as pool:
        # Seven threads keep cycling while the accepted requests are in flight.
        futures = [pool.submit(one, i) for i in range(40)]
        threading.Timer(1.0, release.set).start()
        for future in futures:
            future.result(timeout=30)
    assert len(sent) == 10
    assert len(refused) == 30
    assert usage_caps.status(JOB)["calls"] == 10


def test_token_cap_counts_what_was_already_sent_and_warns_once(task, monkeypatch):
    events = []
    monkeypatch.setattr(usage_caps, "_announce", lambda job, text, name: events.append(name))
    usage_caps.set_caps(JOB, max_tokens=100)
    sent = []
    call = _call(sent, reply="x" * 200)  # estimated 3 + 50 = 53 tokens a call
    call()
    assert not events
    call()  # 106 tokens: the request in flight is counted in full
    assert events == ["usage_cap_warning"]
    assert usage_caps.status(JOB)["tokens"] > 100
    with pytest.raises(usage_caps.UsageCapReachedError):
        call()
    assert len(sent) == 2
    assert events == ["usage_cap_warning"]


def test_a_crash_keeps_the_reservation_and_a_new_cap_allows_more(task):
    usage_caps.set_caps(JOB, max_calls=3)
    usage_caps.reserve(JOB, prompt_chars=400)  # never settled: the process died
    data = usage_caps.status(JOB)
    assert (data["calls"], data["tokens"]) == (1, 100)
    usage_caps.reserve(JOB)
    usage_caps.reserve(JOB)
    with pytest.raises(usage_caps.UsageCapReachedError):
        usage_caps.reserve(JOB)
    usage_caps.set_caps(JOB, max_calls=5)
    assert usage_caps.status(JOB)["calls"] == 3
    assert core.load_job_state(JOB)["usage_caps"]["max_calls"] == 5
    usage_caps.reserve(JOB)
    usage_caps.set_caps(JOB)
    assert usage_caps.status(JOB) is None
    assert "usage_caps" not in core.load_job_state(JOB)


def test_requests_without_a_ledger_are_still_capped(task):
    sent = []

    def fake(*args, **kwargs):
        sent.append(1)
        return "ok"

    call = usage_caps.capped(fake, JOB)  # wrapped before any cap exists
    call("p", "k", "m", "s", "u")
    assert not (core.job_dir(JOB) / usage_caps.COUNTER_FILE).exists()
    sent.clear()
    usage_caps.set_caps(JOB, max_calls=1)  # set while the stage is running
    core._RUNTIME_CTX.job_id = None  # a pool thread has no task bound
    call("p", "k", "m", "s", "u")
    with pytest.raises(usage_caps.UsageCapReachedError):
        call("p", "k", "m", "s", "u")
    assert len(sent) == 1


def test_direct_review_is_counted_in_the_ledger_and_capped(task, monkeypatch):
    monkeypatch.setattr(core, "_call_llm_transport", lambda *a, **kw: "[]")
    provider = next(iter(core.PROVIDERS))
    core._RUNTIME_CTX.job_id = None
    with usage_caps.direct_calls(JOB, "review") as call:
        call(provider, "k", "m", "s", "u")
    assert core.load_job_state(JOB)["llm_usage"]["calls"] == 1
    usage_caps.set_caps(JOB, max_calls=1)
    with pytest.raises(usage_caps.UsageCapReachedError):
        with usage_caps.direct_calls(JOB, "review") as call:
            call(provider, "k", "m", "s", "u")


def test_annotation_requests_are_capped(task, monkeypatch):
    sent = []
    monkeypatch.setattr(core, "call_llm", lambda *a, **kw: sent.append(1) or "[]")
    usage_caps.set_caps(JOB, max_calls=1)
    pairs = [{"source": "A sentence.", "target": "一句。"}]
    provider = next(iter(core.PROVIDERS))
    core.annotate_batch(pairs, "简体中文", provider, "k", "m")
    with pytest.raises(usage_caps.UsageCapReachedError):
        core.annotate_batch(pairs, "简体中文", provider, "k", "m")
    assert len(sent) == 1


def test_a_failed_settle_keeps_the_reply_and_sends_once(task, monkeypatch):
    usage_caps.set_caps(JOB, max_calls=5)
    sent = []

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(usage_caps, "_settle", broken)
    assert _call(sent)() == "ok"
    assert usage_caps.capped(lambda *a, **kw: "ok", JOB)("p", "k", "m", "s", "u") == "ok"
    assert len(sent) == 1
    assert usage_caps.status(JOB)["calls"] == 2  # reservations stay counted


def test_annotation_without_a_cap_does_not_reread_the_task(task, monkeypatch):
    monkeypatch.setattr(core, "call_llm", lambda *a, **kw: "[]")
    reads = []
    original = core.load_job_state
    monkeypatch.setattr(core, "load_job_state",
                        lambda *a, **kw: reads.append(1) or original(*a, **kw))
    pairs = [{"source": "A sentence.", "target": "一句。"}]
    core.annotate_batch(pairs, "简体中文", next(iter(core.PROVIDERS)), "k", "m")
    assert not reads


def test_align_updates_the_state_the_caller_holds(task):
    usage_caps.set_caps(JOB, max_calls=3)
    held = core.load_job_state(JOB)
    held["usage_caps"] = {"max_calls": 1, "max_tokens": None}
    usage_caps.align(JOB, held)
    assert held["usage_caps"]["max_calls"] == 3


def _with_review(job_id):
    state = core.load_job_state(job_id)
    state.update(enable_review=True, review_mode="always", enable_understanding=True)
    core.save_job_state(job_id, state)


_WORKER = """
import os, sys, time, pathlib
import core
from folith import usage_caps
core.OUTPUT_DIR = pathlib.Path(sys.argv[1])
while not os.path.exists(sys.argv[2]):
    time.sleep(0.005)
for _ in range(150):
    usage_caps.settle(sys.argv[3], usage_caps.reserve(sys.argv[3], prompt_chars=40), 10)
"""


def test_three_processes_lose_no_count_and_keep_a_raised_cap(task):
    usage_caps.set_caps(JOB, max_calls=100000)
    go = task / "go"
    root = str(Path(__file__).resolve().parents[1])
    workers = [subprocess.Popen(
        [sys.executable, "-c", _WORKER, str(task), str(go), JOB], cwd=root,
        stderr=subprocess.PIPE) for _ in range(3)]
    go.write_text("")
    time.sleep(0.3)
    usage_caps.set_caps(JOB, max_calls=200000)  # raised while they are counting
    for worker in workers:
        _, errors = worker.communicate(timeout=120)
        assert worker.returncode == 0, errors.decode("utf-8", "replace")[-2000:]
    data = usage_caps.status(JOB)
    assert (data["calls"], data["tokens"], data["max_calls"]) == (450, 4500, 200000)
    assert not list(core.job_dir(JOB).glob("*.tmp"))


def test_a_process_that_never_saw_the_counter_still_counts(task, monkeypatch):
    usage_caps.set_caps(JOB, max_calls=5)
    real = usage_caps.atomic_file.stat_shared
    gaps = [FileNotFoundError()]  # another process is replacing the file

    def vanishing(path):
        if gaps:
            raise gaps.pop()
        return real(path)

    monkeypatch.setattr(usage_caps.atomic_file, "stat_shared", vanishing)
    assert usage_caps.reserve(JOB) is not None
    assert usage_caps.status(JOB)["calls"] == 1


_BLIND_WORKER = """
import random, sys, pathlib
import core
from folith import usage_caps
core.OUTPUT_DIR = pathlib.Path(sys.argv[1])
real = usage_caps.atomic_file.stat_shared
def flaky(path):
    if random.random() < 0.4:
        raise FileNotFoundError(path)
    return real(path)
usage_caps.atomic_file.stat_shared = flaky
granted = 0
for _ in range(100):
    try:
        estimate = usage_caps.reserve(sys.argv[2], prompt_chars=40)
    except usage_caps.UsageCapReachedError:
        break
    granted += estimate is not None
    usage_caps.settle(sys.argv[2], estimate, 10)
print(granted)
"""


def test_processes_that_never_set_the_cap_stop_exactly_at_it(task):
    usage_caps.set_caps(JOB, max_calls=60)
    root = str(Path(__file__).resolve().parents[1])
    workers = [subprocess.Popen(
        [sys.executable, "-c", _BLIND_WORKER, str(task), JOB], cwd=root,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(3)]
    granted = 0
    for worker in workers:
        output, errors = worker.communicate(timeout=120)
        assert worker.returncode == 0, errors[-2000:]
        granted += int(output.split()[-1])
    assert (granted, usage_caps.status(JOB)["calls"]) == (60, 60)


@pytest.mark.parametrize("content", ["[]", "{}", "not json"])
def test_a_damaged_counter_stops_requests_until_the_cap_is_set_again(task, content):
    usage_caps.set_caps(JOB, max_calls=5)
    (core.job_dir(JOB) / usage_caps.COUNTER_FILE).write_text(content, "utf-8")
    with pytest.raises(usage_caps.UsageCapReachedError):
        usage_caps.reserve(JOB)
    usage_caps.set_caps(JOB, max_calls=5)
    assert usage_caps.reserve(JOB) is not None


def test_a_lost_counter_is_rebuilt_from_the_state(task):
    state = core.load_job_state(JOB)
    state["llm_usage"] = {"calls": 3, "total_tokens": 50}
    core.save_job_state(JOB, state)
    usage_caps.set_caps(JOB, max_calls=3)
    (core.job_dir(JOB) / usage_caps.COUNTER_FILE).unlink()
    with pytest.raises(usage_caps.UsageCapReachedError):
        usage_caps.capped(lambda *a, **kw: "ok", JOB)("p", "k", "m", "s", "u")
    assert usage_caps.status(JOB)["calls"] == 3


def test_the_file_wins_over_a_stale_state_and_a_removed_cap_stays_removed(
        task, monkeypatch):
    usage_caps.set_caps(JOB, max_calls=3)
    with monkeypatch.context() as patch:
        patch.setattr(usage_caps, "_mutate_state", lambda *a: False)  # task busy
        assert usage_caps.set_caps(JOB) is False
    assert core.load_job_state(JOB)["usage_caps"]["max_calls"] == 3
    usage_caps.align(JOB)
    assert "usage_caps" not in core.load_job_state(JOB)
    assert usage_caps.status(JOB) is None


def test_a_cap_stop_leaves_nothing_behind_for_the_next_failure(task):
    from folith import workflow_errors

    with pytest.raises(usage_caps.UsageCapReachedError):
        workflow_errors.raise_if_fatal(usage_caps.UsageCapReachedError("cap"), JOB)
    usage_caps.set_caps(JOB, max_calls=9)
    assert workflow_errors.failure(JOB) is None


@pytest.mark.parametrize("engine_child", [False, True])
def test_a_run_pauses_at_the_cap_and_resumes_without_redoing_work(
        tmp_path, monkeypatch, engine_child):
    import json

    from folith.desktop import engine_protocol as protocol
    from folith.desktop.engine_host import _pipeline_kwargs

    data_dir, log_dir = host_harness._isolated_paths(tmp_path, monkeypatch)
    job_id = "capjob000000002"
    host_harness._create_job(job_id)
    _with_review(job_id)
    log = tmp_path / "gateway.jsonl"
    url, server, thread = host_harness._start_gateway(log)
    requests = lambda: [json.loads(line) for line in log.read_text("utf-8").splitlines()]

    def run(mode):
        connection = host_harness._connection(url, api_key="sk-cap-test")
        state = core.load_job_state(job_id)
        if engine_child:
            host = host_harness.HostProcess(data_dir, log_dir)
            host.send(protocol.encode_start_request(job_id, connection, mode=mode))
            host.wait()
        else:
            kwargs, base_url, _ = _pipeline_kwargs(connection, state)
            assert core.start_job_worker(
                job_id, state["filename"], None, kwargs, base_url=base_url)
            assert host_harness._wait_until(lambda: not core.is_job_worker_alive(job_id))
        return core.load_runtime_state(job_id)

    try:
        usage_caps.set_caps(job_id, max_calls=1)
        runtime = run("start")
        assert runtime["status"] == "paused"
        assert runtime["error"]["type"] == "UsageCapReachedError"
        assert len(requests()) == 1
        usage_caps.set_caps(job_id, max_calls=200)
        assert run("start")["status"] == "completed"
        # Pausing and resuming must not have sent anything a second time.
        sent = [(row["system_prompt_excerpt"], row["user_prompt_excerpt"])
                for row in requests()]
        assert len(sent) == len(set(sent)) > 1
        assert usage_caps.status(job_id)["calls"] == len(sent)
    finally:
        host_harness._stop_gateway(server, thread)
        core._workflow_errors.reset(job_id)

def test_reserved_request_finishes_after_cap_latch_and_unsent_slot_refunds(task):
    from folith import model_roles, workflow_errors

    usage_caps.set_caps(JOB, max_calls=5)
    sent = []
    latched = [False]

    def fake(*args, **kwargs):
        if not latched[0]:
            latched[0] = True
            with pytest.raises(usage_caps.UsageCapReachedError):
                workflow_errors.raise_if_fatal(usage_caps.cap_error("cap"), JOB)
        workflow_errors.check(JOB)  # active reservation bypasses the cap latch
        sent.append(1)
        return "ok"

    tracked = usage.tracked_call(fake, {}, role="translation")
    role_call = model_roles.make_role_call(
        tracked, {"provider": "P", "model": "m"}, job_id=JOB)
    core._RUNTIME_CTX.job_id = JOB
    assert role_call("p", "k", "m", "s", "u") == "ok"
    assert len(sent) == 1
    assert usage_caps.status(JOB)["calls"] == 1

    with pytest.raises(usage_caps.UsageCapReachedError):
        role_call("p", "k", "m", "s", "u")
    assert len(sent) == 1 and usage_caps.status(JOB)["calls"] == 1

    workflow_errors.reset(JOB)
    (core.job_dir(JOB) / usage_caps.COUNTER_FILE).unlink(missing_ok=True)
    usage_caps.set_caps(JOB, max_calls=1)

    def unsent(*args, **kwargs):
        raise RuntimeError("blocked before dispatch")

    blocked = usage.tracked_call(unsent, {}, role="translation")
    with pytest.raises(RuntimeError):
        blocked("p", "k", "m", "s", "u")
    refunded = usage_caps.status(JOB)
    assert refunded["calls"] == 0 and refunded["tokens"] == 0

    def ok(*args, **kwargs):
        return "ok"

    assert usage.tracked_call(ok, {}, role="translation")(
        "p", "k", "m", "s", "u") == "ok"
    assert usage_caps.status(JOB)["calls"] == 1


def test_counter_read_survives_a_windows_replacement_collision(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from folith.storage import atomic_file

    counter = tmp_path / usage_caps.COUNTER_FILE
    counter.write_text('{"max_calls": 2, "calls": 1}', encoding="utf-8")
    monkeypatch.setattr(usage_caps, "_path", lambda _job_id: counter)
    monkeypatch.setattr(atomic_file, "_WINDOWS", True)
    attempts = []

    @contextmanager
    def reader(path, encoding="utf-8"):
        attempts.append(path)
        if len(attempts) == 1:
            error = PermissionError(13, "sharing violation")
            error.winerror = 32
            raise error
        with open(path, encoding=encoding) as stream:
            yield stream

    monkeypatch.setattr(atomic_file, "shared_text_reader", reader)
    assert usage_caps.status("job")["calls"] == 1
    assert len(attempts) == 2


def test_reserve_still_counts_when_the_counter_is_briefly_missing(
        tmp_path, monkeypatch):
    counter = tmp_path / usage_caps.COUNTER_FILE
    counter.write_text('{"max_calls": 2, "calls": 0, "tokens": 0}', encoding="utf-8")
    counter.with_name(usage_caps.LOCK_FILE).touch()  # left by the first write
    monkeypatch.setattr(usage_caps, "_path", lambda _job_id: counter)
    real = usage_caps.atomic_file.stat_shared
    misses = []

    def vanishing(path):
        if not misses:
            misses.append(path)
            raise FileNotFoundError(path)
        return real(path)

    monkeypatch.setattr(usage_caps.atomic_file, "stat_shared", vanishing)
    assert usage_caps.reserve("job") is not None
    assert usage_caps.status("job")["calls"] == 1
    assert usage_caps.reserve("job") is not None
    misses.clear()
    with pytest.raises(usage_caps.UsageCapReachedError):
        usage_caps.reserve("job")


def test_reserve_returns_at_once_for_a_task_never_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(usage_caps, "_path",
                        lambda _job_id: tmp_path / usage_caps.COUNTER_FILE)

    def no_lock(_job_id):
        raise AssertionError("an uncapped task must not take the counter lock")

    monkeypatch.setattr(usage_caps, "_locked", no_lock)
    assert usage_caps.reserve("job") is None
    assert list(tmp_path.iterdir()) == []
