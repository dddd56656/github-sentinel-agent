"""Data fetchers for GitHub REST API, Hacker News Firebase API, and offline fixtures."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .config import AppConfig, GitHubConfig, HackerNewsConfig, RepoTarget
from .models import HNStory, IssuePRItem, ReleaseItem, RepoSnapshot

HttpGetJson = Callable[[str, dict[str, str], float], Any]


def default_http_get_json(url: str, headers: dict[str, str], timeout: float = 20.0) -> Any:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


@dataclass
class FetchBundle:
    source_mode: str  # "offline" | "live"
    fetched_at: str
    repos: list[RepoSnapshot] = field(default_factory=list)
    issues_prs: list[IssuePRItem] = field(default_factory=list)
    releases: list[ReleaseItem] = field(default_factory=list)
    hn_stories: list[HNStory] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_repo_snapshot(raw: dict[str, Any]) -> RepoSnapshot:
    return RepoSnapshot(
        full_name=str(raw["full_name"]),
        html_url=str(raw.get("html_url", f"https://github.com/{raw['full_name']}")),
        description=str(raw.get("description") or "").strip(),
        stargazers_count=int(raw.get("stargazers_count", 0)),
        forks_count=int(raw.get("forks_count", 0)),
        open_issues_count=int(raw.get("open_issues_count", 0)),
        language=str(raw.get("language") or ""),
        default_branch=str(raw.get("default_branch") or "main"),
        pushed_at=str(raw.get("pushed_at") or ""),
    )


def parse_issue_pr(repo: str, raw: dict[str, Any]) -> IssuePRItem:
    is_pr = "pull_request" in raw and raw["pull_request"] is not None
    labels_raw = raw.get("labels") or []
    labels = tuple(
        str(lbl["name"]) if isinstance(lbl, dict) else str(lbl)
        for lbl in labels_raw
        if (isinstance(lbl, dict) and lbl.get("name")) or (isinstance(lbl, str) and lbl)
    )
    user_obj = raw.get("user") or {}
    author = str(user_obj.get("login", "unknown")) if isinstance(user_obj, dict) else str(user_obj)
    return IssuePRItem(
        repo=repo,
        item_id=int(raw["id"]),
        number=int(raw["number"]),
        kind="pr" if is_pr else "issue",
        title=str(raw.get("title", "")).strip(),
        state=str(raw.get("state", "open")).lower(),
        html_url=str(raw.get("html_url", "")),
        author=author,
        labels=labels,
        comments=int(raw.get("comments", 0)),
        created_at=str(raw.get("created_at", "")),
        updated_at=str(raw.get("updated_at", "")),
        body=str(raw.get("body") or "").strip(),
    )


def parse_release(repo: str, raw: dict[str, Any]) -> ReleaseItem:
    return ReleaseItem(
        repo=repo,
        release_id=int(raw["id"]),
        tag_name=str(raw.get("tag_name", "")).strip(),
        name=str(raw.get("name") or raw.get("tag_name") or "").strip(),
        html_url=str(raw.get("html_url", "")),
        published_at=str(raw.get("published_at") or raw.get("created_at") or ""),
        body=str(raw.get("body") or "").strip(),
        prerelease=bool(raw.get("prerelease", False)),
        draft=bool(raw.get("draft", False)),
    )


def parse_hn_story(raw: dict[str, Any]) -> HNStory | None:
    if not raw or raw.get("deleted") or raw.get("dead"):
        return None
    if raw.get("type", "story") != "story":
        return None
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    return HNStory(
        story_id=int(raw["id"]),
        title=title,
        url=str(raw.get("url") or "").strip(),
        author=str(raw.get("by") or "unknown"),
        score=int(raw.get("score", 0)),
        descendants=int(raw.get("descendants", 0)),
        timestamp=int(raw.get("time", 0)),
    )


def filter_hn_stories(stories: list[HNStory], config: HackerNewsConfig) -> list[HNStory]:
    keywords = [kw.lower() for kw in config.keywords]
    filtered: list[HNStory] = []
    for story in stories:
        if story.score < config.min_score:
            continue
        if keywords:
            title_lc = story.title.lower()
            if not any(kw in title_lc for kw in keywords):
                continue
        filtered.append(story)
    filtered.sort(key=lambda item: (item.score, item.descendants), reverse=True)
    return filtered[: config.max_stories]


class GitHubFetcher:
    """GitHub REST API v3 client using Python stdlib urllib."""

    def __init__(
        self,
        config: GitHubConfig,
        token: str | None = None,
        timeout: float = 20.0,
        http_get_json: HttpGetJson | None = None,
    ) -> None:
        self.config = config
        self.token = (token or "").strip()
        self.timeout = timeout
        self._http_get_json = http_get_json or default_http_get_json

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "github-sentinel-agent/0.1",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.config.api_base}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        return self._http_get_json(url, self._headers(), self.timeout)

    def fetch_repo(
        self,
        target: RepoTarget,
        max_items: int = 10,
        lookback_hours: int = 48,
    ) -> tuple[RepoSnapshot, list[IssuePRItem], list[ReleaseItem]]:
        repo_raw = self._get(f"/repos/{target.full_name}")
        snapshot = parse_repo_snapshot(repo_raw)

        since_dt = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
        since_iso = since_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")

        issues_prs: list[IssuePRItem] = []
        if target.track_issues or target.track_prs:
            raw_items = self._get(
                f"/repos/{target.full_name}/issues",
                params={
                    "state": "all",
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": min(100, max_items * 2),
                    "since": since_iso,
                },
            )
            for raw in raw_items or []:
                item = parse_issue_pr(target.full_name, raw)
                if item.kind == "pr" and not target.track_prs:
                    continue
                if item.kind == "issue" and not target.track_issues:
                    continue
                issues_prs.append(item)
                if len(issues_prs) >= max_items:
                    break

        releases: list[ReleaseItem] = []
        if target.track_releases:
            raw_releases = self._get(
                f"/repos/{target.full_name}/releases",
                params={"per_page": min(20, max_items)},
            )
            for raw in raw_releases or []:
                rel = parse_release(target.full_name, raw)
                if rel.draft:
                    continue
                releases.append(rel)
                if len(releases) >= max_items:
                    break

        return snapshot, issues_prs, releases

    def fetch_all(
        self,
        max_items_per_repo: int = 10,
        lookback_hours: int = 48,
    ) -> tuple[list[RepoSnapshot], list[IssuePRItem], list[ReleaseItem], list[str]]:
        repos: list[RepoSnapshot] = []
        items: list[IssuePRItem] = []
        releases: list[ReleaseItem] = []
        warnings: list[str] = []

        for target in self.config.repos:
            try:
                snap, repo_items, repo_rels = self.fetch_repo(
                    target, max_items=max_items_per_repo, lookback_hours=lookback_hours
                )
                repos.append(snap)
                items.extend(repo_items)
                releases.extend(repo_rels)
            except urllib.error.HTTPError as exc:
                hint = " (rate limit? configure GITHUB_TOKEN)" if exc.code == 403 else ""
                warnings.append(f"GitHub fetch failed for {target.full_name}: HTTP {exc.code}{hint}")
            except Exception as exc:  # pragma: no cover - defensive runtime warning
                warnings.append(f"GitHub fetch failed for {target.full_name}: {exc}")

        return repos, items, releases, warnings


class HackerNewsFetcher:
    """Hacker News Firebase REST API client using Python stdlib urllib."""

    def __init__(
        self,
        config: HackerNewsConfig,
        timeout: float = 15.0,
        http_get_json: HttpGetJson | None = None,
    ) -> None:
        self.config = config
        self.timeout = timeout
        self._http_get_json = http_get_json or default_http_get_json

    def fetch_top_stories(self, candidate_limit: int = 60) -> tuple[list[HNStory], list[str]]:
        if not self.config.enabled:
            return [], []

        headers = {"User-Agent": "github-sentinel-agent/0.1"}
        warnings: list[str] = []
        try:
            ids = self._http_get_json(f"{self.config.api_base}/topstories.json", headers, self.timeout)
        except Exception as exc:
            return [], [f"Hacker News topstories fetch failed: {exc}"]

        stories: list[HNStory] = []
        for story_id in (ids or [])[:candidate_limit]:
            try:
                raw = self._http_get_json(
                    f"{self.config.api_base}/item/{int(story_id)}.json",
                    headers,
                    self.timeout,
                )
            except Exception as exc:
                warnings.append(f"HN item {story_id} fetch failed: {exc}")
                continue
            parsed = parse_hn_story(raw)
            if parsed is not None:
                stories.append(parsed)

        return filter_hn_stories(stories, self.config), warnings


class OfflineFixtureFetcher:
    """Deterministic local JSON fixture replay fetcher for demos and tests."""

    def __init__(self, fixtures_dir: Path | str) -> None:
        self.fixtures_dir = Path(fixtures_dir)

    def _read_json(self, filename: str) -> list[dict[str, Any]]:
        path = self.fixtures_dir / filename
        if not path.is_file():
            raise FileNotFoundError(f"Offline fixture file not found: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError(f"Fixture {path} must contain a JSON array")
        return data

    def fetch(self, app_config: AppConfig) -> FetchBundle:
        subscribed = {target.full_name: target for target in app_config.github.repos}
        filter_repos = bool(subscribed)

        repos: list[RepoSnapshot] = []
        for raw in self._read_json("github_repos.json"):
            snap = parse_repo_snapshot(raw)
            if not filter_repos or snap.full_name in subscribed:
                repos.append(snap)

        issues_prs: list[IssuePRItem] = []
        for raw in self._read_json("github_issues_prs.json"):
            repo_name = str(raw["repo"])
            target = subscribed.get(repo_name)
            if filter_repos and target is None:
                continue
            item = parse_issue_pr(repo_name, raw)
            if target is not None:
                if item.kind == "pr" and not target.track_prs:
                    continue
                if item.kind == "issue" and not target.track_issues:
                    continue
            issues_prs.append(item)

        releases: list[ReleaseItem] = []
        for raw in self._read_json("github_releases.json"):
            repo_name = str(raw["repo"])
            target = subscribed.get(repo_name)
            if filter_repos and target is None:
                continue
            if target is not None and not target.track_releases:
                continue
            rel = parse_release(repo_name, raw)
            if not rel.draft:
                releases.append(rel)

        hn_stories: list[HNStory] = []
        if app_config.hacker_news.enabled:
            parsed_stories: list[HNStory] = []
            for raw in self._read_json("hackernews_stories.json"):
                story = parse_hn_story(raw)
                if story is not None:
                    parsed_stories.append(story)
            hn_stories = filter_hn_stories(parsed_stories, app_config.hacker_news)

        return FetchBundle(
            source_mode="offline",
            fetched_at=_utc_now_iso(),
            repos=repos,
            issues_prs=issues_prs,
            releases=releases,
            hn_stories=hn_stories,
        )


def fetch_live(app_config: AppConfig, github_token: str | None = None) -> FetchBundle:
    """Fetch live updates from GitHub REST API and Hacker News Firebase API."""
    gh = GitHubFetcher(app_config.github, token=github_token)
    repos, issues_prs, releases, gh_warnings = gh.fetch_all(
        max_items_per_repo=app_config.report.max_items_per_repo,
        lookback_hours=app_config.report.lookback_hours,
    )
    hn = HackerNewsFetcher(app_config.hacker_news)
    hn_stories, hn_warnings = hn.fetch_top_stories()

    return FetchBundle(
        source_mode="live",
        fetched_at=_utc_now_iso(),
        repos=repos,
        issues_prs=issues_prs,
        releases=releases,
        hn_stories=hn_stories,
        warnings=gh_warnings + hn_warnings,
    )
