"""SQLite incremental state store for deduplicating GitHub and Hacker News diffs."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from .fetchers import FetchBundle
from .models import DiffBundle, HNStory, IssuePRItem, ReleaseItem, RepoDelta

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS seen_items (
    entity_type TEXT NOT NULL,
    entity_key  TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    last_updated_run_id INTEGER NOT NULL,
    PRIMARY KEY (entity_type, entity_key)
);

CREATE TABLE IF NOT EXISTS repo_snapshots (
    full_name TEXT PRIMARY KEY,
    stargazers_count INTEGER NOT NULL,
    forks_count INTEGER NOT NULL,
    open_issues_count INTEGER NOT NULL,
    pushed_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    source_mode TEXT NOT NULL,
    new_count INTEGER NOT NULL DEFAULT 0,
    updated_count INTEGER NOT NULL DEFAULT 0,
    unchanged_count INTEGER NOT NULL DEFAULT 0,
    summary_engine TEXT NOT NULL DEFAULT '',
    report_path TEXT NOT NULL DEFAULT '',
    mail_status TEXT NOT NULL DEFAULT ''
);
"""


def _fingerprint(data: dict[str, Any]) -> str:
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _issue_pr_fp(item: IssuePRItem) -> str:
    return _fingerprint(
        {
            "title": item.title,
            "state": item.state,
            "labels": list(item.labels),
            "comments": item.comments,
            "updated_at": item.updated_at,
            "body": item.body[:600],
        }
    )


def _release_fp(item: ReleaseItem) -> str:
    return _fingerprint(
        {
            "tag_name": item.tag_name,
            "name": item.name,
            "published_at": item.published_at,
            "prerelease": item.prerelease,
            "body": item.body[:800],
        }
    )


def _hn_fp(item: HNStory) -> str:
    # Ignore volatile score/comment fluctuations so re-polling unchanged stories
    # does not trigger duplicate alerts; title or URL edits still register.
    return _fingerprint(
        {
            "title": item.title,
            "url": item.url,
            "author": item.author,
        }
    )


def _detect_changes(prev: dict[str, Any], curr: dict[str, Any], fields: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    for field_name in fields:
        if prev.get(field_name) != curr.get(field_name):
            changes[field_name] = {"from": prev.get(field_name), "to": curr.get(field_name)}
    return changes


class DiffStore:
    """Tracks previously seen items in SQLite and computes exact new/updated diffs."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(SCHEMA_SQL)
            conn.commit()
        finally:
            conn.close()

    def compute_and_record(self, bundle: FetchBundle, commit: bool = True) -> DiffBundle:
        """Compare fetched snapshot against SQLite state, returning only new/updated items."""
        conn = self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO runs (started_at, source_mode) VALUES (?, ?)",
                (bundle.fetched_at, bundle.source_mode),
            )
            run_id = int(cur.lastrowid)

            diff = DiffBundle(
                run_id=run_id,
                started_at=bundle.fetched_at,
                source_mode=bundle.source_mode,
            )

            # Repo metric deltas (tracked separately so stat ticks alone do not duplicate alerts)
            for repo in bundle.repos:
                row = conn.execute(
                    "SELECT stargazers_count, forks_count, open_issues_count FROM repo_snapshots WHERE full_name = ?",
                    (repo.full_name,),
                ).fetchone()
                prev_stars = int(row["stargazers_count"]) if row else None
                prev_forks = int(row["forks_count"]) if row else None
                prev_open = int(row["open_issues_count"]) if row else None
                diff.repos.append(
                    RepoDelta(
                        repo=repo,
                        previous_stars=prev_stars,
                        previous_forks=prev_forks,
                        previous_open_issues=prev_open,
                    )
                )
                conn.execute(
                    """
                    INSERT INTO repo_snapshots (
                        full_name, stargazers_count, forks_count, open_issues_count,
                        pushed_at, payload_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(full_name) DO UPDATE SET
                        stargazers_count = excluded.stargazers_count,
                        forks_count = excluded.forks_count,
                        open_issues_count = excluded.open_issues_count,
                        pushed_at = excluded.pushed_at,
                        payload_json = excluded.payload_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        repo.full_name,
                        repo.stargazers_count,
                        repo.forks_count,
                        repo.open_issues_count,
                        repo.pushed_at,
                        json.dumps(repo.to_dict(), ensure_ascii=False),
                        bundle.fetched_at,
                    ),
                )

            # Issues & PRs
            for item in bundle.issues_prs:
                fp = _issue_pr_fp(item)
                curr_dict = item.to_dict()
                self._upsert_tracked(
                    conn=conn,
                    entity_type=item.entity_type,
                    entity_key=item.entity_key,
                    fingerprint=fp,
                    curr_dict=curr_dict,
                    now_iso=bundle.fetched_at,
                    run_id=run_id,
                    on_new=lambda: diff.new_issues_prs.append(item),
                    on_updated=lambda prev: diff.updated_issues_prs.append(
                        {
                            "item": curr_dict,
                            "changes": _detect_changes(
                                prev, curr_dict, ("title", "state", "labels", "comments", "updated_at")
                            ),
                        }
                    ),
                    on_unchanged=lambda: setattr(diff, "unchanged_count", diff.unchanged_count + 1),
                )

            # Releases
            for rel in bundle.releases:
                fp = _release_fp(rel)
                curr_dict = rel.to_dict()
                self._upsert_tracked(
                    conn=conn,
                    entity_type="release",
                    entity_key=rel.entity_key,
                    fingerprint=fp,
                    curr_dict=curr_dict,
                    now_iso=bundle.fetched_at,
                    run_id=run_id,
                    on_new=lambda: diff.new_releases.append(rel),
                    on_updated=lambda prev: diff.updated_releases.append(
                        {
                            "item": curr_dict,
                            "changes": _detect_changes(prev, curr_dict, ("name", "published_at", "body")),
                        }
                    ),
                    on_unchanged=lambda: setattr(diff, "unchanged_count", diff.unchanged_count + 1),
                )

            # Hacker News stories
            for story in bundle.hn_stories:
                fp = _hn_fp(story)
                curr_dict = story.to_dict()
                self._upsert_tracked(
                    conn=conn,
                    entity_type="hn_story",
                    entity_key=story.entity_key,
                    fingerprint=fp,
                    curr_dict=curr_dict,
                    now_iso=bundle.fetched_at,
                    run_id=run_id,
                    on_new=lambda: diff.new_hn_stories.append(story),
                    on_updated=lambda prev: diff.updated_hn_stories.append(
                        {
                            "item": curr_dict,
                            "changes": _detect_changes(prev, curr_dict, ("title", "url")),
                        }
                    ),
                    on_unchanged=lambda: setattr(diff, "unchanged_count", diff.unchanged_count + 1),
                )

            total_row = conn.execute("SELECT COUNT(*) AS cnt FROM seen_items").fetchone()
            diff.total_seen_items = int(total_row["cnt"])

            conn.execute(
                """
                UPDATE runs
                SET new_count = ?, updated_count = ?, unchanged_count = ?
                WHERE run_id = ?
                """,
                (diff.new_count, diff.updated_count, diff.unchanged_count, run_id),
            )

            if commit:
                conn.commit()
            else:
                conn.rollback()
            return diff
        finally:
            conn.close()

    def _upsert_tracked(
        self,
        conn: sqlite3.Connection,
        entity_type: str,
        entity_key: str,
        fingerprint: str,
        curr_dict: dict[str, Any],
        now_iso: str,
        run_id: int,
        on_new: Any,
        on_updated: Any,
        on_unchanged: Any,
    ) -> None:
        row = conn.execute(
            "SELECT fingerprint, payload_json FROM seen_items WHERE entity_type = ? AND entity_key = ?",
            (entity_type, entity_key),
        ).fetchone()
        payload_json = json.dumps(curr_dict, ensure_ascii=False)
        if row is None:
            conn.execute(
                """
                INSERT INTO seen_items (
                    entity_type, entity_key, fingerprint, payload_json,
                    first_seen_at, last_seen_at, last_updated_run_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (entity_type, entity_key, fingerprint, payload_json, now_iso, now_iso, run_id),
            )
            on_new()
        elif row["fingerprint"] != fingerprint:
            prev_dict = json.loads(row["payload_json"])
            conn.execute(
                """
                UPDATE seen_items
                SET fingerprint = ?, payload_json = ?, last_seen_at = ?, last_updated_run_id = ?
                WHERE entity_type = ? AND entity_key = ?
                """,
                (fingerprint, payload_json, now_iso, run_id, entity_type, entity_key),
            )
            on_updated(prev_dict)
        else:
            conn.execute(
                "UPDATE seen_items SET last_seen_at = ? WHERE entity_type = ? AND entity_key = ?",
                (now_iso, entity_type, entity_key),
            )
            on_unchanged()

    def finalize_run(
        self,
        run_id: int,
        summary_engine: str,
        report_path: str = "",
        mail_status: str = "",
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                UPDATE runs
                SET summary_engine = ?, report_path = ?, mail_status = ?
                WHERE run_id = ?
                """,
                (summary_engine, report_path, mail_status, run_id),
            )
            conn.commit()
        finally:
            conn.close()

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT run_id, started_at, source_mode, new_count, updated_count,
                       unchanged_count, summary_engine, report_path, mail_status
                FROM runs
                ORDER BY run_id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def count_seen(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM seen_items").fetchone()
            return int(row["cnt"])
        finally:
            conn.close()
