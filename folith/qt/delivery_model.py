"""交付页的数据：冻结快照的 manifest → 页面要显示的文件、名称、大小和统计。

只有一份真值。文件数、总大小、格式都由 :func:`build_model` 从同一份资产列表派生，
界面不另外硬编码任何统计。这里不建控件，可以单独测。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from folith import snapshots

from . import i18n
from . import style as style_module
from .delivery_notes import render_notes

# ================= 内容分类 =================

#: 内容分类（顺序即页面顺序）：key、图标名。标题与说明在 :func:`content_text` 里
#: **以字面量**出现在 ``i18n.tr(...)`` 中——两个 i18n 门禁（check_ui_locales /
#: qt_i18n_coverage）都按字面量扫描，藏在模块常量里再传进 tr 的文案它们看不见。
CONTENT_GROUPS: tuple[tuple[str, str], ...] = (
    ("translation", "translate"),
    ("bilingual", "segments"),
    ("terms", "termbase"),
)
TECHNICAL_KEY = "technical"


def content_text(key: str) -> tuple[str, str]:
    """内容分组的（标题，说明）。字面量必须留在 tr() 里，别挪进常量。"""
    if key == "translation":
        return i18n.tr("译文"), i18n.tr("翻译后的完整文档")
    if key == "bilingual":
        return i18n.tr("双语对照"), i18n.tr("原文与译文并列展示")
    return i18n.tr("术语表"), i18n.tr("术语及其统一译法")


def technical_text() -> tuple[str, str]:
    """技术附件的（标题，说明）。"""
    return (i18n.tr("技术与追溯附件"),
            i18n.tr("翻译证据、交付清单、导出报告等"))

#: 已知交付文件 -> 内容分类。未列出的文件（含将来新增的格式）归入技术附件。
#: 语义：同一分类可以有多份文件、多种格式；分类由**成果**决定，不由扩展名决定。
ASSET_GROUPS: dict[str, str] = {
    "translation.docx": "translation",
    "translation.pdf": "translation",
    "translation.epub": "translation",
    "translation.md": "translation",
    "original_format.docx": "translation",
    "original_layout.pdf": "translation",
    "bilingual.docx": "bilingual",
    "bilingual.epub": "bilingual",
    "annotated_bilingual.docx": "bilingual",
    "stage2_bilingual.docx": "bilingual",
    "bilingual_epub_export_report.json": TECHNICAL_KEY,
    "terms.xlsx": "terms",
    "terms.tbx": "terms",
    "auto_terms.xlsx": "terms",
    "memory.tmx": "bilingual",
}

#: 导出报告 -> 它说的是哪种格式。
_EXPORT_REPORTS = {"docx_export_report.json": "DOCX", "epub_export_report.json": "EPUB",
                   "original_layout_report.json": "PDF", "markdown_export_report.json": "MD"}

#: 所有会显示我们自己起的名称的文件：缩略图按它们量一格要多宽。
KNOWN_FILES: tuple[str, ...] = (
    *ASSET_GROUPS, *_EXPORT_REPORTS, "delivery_manifest.json", "segment_evidence.jsonl",
    "excluded_segments.json", "export_report.json")

#: 没有登记的文件按文件名前缀兜底：``translation_*.docx`` 仍属于译文。
_PREFIX_GROUPS: tuple[tuple[str, str], ...] = (
    ("translation", "translation"),
    ("bilingual", "bilingual"),
    ("terms", "terms"),
    ("termbase", "terms"),
)

#: 扩展名 -> 图标名。未知扩展名用 ``file``。
SUFFIX_ICONS: dict[str, str] = {
    ".docx": "file-text", ".doc": "file-text", ".pdf": "file-text",
    ".epub": "file-text", ".txt": "file-text", ".md": "file-text",
    ".markdown": "file-text",
    ".xlsx": "file-sheet", ".xls": "file-sheet", ".csv": "file-sheet",
    ".tbx": "file-sheet", ".tmx": "file-sheet",
    ".json": "file-code", ".jsonl": "file-code", ".xml": "file-code",
    ".zip": "package",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
}

#: 格式标签的语义色调来自 ``style.FORMAT_TONES``（#759：只留一个来源）。
FORMAT_TONES = style_module.FORMAT_TONES


def format_label(name: str) -> str:
    """文件名 -> 大写的格式标签（``translation.docx`` → ``DOCX``）。"""
    base = str(name or "").rsplit("/", 1)[-1]
    if "." not in base or base.startswith("."):
        return "FILE"
    return base.rsplit(".", 1)[-1].upper()[:8] or "FILE"


def alert_notes() -> tuple[str, str]:
    """文件找不到、内容对不上时，大小的位置写这个。"""
    return i18n.tr('文件缺失'), i18n.tr('未通过校验')


def asset_title(name: str) -> str:
    """文件的显示名称：说内容，不说文件名。没登记过的文件显示文件名本身。"""
    base = str(name or "").rsplit("/", 1)[-1]
    if base in {"translation.docx", "translation.pdf", "translation.epub"}:
        return i18n.tr("译文")
    if base in {"original_format.docx", "translation.md"}:
        return i18n.tr("译文 · 原格式")
    if base == "original_layout.pdf":
        return i18n.tr("译文 · 原版式")
    if base in {"bilingual.docx", "bilingual.epub", "bilingual.jsonl", "stage2_bilingual.docx"}:
        return i18n.tr("双语对照")
    if base == "annotated_bilingual.docx":
        return i18n.tr("双语 · 带批注")
    if base in {"terms.xlsx", "terms.tbx", "auto_terms.xlsx"}:
        return i18n.tr("术语表")
    if base == "memory.tmx":
        return i18n.tr("翻译记忆")
    if base == "delivery_manifest.json":
        return i18n.tr("交付清单")
    if base == "segment_evidence.jsonl":
        return i18n.tr("翻译证据")
    if base.startswith("excluded_segments."):
        return i18n.tr("排除清单")
    if base in _EXPORT_REPORTS:
        return i18n.tr("导出报告 · {v0}", v0=_EXPORT_REPORTS[base])
    if base == "bilingual_epub_export_report.json":
        return i18n.tr("双语导出报告 · {v0}", v0="EPUB")
    if base.endswith("_report.json"):
        return i18n.tr("导出报告")
    return base


def asset_summary(name: str) -> str:
    """交付之前，大小还不知道，名称下面写这一句简短说明。"""
    group = asset_group(name)[0]
    base = str(name or "").rsplit("/", 1)[-1].lower()
    if base == "memory.tmx":
        return i18n.tr("供 CAT 工具使用")
    if group == "bilingual":
        return i18n.tr("原文译文并列")
    if group == "terms":
        return i18n.tr("统一译法")
    return i18n.tr("电子书") if base.endswith(".epub") else i18n.tr("完整文档")


def distinct_titles(names) -> list[str]:
    """一组文件的显示名称；名称和格式都相同的几份分不出来，就改写成文件名。"""
    names = [str(name) for name in names]
    keys = [(asset_title(name), format_label(name)) for name in names]
    seen = Counter(keys)
    return [name.rsplit("/", 1)[-1] if seen[key] > 1 else key[0]
            for name, key in zip(names, keys)]


def asset_group(name: str) -> tuple[str, str]:
    """文件名 -> (内容分类 key, 图标名)。未知文件一律进技术附件。"""
    base = str(name or "").rsplit("/", 1)[-1]
    group = ASSET_GROUPS.get(base)
    if group is None:
        lowered = base.lower()
        group = next((key for prefix, key in _PREFIX_GROUPS
                      if lowered.startswith(prefix)), TECHNICAL_KEY)
    icon = "file"
    lowered = base.lower()
    for suffix, candidate in SUFFIX_ICONS.items():
        if lowered.endswith(suffix):
            icon = candidate
            break
    return group, icon


def human_size(size) -> str:
    """字节数 -> ``36.5 KB``。取不到大小就返回 ``—``，不猜一个数。

    与界面其它地方（``views._human_size``）同一套换算与舍入：顶部合计与分组统计
    走同一个函数，避免"上面 80.7、下面加起来 84.0"这类矛盾。
    """
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "—"
    if value < 0:
        return "—"
    if value < 1024:
        return f"{int(value)} B"
    for unit, divisor in (("KB", 1024), ("MB", 1024 ** 2), ("GB", 1024 ** 3)):
        if value < divisor * 1024 or unit == "GB":
            return f"{value / divisor:.1f} {unit}"
    return f"{value:.0f} B"


def shown_size(size) -> str:
    """写到界面上的大小。阿拉伯语里不隔离的话，「36.5 KB」会排成「KB 36.5」。"""
    text = human_size(size)
    return f"\u2066{text}\u2069" if i18n.is_rtl() else text


def _list_separator() -> str:
    """文件名列表的连接符：中文用顿号，其它语言用逗号（不把中文标点漏出去）。"""
    return "、" if i18n.language().startswith("zh") else ", "


def count_label(count: int) -> str:
    return i18n.tr("{v0} 个文件", v0=int(count))


def size_label(total: int | None, count: int) -> str:
    """``3 个文件 · 6.5 KB``；大小未知时不编一个数。"""
    text = count_label(count)
    return f"{text} · {shown_size(total)}" if total is not None else text


# ================= 数据模型 =================


@dataclass(frozen=True)
class FileEntry:
    """一个交付文件。``path`` 为空表示无法解析（任务未加载或快照缺失）。"""

    name: str
    group: str
    icon: str
    format: str
    size: int | None = None
    sha256: str = ""
    missing: bool = False
    path: str = ""
    #: 文件还在，但内容和交付时的记录不一致。
    damaged: bool = False
    #: 还没交付，只是「将会生成」的文件。
    planned: bool = False

    @property
    def size_text(self) -> str:
        if self.missing:
            return alert_notes()[0]
        if self.damaged:
            return alert_notes()[1]
        return asset_summary(self.name) if self.planned else shown_size(self.size)


@dataclass(frozen=True)
class GroupEntry:
    key: str
    title: str
    hint: str
    icon: str
    files: tuple[FileEntry, ...] = ()

    @property
    def count(self) -> int:
        return len(self.files)

    @property
    def total_size(self) -> int | None:
        sizes = [item.size for item in self.files if isinstance(item.size, (int, float))]
        return int(sum(sizes)) if len(sizes) == len(self.files) and self.files else None

    @property
    def meta(self) -> str:
        return size_label(self.total_size, self.count)


@dataclass(frozen=True)
class DeliveryModel:
    """页面渲染所需的全部展示数据，唯一来源是冻结快照的 manifest。"""

    frozen: bool = False
    version: int | None = None
    created_at: str = ""
    frozen_at: str = ""
    source_name: str = ""
    groups: tuple[GroupEntry, ...] = ()
    technical: GroupEntry | None = None
    integrity: bool = True
    original_layout_status: str = ""
    original_layout_note: str = ""
    renderer_notes: tuple[str, ...] = ()
    #: 选了但这一版没做出来的文件（原排版 PDF 另有自己的说明，不在这里）。
    skipped: tuple[str, ...] = ()
    #: 交付时写下的说明（快照里的批准记录）。
    note: str = ""

    @property
    def content_files(self) -> tuple[FileEntry, ...]:
        """译文、双语、术语这些成果；技术附件另放。"""
        return tuple(item for group in self.groups for item in group.files)

    @property
    def all_files(self) -> tuple[FileEntry, ...]:
        files = [item for group in self.groups for item in group.files]
        if self.technical is not None:
            files.extend(self.technical.files)
        return tuple(files)

    @property
    def file_count(self) -> int:
        return len(self.all_files)

    @property
    def total_size(self) -> int | None:
        files = self.all_files
        sizes = [item.size for item in files if isinstance(item.size, (int, float))]
        return int(sum(sizes)) if files and len(sizes) == len(files) else None

    @property
    def missing(self) -> tuple[FileEntry, ...]:
        return tuple(item for item in self.all_files if item.missing)

    @property
    def damaged(self) -> tuple[FileEntry, ...]:
        """还在磁盘上，但内容和交付时的记录对不上。"""
        return tuple(item for item in self.all_files if item.damaged and not item.missing)

    @property
    def broken_count(self) -> int:
        return len(self.missing) + len(self.damaged)

    def signature(self) -> tuple:
        """内容签名：只有它变了才重建控件树（后台每秒刷新，重建会产生 AX churn）。"""
        return (self.frozen, self.version, self.created_at, self.source_name,
                self.integrity, self.original_layout_status,
                self.original_layout_note, self.renderer_notes, self.skipped, self.note,
                tuple((item.name, item.size, item.sha256, item.missing, item.path, item.damaged)
                      for item in self.all_files))


def _entry(asset: dict, *, group: str, icon: str, resolve, integrity: bool) -> FileEntry:
    name = str(asset.get("name") or "")
    size = asset.get("size")
    path = ""
    missing = False
    if resolve is not None:
        try:
            resolved = resolve(name)
        except Exception:  # noqa: BLE001 - 读不到快照目录就按缺失显示
            resolved = None
        if resolved is not None:
            path = str(resolved)
            missing = not getattr(resolved, "is_file", lambda: False)()
    digest = str(asset.get("sha256") or "")
    # 整包校验没通过时才逐个比对，找出是哪一个（指纹有缓存，刚校验过的文件不会再读一遍）。
    damaged = bool(not integrity and path and not missing and digest
                   and not snapshots.file_matches(Path(path), digest))
    return FileEntry(
        name=name, group=group, icon=icon, format=format_label(name),
        size=int(size) if isinstance(size, (int, float)) else None,
        sha256=digest, missing=missing, path=path, damaged=damaged)


def _original_layout_view(latest: dict) -> tuple[str, str]:
    """Localized persistent status for the original-layout PDF (#884)."""
    original = latest.get("original_layout")
    original = original if isinstance(original, dict) else {}
    status = str(original.get("status") or "")
    placed = int(original.get("placed") or 0)
    slots = int(original.get("slots") or 0)
    unresolved = int(original.get("unresolved_items") or 0)
    skipped = latest.get("skipped_assets")
    skipped_reason = ""
    if isinstance(skipped, dict):
        skipped_reason = str(skipped.get("original_layout.pdf") or "")
    assets = {str(item.get("name") or "") for item in latest.get("assets") or []
              if isinstance(item, dict)}
    if status == "empty":
        return status, i18n.tr(
            "原排版 PDF 未生成：写入 0 段，未定位 {v0} 段。请改用纯译文 PDF（translation.pdf）或双语 DOCX（bilingual.docx），并检查扫描件识别定位。",
            v0=unresolved)
    if status == "partial":
        return status, i18n.tr(
            "原排版 PDF 已写入 {v0}/{v1} 段，未定位 {v2} 段。",
            v0=placed, v1=slots, v2=unresolved)
    if status == "skipped" or (skipped_reason and "original_layout.pdf" not in assets):
        return "skipped", i18n.tr(
            "原排版 PDF 未生成，请改用纯译文 PDF（translation.pdf）或双语 DOCX（bilingual.docx）。")
    return status, ""


def _skipped_outputs(latest: dict) -> tuple[str, ...]:
    """交付时跳过的成果文件名：交付前预告过，没做出来就得说一声。"""
    skipped = latest.get("skipped_assets")
    if not isinstance(skipped, dict):
        return ()
    return tuple(name for name in map(str, skipped)
                 if name != "original_layout.pdf" and asset_group(name)[0] != TECHNICAL_KEY)


def build_model(latest: dict | None, *, resolve=None, source_name: str = "",
                integrity: bool = True) -> DeliveryModel:
    """manifest -> 页面模型。``resolve`` 由调用方注入（快照资产路径），纯函数、可单测。"""
    latest = latest or {}
    assets = [item for item in (latest.get("assets") or [])
              if str(item.get("name") or "")]
    created_at = str(latest.get("created_at") or "")
    original_status, original_note = _original_layout_view(latest)
    renderer_notes = tuple(render_notes(latest.get("renderer_notes") or []))
    if not assets:
        return DeliveryModel(frozen=False, source_name=source_name,
                             created_at=created_at, integrity=bool(integrity),
                             original_layout_status=original_status,
                             original_layout_note=original_note,
                             renderer_notes=renderer_notes)
    grouped: dict[str, list[FileEntry]] = {}
    for asset in assets:
        group, icon = asset_group(str(asset.get("name")))
        grouped.setdefault(group, []).append(
            _entry(asset, group=group, icon=icon, resolve=resolve, integrity=bool(integrity)))
    ordered: list[GroupEntry] = []
    for key, icon in CONTENT_GROUPS:
        files = grouped.get(key) or []
        if not files:
            # 没有实际文件的分类不出现：不留空卡片，也不为了填满界面造文件。
            continue
        title, hint = content_text(key)
        ordered.append(GroupEntry(key=key, title=title, hint=hint,
                                  icon=icon, files=tuple(files)))
    technical_files = grouped.get(TECHNICAL_KEY) or []
    technical_title, technical_hint = technical_text()
    technical = (GroupEntry(key=TECHNICAL_KEY, title=technical_title,
                            hint=technical_hint, icon="package",
                            files=tuple(technical_files))
                 if technical_files else None)
    return DeliveryModel(
        frozen=True, version=latest.get("snapshot_version"), created_at=created_at,
        frozen_at=local_stamp(created_at),
        source_name=source_name, groups=tuple(ordered), technical=technical,
        integrity=bool(integrity), original_layout_status=original_status,
        original_layout_note=original_note, renderer_notes=renderer_notes,
        skipped=_skipped_outputs(latest),
        note=" ".join(str((latest.get("approval") or {}).get("note") or "").split()))


def planned_files(names) -> tuple[FileEntry, ...]:
    """还没交付时「将会生成」的成果文件（技术附件不在这里预告）。"""
    entries = []
    for name in names or ():
        group, icon = asset_group(name)
        if group != TECHNICAL_KEY:
            entries.append(FileEntry(name=str(name), group=group, icon=icon,
                                     format=format_label(name), planned=True))
    order = [key for key, _icon in CONTENT_GROUPS]
    return tuple(sorted(entries, key=lambda item: order.index(item.group)))


def moment_text(value: str) -> str:
    """交付时间：今天、昨天只写钟点，再早写日期。"""
    from datetime import datetime, timedelta

    stamp = local_stamp(value)
    today = datetime.now().date()
    try:
        moment = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    except ValueError:
        return stamp
    if moment.date() == today:
        return i18n.tr("今天 {v0}", v0=moment.strftime("%H:%M"))
    if moment.date() == today - timedelta(days=1):
        return i18n.tr("昨天 {v0}", v0=moment.strftime("%H:%M"))
    return stamp


def local_stamp(value: str) -> str:
    """快照 ``created_at``（UTC ISO）-> 本地 ``YYYY-MM-DD HH:MM``；解析不了就原样。"""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        from datetime import datetime

        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if moment.tzinfo is not None:
            moment = moment.astimezone()
        return moment.strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return text[:16].replace("T", " ")
