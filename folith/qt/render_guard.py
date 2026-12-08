"""Visible fallback for workbench page renders that hit bad data or IO.

The translation page used to wrap a dozen projections in ``except Exception``
and leave the panel blank. That also hid ``NameError`` / ``RuntimeError``.
Expected failures are now logged and shown as one line on the panel; the next
successful render of that same slot hides the line. Programming defects
propagate.

What each slot can actually raise (the shared tuple is the union; nothing
outside it is treated as data):

* ``report`` — ``report_view``. Academic artifact reads swallow their own IO.
  ``page_view`` / the runtime and template readers still raise ``KeyError``,
  ``TypeError`` and ``ValueError`` on a malformed projection, and ``OSError``
  if a file read is not swallowed underneath.
* ``cases`` — ``case_views`` (``translation_truth`` already returns ``{}`` on
  any failure). Same shape errors from ``workspace_cases``.
* ``qa`` — ``qa_view``. Compliance / structural QA on a bad state:
  ``KeyError``, ``TypeError``, ``ValueError``.
* ``qa-sync`` — ``qa_view`` plus ``sync_structural_qa`` → ``mutate_job_state``.
  ``ValueError`` (missing job), ``OSError`` (snapshot write),
  ``json.JSONDecodeError`` / ``UnicodeDecodeError`` (corrupt ``state.json``),
  ``ColdStateError`` (damaged v2 snapshot). A busy-worker or stale-revision
  ``RuntimeError``, and ``StoreLockTimeout``, are not data and still propagate.
* ``followup`` — ``followup_view``. ``run_facts`` raises ``ValueError`` /
  ``TypeError`` on a bad latency; ``state_facts`` raises ``KeyError`` when a
  nested mapping is the wrong shape. Recovery and the blocking list are
  already swallowed inside the adapter.
* ``details`` — ``task_details``. ``int(...)`` in the setup view raises
  ``ValueError``; a malformed profile raises ``TypeError`` / ``KeyError``.
  Project-memory reads are swallowed inside the adapter.
* ``details-facts`` — ``run_facts``. ``float`` / ``int`` on the usage ledger
  raise ``ValueError`` or ``TypeError``.
* ``activity`` — ``activity_events``. The log reader swallows ``OSError`` and
  per-line JSON, but ``line.decode("utf-8")`` still raises ``UnicodeDecodeError``.
  ``activity_rows`` raises ``TypeError`` when metadata is not a mapping.
* ``terms`` — ``glossary_view``. ``source_forms`` raises ``TypeError`` when an
  entry is not a mapping. ``AttributeError`` from ``.get`` on a non-dict entry
  is left alone: it is a programming defect, not this tuple.
* ``review`` — ``review_queue`` and the prepared ``(state, view)`` pair.
  ``KeyError`` / ``TypeError`` / ``ValueError`` from the projection.
  ``IndexError`` on a truncated pair is not included: ``apply`` always stores
  a 2-tuple, so a short one is a bug.
* ``pdf`` — ``pdf_available``. ``has_pdf_source`` already turns an ``OSError``
  on the header read into "no PDF". ``OSError`` / ``ValueError`` that still
  escape (or are injected) are logged instead of aborting the open.
* ``source`` — ``source_context_available`` → ``load_source``. ``read_bytes``
  raises ``OSError`` (permission, or the file vanished after ``is_file``).
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from folith.storage.cold_state import ColdStateError

from . import adapter
from . import i18n

_log = logging.getLogger(__name__)

#: One line, already in every Qt catalog. Missing translations fall back to it.
PLACEHOLDER_TEXT = "这一页无法渲染。"

#: Data, IO and adapter failures. ``AdapterError`` and ``ColdStateError`` are
#: ``RuntimeError`` subclasses listed by name so a bare ``RuntimeError`` still
#: propagates. ``JSONDecodeError`` and ``UnicodeDecodeError`` are ``ValueError``
#: subclasses, listed so the set is obvious at the call site.
RENDER_FAILURES: tuple[type[BaseException], ...] = (
    OSError,
    json.JSONDecodeError,
    UnicodeDecodeError,
    ValueError,
    KeyError,
    TypeError,
    adapter.AdapterError,
    ColdStateError,
)


class RenderAttempt:
    """Result of one :func:`protect` block.

    ``failed`` is set only when the block raised a member of
    :data:`RENDER_FAILURES`. Any other exception leaves it false and propagates.
    """

    __slots__ = ("failed",)

    def __init__(self) -> None:
        self.failed = False


def _reason(exc: BaseException) -> str:
    """Short log text. ``OSError`` keeps ``strerror`` only — ``str(exc)`` appends the path."""
    if isinstance(exc, OSError):
        text = exc.strerror or ""
    else:
        text = str(exc)
    text = " ".join(text.split())
    if "/" in text or "\\" in text:
        text = ""
    if len(text) > 160:
        text = text[:157] + "..."
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _slots(host: Any) -> dict[str, str]:
    slots = getattr(host, "_render_guard_slots", None)
    if slots is None:
        slots = {}
        host._render_guard_slots = slots
    return slots


def _banner(host: Any, *, create: bool) -> Any:
    banner = getattr(host, "_render_guard_banner", None)
    if banner is not None or not create:
        return banner
    from . import style as style_module

    banner = style_module.NoticeStrip("", tone="danger", parent=host)
    banner.setProperty("renderGuard", "error")
    layout = host.layout()
    if layout is not None:
        layout.insertWidget(0, banner)
    host._render_guard_banner = banner
    return banner


def placeholder(host: Any) -> Any:
    """The error strip on ``host``, or ``None`` if this panel has not failed yet."""
    return getattr(host, "_render_guard_banner", None)


def _refresh(host: Any) -> None:
    slots = getattr(host, "_render_guard_slots", None) or {}
    banner = _banner(host, create=bool(slots))
    if banner is None:
        return
    # One line for the whole panel. A later success of every open slot hides it.
    banner.set_text(i18n.tr(PLACEHOLDER_TEXT) if slots else "")


def record(host: Any, slot: str, exc: BaseException) -> None:
    """Log ``exc`` and show the placeholder. The panel object is not rendered blank."""
    _log.warning(
        "%s render failed on %s: %s",
        slot, type(host).__name__, _reason(exc),
        exc_info=(type(exc), exc, exc.__traceback__))
    _slots(host)[slot] = slot
    _refresh(host)


def clear(host: Any, slot: str) -> None:
    """Drop ``slot``. The strip hides once no slot on this panel is still failing."""
    slots = getattr(host, "_render_guard_slots", None)
    if not slots or slot not in slots:
        return
    slots.pop(slot, None)
    _refresh(host)


@contextmanager
def protect(
    host: Any, slot: str, remember: Callable[[], None] | None = None,
) -> Iterator[RenderAttempt]:
    """Run a projection. Expected failures are logged and shown; other errors propagate.

    ``remember`` runs only after a clean exit (cache keys must not stick a failure,
    or the next render would skip the slot and leave the placeholder up).
    """
    attempt = RenderAttempt()
    try:
        yield attempt
    except RENDER_FAILURES as exc:
        attempt.failed = True
        record(host, slot, exc)
    else:
        clear(host, slot)
        if remember is not None:
            remember()
