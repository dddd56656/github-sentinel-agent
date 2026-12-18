"""Zero-dependency JSON subscription config and .env loader."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RepoTarget:
    full_name: str
    track_issues: bool = True
    track_prs: bool = True
    track_releases: bool = True
    focus_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class GitHubConfig:
    api_base: str = "https://api.github.com"
    repos: tuple[RepoTarget, ...] = ()


@dataclass(frozen=True)
class HackerNewsConfig:
    enabled: bool = True
    api_base: str = "https://hacker-news.firebaseio.com/v0"
    max_stories: int = 15
    min_score: int = 80
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReportConfig:
    title: str = "开源生态与 AI 工程每日研报"
    language: str = "zh"
    max_items_per_repo: int = 10
    lookback_hours: int = 48
    export_json: bool = True


@dataclass(frozen=True)
class ScheduleConfig:
    mode: str = "once"  # "once" | "interval" | "daily_utc"
    daily_utc: str = "01:00"
    interval_seconds: int = 3600


@dataclass(frozen=True)
class AppConfig:
    report: ReportConfig = field(default_factory=ReportConfig)
    github: GitHubConfig = field(default_factory=GitHubConfig)
    hacker_news: HackerNewsConfig = field(default_factory=HackerNewsConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)


def load_dotenv(path: Path | str = ".env", override: bool = False) -> dict[str, str]:
    """Minimal .env parser using stdlib only; returns variables loaded."""
    env_path = Path(path)
    loaded: dict[str, str] = {}
    if not env_path.is_file():
        return loaded

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if not key:
            continue
        if override or key not in os.environ:
            os.environ[key] = value
        loaded[key] = value
    return loaded


def parse_bool(value: str | bool | None, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    lowered = str(value).strip().lower()
    if lowered in {"1", "true", "yes", "y", "on"}:
        return True
    if lowered in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _as_tuple(values: Any) -> tuple[str, ...]:
    if not values:
        return ()
    return tuple(str(v).strip() for v in values if str(v).strip())


def load_config(path: Path | str) -> AppConfig:
    """Load and validate subscription JSON configuration."""
    config_path = Path(path)
    raw = json.loads(config_path.read_text(encoding="utf-8"))

    rep = raw.get("report", {})
    report_cfg = ReportConfig(
        title=str(rep.get("title", "开源生态与 AI 工程每日研报")),
        language=str(rep.get("language", "zh")).lower(),
        max_items_per_repo=max(1, int(rep.get("max_items_per_repo", 10))),
        lookback_hours=max(1, int(rep.get("lookback_hours", 48))),
        export_json=bool(rep.get("export_json", True)),
    )

    gh = raw.get("github", {})
    repos: list[RepoTarget] = []
    for entry in gh.get("repos", []):
        if isinstance(entry, str):
            repos.append(RepoTarget(full_name=entry.strip()))
        else:
            full_name = str(entry.get("full_name", "")).strip()
            if not full_name or "/" not in full_name:
                raise ValueError(f"Invalid GitHub repo entry: {entry!r}")
            repos.append(
                RepoTarget(
                    full_name=full_name,
                    track_issues=bool(entry.get("track_issues", True)),
                    track_prs=bool(entry.get("track_prs", True)),
                    track_releases=bool(entry.get("track_releases", True)),
                    focus_labels=_as_tuple(entry.get("focus_labels")),
                )
            )
    github_cfg = GitHubConfig(
        api_base=str(gh.get("api_base", "https://api.github.com")).rstrip("/"),
        repos=tuple(repos),
    )

    hn = raw.get("hacker_news", {})
    hn_cfg = HackerNewsConfig(
        enabled=bool(hn.get("enabled", True)),
        api_base=str(hn.get("api_base", "https://hacker-news.firebaseio.com/v0")).rstrip("/"),
        max_stories=max(1, int(hn.get("max_stories", 15))),
        min_score=max(0, int(hn.get("min_score", 80))),
        keywords=_as_tuple(hn.get("keywords")),
    )

    sched = raw.get("schedule", {})
    sched_cfg = ScheduleConfig(
        mode=str(sched.get("mode", "once")).lower(),
        daily_utc=str(sched.get("daily_utc", "01:00")),
        interval_seconds=max(1, int(sched.get("interval_seconds", 3600))),
    )

    return AppConfig(
        report=report_cfg,
        github=github_cfg,
        hacker_news=hn_cfg,
        schedule=sched_cfg,
    )
