"""Render a UV payload as the Markdown table the release note needs."""
from __future__ import annotations

import json
import time
from pathlib import Path

def _value(value, unit: str = "", digits: int = 1) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        text = f"{value:.{digits}f}"
    else:
        text = str(value)
    return f"{text} {unit}".strip()


def _dist_text(dist: dict, unit: str = "") -> str:
    if not dist or dist.get("n") == 0:
        return "—"
    return (f"{_value(dist['median'], unit)} "
            f"（{_value(dist['min'], unit)} / {_value(dist['max'], unit)}）")


def _change(change: dict) -> str:
    if change.get("pct") is None:
        return "—"
    sign = "+" if change["pct"] >= 0 else ""
    return f"{sign}{change['pct']:.1f}%"


def _verdict_word(verdict: str) -> str:
    return {
        "improved": "改善",
        "regressed": "回退",
        "flat": "持平",
        "identical": "一致",
        "differs": "有差异",
        "unknown": "无法判定",
    }.get(verdict, verdict or "—")


def _revision_text(side: dict) -> tuple[str, str]:
    revision = side.get("revision") or {}
    return (str(side.get("rev") or revision.get("rev") or "?"),
            str(side.get("sha") or revision.get("sha") or ""))


def _header(payload: dict, ctx) -> list[str]:
    base = payload.get("base") or {}
    head = payload.get("head") or {}
    base_rev, base_sha = _revision_text(base)
    head_rev, head_sha = _revision_text(head)
    lines = [
        f"# UV{payload.get('uv')} 实测（0.8.4 → 候选）",
        "",
        f"- 日期：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 基线：`{base_rev}` @ `{base_sha[:10]}`",
        f"- 对比：`{head_rev}` @ `{head_sha[:10]}`",
        "- 同机、同合成数据、独立数据/设置/日志目录；不含真实书稿或 API 密钥",
    ]
    if payload.get("uv") == 1:
        lines.append(f"- 模式：{payload.get('mode')} / {payload.get('platform')}"
                     f"；RSS 读取：{payload.get('rss_method')}")
        lines.append(f"- 交替各 {payload.get('rounds')} 轮取中位")
    return lines


def render_uv1(payload: dict, ctx) -> str:
    lines = _header(payload, ctx)
    lines += ["", "| 指标 | 基线 0.8.4 | 候选 | 变化 | 判定 |",
              "|---|---:|---:|---:|---|"]
    for key in ("smoke_ms", "interactive_ms", "idle_rss_mb", "smoke_peak_mb"):
        item = (payload.get("summary") or {}).get(key)
        if not item:
            continue
        lines.append(
            f"| {item['label']} | {_dist_text(item['base'], item['unit'])} | "
            f"{_dist_text(item['head'], item['unit'])} | "
            f"{_change(item['change'])} | {_verdict_word(item['verdict'])} |")
    lines += ["", "## 每轮样本", ""]
    for key in ("smoke_ms", "interactive_ms", "idle_rss_mb", "smoke_peak_mb"):
        item = (payload.get("summary") or {}).get(key)
        if not item:
            continue
        lines.append(f"- {item['label']} — 0.8.4: "
                     + ", ".join(str(value) for value in item["base_values"]))
        lines.append(f"- {item['label']} — 候选: "
                     + ", ".join(str(value) for value in item["head_values"]))
    lines += ["", "判定规则：UV1 要求启动中位 ≥30% 更快；回退需中位差 ≥ 门槛且"
                  "最小值也更差（A-47），否则记持平。"]
    return "\n".join(lines) + "\n"


def render_uv2(payload: dict, ctx) -> str:
    lines = _header(payload, ctx)
    summary = payload.get("summary") or {}
    lines += ["", f"合成书：{payload.get('segments')} 段 + "
                  f"{payload.get('terms')} 术语；零延迟离线 provider；"
                  f"每批 {payload.get('batch_size')} 段。", "",
              "| 指标 | 基线 0.8.4 | 候选 | 变化 |", "|---|---:|---:|---:|"]
    for key in ("cpu_s", "wall_s"):
        item = summary.get(key) or {}
        if not item:
            continue
        lines.append(
            f"| {item['label']} | {_value(item['base'], 's', 2)} | "
            f"{_value(item['head'], 's', 2)} | {_change(item['change'])} |")
    commit_10 = summary.get("commit_batch_10") or {}
    commit_target = summary.get("commit_target_batch") or {}
    growth = summary.get("commit_late_vs_early") or {}
    lines += [
        f"| {commit_10.get('label', '第 10 批提交')} | "
        f"{_value(commit_10.get('base'), 'ms', 2)} | "
        f"{_value(commit_10.get('head'), 'ms', 2)} | — |",
        f"| {commit_target.get('label', '第 2400 批提交')} | "
        f"{_value(commit_target.get('base'), 'ms', 2)} | "
        f"{_value(commit_target.get('head'), 'ms', 2)} | — |",
        f"| 后段/前段提交比 | {_value(growth.get('base'), '×', 2)} | "
        f"{_value(growth.get('head'), '×', 2)} | — |",
        "",
        f"判定：**{_verdict_word(payload.get('verdict'))}**（后段提交不随段数增长）。",
    ]
    for label, side in (("基线", payload.get("base")), ("候选", payload.get("head"))):
        commit = (side or {}).get("commit") or {}
        prepare = (side or {}).get("prepare") or {}
        lines += [
            "",
            f"- {label}：批数 {commit.get('count')}，提交 p50 "
            f"{_value(commit.get('p50_ms'), 'ms', 2)} / p95 "
            f"{_value(commit.get('p95_ms'), 'ms', 2)}，斜率 "
            f"{_value(commit.get('slope_ms_per_batch'), 'ms/批', 4)}；"
            f"prepare p50 {_value(prepare.get('p50_ms'), 'ms', 2)}",
        ]
    return "\n".join(lines) + "\n"


def render_uv3(payload: dict, ctx) -> str:
    lines = _header(payload, ctx)
    comparison = payload.get("comparison") or {}
    lines += [
        "",
        f"策略：`{payload.get('strategy')}`；review={payload.get('review')}；"
        f"knowledge={payload.get('knowledge')}",
        "",
        "| 项 | 基线 0.8.4 | 候选 |", "|---|---:|---:|",
        f"| 模型请求数 | {comparison.get('base_requests')} | "
        f"{comparison.get('head_requests')} |",
        f"| 请求逐字相同 | {comparison.get('identical')} | — |",
        f"| 请求有差异 | {comparison.get('changed')} | — |",
        f"| 空译文 | {(payload.get('base') or {}).get('empty_targets')} | "
        f"{(payload.get('head') or {}).get('empty_targets')} |",
        "",
        f"判定：**{_verdict_word(payload.get('verdict'))}**。"
        "请求差异原文供 B/E 做内容对比。",
    ]
    for entry in (comparison.get("changed_details") or [])[:10]:
        if entry.get("kind") != "changed" or not entry.get("diff"):
            continue
        lines += ["", f"### 请求 #{entry['index']}（{entry.get('role')}）", "",
                  "```diff", entry["diff"][:4000], "```"]
    return "\n".join(lines) + "\n"


def render_uv4(payload: dict, ctx) -> str:
    lines = _header(payload, ctx)
    base = payload.get("base") or {}
    head = payload.get("head") or {}
    base_slope = (base.get("last_2h_slope") or {}).get("slope_mb_per_hour")
    head_slope = (head.get("last_2h_slope") or {}).get("slope_mb_per_hour")
    lines += [
        "",
        f"运行 {payload.get('hours')} h，采样间隔 {payload.get('sample_seconds')} s。",
        "",
        "| 指标 | 基线 0.8.4 | 候选 |", "|---|---:|---:|",
        f"| 轮数 | {base.get('cycles')} | {head.get('cycles')} |",
        f"| 后 2 h RSS 斜率 (MB/h) | {_value(base_slope, '', 3)} | "
        f"{_value(head_slope, '', 3)} |",
        f"| MB/轮 | {_value((base.get('mb_per_round') or {}).get('mb_per_round'), '', 3)} | "
        f"{_value((head.get('mb_per_round') or {}).get('mb_per_round'), '', 3)} |",
        f"| 崩溃 / 无响应 | {base.get('crashes')} / {base.get('not_responding')} | "
        f"{head.get('crashes')} / {head.get('not_responding')} |",
        "",
        f"判定：**{_verdict_word(payload.get('verdict'))}**（后 2 h 斜率 ≈ 0）。",
    ]
    return "\n".join(lines) + "\n"


def render_uv5(payload: dict, ctx) -> str:
    lines = _header(payload, ctx)
    base = payload.get("base") or {}
    lines += [
        "",
        f"合成书：{base.get('source_paragraphs')} 源段 / "
        f"{base.get('target_pairs')} 译文段；EPUB {base.get('epub_bytes', 0)} 字节。",
        "",
        "| 缺陷 | 基线 0.8.4 | 候选 | 变化 | 判定 |",
        "|---|---:|---:|---:|---|",
    ]
    for key, item in (payload.get("summary") or {}).items():
        lines.append(
            f"| {item['label']} | {item.get('base')} | {item.get('head')} | "
            f"{_value(item.get('delta'), '', 0)} | {_verdict_word(item['verdict'])} |")
    lines += ["", f"判定：**{_verdict_word(payload.get('verdict'))}**。"]
    examples = base.get("extra_space_examples") or []
    if examples:
        lines += ["", "基线多余空格样例："]
        lines += [f"- `{text}`" for text in examples[:5]]
    broken = base.get("broken_link_examples") or []
    if broken:
        lines += ["", "基线失效链接样例："]
        lines += [f"- `{text}`" for text in broken[:5]]
    return "\n".join(lines) + "\n"


RENDERERS = {1: render_uv1, 2: render_uv2, 3: render_uv3, 4: render_uv4,
             5: render_uv5, 6: render_uv3}


def render(payload: dict, ctx) -> str:
    renderer = RENDERERS.get(int(payload.get("uv") or 0))
    if renderer is None:
        return f"# UV{payload.get('uv')}\n\n```json\n" + json.dumps(
            payload, ensure_ascii=False, indent=2) + "\n```\n"
    return renderer(payload, ctx)


def write(out_dir: Path, payload: dict, ctx) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "result.json"
    md_path = out_dir / "report.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    md_path.write_text(render(payload, ctx), encoding="utf-8")
    return json_path, md_path
