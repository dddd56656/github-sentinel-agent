"""Comprehensive unit & integration tests (unittest + pytest compatible)."""

from __future__ import annotations

import email
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from sentinel.cli import main as cli_main
from sentinel.config import AppConfig, GitHubConfig, HackerNewsConfig, RepoTarget, load_config, load_dotenv
from sentinel.diff_store import DiffStore
from sentinel.fetchers import GitHubFetcher, HackerNewsFetcher, OfflineFixtureFetcher
from sentinel.mailer import MailConfig, deliver_report, render_email_message, send_smtp_message
from sentinel.models import HNStory
from sentinel.report import build_report
from sentinel.scheduler import next_daily_utc_delay, run_scheduled
from sentinel.summarizer import (
    LLMConfig,
    OllamaSummarizer,
    OpenAICompatibleSummarizer,
    RuleBasedSummarizer,
    create_summarizer,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "fixtures"
WAVE2_DIR = FIXTURES_DIR / "updates_wave2"
EXAMPLE_CONFIG = REPO_ROOT / "config" / "subscriptions.example.json"


class TestConfigAndFetchers(unittest.TestCase):
    def test_load_example_config_and_dotenv(self) -> None:
        cfg = load_config(EXAMPLE_CONFIG)
        self.assertEqual(len(cfg.github.repos), 3)
        self.assertTrue(cfg.hacker_news.enabled)
        self.assertEqual(cfg.report.language, "zh")

        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                '# comment\nSENTINEL_TEST_KEY="hello"\nexport SENTINEL_TEST_NUM=42\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SENTINEL_TEST_KEY", None)
                os.environ.pop("SENTINEL_TEST_NUM", None)
                loaded = load_dotenv(env_path)
                self.assertEqual(loaded["SENTINEL_TEST_KEY"], "hello")
                self.assertEqual(os.environ["SENTINEL_TEST_NUM"], "42")

    def test_offline_fixture_parsing_and_hn_filtering(self) -> None:
        cfg = load_config(EXAMPLE_CONFIG)
        bundle = OfflineFixtureFetcher(FIXTURES_DIR).fetch(cfg)
        self.assertEqual(bundle.source_mode, "offline")
        self.assertEqual(len(bundle.repos), 3)
        self.assertEqual(len(bundle.issues_prs), 5)
        self.assertEqual(sum(1 for i in bundle.issues_prs if i.kind == "pr"), 3)
        self.assertEqual(sum(1 for i in bundle.issues_prs if i.kind == "issue"), 2)
        self.assertEqual(len(bundle.releases), 2)
        # Coffee story (score=45) must be filtered out
        self.assertEqual(len(bundle.hn_stories), 4)
        self.assertTrue(all(s.score >= 80 for s in bundle.hn_stories))

    def test_github_and_hn_fetchers_mocked_http(self) -> None:
        seen_calls: list[tuple[str, dict[str, str]]] = []

        def fake_get(url: str, headers: dict[str, str], timeout: float):
            seen_calls.append((url, headers))
            if url.endswith("/repos/acme/demo"):
                return {
                    "full_name": "acme/demo",
                    "html_url": "https://github.com/acme/demo",
                    "description": "Demo repo",
                    "stargazers_count": 100,
                    "forks_count": 10,
                    "open_issues_count": 2,
                    "language": "Python",
                }
            if "/issues?" in url:
                return [
                    {
                        "id": 1,
                        "number": 7,
                        "title": "Fix bug",
                        "state": "open",
                        "html_url": "https://github.com/acme/demo/issues/7",
                        "user": {"login": "bob"},
                        "labels": [{"name": "bug"}],
                        "comments": 1,
                        "created_at": "2026-12-18T00:00:00Z",
                        "updated_at": "2026-12-18T01:00:00Z",
                        "body": "Crash on empty input.",
                    }
                ]
            if "/releases?" in url:
                return [
                    {
                        "id": 10,
                        "tag_name": "v1.0.0",
                        "name": "v1.0.0",
                        "html_url": "https://github.com/acme/demo/releases/tag/v1.0.0",
                        "published_at": "2026-12-18T01:00:00Z",
                        "draft": False,
                        "body": "Initial release.",
                    },
                    {
                        "id": 11,
                        "tag_name": "v1.1.0-draft",
                        "draft": True,
                        "body": "Should be skipped.",
                    },
                ]
            if url.endswith("/topstories.json"):
                return [501, 502]
            if url.endswith("/item/501.json"):
                return {"id": 501, "type": "story", "title": "Python agent benchmark", "score": 150, "descendants": 30, "by": "alice", "time": 1797570000}
            if url.endswith("/item/502.json"):
                return {"id": 502, "type": "story", "deleted": True, "title": "Removed"}
            raise AssertionError(f"Unexpected URL: {url}")

        gh = GitHubFetcher(
            GitHubConfig(repos=(RepoTarget(full_name="acme/demo"),)),
            token="secret-tok",
            http_get_json=fake_get,
        )
        repos, items, releases, warns = gh.fetch_all()
        self.assertEqual(warns, [])
        self.assertEqual(len(repos), 1)
        self.assertEqual(len(items), 1)
        self.assertEqual(len(releases), 1)
        self.assertEqual(seen_calls[0][1]["Authorization"], "Bearer secret-tok")

        hn = HackerNewsFetcher(
            HackerNewsConfig(enabled=True, min_score=100, keywords=("python",)),
            http_get_json=fake_get,
        )
        stories, hn_warns = hn.fetch_top_stories()
        self.assertEqual(hn_warns, [])
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0].story_id, 501)


class TestDiffStore(unittest.TestCase):
    def test_incremental_dedup_and_update_detection(self) -> None:
        cfg = load_config(EXAMPLE_CONFIG)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "state.db"
            store = DiffStore(db_path)

            # Run 1: baseline sees 5 issues/PRs + 2 releases + 4 HN = 11 new items
            bundle1 = OfflineFixtureFetcher(FIXTURES_DIR).fetch(cfg)
            diff1 = store.compute_and_record(bundle1)
            self.assertEqual(diff1.new_count, 11)
            self.assertEqual(diff1.updated_count, 0)
            self.assertEqual(diff1.unchanged_count, 0)
            self.assertEqual(diff1.total_seen_items, 11)

            # Run 2: exact replay -> 0 new, 0 updated, 11 unchanged skipped
            bundle2 = OfflineFixtureFetcher(FIXTURES_DIR).fetch(cfg)
            diff2 = store.compute_and_record(bundle2)
            self.assertEqual(diff2.new_count, 0)
            self.assertEqual(diff2.updated_count, 0)
            self.assertEqual(diff2.unchanged_count, 11)
            self.assertFalse(diff2.has_changes)

            # Run 3: wave2 -> 1 updated PR, 1 new Release, 1 new HN story, 10 unchanged
            bundle3 = OfflineFixtureFetcher(WAVE2_DIR).fetch(cfg)
            diff3 = store.compute_and_record(bundle3)
            self.assertEqual(len(diff3.updated_issues_prs), 1)
            upd = diff3.updated_issues_prs[0]
            self.assertEqual(upd["item"]["number"], 1842)
            self.assertEqual(upd["changes"]["state"], {"from": "open", "to": "closed"})
            self.assertEqual(upd["changes"]["comments"], {"from": 7, "to": 12})
            self.assertEqual([r.tag_name for r in diff3.new_releases], ["1.3.4"])
            self.assertEqual([s.story_id for s in diff3.new_hn_stories], [43990106])
            self.assertEqual(diff3.unchanged_count, 10)
            self.assertEqual(diff3.total_seen_items, 13)

            repo_deltas = {d.repo.full_name: d.stars_delta for d in diff3.repos}
            self.assertEqual(repo_deltas["modelcontextprotocol/servers"], 85)
            self.assertEqual(repo_deltas["ros-navigation/navigation2"], 22)

    def test_commit_false_rolls_back_and_hn_score_jitter_ignored(self) -> None:
        cfg = load_config(EXAMPLE_CONFIG)
        with tempfile.TemporaryDirectory() as tmp:
            store = DiffStore(Path(tmp) / "rb.db")
            b1 = OfflineFixtureFetcher(FIXTURES_DIR).fetch(cfg)
            preview = store.compute_and_record(b1, commit=False)
            self.assertEqual(preview.new_count, 11)
            self.assertEqual(store.count_seen(), 0)

            store.compute_and_record(b1, commit=True)
            self.assertEqual(store.count_seen(), 11)

            # Only HN score/descendants changed -> still unchanged (no spam alerts)
            jitter = OfflineFixtureFetcher(FIXTURES_DIR).fetch(cfg)
            s0 = jitter.hn_stories[0]
            jitter.hn_stories[0] = HNStory(
                story_id=s0.story_id,
                title=s0.title,
                url=s0.url,
                author=s0.author,
                score=s0.score + 50,
                descendants=s0.descendants + 10,
                timestamp=s0.timestamp,
            )
            diff_jitter = store.compute_and_record(jitter)
            self.assertEqual(diff_jitter.updated_count, 0)
            self.assertEqual(diff_jitter.new_count, 0)


class TestSummarizerAndReport(unittest.TestCase):
    def _sample_diff(self):
        cfg = load_config(EXAMPLE_CONFIG)
        with tempfile.TemporaryDirectory() as tmp:
            store = DiffStore(Path(tmp) / "sum.db")
            return store.compute_and_record(OfflineFixtureFetcher(FIXTURES_DIR).fetch(cfg))

    def test_rule_based_fallback_clearly_labeled(self) -> None:
        diff = self._sample_diff()
        summarizer = create_summarizer(LLMConfig(provider="auto"))
        self.assertIsInstance(summarizer, RuleBasedSummarizer)
        res_zh = summarizer.summarize(diff, language="zh")
        self.assertTrue(res_zh.used_fallback)
        self.assertIn("未配置 LLM API Key", res_zh.engine_label)
        self.assertGreaterEqual(len(res_zh.key_highlights), 3)
        self.assertGreaterEqual(len(res_zh.action_items), 1)

        res_en = summarizer.summarize(diff, language="en")
        self.assertIn("no LLM API key", res_en.engine_label)

    def test_openai_compatible_payload_and_response_parsing(self) -> None:
        diff = self._sample_diff()
        captured: dict[str, object] = {}

        def fake_post(url, payload, headers, timeout):
            captured["url"] = url
            captured["payload"] = payload
            captured["headers"] = headers
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "executive_summary": "Mocked concise summary.",
                                    "key_highlights": ["Highlight A"],
                                    "trend_notes": ["Trend B"],
                                    "action_items": ["Action C"],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

        adapter = OpenAICompatibleSummarizer(
            provider_name="openai",
            base_url="https://api.openai.com/v1",
            api_key="sk-test-123",
            model="gpt-4o-mini",
            http_post_json=fake_post,
        )
        res = adapter.summarize(diff, language="zh")
        self.assertFalse(res.used_fallback)
        self.assertEqual(res.executive_summary, "Mocked concise summary.")
        self.assertEqual(captured["url"], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(captured["headers"], {"Authorization": "Bearer sk-test-123"})
        payload = captured["payload"]
        assert isinstance(payload, dict)
        self.assertEqual(payload["model"], "gpt-4o-mini")
        self.assertEqual(len(payload["messages"]), 2)
        self.assertIn("langgraph", payload["messages"][1]["content"])

    def test_ollama_payload_and_http_error_fallback(self) -> None:
        diff = self._sample_diff()
        ollama = OllamaSummarizer(
            base_url="http://127.0.0.1:11434",
            model="qwen2.5:7b",
            http_post_json=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("connection refused")),
        )
        payload = ollama.build_payload(diff, language="zh")
        self.assertEqual(ollama.endpoint_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(payload["format"], "json")
        self.assertFalse(payload["stream"])

        res = ollama.summarize(diff, language="zh")
        self.assertTrue(res.used_fallback)
        self.assertIn("自动降级", res.fallback_reason)

    def test_markdown_report_sections_and_json_export(self) -> None:
        diff = self._sample_diff()
        summary = RuleBasedSummarizer().summarize(diff, language="zh")
        with tempfile.TemporaryDirectory() as tmp:
            art_zh = build_report("开源生态研报", diff, summary, language="zh", output_dir=tmp, export_json=True)
            for heading in ("## 核心更新", "## PR 与 Issue 趋势", "## HN 热点", "## 待跟进建议"):
                self.assertIn(heading, art_zh.markdown)
            self.assertTrue(art_zh.markdown_path and art_zh.markdown_path.is_file())
            self.assertTrue(art_zh.json_path and art_zh.json_path.is_file())
            exported = json.loads(art_zh.json_path.read_text(encoding="utf-8"))
            self.assertEqual(exported["diff"]["new_count"], 11)

            sum_en = RuleBasedSummarizer().summarize(diff, language="en")
            art_en = build_report("Daily Brief", diff, sum_en, language="en")
            for heading in ("## Key Updates", "## PR & Issue Trends", "## Hacker News Highlights", "## Actionable Follow-ups"):
                self.assertIn(heading, art_en.markdown)


class TestMailerAndScheduler(unittest.TestCase):
    def test_eml_dry_run_output_is_valid_rfc5322(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_file = Path(tmp) / "brief.md"
            md_file.write_text("# 测试研报\n\n## 核心更新\n- 条目 1\n", encoding="utf-8")
            eml_file = Path(tmp) / "preview.eml"

            res = deliver_report(
                subject="每日研报 2026-12-18",
                markdown_body=md_file.read_text(encoding="utf-8"),
                mail_config=MailConfig(
                    sender="bot@example.com",
                    recipients=("reader@example.com",),
                    subject_prefix="[Sentinel]",
                ),
                dry_run=True,
                send_real=False,
                eml_path=eml_file,
                attachment_path=md_file,
            )
            self.assertEqual(res.mode, "dry_run")
            self.assertTrue(eml_file.is_file())
            parsed = email.message_from_bytes(eml_file.read_bytes())
            self.assertIn("[Sentinel]", parsed["Subject"])
            self.assertEqual(parsed["From"], "bot@example.com")
            self.assertEqual(parsed["To"], "reader@example.com")
            self.assertTrue(parsed.is_multipart())
            attachments = [p.get_filename() for p in parsed.walk() if p.get_filename()]
            self.assertIn("brief.md", attachments)

    def test_mocked_smtp_ssl_and_starttls_flows(self) -> None:
        events: list[str] = []

        class FakeSMTP:
            def __init__(self, host, port, timeout=None, context=None):
                events.append(f"connect:{host}:{port}:ssl={context is not None}")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                events.append("close")

            def ehlo(self):
                events.append("ehlo")

            def starttls(self, context=None):
                events.append(f"starttls:{context is not None}")

            def login(self, user, pwd):
                events.append(f"login:{user}")

            def send_message(self, msg):
                events.append(f"send:{msg['To']}")

        msg = render_email_message("Hi", "Body", "bot@example.com", ("u@example.com",))
        ssl_cfg = MailConfig(host="smtp.qq.com", port=465, use_ssl=True, username="bot@qq.com", password="pw", sender="bot@qq.com", recipients=("u@example.com",))
        send_smtp_message(ssl_cfg, msg, smtp_ssl_cls=FakeSMTP)
        self.assertEqual(events, ["connect:smtp.qq.com:465:ssl=True", "login:bot@qq.com", "send:u@example.com", "close"])

        events.clear()
        tls_cfg = MailConfig(host="smtp.gmail.com", port=587, use_ssl=False, use_starttls=True, username="bot@gmail.com", password="pw", sender="bot@gmail.com", recipients=("u@example.com",))
        send_smtp_message(tls_cfg, msg, smtp_cls=FakeSMTP)
        self.assertEqual(events, ["connect:smtp.gmail.com:587:ssl=False", "ehlo", "starttls:True", "ehlo", "login:bot@gmail.com", "send:u@example.com", "close"])

    def test_scheduler_delay_and_interval_runner(self) -> None:
        before = datetime(2026, 12, 18, 0, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(next_daily_utc_delay("01:00", now=before), 1800.0)
        after = datetime(2026, 12, 18, 2, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(next_daily_utc_delay("01:00", now=after), 23 * 3600.0)

        sleeps: list[float] = []
        outputs = run_scheduled(
            lambda idx: idx * 10,
            mode="interval",
            interval_seconds=120,
            max_runs=3,
            sleep_fn=sleeps.append,
        )
        self.assertEqual(outputs, [10, 20, 30])
        self.assertEqual(sleeps, [120.0, 120.0])

        once_out = run_scheduled(lambda idx: "ok", mode="once", max_runs=5)
        self.assertEqual(once_out, ["ok"])


class TestCLIEndToEnd(unittest.TestCase):
    def test_cli_demo_run_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            demo_dir = Path(tmp) / "demo"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["demo", "--output-dir", str(demo_dir)])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("new=11 | updated=0 | unchanged_skipped=0", out)
            self.assertIn("new=0 | updated=0 | unchanged_skipped=11", out)
            self.assertIn("new=2 | updated=1 | unchanged_skipped=10", out)
            self.assertTrue((demo_dir / "demo_run1_baseline.md").is_file())
            self.assertTrue((demo_dir / "demo_run2_dedup.json").is_file())
            self.assertTrue((demo_dir / "demo_run3_wave2.eml").is_file())

            hist_buf = io.StringIO()
            with redirect_stdout(hist_buf):
                rc_hist = cli_main(["history", "--db", str(demo_dir / "demo_sentinel.db")])
            self.assertEqual(rc_hist, 0)
            self.assertIn("Total unique tracked items in SQLite: 13", hist_buf.getvalue())

    def test_cli_env_file_overrides_defaults_and_rejects_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            db_path = Path(tmp) / "custom.db"
            out_dir = Path(tmp) / "custom_out"
            env_file.write_text(
                f"SENTINEL_DB_PATH={db_path}\nSENTINEL_OUTPUT_DIR={out_dir}\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SENTINEL_DB_PATH", None)
                os.environ.pop("SENTINEL_OUTPUT_DIR", None)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli_main(["--env-file", str(env_file), "run", "--offline", "--dry-run-mail"])
                self.assertEqual(rc, 0)
                self.assertTrue(db_path.is_file())
                self.assertTrue(list(out_dir.glob("*.eml")))

            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                self.assertEqual(cli_main(["run", "--offline", "--live"]), 2)
                self.assertEqual(cli_main(["run", "--dry-run-mail", "--send-mail"]), 2)


if __name__ == "__main__":
    unittest.main()
