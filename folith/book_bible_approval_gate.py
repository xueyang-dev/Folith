"""Read-only startup gate and projection for #944 approval work orders.

The approved design (``design-944-approval.md`` §5) gates translation startup on
the persisted ``book_bible_approval`` work order.  This module contains all of
that logic; core and worker startup call :func:`evaluate_start_gate` and
:func:`publish_blocked_start` with only a few lines.

Rules:

* First release is feature-off: when :func:`approval_feature_enabled` is false
  no approval state is read, normalised, copied or written and startup behaves
  exactly like the legacy pipeline (``reason="feature_disabled"``).
* A task without an approval object/work order stays allowed (legacy tasks).
* ``proposed`` / ``pending_approval`` work orders block startup *before* any
  model call, glossary auto-freeze or TM write, with a recoverable
  ``pending_chief_approval`` runtime status (not paused/failed, no
  ``translation_failures``).
* ``rejected`` / stale / unapproved orders block with their own reason.
* ``approved`` orders are allowed to start; repeated worker starts are still
  deduplicated by the existing worker lock/liveness checks (the approved order
  is never treated as a new proposal or re-frozen).
* A newer schema version is read-only passthrough: it is never rewritten and
  its unknown work order does not block the legacy flow.
* A present but corrupt work order blocks conservatively as pending approval
  instead of guessing that it is safe to run.

The module is pure except :func:`publish_blocked_start`, which receives the
core module explicitly and only publishes the recoverable runtime projection.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

__all__ = [
    "PENDING_CHIEF_APPROVAL",
    "PENDING_REASON",
    "BLOCKED_RUNTIME_STATUS",
    "StartGateResult",
    "approval_feature_enabled",
    "evaluate_start_gate",
    "start_gate",
    "state_start_gate",
    "approval_start_gate",
    "start_gate_for_state",
    "start_gate_tuple",
    "StartGateTuple",
    "start_gate_projection",
    "start_gate_result",
    "start_gate_tuple",
    "publish_blocked_start",
    "blocked_pipeline_state",
    "block_start",
    "gate_pipeline_state",
    "block_worker_start",
]

PENDING_CHIEF_APPROVAL = "pending_chief_approval"
PENDING_REASON = "pending_chiefs_approval"
BLOCKED_RUNTIME_STATUS = PENDING_CHIEF_APPROVAL
PENDING_LABEL = "待总编审批"
#: Mirrors the first-release default in book_bible_approval_state (off);
#: evaluate_start_gate delegates to the state module so monkeypatching there
#: is honored.
DEFAULT_FEATURE_ENABLED = False

_ALLOWED = "allowed"
_BLOCKED = "blocked"
_STATUS_PENDING = "pending_approval"
_STATUS_PROPOSED = "proposed"
_STATUS_APPROVED = "approved"
_STATUS_REJECTED = "rejected"
_STATUS_STALE = "stale"


def _state_module():
    from . import book_bible_approval_state as _state  # noqa: PLC0415
    return _state


def approval_feature_enabled(source: Any = None, *,
                             explicit: Optional[bool] = None) -> bool:
    """Delegate the default-off task feature switch to the state module."""
    return _state_module().approval_feature_enabled(source, explicit=explicit)


class StartGateResult(dict):
    """Dict result with attribute access and a tuple compatibility helper."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    @property
    def allowed(self) -> bool:
        return bool(self.get("allowed"))

    @property
    def blocked(self) -> bool:
        return not self.allowed

    @property
    def reason(self) -> str:
        return str(self.get("reason") or "")

    @property
    def status(self) -> str:
        return str(self.get("status") or "")

    @property
    def label(self) -> str:
        return str(self.get("label") or "")

    @property
    def projection(self) -> dict[str, Any]:
        return self  # the result itself is the read-only projection

    def as_tuple(self) -> tuple[bool, str]:
        return self.allowed, self.reason


@dataclass(frozen=True)
class _ApprovalFacts:
    order_id: str = ""
    version: Optional[int] = None
    status: str = ""
    approved_version: Optional[int] = None
    started_version: Optional[int] = None
    start_attempt_id: str = ""
    proposals_total: int = 0
    pending_proposals: int = 0
    needs_verification: int = 0
    read_only: bool = False
    warnings: tuple[str, ...] = ()


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean(value: Any) -> str:
    return str(value or "").strip().casefold()


def _raw_payload(state: Any) -> Any:
    if isinstance(state, Mapping):
        return state.get(_state_module().APPROVAL_KEY)
    return None


def _work_order_facts(state: Any) -> tuple[Optional[_ApprovalFacts], Optional[str]]:
    """Return (facts, corrupt_kind) from the raw persisted approval object.

    Uses the canonical reader when possible; a raw work-order object that
    normalization dropped as malformed is still detected so the gate can block
    conservatively instead of silently allowing startup.
    """
    state_mod = _state_module()
    raw = _raw_payload(state)
    if raw is None:
        return None, None
    if state_mod.is_high_version(raw):
        # Newer schemas are read-only passthrough: never guess, never block.
        return None, None
    if not isinstance(raw, Mapping):
        return None, None
    views = state_mod.read_book_bible_approval(state)
    work = views.work_order
    if work is not None:
        proposals = tuple(views.proposals)
        pending = sum(1 for item in proposals
                      if item.status == _STATUS_PENDING)
        needs_verify = sum(1 for item in proposals
                           if bool(item.needs_verification))
        raw_work = raw.get("work_order") if isinstance(raw, Mapping) else None
        attempt_id = ""
        if isinstance(raw_work, Mapping):
            attempt_id = str(raw_work.get("start_attempt_id") or "")
        return _ApprovalFacts(
            order_id=work.order_id,
            version=work.version,
            status=str(work.status or ""),
            approved_version=_as_int(work.approved_version),
            started_version=_as_int(work.started_version),
            start_attempt_id=attempt_id,
            proposals_total=len(proposals),
            pending_proposals=pending,
            needs_verification=needs_verify,
            read_only=bool(views.read_only),
            warnings=tuple(views.warnings),
        ), None
    raw_work = raw.get("work_order")
    if raw_work is None:
        # No work order: legacy / empty object stays allowed.
        return None, None
    if not isinstance(raw_work, Mapping):
        return _ApprovalFacts(), "malformed_work_order"
    raw_status = _clean(raw_work.get("status"))
    order_id = str(raw_work.get("order_id") or "").strip()
    version = _as_int(raw_work.get("version",
                                   raw_work.get("order_version")))
    approved_version = _as_int(raw_work.get("approved_version"))
    started_version = _as_int(raw_work.get("started_version"))
    raw_proposals = raw.get("proposals")
    pending = 0
    needs_verify = 0
    total = 0
    if isinstance(raw_proposals, (list, tuple)):
        for item in raw_proposals:
            if not isinstance(item, Mapping):
                continue
            total += 1
            if _clean(item.get("status")) in {_STATUS_PENDING,
                                              _STATUS_PROPOSED}:
                pending += 1
            if bool(item.get("needs_verification")):
                needs_verify += 1
    if (not raw_status or not order_id or version is None
            or raw_status not in {
                _STATUS_PENDING, _STATUS_PROPOSED, _STATUS_APPROVED,
                _STATUS_REJECTED, _STATUS_STALE}):
        return _ApprovalFacts(
            order_id=order_id, version=version,
            status=raw_status or "invalid",
            approved_version=approved_version,
            started_version=started_version,
            proposals_total=total, pending_proposals=pending,
            needs_verification=needs_verify,
        ), "malformed_work_order"
    return _ApprovalFacts(
        order_id=order_id,
        version=version,
        status=raw_status,
        approved_version=approved_version,
        started_version=started_version,
        start_attempt_id=str(raw_work.get("start_attempt_id") or ""),
        proposals_total=total,
        pending_proposals=pending,
        needs_verification=needs_verify,
    ), None


def _make_result(
    *,
    allowed: bool,
    reason: str,
    status: str,
    label: str,
    detail: str,
    facts: Optional[_ApprovalFacts] = None,
    corrupt_kind: Optional[str] = None,
) -> StartGateResult:
    facts = facts or _ApprovalFacts()
    pending = bool(not allowed and reason == PENDING_REASON)
    result = StartGateResult({
        "allowed": bool(allowed),
        "blocked": bool(not allowed),
        "outcome": _ALLOWED if allowed else _BLOCKED,
        "reason": reason,
        "status": status,
        "phase": status,
        "phase_label": label,
        "label": label,
        "detail": detail,
        "pending_chief_approval": pending,
        "requires_approval": pending or reason in {
            "work_order_not_approved", "work_order_rejected"},
        "order_id": facts.order_id,
        "version": facts.version,
        "order_status": facts.status,
        "approved_version": facts.approved_version,
        "started_version": facts.started_version,
        "start_attempt_id": facts.start_attempt_id,
        "already_started": bool(
            facts.status == _STATUS_APPROVED
            and facts.started_version is not None
            and facts.version is not None
            and facts.started_version == facts.version),
        "needs_claim": bool(
            allowed and facts.status == _STATUS_APPROVED
            and (facts.started_version is None
                 or facts.version is None
                 or facts.started_version != facts.version)),
        "proposal_count": facts.pending_proposals,
        "pending_proposals": facts.pending_proposals,
        "needs_verification": facts.needs_verification,
        "proposals_total": facts.proposals_total,
        "can_approve": bool(
            not allowed and facts.status in {_STATUS_PENDING,
                                             _STATUS_PROPOSED}
            and not corrupt_kind and not facts.read_only),
        "can_start": bool(allowed),
        "can_claim_start": bool(
            allowed and facts.status == _STATUS_APPROVED),
        "read_only": bool(facts.read_only),
        "corrupt": bool(corrupt_kind),
        "corrupt_kind": corrupt_kind or "",
        "warnings": list(facts.warnings),
    })
    return result


def evaluate_start_gate(
    state: Any = None,
    *,
    enabled: Optional[bool] = None,
    feature: Optional[bool] = None,
) -> StartGateResult:
    """Return the read-only startup gate decision for one task state.

    ``enabled``/``feature`` may override the task switch explicitly (tests or
    callers that already resolved it); by default the default-off feature
    switch in :mod:`folith.book_bible_approval_state` decides.
    """
    explicit = enabled if enabled is not None else feature
    state_mod = _state_module()
    if not state_mod.approval_feature_enabled(state, explicit=explicit):
        return _make_result(
            allowed=True, reason="feature_disabled",
            status="feature_disabled", label="审批流程未开启",
            detail="审批启动门禁未开启（默认关闭），保持原有启动流程。")

    raw = _raw_payload(state)
    dropped_work_order = False
    if isinstance(state, Mapping):
        dropped_work_order = any(
            isinstance(item, str)
            and "book_bible_approval: work_order dropped" in item
            for item in (state.get("warnings") or ()))
    if dropped_work_order and (
            raw is None or (isinstance(raw, Mapping)
                           and raw.get("work_order") is None)):
        return _make_result(
            allowed=False, reason=PENDING_REASON,
            status=PENDING_CHIEF_APPROVAL, label=PENDING_LABEL,
            detail="审批工单结构损坏，无法判断是否已批准；保守等待人工审批处理。",
            corrupt_kind="malformed_work_order")
    if raw is None or (isinstance(raw, Mapping) and not raw):
        return _make_result(
            allowed=True, reason="no_work_order",
            status="no_work_order", label="无需审批",
            detail="没有待审批工单，保持原有启动流程。")
    if state_mod.is_high_version(raw):
        warnings = [f"book_bible_approval: schema_version {raw.get('schema_version')} "
                    "is newer than supported; read-only passthrough"]
        facts = _ApprovalFacts(read_only=True, warnings=tuple(warnings))
        return _make_result(
            allowed=True, reason="no_work_order",
            status="no_work_order", label="无需审批",
            detail="审批状态由更新版本写入，按只读透传放行旧流程。",
            facts=facts)

    facts, corrupt = _work_order_facts(state)
    if corrupt:
        return _make_result(
            allowed=False, reason=PENDING_REASON,
            status=PENDING_CHIEF_APPROVAL, label=PENDING_LABEL,
            detail="审批工单结构损坏，无法判断是否已批准；保守等待人工审批处理。",
            facts=facts, corrupt_kind=corrupt)
    if facts is None:
        return _make_result(
            allowed=True, reason="no_work_order",
            status="no_work_order", label="无需审批",
            detail="没有待审批工单，保持原有启动流程。")

    status = _clean(facts.status)
    if status in {_STATUS_PENDING, _STATUS_PROPOSED}:
        return _make_result(
            allowed=False, reason=PENDING_REASON,
            status=PENDING_CHIEF_APPROVAL, label=PENDING_LABEL,
            detail="任务待总编审批：批准前不调用翻译模型、不自动冻结术语、不写 TM。",
            facts=facts)
    if status == _STATUS_REJECTED:
        return _make_result(
            allowed=False, reason="work_order_rejected",
            status="work_order_rejected", label="审批未通过",
            detail="审批工单已被拒绝；可重新提交新版本提议后再开工。",
            facts=facts)
    if status == _STATUS_APPROVED:
        if (facts.approved_version is None or facts.version is None
                or facts.approved_version != facts.version):
            return _make_result(
                allowed=False, reason="work_order_not_approved",
                status="work_order_not_approved", label="审批未生效",
                detail="工单尚未按当前版本批准，不能开工。",
                facts=facts)
        detail = ("已批准工单可直接开工一次；重复开始由现有 worker 锁与存活检查去重。")
        if facts.started_version is not None and facts.started_version == facts.version:
            detail = ("该批准版本已认领开工；重复开始不启动第二个 worker，"
                      "存活任务沿用 continue_job。")
        return _make_result(
            allowed=True, reason="approved", status="approved",
            label="已批准", detail=detail, facts=facts)
    # stale / unknown persisted status
    return _make_result(
        allowed=False, reason="work_order_not_approved",
        status="work_order_not_approved", label="审批已过期",
        detail="审批工单已过期或未批准，需要重新提交后审批。",
        facts=facts)


def start_gate_result(state: Any = None, **kwargs: Any) -> StartGateResult:
    return evaluate_start_gate(state, **kwargs)


start_gate_projection = start_gate_result


class StartGateTuple(tuple):
    """Tuple ``(allowed, reason)`` that also exposes projection fields.

    Keeps compatibility with the pure #294 ``(allowed, reason)`` helper while
    letting callers read ``gate["status"]`` / ``gate.allowed`` from the same
    state-level result.
    """

    def __new__(cls, result: StartGateResult):
        obj = super().__new__(cls, (bool(result.allowed), str(result.reason)))
        obj._result = result
        return obj

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            return self._result[key]
        return super().__getitem__(key)

    def get(self, key: Any, default: Any = None) -> Any:
        return self._result.get(key, default)

    def __getattr__(self, name: str) -> Any:
        try:
            return getattr(self._result, name)
        except AttributeError as exc:
            raise AttributeError(name) from exc

    @property
    def result(self) -> StartGateResult:
        return self._result


def start_gate_tuple(state: Any = None, **kwargs: Any) -> StartGateTuple:
    return StartGateTuple(evaluate_start_gate(state, **kwargs))


# Discoverable aliases for callers wiring a single state/gate helper.
start_gate = evaluate_start_gate
state_start_gate = evaluate_start_gate
approval_start_gate = evaluate_start_gate
start_gate_for_state = evaluate_start_gate


def publish_blocked_start(job_id: str, gate: Any = None, *,
                          core_module: Any = None,
                          state: Any = None) -> Any:
    """Publish the recoverable blocked runtime projection (never job state).

    Only called for a blocked decision; feature-off/approved paths never reach
    this function, so the default pipeline has zero writes from the gate.
    """
    if gate is None:
        return None
    allowed = gate.get("allowed") if isinstance(gate, Mapping) \
        else getattr(gate, "allowed", False)
    if allowed:
        return None
    if core_module is None:
        import core as core_module  # noqa: PLC0415 - same lazy boundary as core callers
    status = (gate.get("status") if isinstance(gate, Mapping)
              else getattr(gate, "status", "")) or PENDING_CHIEF_APPROVAL
    label = (gate.get("label") if isinstance(gate, Mapping)
             else getattr(gate, "label", "")) or PENDING_LABEL
    detail = (gate.get("detail") if isinstance(gate, Mapping)
              else getattr(gate, "detail", "")) or ""
    changes = {
        "status": status,
        "phase": status,
        "phase_label": label,
        "operation_label": label,
        "error": None,
        "worker": {"owner_pid": None, "worker_id": None,
                   "lease_expires_at": None},
        "event": detail,
        "event_name": status,
        "event_visibility": "user",
        "event_category": "lifecycle",
    }
    try:
        return core_module.update_runtime_state(
            job_id, on_timeout="skip", **changes)
    except Exception:  # noqa: BLE001 - projection must never turn a block into a failure
        return None


block_start = publish_blocked_start


class BlockedPipelineState(dict):
    """Copy of task state that exposes the recoverable status without saving.

    Underlying keys/equality match the authoritative state (so no new field is
    persisted), while ``result["status"]`` / ``result.status`` reports the
    blocked projection for callers of ``run_job_pipeline``.
    """

    def __init__(self, state: Mapping[str, Any], gate: StartGateResult):
        super().__init__(state)
        self.gate = gate

    @property
    def status(self) -> str:
        return str(self.gate.get("status") or PENDING_CHIEF_APPROVAL)

    @property
    def approval_gate(self) -> StartGateResult:
        return self.gate

    def _virtual(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "phase": self.status,
            "phase_label": str(self.gate.get("label") or PENDING_LABEL),
            "status_label": str(self.gate.get("label") or PENDING_LABEL),
            "reason": str(self.gate.get("reason") or ""),
            "approval_gate": self.gate,
            "pending_chief_approval": bool(
                self.gate.get("pending_chief_approval")),
            "requires_approval": bool(self.gate.get("requires_approval")),
        }

    def __getitem__(self, key: Any) -> Any:
        virtual = self._virtual()
        if key in virtual:
            return virtual[key]
        return super().__getitem__(key)

    def get(self, key: Any, default: Any = None) -> Any:
        virtual = self._virtual()
        if key in virtual:
            return virtual[key]
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        return key in self._virtual() or super().__contains__(key)


def blocked_pipeline_state(state: Any,
                           gate: StartGateResult) -> BlockedPipelineState:
    if isinstance(state, Mapping):
        return BlockedPipelineState(state, gate)
    return BlockedPipelineState({}, gate)


def gate_pipeline_state(job_id: str, state: Any, *,
                        core_module: Any = None) -> Optional[BlockedPipelineState]:
    """Pipeline startup hook: None when allowed, blocked view otherwise."""
    gate = evaluate_start_gate(state)
    if gate.allowed:
        return None
    publish_blocked_start(job_id, gate, core_module=core_module)
    return blocked_pipeline_state(state, gate)


def block_worker_start(job_id: str, state: Any, *,
                       core_module: Any = None) -> bool:
    """Worker-spawn hook: True when blocked (and runtime projection published)."""
    gate = evaluate_start_gate(state)
    if gate.allowed:
        return False
    publish_blocked_start(job_id, gate, core_module=core_module)
    return True
