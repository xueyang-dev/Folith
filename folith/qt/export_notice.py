"""User-visible notice for a current-copy export (#829/#936)."""
from __future__ import annotations

from . import i18n


def export_notice(written, target) -> dict:
    """Return ``{"message", "error"}`` for the export completion toast."""
    leftovers = list(getattr(written, "leftovers", []) or [])
    message = i18n.tr(
        '已导出 {v0} 个文件到 {v1}（未冻结交付，仅供查看）。',
        v0=len(written), v1=target)
    if leftovers:
        message += "\n" + i18n.tr(
            '导出完成，但临时文件未能清理：{v0}。请手动删除这些文件。',
            v0="、".join(leftovers))
    return {"message": message, "error": bool(leftovers)}
