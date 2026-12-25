"""项目里保存的翻译判断（#979 C1）：归一化与恢复副本。

``project.json`` 的 ``concept_precedents`` 是唯一真值，每条是一本书里由人确认
过的概念决定。同一概念在不同书里的不同判断并列保存。

旧版本（0.9.1 及更早）保存项目时会整个丢掉它不认识的键，所以另在项目目录
存一份恢复副本：键缺失或值不是列表（损坏）时才读回；空列表表示用户清空过，
不恢复。
副本只用于恢复，不参与任何判断。写入跟随 ``save_project``，调用方照常持有
``core.project_mutation_lock``。
"""
from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any, List, Mapping, MutableMapping

from folith.concept_cards import normalize_concept_decisions

_log = logging.getLogger(__name__)

KEY = "concept_precedents"
BACKUP_FILE = "concept_precedents.backup.json"
_SOURCE_FIELDS = ("source_job_id", "source_title", "confirmed_at")


def normalize_precedents(raw: Any) -> List[dict]:
    """只收 ``status == "confirmed"`` 的决定；按段号写的例外属于原书，不带走。"""
    result: List[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping) or item.get("status") != "confirmed":
            continue
        card = normalize_concept_decisions(
            {"cards": {"entry": dict(item)}})["cards"].get("entry")
        if not card:
            continue
        card.pop("exceptions", None)
        card.pop("decided_at", None)
        for field in _SOURCE_FIELDS:
            card[field] = str(item.get(field) or "").strip()[:300]
        if card not in result:
            result.append(card)
    return result


def read_backup(directory: Path) -> "List[dict] | None":
    """副本不存在或读不出时返回 None（与“空列表”区分）。纯读取。"""
    try:
        raw = json.loads((directory / BACKUP_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return normalize_precedents(raw) if isinstance(raw, list) else None


def restore_missing(project: MutableMapping[str, Any], raw: Any, directory: Path) -> None:
    if isinstance(raw, Mapping) and not isinstance(raw.get(KEY), list):
        saved = read_backup(directory)
        if saved is not None:
            project[KEY] = saved


def write_backup(project: Mapping[str, Any], directory: Path) -> None:
    """正本已经写成功，副本写失败只记日志，旧副本保持原样。"""
    if KEY not in project:
        return
    tmp = directory / f"{BACKUP_FILE}.{uuid.uuid4().hex}.tmp"
    try:
        tmp.write_text(json.dumps(project[KEY], ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        tmp.replace(directory / BACKUP_FILE)
    except OSError as exc:
        _log.warning("judgment backup not written (%s)", type(exc).__name__)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
