"""Localized ActivityPanel text for role-event rows (#943)."""
from __future__ import annotations

from typing import Any, Mapping

from . import i18n

_ROLE_KEYS = {
    "translator": "翻译",
    "reviewer": "审校",
    "repairer": "修复",
    "human": "人工",
    "deliverer": "交付",
}
_STATUS_KEYS = {
    "completed": "已完成",
    "running": "运行中",
    "failed": "失败",
    "paused": "已暂停",
    "cancelled": "任务已取消",
    "cancelling": "正在取消",
    "interrupted": "已中断",
    "stalled": "已中断",
    "needs_review": "待审校",
    "rejected": "已拒绝",
    "skipped": "已跳过",
    "queued": "等待中",
    "starting": "启动中",
    "resume_requested": "已请求继续",
    "waiting_external": "等待中",
}


def _role_text(role: Any) -> str:
    if not role:
        return i18n.tr("任务")
    key = _ROLE_KEYS.get(str(role))
    return i18n.tr(key) if key else str(role)


def _status_text(status: Any) -> str:
    key = _STATUS_KEYS.get(str(status or ""))
    return i18n.tr(key) if key else str(status or "")


def _clip(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


def label(row: Mapping[str, Any]) -> str:
    """Localized row summary mirroring the role-event semantics."""
    role = row.get("role")
    role_status = str(row.get("role_status") or row.get("status") or "")
    operation = row.get("operation")
    batch = row.get("batch")
    segment_ids = row.get("segment_ids") or []
    artifacts = row.get("artifacts") or []
    reason = row.get("reason")
    role_text = _role_text(role)
    if role_status in ("failed", "interrupted", "stalled"):
        text = f"{role_text} · {i18n.tr('失败')}"
    elif role_status == "paused":
        text = f"{role_text} · {i18n.tr('已暂停')}"
    elif role_status in ("cancelled", "cancelling"):
        text = f"{role_text} · {_status_text(role_status)}"
    elif role_status in ("needs_review", "rejected", "skipped"):
        text = f"{role_text} · {_status_text(role_status)}"
    elif role == "translator" and batch is not None:
        text = f"{role_text} · {i18n.tr('批次')} {batch}"
        if segment_ids:
            text += (f"{i18n.tr('（')}{len(segment_ids)} "
                     f"{i18n.tr('段')}{i18n.tr('）')}")
    elif role in ("reviewer", "repairer") and batch is not None:
        text = f"{role_text} · {i18n.tr('批次')} {batch}"
    elif role == "human" and operation:
        text = f"{role_text} · {operation}"
    elif role == "deliverer":
        ref = (artifacts[0].get("ref") if artifacts else "") or ""
        text = f"{role_text} · {ref}".strip(" ·")
    elif role_status == "running":
        text = f"{role_text} · {i18n.tr('运行中')}"
        if operation:
            text += f" · {operation}"
    else:
        text = f"{role_text} · {_status_text(role_status)}"
    if reason:
        text = f"{text}{i18n.tr('：')}{_clip(reason, 60)}"
    return text


def detail(row: Mapping[str, Any]) -> str:
    """Localized multiline tooltip detail for one role-event row."""
    lines: list[str] = []
    operation = row.get("operation")
    attempt = row.get("attempt")
    batch = row.get("batch")
    section_id = row.get("section_id")
    segment_ids = row.get("segment_ids") or []
    handoff_from = row.get("handoff_from")
    handoff_to = row.get("handoff_to")
    reason = row.get("reason")
    artifacts = row.get("artifacts") or []
    call_id = row.get("call_id")
    if operation:
        lines.append(f"{i18n.tr('操作：')}{operation}")
    if attempt is not None:
        lines.append(f"{i18n.tr('运行尝试：')}{attempt}")
    if batch is not None:
        lines.append(f"{i18n.tr('批次：')}{batch}")
    if section_id:
        lines.append(f"{i18n.tr('章节：')}{section_id}")
    if segment_ids:
        separator = "、" if i18n.language() == "zh-CN" else ", "
        lines.append(f"{i18n.tr('段落：')}"
                     f"{separator.join(str(item) for item in segment_ids)}")
    if handoff_from and handoff_to:
        lines.append(f"{i18n.tr('交接：')}{_role_text(handoff_from)}"
                     f" → {_role_text(handoff_to)}")
    elif handoff_from:
        lines.append(f"{i18n.tr('交接：来自')} {_role_text(handoff_from)}")
    elif handoff_to:
        lines.append(f"{i18n.tr('交接：交给')} {_role_text(handoff_to)}")
    if reason:
        lines.append(f"{i18n.tr('原因：')}{reason}")
    for artifact in artifacts:
        if not isinstance(artifact, Mapping):
            continue
        target = artifact.get("path") or artifact.get("ref") or ""
        if target:
            lines.append(f"{i18n.tr('产物：')}{target}")
    if call_id:
        lines.append(f"{i18n.tr('调用：')}{call_id}")
    return "\n".join(lines)
