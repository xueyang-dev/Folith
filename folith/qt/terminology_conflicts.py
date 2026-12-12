"""术语冲突分类（从 ``views.py`` 抽出，保持大文件只降不升）。

视图只负责展示；冲突类型的判定是纯函数，放在这里供任务库/术语面板共用。
"""
from __future__ import annotations

from . import i18n

TERMINOLOGY_CONFLICT_KINDS = (
    ("all", "全部冲突类型"),
    ("multiple", "同一源术语多个译名"),
    ("missing", "未采用首选译名"),
    ("forbidden", "使用禁用译名"),
    ("duplicate", "潜在重复术语"),
    ("ai", "AI 建议与人工决定冲突"),
    ("other", "其他术语一致性问题"),
)


def terminology_conflict_kind(item: dict) -> str:
    """Classify a terminology review item without creating a second queue.

    Persisted finding types are authoritative. Older finding records did not
    consistently carry a type, so their summaries are the compatibility
    fallback.
    """
    finding_type = str(item.get("finding_type") or "")
    summary = str(item.get("summary") or item.get("reason") or "")
    if finding_type in ("glossary_source_conflict", "entity_conflict"):
        return "multiple"
    if finding_type == "glossary_duplicate_conflict":
        return "duplicate"
    if finding_type == "glossary_ai_conflict":
        return "ai"
    if "禁止译名" in summary:
        return "forbidden"
    if "多种译法" in summary:
        return "multiple"
    if finding_type in ("glossary", "glossary_stale") \
            or "首选译名" in summary or "锁定保留项" in summary:
        return "missing"
    return "other"


def terminology_conflict_label(kind: str) -> str:
    label = next((label for code, label in TERMINOLOGY_CONFLICT_KINDS
                  if code == kind), "其他术语一致性问题")
    return i18n.tr(label)
