"""Typed dataclasses shared across the GitHub Sentinel pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RepoSnapshot:
    full_name: str
    html_url: str
    description: str
    stargazers_count: int
    forks_count: int
    open_issues_count: int
    language: str = ""
    default_branch: str = "main"
    pushed_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "full_name": self.full_name,
            "html_url": self.html_url,
            "description": self.description,
            "stargazers_count": self.stargazers_count,
            "forks_count": self.forks_count,
            "open_issues_count": self.open_issues_count,
            "language": self.language,
            "default_branch": self.default_branch,
            "pushed_at": self.pushed_at,
        }


@dataclass(frozen=True)
class IssuePRItem:
    repo: str
    item_id: int
    number: int
    kind: str  # "issue" | "pr"
    title: str
    state: str
    html_url: str
    author: str
    labels: tuple[str, ...]
    comments: int
    created_at: str
    updated_at: str
    body: str

    @property
    def entity_type(self) -> str:
        return self.kind

    @property
    def entity_key(self) -> str:
        return f"{self.repo}#{self.number}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "item_id": self.item_id,
            "number": self.number,
            "kind": self.kind,
            "title": self.title,
            "state": self.state,
            "html_url": self.html_url,
            "author": self.author,
            "labels": list(self.labels),
            "comments": self.comments,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "body": self.body,
        }


@dataclass(frozen=True)
class ReleaseItem:
    repo: str
    release_id: int
    tag_name: str
    name: str
    html_url: str
    published_at: str
    body: str
    prerelease: bool = False
    draft: bool = False

    @property
    def entity_key(self) -> str:
        return f"{self.repo}@{self.tag_name}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "release_id": self.release_id,
            "tag_name": self.tag_name,
            "name": self.name,
            "html_url": self.html_url,
            "published_at": self.published_at,
            "body": self.body,
            "prerelease": self.prerelease,
            "draft": self.draft,
        }


@dataclass(frozen=True)
class HNStory:
    story_id: int
    title: str
    url: str
    author: str
    score: int
    descendants: int
    timestamp: int

    @property
    def entity_key(self) -> str:
        return f"hn:{self.story_id}"

    @property
    def discussion_url(self) -> str:
        return f"https://news.ycombinator.com/item?id={self.story_id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "story_id": self.story_id,
            "title": self.title,
            "url": self.url,
            "discussion_url": self.discussion_url,
            "author": self.author,
            "score": self.score,
            "descendants": self.descendants,
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class RepoDelta:
    repo: RepoSnapshot
    previous_stars: int | None
    previous_forks: int | None
    previous_open_issues: int | None

    @property
    def stars_delta(self) -> int:
        if self.previous_stars is None:
            return 0
        return self.repo.stargazers_count - self.previous_stars

    @property
    def forks_delta(self) -> int:
        if self.previous_forks is None:
            return 0
        return self.repo.forks_count - self.previous_forks

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo.to_dict(),
            "previous_stars": self.previous_stars,
            "previous_forks": self.previous_forks,
            "previous_open_issues": self.previous_open_issues,
            "stars_delta": self.stars_delta,
            "forks_delta": self.forks_delta,
        }


@dataclass
class DiffBundle:
    run_id: int
    started_at: str
    source_mode: str  # "offline" | "live"
    repos: list[RepoDelta] = field(default_factory=list)
    new_issues_prs: list[IssuePRItem] = field(default_factory=list)
    updated_issues_prs: list[dict[str, Any]] = field(default_factory=list)
    new_releases: list[ReleaseItem] = field(default_factory=list)
    updated_releases: list[dict[str, Any]] = field(default_factory=list)
    new_hn_stories: list[HNStory] = field(default_factory=list)
    updated_hn_stories: list[dict[str, Any]] = field(default_factory=list)
    unchanged_count: int = 0
    total_seen_items: int = 0

    @property
    def new_count(self) -> int:
        return len(self.new_issues_prs) + len(self.new_releases) + len(self.new_hn_stories)

    @property
    def updated_count(self) -> int:
        return (
            len(self.updated_issues_prs)
            + len(self.updated_releases)
            + len(self.updated_hn_stories)
        )

    @property
    def has_changes(self) -> bool:
        return self.new_count > 0 or self.updated_count > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "source_mode": self.source_mode,
            "new_count": self.new_count,
            "updated_count": self.updated_count,
            "unchanged_count": self.unchanged_count,
            "total_seen_items": self.total_seen_items,
            "repos": [item.to_dict() for item in self.repos],
            "new_issues_prs": [item.to_dict() for item in self.new_issues_prs],
            "updated_issues_prs": self.updated_issues_prs,
            "new_releases": [item.to_dict() for item in self.new_releases],
            "updated_releases": self.updated_releases,
            "new_hn_stories": [item.to_dict() for item in self.new_hn_stories],
            "updated_hn_stories": self.updated_hn_stories,
        }
