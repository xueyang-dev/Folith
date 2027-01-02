"""Drain in-flight translation batches after a usage-cap stop (#468)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from . import usage_caps


def run_pool_batches(
    *,
    start_batch: int,
    total_batches: int,
    concurrency: int,
    submit: Callable[[ThreadPoolExecutor, int], Any],
    commit: Callable[[Any], None],
    pause_check: Callable[[], None],
    cancel_check: Callable[[], bool],
) -> None:
    """Run batches on a pool; cap failures keep every received translation."""
    window = min(total_batches - start_batch, concurrency * 2)
    futures = {}
    max_submitted = start_batch - 1
    cap_stop = None
    with ThreadPoolExecutor(
            max_workers=concurrency, thread_name_prefix="ft-trans") as executor:
        for bi in range(start_batch, min(total_batches, start_batch + window)):
            futures[bi] = submit(executor, bi)
            max_submitted = bi
        for bi in range(start_batch, total_batches):
            if cap_stop is not None:
                if bi > max_submitted:
                    break
            else:
                try:
                    pause_check()
                    cancelled = cancel_check()
                except Exception as exc:
                    if not usage_caps.is_cap_stop(exc):
                        raise
                    cap_stop = exc
                    cancelled = False
                if cancelled:
                    for future in futures.values():
                        future.cancel()
                    raise RuntimeError("任务已请求取消")
                next_bi = bi + window
                if cap_stop is None and next_bi < total_batches:
                    futures[next_bi] = submit(executor, next_bi)
                    max_submitted = next_bi
            future = futures.pop(bi, None)
            if future is None:
                continue
            try:
                bundle = future.result()
            except Exception as exc:
                if not usage_caps.is_cap_stop(exc):
                    raise
                if cap_stop is None:
                    cap_stop = exc
                continue
            commit(bundle)
            if bundle.get("usage_cap_stop") and cap_stop is None:
                cap_stop = usage_caps.cap_error(bundle.get("usage_cap_message"))
    if cap_stop is not None:
        raise cap_stop


def run_review_batches(
    *,
    job_id: str,
    groups: Any,
    in_flight: int,
    prepare: Callable[[Any], Any],
    request: Callable[[Any], Any],
    apply: Callable[[Any, Any], None],
    fatal_failure: Callable[[Any], Any],
) -> None:
    """Run manual/backfill review batches with cap-safe concurrency and draining."""
    import contextvars

    counter = usage_caps.read_counter(job_id) or {}
    max_calls = counter.get("max_calls")
    if isinstance(max_calls, int) and max_calls > 0:
        remaining = max(1, max_calls - int(counter.get("calls") or 0))
        in_flight = min(in_flight, remaining)
    upcoming = iter(groups)
    pending = []
    cap_stop = None
    pool = ThreadPoolExecutor(max_workers=max(1, int(in_flight)),
                              thread_name_prefix="manual-review")

    def submit_next():
        if cap_stop is not None:
            return
        batch = next(upcoming, None)
        if batch is None:
            return
        ids, parts = batch
        prepared = prepare(ids)
        prepared["parts"] = parts
        context = contextvars.copy_context()
        pending.append((prepared, pool.submit(context.run, request, prepared)))

    try:
        for _ in range(max(1, int(in_flight))):
            submit_next()
        while pending:
            prepared, future = pending.pop(0)
            try:
                outcome = future.result()
            except Exception as exc:
                if not usage_caps.is_cap_stop(exc):
                    raise
                if cap_stop is None:
                    cap_stop = exc
                continue
            stopped = fatal_failure(outcome)
            if stopped is None and outcome[1] and len(prepared["parts"]) > 1:
                for part in prepared["parts"]:
                    if cap_stop is not None:
                        break
                    single = prepare(part)
                    try:
                        single_outcome = request(single)
                    except Exception as exc:
                        if not usage_caps.is_cap_stop(exc):
                            raise
                        cap_stop = exc
                        break
                    apply(single, single_outcome)
                    stopped = fatal_failure(single_outcome)
                    if stopped is not None:
                        break
            else:
                apply(prepared, outcome)
            if stopped is not None:
                raise stopped
            submit_next()
    finally:
        # On a usage-cap stop, wait for already-running threads to exit so no
        # late response overwrites the terminal paused runtime state.
        pool.shutdown(wait=(cap_stop is not None), cancel_futures=True)
    if cap_stop is not None:
        raise cap_stop
