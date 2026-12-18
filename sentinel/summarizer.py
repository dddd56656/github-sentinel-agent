"""Pluggable summarizer adapters: DeepSeek, OpenAI-compatible, Ollama, and rule-based fallback."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from .models import DiffBundle

HttpPostJson = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]


def default_http_post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float = 45.0,
) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", **headers}
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


@dataclass(frozen=True)
class LLMConfig:
    provider: str = "auto"  # "auto" | "deepseek" | "openai" | "ollama" | "rule_based"
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_model: str = "deepseek-chat"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    ollama_base_url: str = ""
    ollama_model: str = "qwen2.5:7b"
    timeout: float = 45.0

    @classmethod
    def from_env(cls) -> "LLMConfig":
        return cls(
            provider=os.getenv("SENTINEL_LLM_PROVIDER", "auto").strip().lower(),
            deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
            deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").strip().rstrip("/"),
            deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "").strip().rstrip("/"),
            ollama_model=os.getenv("OLLAMA_MODEL", "qwen2.5:7b").strip(),
            timeout=float(os.getenv("SENTINEL_LLM_TIMEOUT", "45")),
        )


@dataclass
class SummaryResult:
    engine_id: str
    engine_label: str
    used_fallback: bool
    fallback_reason: str = ""
    executive_summary: str = ""
    key_highlights: list[str] = field(default_factory=list)
    trend_notes: list[str] = field(default_factory=list)
    action_items: list[str] = field(default_factory=list)


def _first_sentence(text: str, max_len: int = 120) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return ""
    match = re.split(r"(?<=[.!?。！？])\s+", cleaned, maxsplit=1)
    snippet = match[0]
    return snippet if len(snippet) <= max_len else snippet[: max_len - 1].rstrip() + "…"


def _format_diff_context(diff: DiffBundle) -> str:
    lines: list[str] = [
        f"run_id={diff.run_id} source={diff.source_mode} new={diff.new_count} updated={diff.updated_count} unchanged={diff.unchanged_count}"
    ]
    for rel in diff.new_releases:
        lines.append(f"[NEW RELEASE] {rel.entity_key} {rel.name}: {_first_sentence(rel.body, 180)}")
    for item in diff.new_issues_prs:
        labels = ",".join(item.labels)
        lines.append(
            f"[NEW {item.kind.upper()}] {item.entity_key} ({item.state}) [{labels}] {item.title} :: {_first_sentence(item.body, 160)}"
        )
    for upd in diff.updated_issues_prs:
        item = upd["item"]
        changes = ", ".join(f"{k}:{v['from']}->{v['to']}" for k, v in upd.get("changes", {}).items())
        lines.append(f"[UPDATED {item['kind'].upper()}] {item['repo']}#{item['number']} {item['title']} ({changes})")
    for upd in diff.updated_releases:
        item = upd["item"]
        lines.append(f"[UPDATED RELEASE] {item['repo']}@{item['tag_name']} {item['name']}")
    for story in diff.new_hn_stories:
        lines.append(f"[NEW HN] {story.title} (score={story.score}, comments={story.descendants})")
    return "\n".join(lines)


class BaseSummarizer:
    engine_id: str = "base"
    engine_label: str = "Base Summarizer"

    def summarize(self, diff: DiffBundle, language: str = "zh") -> SummaryResult:  # pragma: no cover
        raise NotImplementedError


class RuleBasedSummarizer(BaseSummarizer):
    """Deterministic extractive summarizer requiring zero external APIs."""

    engine_id = "rule_based_extractive"

    def _label(self, language: str) -> str:
        if language == "en":
            return "Rule-based extractive summary (no LLM API key configured; deterministic local fallback)"
        return "规则抽取摘要（未配置 LLM API Key，本地确定性兜底）"

    def summarize(self, diff: DiffBundle, language: str = "zh") -> SummaryResult:
        is_en = language == "en"
        if not diff.has_changes:
            msg = (
                f"No new or updated items detected ({diff.unchanged_count} unchanged items skipped to avoid duplicate alerts)."
                if is_en
                else f"本轮未检测到新增或变更条目（已跳过 {diff.unchanged_count} 条重复项，避免重复推送）。"
            )
            return SummaryResult(
                engine_id=self.engine_id,
                engine_label=self._label(language),
                used_fallback=True,
                executive_summary=msg,
                key_highlights=[],
                trend_notes=[],
                action_items=[
                    "Keep scheduled polling active." if is_en else "保持定时增量巡检，等待下一轮上游更新。"
                ],
            )

        pr_new = sum(1 for item in diff.new_issues_prs if item.kind == "pr")
        issue_new = sum(1 for item in diff.new_issues_prs if item.kind == "issue")
        label_counts: dict[str, int] = {}
        priority_items: list[tuple[str, str]] = []

        for item in diff.new_issues_prs:
            for lbl in item.labels:
                label_counts[lbl] = label_counts.get(lbl, 0) + 1
            if any(k in {l.lower() for l in item.labels} for k in ("security", "breaking-change", "bug", "performance")):
                priority_items.append((item.entity_key, item.title))

        highlights: list[str] = []
        for rel in diff.new_releases[:5]:
            snippet = _first_sentence(rel.body, 110)
            if is_en:
                highlights.append(f"Release {rel.entity_key}: {rel.name} — {snippet}")
            else:
                highlights.append(f"新版本 {rel.entity_key}（{rel.name}）：{snippet}")

        for upd in diff.updated_issues_prs[:5]:
            item = upd["item"]
            change_keys = []
            for key, delta in upd.get("changes", {}).items():
                if key == "state":
                    change_keys.append(f"state {delta['from']}→{delta['to']}")
                elif key == "comments":
                    change_keys.append(f"comments {delta['from']}→{delta['to']}")
                else:
                    change_keys.append(f"{key} updated")
            change_desc = ", ".join(change_keys) or ("content updated" if is_en else "内容更新")
            if is_en:
                highlights.append(f"Updated {item['kind'].upper()} {item['repo']}#{item['number']}: {item['title']} ({change_desc})")
            else:
                highlights.append(f"状态变更 {item['kind'].upper()} {item['repo']}#{item['number']}：{item['title']}（{change_desc}）")

        for item in diff.new_issues_prs[:4]:
            if len(highlights) >= 8:
                break
            tag = "PR" if item.kind == "pr" else "Issue"
            highlights.append(f"新增 {tag} {item.entity_key}：{item.title}" if not is_en else f"New {tag} {item.entity_key}: {item.title}")

        trend_notes: list[str] = []
        if is_en:
            trend_notes.append(
                f"Delta counts: {len(diff.new_releases)} new release(s), {pr_new} new PR(s), {issue_new} new issue(s), {diff.updated_count} updated item(s), {len(diff.new_hn_stories)} HN stor(y/ies)."
            )
            if label_counts:
                top_labels = ", ".join(f"{k}({v})" for k, v in sorted(label_counts.items(), key=lambda x: (-x[1], x[0]))[:5])
                trend_notes.append(f"Active labels: {top_labels}.")
            if diff.new_hn_stories:
                top_hn = max(diff.new_hn_stories, key=lambda s: s.score)
                trend_notes.append(f"Top HN discussion: \"{top_hn.title}\" ({top_hn.score} pts, {top_hn.descendants} comments).")
        else:
            trend_notes.append(
                f"增量统计：新增 Release {len(diff.new_releases)} 个、PR {pr_new} 个、Issue {issue_new} 个，更新条目 {diff.updated_count} 条，HN 热点 {len(diff.new_hn_stories)} 条。"
            )
            if label_counts:
                top_labels = "、".join(f"{k}({v})" for k, v in sorted(label_counts.items(), key=lambda x: (-x[1], x[0]))[:5])
                trend_notes.append(f"高频标签分布：{top_labels}。")
            if diff.new_hn_stories:
                top_hn = max(diff.new_hn_stories, key=lambda s: s.score)
                trend_notes.append(f"社区最高热度话题：《{top_hn.title}》（{top_hn.score} 分 / {top_hn.descendants} 评论）。")

        actions: list[str] = []
        for rel in diff.new_releases[:3]:
            actions.append(
                f"Review changelog and breaking changes for {rel.entity_key} before upgrading."
                if is_en
                else f"评估 {rel.entity_key} 的变更日志与兼容性，再决定是否升级依赖。"
            )
        for key, title in priority_items[:3]:
            actions.append(
                f"Inspect high-priority item {key}: {title}."
                if is_en
                else f"优先排查高关注标签条目 {key}：{title}。"
            )
        for upd in diff.updated_issues_prs[:2]:
            item = upd["item"]
            if upd.get("changes", {}).get("state", {}).get("to") == "closed":
                actions.append(
                    f"Verify merged/closed resolution of {item['repo']}#{item['number']} against local fork."
                    if is_en
                    else f"核对已关闭条目 {item['repo']}#{item['number']} 的修复结论是否需同步到本地环境。"
                )
        if not actions:
            actions.append(
                "Skim the new HN threads and archive items relevant to current architecture."
                if is_en
                else "快速浏览本期 HN 热点与仓库更新，归档与当前工程栈相关的实践。"
            )

        executive = (
            f"Captured {diff.new_count} new and {diff.updated_count} updated items ({diff.unchanged_count} unchanged skipped) across {len(diff.repos)} tracked repositories."
            if is_en
            else f"本轮共监控 {len(diff.repos)} 个仓库，捕获新增 {diff.new_count} 条、变更 {diff.updated_count} 条（已去重跳过 {diff.unchanged_count} 条未变更内容）。"
        )

        return SummaryResult(
            engine_id=self.engine_id,
            engine_label=self._label(language),
            used_fallback=True,
            executive_summary=executive,
            key_highlights=highlights,
            trend_notes=trend_notes,
            action_items=actions,
        )


def _parse_llm_json(content: str) -> dict[str, Any] | None:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _build_prompt(diff: DiffBundle, language: str) -> tuple[str, str]:
    if language == "en":
        system_prompt = (
            "You are a concise open-source intelligence analyst. "
            "Respond strictly in JSON with keys: executive_summary (string), "
            "key_highlights (string[]), trend_notes (string[]), action_items (string[]). "
            "Only state facts present in the input."
        )
    else:
        system_prompt = (
            "你是一名克制、严谨的开源情报分析助手。"
            "请严格输出 JSON，包含键：executive_summary (string)、"
            "key_highlights (string[])、trend_notes (string[])、action_items (string[])。"
            "只总结输入中存在的事实，不要臆造数据。"
        )
    return system_prompt, _format_diff_context(diff)


class OpenAICompatibleSummarizer(BaseSummarizer):
    """Works with OpenAI, DeepSeek, SiliconFlow, Qwen, vLLM, and any /chat/completions endpoint."""

    def __init__(
        self,
        provider_name: str,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 45.0,
        http_post_json: HttpPostJson | None = None,
        allow_fallback: bool = True,
    ) -> None:
        self.provider_name = provider_name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._http_post_json = http_post_json or default_http_post_json
        self.allow_fallback = allow_fallback
        self.engine_id = f"{provider_name}:{model}"
        self.engine_label = f"{provider_name} ({model})"

    @property
    def endpoint_url(self) -> str:
        return f"{self.base_url}/chat/completions"

    def build_payload(self, diff: DiffBundle, language: str = "zh") -> dict[str, Any]:
        system_prompt, user_prompt = _build_prompt(diff, language)
        return {
            "model": self.model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

    def summarize(self, diff: DiffBundle, language: str = "zh") -> SummaryResult:
        if not diff.has_changes:
            return RuleBasedSummarizer().summarize(diff, language=language)

        payload = self.build_payload(diff, language=language)
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            response = self._http_post_json(self.endpoint_url, payload, headers, self.timeout)
            content = str(response["choices"][0]["message"]["content"])
            parsed = _parse_llm_json(content)
            if parsed is not None:
                return SummaryResult(
                    engine_id=self.engine_id,
                    engine_label=self.engine_label,
                    used_fallback=False,
                    executive_summary=str(parsed.get("executive_summary", "")).strip(),
                    key_highlights=[str(x).strip() for x in parsed.get("key_highlights", []) if str(x).strip()],
                    trend_notes=[str(x).strip() for x in parsed.get("trend_notes", []) if str(x).strip()],
                    action_items=[str(x).strip() for x in parsed.get("action_items", []) if str(x).strip()],
                )
            return SummaryResult(
                engine_id=self.engine_id,
                engine_label=self.engine_label,
                used_fallback=False,
                executive_summary=content.strip(),
            )
        except Exception as exc:
            if not self.allow_fallback:
                raise
            fallback = RuleBasedSummarizer().summarize(diff, language=language)
            reason = f"{self.engine_label} 调用失败，已自动降级为规则抽取摘要：{exc}"
            fallback.fallback_reason = reason
            return fallback


class OllamaSummarizer(BaseSummarizer):
    """Local Ollama /api/chat summarizer requiring zero cloud API keys."""

    def __init__(
        self,
        base_url: str,
        model: str = "qwen2.5:7b",
        timeout: float = 60.0,
        http_post_json: HttpPostJson | None = None,
        allow_fallback: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._http_post_json = http_post_json or default_http_post_json
        self.allow_fallback = allow_fallback
        self.engine_id = f"ollama:{model}"
        self.engine_label = f"Ollama Local ({model})"

    @property
    def endpoint_url(self) -> str:
        return f"{self.base_url}/api/chat"

    def build_payload(self, diff: DiffBundle, language: str = "zh") -> dict[str, Any]:
        system_prompt, user_prompt = _build_prompt(diff, language)
        return {
            "model": self.model,
            "stream": False,
            "format": "json",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

    def summarize(self, diff: DiffBundle, language: str = "zh") -> SummaryResult:
        if not diff.has_changes:
            return RuleBasedSummarizer().summarize(diff, language=language)

        payload = self.build_payload(diff, language=language)
        try:
            response = self._http_post_json(self.endpoint_url, payload, {}, self.timeout)
            content = str(response["message"]["content"])
            parsed = _parse_llm_json(content)
            if parsed is not None:
                return SummaryResult(
                    engine_id=self.engine_id,
                    engine_label=self.engine_label,
                    used_fallback=False,
                    executive_summary=str(parsed.get("executive_summary", "")).strip(),
                    key_highlights=[str(x).strip() for x in parsed.get("key_highlights", []) if str(x).strip()],
                    trend_notes=[str(x).strip() for x in parsed.get("trend_notes", []) if str(x).strip()],
                    action_items=[str(x).strip() for x in parsed.get("action_items", []) if str(x).strip()],
                )
            return SummaryResult(
                engine_id=self.engine_id,
                engine_label=self.engine_label,
                used_fallback=False,
                executive_summary=content.strip(),
            )
        except Exception as exc:
            if not self.allow_fallback:
                raise
            fallback = RuleBasedSummarizer().summarize(diff, language=language)
            fallback.fallback_reason = f"{self.engine_label} 调用失败，已自动降级为规则抽取摘要：{exc}"
            return fallback


def create_summarizer(
    config: LLMConfig | None = None,
    http_post_json: HttpPostJson | None = None,
) -> BaseSummarizer:
    """Resolve the configured summarizer backend, falling back safely to rule-based mode."""
    cfg = config or LLMConfig.from_env()
    provider = cfg.provider

    if provider == "rule_based":
        return RuleBasedSummarizer()
    if provider == "deepseek" and cfg.deepseek_api_key:
        return OpenAICompatibleSummarizer(
            provider_name="deepseek",
            base_url=cfg.deepseek_base_url,
            api_key=cfg.deepseek_api_key,
            model=cfg.deepseek_model,
            timeout=cfg.timeout,
            http_post_json=http_post_json,
        )
    if provider == "openai" and cfg.openai_api_key:
        return OpenAICompatibleSummarizer(
            provider_name="openai",
            base_url=cfg.openai_base_url,
            api_key=cfg.openai_api_key,
            model=cfg.openai_model,
            timeout=cfg.timeout,
            http_post_json=http_post_json,
        )
    if provider == "ollama" and cfg.ollama_base_url:
        return OllamaSummarizer(
            base_url=cfg.ollama_base_url,
            model=cfg.ollama_model,
            timeout=cfg.timeout,
            http_post_json=http_post_json,
        )
    if provider == "auto":
        if cfg.deepseek_api_key:
            return OpenAICompatibleSummarizer(
                provider_name="deepseek",
                base_url=cfg.deepseek_base_url,
                api_key=cfg.deepseek_api_key,
                model=cfg.deepseek_model,
                timeout=cfg.timeout,
                http_post_json=http_post_json,
            )
        if cfg.openai_api_key:
            return OpenAICompatibleSummarizer(
                provider_name="openai",
                base_url=cfg.openai_base_url,
                api_key=cfg.openai_api_key,
                model=cfg.openai_model,
                timeout=cfg.timeout,
                http_post_json=http_post_json,
            )
        if cfg.ollama_base_url:
            return OllamaSummarizer(
                base_url=cfg.ollama_base_url,
                model=cfg.ollama_model,
                timeout=cfg.timeout,
                http_post_json=http_post_json,
            )

    return RuleBasedSummarizer()
