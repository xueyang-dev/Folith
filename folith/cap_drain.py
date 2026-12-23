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
