"""任务库里的字：书名、语言方向、状态、分组。

只把任务行（:class:`folith.qt.adapter.JobRow`）翻成用户能懂的话，不算任何新的业务结论：
状态来自 :mod:`folith.qt.status_voice`，进度和运行阶段沿用工作台的口径。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from folith import project_digest, source_languages

from . import adapter, i18n, stage as stage_model, status_voice, xliff_io

#: 状态 → 文字颜色（``theme_tokens`` 的 token 名）。
TONE_TOKENS = {"active": "accent", "ok": "library-ok", "warn": "library-warn",
               "danger": "library-danger", "muted": "library-ink-3"}


# ---------------------------------------------------------------------------
# 书名、格式、语言方向
# ---------------------------------------------------------------------------
_SUFFIXES = tuple(sorted({*adapter.SOURCE_SUFFIXES, *xliff_io.BILINGUAL_SUFFIXES},
                         key=len, reverse=True))


def book_title(row) -> str:
    """书名：文件名去掉扩展名；没有文件名时用任务号。"""
    name = " ".join(str(getattr(row, "filename", "") or "").split())
    for suffix in _SUFFIXES:
        if len(name) > len(suffix) and name.lower().endswith(suffix):
            name = name[:-len(suffix)].rstrip()
            break
    if is_unreadable(row):
        name = name.strip("（）()")          # 读不出来的任务：核心给的名字带一对括号
    return name or str(getattr(row, "job_id", "") or "") or i18n.tr("未命名任务")


def book_format(row) -> str:
    """封面左下角的格式：EPUB / DOCX / …"""
    name = str(getattr(row, "filename", "") or "")
    suffix = name.rsplit(".", 1)[-1] if "." in name else ""
    return {"MARKDOWN": "MD"}.get(suffix.upper(), suffix.upper()[:5])


#: 语言（保存值）→（中文界面的一字简称, 其他界面的代码）。
_SHORT = {
    "English": ("英", "EN"), "简体中文": ("中", "ZH"), "繁体中文": ("繁中", "ZH-TW"),
    "日本語": ("日", "JA"), "한국어": ("韩", "KO"), "Deutsch": ("德", "DE"),
    "Français": ("法", "FR"), "Español": ("西", "ES"), "Italiano": ("意", "IT"),
    "Português": ("葡", "PT"), "Русский": ("俄", "RU"), "Nederlands": ("荷", "NL"),
    "Polski": ("波兰", "PL"), "Українська": ("乌克兰", "UK"), "Tiếng Việt": ("越", "VI"),
    "Türkçe": ("土", "TR"), "العربية": ("阿", "AR"), "اردو": ("乌尔都", "UR"),
    "فارسی": ("波斯", "FA"), "ئۇيغۇرچە": ("维", "UG"), "עברית": ("希伯来", "HE"),
}


@lru_cache(maxsize=256)
def _short_names(text: str) -> tuple[str, str]:
    # 匹配要把所有语言的所有写法比一遍；同一种语言在一屏里会问几十次。
    return _SHORT.get(source_languages.match(text) or text) or (text[:8], text[:8])


def language_short(value: str) -> str:
    """一种语言的短写；不认识的原样显示（不猜）。"""
    text = str(value or "").strip()
    return _short_names(text)[0 if i18n.language().startswith("zh") else 1] if text else ""


def source_language(job_id: str) -> str:
    """原文语言：只看已经读进内存的任务摘要；还没读到就是空，不为它再读一次盘。"""
    return str(project_digest.peek_state(job_id).get("source_lang") or "")


def language_pair(row, source: str | None = None) -> str:
    """「英 → 中」。原文语言未知时只写目标语言，不编一个。"""
    source = source_language(row.job_id) if source is None else source
    left, right = language_short(source), language_short(getattr(row, "target_lang", ""))
    if not left or left == right:
        return right
    # 方向是从左到右的约定；阿拉伯语界面里不隔离就会被排成「ZH → EN」。
    return f"\u2066{left} → {right}\u2069" if right else left


def segments_text(row) -> str:
    count = int(getattr(row, "segment_count", 0) or 0)
    return i18n.tr("{v0} 段", v0=f"{count:,}") if count else ""


def stamp_text(value: str) -> str:
    text = (value or "").replace("T", " ")[:16]
    # 阿拉伯语里不隔离的话，日期和时间会左右对调。
    return f"\u2066{text}\u2069" if text and i18n.language() == "ar" else text


# ---------------------------------------------------------------------------
# 进度与运行状态
# ---------------------------------------------------------------------------
def row_percent(row) -> int | None:
    """从进度/状态文案里取出百分比（"正在翻译 · 63%"），没有就返回 None。"""
    runtime = getattr(row, "runtime", {}) or {}
    total = int(runtime.get("total_units") or 0)
    if total > 0:
        return max(0, min(100, round(100 * int(runtime.get("completed_units") or 0) / total)))
    saved = getattr(row, "progress_percent", None)
    if saved is not None:
        return max(0, min(100, int(saved)))
    for text in (getattr(row, "progress_label", ""), getattr(row, "status_label", "")):
        match = re.search(r"(\d{1,3})\s*%", str(text or ""))
        if match:
            return max(0, min(100, int(match.group(1))))
    return None


def library_run_view(row) -> tuple[str, str]:
    """Same runtime colour semantics as the workbench, from lightweight reads."""
    from .views import run_status_view

    status = getattr(row, "runtime_status", "")
    note = i18n.tr_dynamic(row.status_label)
    if status == "stalled":
        note = i18n.tr('暂无运行信号')
    elif status == "failed":
        note = i18n.tr('步骤失败') + (" · " + row.error if row.error else "")
    elif status in ("paused", "interrupted", "cancelled", "idle_incomplete"):
        note = i18n.tr_dynamic({"paused": "已暂停", "interrupted": "上次运行已中断",
                                "cancelled": "任务已取消", "idle_incomplete": "未完成"}[status])
    tone, line = run_status_view(
        {"status": status, "runtime": getattr(row, "runtime", {})},
        note=note, running=row.active,
        completed=0, total=0, unit="",
        job_id=str(getattr(row, "job_id", "") or ""))
    return tone, line or i18n.tr_dynamic(row.status_label)


@dataclass(frozen=True)
class Status:
    """卡片第二行的状态：几个字 + 颜色 + 悬停时的一句解释。"""

    text: str
    tone: str
    detail: str = ""
    #: 只有正在运行才有数字；进度条也只在这时出现。
    percent: int | None = None

    @property
    def token(self) -> str:
        return TONE_TOKENS[self.tone]


def _running(row) -> Status:
    percent = row_percent(row)
    run_tone, line = library_run_view(row)
    if run_tone == "stalled":
        return Status(i18n.tr("没有进展"), "warn", line, percent)
    if run_tone == "retrying":
        text = i18n.tr("正在重试")
    elif stage_model.stage_headline(runtime=row.runtime, state={})["stage"] == stage_model.REVIEW:
        text = i18n.tr("审校中")
    else:
        text = i18n.tr("翻译中")
    if percent is not None:
        text = f"{text} {percent}%"
    return Status(text, "active", line, percent)


def status_of(row) -> Status:
    """一个任务现在怎么样，用用户的话说。"""
    copy = status_voice.task_status_copy(row.status_label, blocking=row.attention_count)
    if is_unreadable(row) or copy.key == "unreadable":
        return Status(i18n.tr("无法读取"), "danger", str(row.error or "") or copy.detail)
    if usage_cap_stopped(row):
        return Status(i18n.tr("已到用量上限"), "warn",
                      i18n.tr("不再发新请求；调高上限后可继续，译好的段落都保留。"))
    if row.active:
        return _running(row)
    runtime = str(row.runtime_status or "")
    if runtime == "failed":
        error = (row.runtime or {}).get("error")
        message = error.get("message") if isinstance(error, dict) else error
        return Status(i18n.tr("出错"), "danger", i18n.tr_dynamic(str(message or "")))
    if runtime == "stalled":
        return Status(i18n.tr("没有进展"), "warn", library_run_view(row)[1])
    finished = copy.key in ("ready", "frozen", "diverged")
    if runtime == "paused" and not finished:
        return Status(i18n.tr("已暂停"), "warn", library_run_view(row)[1])
    if runtime == "interrupted" and not finished:
        return Status(i18n.tr("已中断"), "warn", library_run_view(row)[1])
    return {
        "ready": lambda: Status(i18n.tr("待交付"), "ok", i18n.tr("译文已就绪，可以交付")),
        "frozen": lambda: Status(i18n.tr("已交付"), "muted"),
        "diverged": lambda: Status(i18n.tr("交付后有改动"), "warn",
                                   i18n.tr("交付之后又改过，需要重新交付")),
        "review": lambda: Status(i18n.tr("待审校"), "warn", i18n.tr("译文已完成，等你审校")),
        "academic": lambda: Status(i18n.tr("待学术复核"), "warn"),
        "terms": lambda: Status(i18n.tr("待确认术语"), "warn", i18n.tr("有候选术语等你确认")),
        "blocked": lambda: Status(i18n.tr("有问题待处理"), "warn",
                                  i18n.tr("交付前还有问题要处理")),
        "interrupted": lambda: Status(i18n.tr("已中断"), "warn",
                                      i18n.tr("上次运行中断，可以接着做")),
        "pending": lambda: Status(i18n.tr("待翻译"), "muted", i18n.tr("还没有开始翻译")),
    }.get(copy.key, lambda: Status(copy.label, "muted", copy.detail))()


def usage_cap_stopped(row) -> bool:
    """Whether this paused task stopped because its usage cap was reached."""
    runtime = getattr(row, "runtime", None)
    if not isinstance(runtime, dict):
        return False
    error = runtime.get("error")
    if isinstance(error, dict) and error.get("type") == "UsageCapReachedError":
        return True
    if isinstance(runtime.get("runtime"), dict):
        nested = runtime["runtime"].get("error")
        if isinstance(nested, dict) and nested.get("type") == "UsageCapReachedError":
            return True
    return str(runtime.get("phase_label") or "") == "用量到上限已暂停"


# ---------------------------------------------------------------------------
# 侧栏的状态分组
# ---------------------------------------------------------------------------
#: 侧栏「状态」组的键，按显示顺序。
GROUPS = ("active", "ready", "delivered", "errored")


def group_label(key: str) -> str:
    return {"active": lambda: i18n.tr("运行中"), "ready": lambda: i18n.tr("待交付"),
            "delivered": lambda: i18n.tr("已交付"), "errored": lambda: i18n.tr("有错误")}.get(key, lambda: i18n.tr("全部任务"))()


def is_unreadable(row) -> bool:
    return bool(str(getattr(row, "error", "") or "").strip())


def in_group(row, key: str) -> bool:
    status_key = status_voice.task_status_copy(row.status_label).key
    if key == "active":
        return bool(row.active)
    if key == "ready":
        return status_key == "ready" and not row.active and row.runtime_status != "failed"
    if key == "delivered":
        return (status_key == "frozen" or bool(row.snapshot_version)) and status_key != "ready"
    if key == "errored":
        # 读不出来的任务，和上次运行失败的任务。
        return is_unreadable(row) or (row.runtime_status == "failed" and not row.active)
    return True


def group_counts(rows) -> dict[str, int]:
    return {key: sum(1 for row in rows if in_group(row, key)) for key in GROUPS}
