"""Markdown and JSON daily intelligence brief builder (Chinese & English)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import DiffBundle
from .summarizer import SummaryResult


@dataclass
class ReportArtifact:
    title: str
    language: str
    markdown: str
    payload: dict[str, Any]
    markdown_path: Path | None = None
    json_path: Path | None = None


def _fmt_delta(delta: int) -> str:
    if delta > 0:
        return f"+{delta}"
    if delta < 0:
        return str(delta)
    return "0"


def _render_zh(title: str, diff: DiffBundle, summary: SummaryResult, warnings: list[str]) -> str:
    lines: list[str] = [
        f"# {title}",
        "",
        f"> 生成时间：`{diff.started_at}` ｜ 运行批次：`#{diff.run_id}` ｜ 数据源：`{diff.source_mode}`",
        f"> 摘要引擎：`{summary.engine_label}`",
    ]
    if summary.fallback_reason:
        lines.append(f"> 降级说明：{summary.fallback_reason}")
    lines.extend(
        [
            f"> 增量概览：新增 **{diff.new_count}** 条 ｜ 变更 **{diff.updated_count}** 条 ｜ 跳过重复 **{diff.unchanged_count}** 条 ｜ 累计已见 **{diff.total_seen_items}** 条",
            "",
            "## 核心更新",
            "",
            summary.executive_summary,
            "",
        ]
    )

    if summary.key_highlights:
        for item in summary.key_highlights:
            lines.append(f"- {item}")
        lines.append("")

    if diff.new_releases:
        lines.append("### 新发布版本（Releases）")
        lines.append("")
        for rel in diff.new_releases:
            body_preview = rel.body.replace("\n", " ").strip()
            if len(body_preview) > 160:
                body_preview = body_preview[:159] + "…"
            lines.append(
                f"- **[{rel.entity_key}]({rel.html_url})** — {rel.name}（`{rel.published_at}`）：{body_preview}"
            )
        lines.append("")

    if diff.updated_issues_prs:
        lines.append("### 状态与内容变更")
        lines.append("")
        for upd in diff.updated_issues_prs:
            item = upd["item"]
            change_parts = [
                f"{k}: `{v['from']}` → `{v['to']}`" for k, v in upd.get("changes", {}).items()
            ]
            change_text = "；".join(change_parts) or "内容已更新"
            lines.append(
                f"- **[{item['repo']}#{item['number']}]({item['html_url']})** `{item['kind'].upper()}` {item['title']} — {change_text}"
            )
        lines.append("")

    lines.extend(["## PR 与 Issue 趋势", ""])
    if summary.trend_notes:
        for note in summary.trend_notes:
            lines.append(f"- {note}")
        lines.append("")

    if diff.repos:
        lines.extend(
            [
                "| 仓库 | Stars (变化) | Forks (变化) | Open Issues | 主要语言 |",
                "| :--- | :---: | :---: | :---: | :---: |",
            ]
        )
        for delta in diff.repos:
            r = delta.repo
            lines.append(
                f"| [{r.full_name}]({r.html_url}) | {r.stargazers_count} ({_fmt_delta(delta.stars_delta)}) | {r.forks_count} ({_fmt_delta(delta.forks_delta)}) | {r.open_issues_count} | {r.language or '-'} |"
            )
        lines.append("")

    if diff.new_issues_prs:
        lines.append("### 新增 PR / Issue 明细")
        lines.append("")
        for item in diff.new_issues_prs:
            label_str = " ".join(f"`{lbl}`" for lbl in item.labels)
            kind_tag = "PR" if item.kind == "pr" else "Issue"
            lines.append(
                f"- [{item.entity_key}]({item.html_url}) **{kind_tag}** (`{item.state}`) {item.title} {label_str}".rstrip()
            )
        lines.append("")
    elif not diff.updated_issues_prs:
        lines.append("本轮无新增或变更的 PR / Issue。")
        lines.append("")

    lines.extend(["## HN 热点", ""])
    if diff.new_hn_stories:
        for story in diff.new_hn_stories:
            target_url = story.url or story.discussion_url
            lines.append(
                f"- **[{story.title}]({target_url})** — {story.score} 分 / {story.descendants} 评论（[讨论区]({story.discussion_url})，作者：`{story.author}`）"
            )
        lines.append("")
    else:
        lines.append("本轮无符合阈值的新增 Hacker News 热点。")
        lines.append("")

    lines.extend(["## 待跟进建议", ""])
    for idx, action in enumerate(summary.action_items, start=1):
        lines.append(f"{idx}. {action}")
    lines.append("")

    if warnings:
        lines.extend(["## 采集告警", ""])
        for warn in warnings:
            lines.append(f"- {warn}")
        lines.append("")

    return "\n".join(lines)


def _render_en(title: str, diff: DiffBundle, summary: SummaryResult, warnings: list[str]) -> str:
    lines: list[str] = [
        f"# {title}",
        "",
        f"> Generated: `{diff.started_at}` | Run: `#{diff.run_id}` | Source: `{diff.source_mode}`",
        f"> Summarizer: `{summary.engine_label}`",
    ]
    if summary.fallback_reason:
        lines.append(f"> Fallback note: {summary.fallback_reason}")
    lines.extend(
        [
            f"> Delta: **{diff.new_count}** new | **{diff.updated_count}** updated | **{diff.unchanged_count}** unchanged skipped | **{diff.total_seen_items}** total tracked",
            "",
            "## Key Updates",
            "",
            summary.executive_summary,
            "",
        ]
    )

    if summary.key_highlights:
        for item in summary.key_highlights:
            lines.append(f"- {item}")
        lines.append("")

    if diff.new_releases:
        lines.append("### New Releases")
        lines.append("")
        for rel in diff.new_releases:
            preview = rel.body.replace("\n", " ").strip()
            if len(preview) > 160:
                preview = preview[:159] + "…"
            lines.append(f"- **[{rel.entity_key}]({rel.html_url})** — {rel.name} (`{rel.published_at}`): {preview}")
        lines.append("")

    if diff.updated_issues_prs:
        lines.append("### Updated Items")
        lines.append("")
        for upd in diff.updated_issues_prs:
            item = upd["item"]
            change_parts = [f"{k}: `{v['from']}` -> `{v['to']}`" for k, v in upd.get("changes", {}).items()]
            lines.append(
                f"- **[{item['repo']}#{item['number']}]({item['html_url']})** `{item['kind'].upper()}` {item['title']} — {'; '.join(change_parts) or 'updated'}"
            )
        lines.append("")

    lines.extend(["## PR & Issue Trends", ""])
    if summary.trend_notes:
        for note in summary.trend_notes:
            lines.append(f"- {note}")
        lines.append("")

    if diff.repos:
        lines.extend(
            [
                "| Repository | Stars (Delta) | Forks (Delta) | Open Issues | Language |",
                "| :--- | :---: | :---: | :---: | :---: |",
            ]
        )
        for delta in diff.repos:
            r = delta.repo
            lines.append(
                f"| [{r.full_name}]({r.html_url}) | {r.stargazers_count} ({_fmt_delta(delta.stars_delta)}) | {r.forks_count} ({_fmt_delta(delta.forks_delta)}) | {r.open_issues_count} | {r.language or '-'} |"
            )
        lines.append("")

    if diff.new_issues_prs:
        lines.append("### New PRs & Issues")
        lines.append("")
        for item in diff.new_issues_prs:
            label_str = " ".join(f"`{lbl}`" for lbl in item.labels)
            lines.append(
                f"- [{item.entity_key}]({item.html_url}) **{item.kind.upper()}** (`{item.state}`) {item.title} {label_str}".rstrip()
            )
        lines.append("")
    elif not diff.updated_issues_prs:
        lines.append("No new or updated PRs/Issues in this run.")
        lines.append("")

    lines.extend(["## Hacker News Highlights", ""])
    if diff.new_hn_stories:
        for story in diff.new_hn_stories:
            target_url = story.url or story.discussion_url
            lines.append(
                f"- **[{story.title}]({target_url})** — {story.score} pts / {story.descendants} comments ([thread]({story.discussion_url}), by `{story.author}`)"
            )
        lines.append("")
    else:
        lines.append("No new Hacker News stories matched the threshold.")
        lines.append("")

    lines.extend(["## Actionable Follow-ups", ""])
    for idx, action in enumerate(summary.action_items, start=1):
        lines.append(f"{idx}. {action}")
    lines.append("")

    if warnings:
        lines.extend(["## Fetch Warnings", ""])
        for warn in warnings:
            lines.append(f"- {warn}")
        lines.append("")

    return "\n".join(lines)


def build_report(
    title: str,
    diff: DiffBundle,
    summary: SummaryResult,
    language: str = "zh",
    warnings: list[str] | None = None,
    output_dir: Path | str | None = None,
    export_json: bool = True,
    file_stem: str | None = None,
) -> ReportArtifact:
    """Render Markdown brief + optional JSON export to disk."""
    lang = "en" if language.lower() == "en" else "zh"
    warn_list = list(warnings or [])
    effective_title = title
    if lang == "en" and title == "开源生态与 AI 工程每日研报":
        effective_title = "Daily Open-Source & AI Engineering Brief"

    markdown = (
        _render_en(effective_title, diff, summary, warn_list)
        if lang == "en"
        else _render_zh(effective_title, diff, summary, warn_list)
    )

    payload: dict[str, Any] = {
        "title": effective_title,
        "language": lang,
        "summary": {
            "engine_id": summary.engine_id,
            "engine_label": summary.engine_label,
            "used_fallback": summary.used_fallback,
            "fallback_reason": summary.fallback_reason,
            "executive_summary": summary.executive_summary,
            "key_highlights": summary.key_highlights,
            "trend_notes": summary.trend_notes,
            "action_items": summary.action_items,
        },
        "diff": diff.to_dict(),
        "warnings": warn_list,
    }

    md_path: Path | None = None
    json_path: Path | None = None
    if output_dir is not None:
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        date_slug = diff.started_at[:10].replace("-", "") or "report"
        stem = file_stem or f"sentinel_brief_{date_slug}_run{diff.run_id:03d}"
        md_path = out_dir / f"{stem}.md"
        md_path.write_text(markdown, encoding="utf-8")
        if export_json:
            json_path = out_dir / f"{stem}.json"
            json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    return ReportArtifact(
        title=effective_title,
        language=lang,
        markdown=markdown,
        payload=payload,
        markdown_path=md_path,
        json_path=json_path,
    )
