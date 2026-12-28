"""Deterministic, zero-latency offline provider shared by UV2/UV3/UV6.

It is the same contract the repository's audit scripts use (``core.call_llm``
replacement), but it lives in the kit so both revisions see exactly the same
responses and the recorded prompts are comparable.  No network is contacted.
"""
from __future__ import annotations

import json
import re
import threading
from typing import Any

TRANSLATOR_MARK = "学术翻译专家"
REVIEWER_MARK = "独立的翻译审校专家"
KNOWLEDGE_MARK = "翻译流知识抽取器"
DIGEST_MARK = "文档理解器"
SYNOPSIS_MARK = "全书理解器"

CURRENT_BATCH_HEADER = "【待翻译段落（按序号返回等长数组）】"
_NUMBERED_RE = re.compile(r"^\s*(\d+)\.\s?(.*)$", re.M)
_REPAIR_RE = re.compile(r"^\s*\d+\.\s?原文：(.*)$", re.M)
_TOKEN_RE = re.compile(r"\[[^\]]+\]|%[sd]|\{[^}]+\}")


def _numbered_prompt(text: str) -> str:
    """条目标签还原成行首编号；自带一份，旧版本基线也要能跑。"""
    return re.sub(r"^【(?:条目|待译条目|待译项|ITEM-TAG)\s*(\d+)】\n", r"\1. ", text, flags=re.M)


def fake_target(source: str) -> str:
    """Deterministic Chinese target that keeps protected tokens."""
    kept = " ".join(_TOKEN_RE.findall(source or ""))
    body = "该段描述了宁静的河岸场景。"
    return (body + (" " + kept if kept else "")).strip()


def segments_from_prompt(user: str) -> list[str]:
    """Recover the batch's source segments from any of the prompt shapes."""
    user = _numbered_prompt(user)
    if CURRENT_BATCH_HEADER in user:
        tail = user.rsplit(CURRENT_BATCH_HEADER, 1)[1]
        return [match.group(2) for match in _NUMBERED_RE.finditer(tail)]
    if "问题清单" in user:
        return [match.group(1) for match in _REPAIR_RE.finditer(user)]
    return [match.group(2) for match in _NUMBERED_RE.finditer(user)]


def role_for(system: str, user: str) -> str:
    if REVIEWER_MARK in system:
        return "reviewer"
    if KNOWLEDGE_MARK in system:
        return "knowledge"
    if DIGEST_MARK in system or SYNOPSIS_MARK in system:
        return "digest"
    if TRANSLATOR_MARK in system or "翻译" in system:
        return "translator"
    return "other"


class RecordingProvider:
    """A ``core.call_llm``-compatible callable that records every request."""

    def __init__(self, *, record: bool = True) -> None:
        self.record = record
        self.calls: list[dict] = []
        self._lock = threading.Lock()

    def __call__(self, provider: str, api_key: str, model: str, system: str,
                 user: str, temperature: float = 0.1, **kwargs: Any) -> str:
        role = role_for(system, user)
        response = self._respond(role, system, user)
        if self.record:
            with self._lock:
                self.calls.append({
                    "index": len(self.calls),
                    "role": role,
                    "provider": provider,
                    "model": model,
                    "system": system,
                    "user": user,
                    "response": response,
                })
        return response

    def _respond(self, role: str, system: str, user: str) -> str:
        if role == "reviewer":
            return json.dumps({"findings": [], "evidence_requests": []},
                              ensure_ascii=False)
        if role == "knowledge":
            return "[]"
        if role == "digest":
            return json.dumps({
                "summary": "段落概要", "key_entities": [], "key_terms": [],
                "open_threads": [], "translation_notes": [],
                "document_arc": "", "themes": [], "entities": [], "terms": [],
            }, ensure_ascii=False)
        if role == "translator":
            sources = segments_from_prompt(user)
            return json.dumps([fake_target(source) for source in sources],
                              ensure_ascii=False)
        return "[]"

    def reset(self) -> None:
        with self._lock:
            self.calls = []

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self.calls)


def requests_only(calls: list[dict]) -> list[dict]:
    """Drop the response body when only the request shape is compared."""
    return [{"index": call["index"], "role": call["role"],
             "system": call["system"], "user": call["user"]} for call in calls]
