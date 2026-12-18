"""Command-line interface for GitHub Sentinel Agent."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Sequence

from .config import AppConfig, load_config, load_dotenv
from .diff_store import DiffStore
from .fetchers import OfflineFixtureFetcher, fetch_live
from .mailer import MailConfig, deliver_report
from .report import build_report
from .scheduler import run_scheduled
from .summarizer import LLMConfig, create_summarizer


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _default_config_path() -> Path:
    env_cfg = os.getenv("SENTINEL_CONFIG", "").strip()
    if env_cfg:
        return Path(env_cfg)
    return _repo_root() / "config" / "subscriptions.example.json"


def _default_fixtures_dir() -> Path:
    return _repo_root() / "fixtures"


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def execute_single_run(
    *,
    config: AppConfig,
    db_path: Path,
    output_dir: Path,
    offline: bool,
    fixtures_dir: Path,
    language: str | None,
    export_json: bool | None,
    dry_run_mail: bool,
    send_mail: bool,
    skip_unchanged_mail: bool = True,
    file_stem: str | None = None,
) -> dict[str, object]:
    """Run one complete fetch -> SQLite diff -> summarize -> report -> optional mail cycle."""
    if offline:
        bundle = OfflineFixtureFetcher(fixtures_dir).fetch(config)
    else:
        bundle = fetch_live(config, github_token=os.getenv("GITHUB_TOKEN"))

    store = DiffStore(db_path)
    diff = store.compute_and_record(bundle, commit=True)

    lang = (language or config.report.language or "zh").lower()
    summarizer = create_summarizer(LLMConfig.from_env())
    summary = summarizer.summarize(diff, language=lang)

    do_json = config.report.export_json if export_json is None else export_json
    artifact = build_report(
        title=config.report.title,
        diff=diff,
        summary=summary,
        language=lang,
        warnings=bundle.warnings,
        output_dir=output_dir,
        export_json=do_json,
        file_stem=file_stem,
    )

    mail_cfg = MailConfig.from_env()
    mail_status = "disabled"
    eml_path: Path | None = None

    if send_mail and not dry_run_mail:
        if skip_unchanged_mail and not diff.has_changes:
            mail_status = "skipped (0 changes)"
        else:
            result = deliver_report(
                subject=f"{artifact.title} ({diff.started_at[:10]})",
                markdown_body=artifact.markdown,
                mail_config=mail_cfg,
                dry_run=False,
                send_real=True,
                attachment_path=artifact.markdown_path,
            )
            mail_status = result.status_text
    elif dry_run_mail:
        eml_name = f"{artifact.markdown_path.stem}.eml" if artifact.markdown_path else f"run_{diff.run_id:03d}.eml"
        result = deliver_report(
            subject=f"{artifact.title} ({diff.started_at[:10]})",
            markdown_body=artifact.markdown,
            mail_config=mail_cfg,
            dry_run=True,
            send_real=False,
            eml_path=output_dir / eml_name,
            attachment_path=artifact.markdown_path,
        )
        mail_status = result.status_text
        eml_path = result.eml_path

    store.finalize_run(
        run_id=diff.run_id,
        summary_engine=summary.engine_id,
        report_path=str(artifact.markdown_path or ""),
        mail_status=mail_status,
    )

    return {
        "run_id": diff.run_id,
        "source_mode": diff.source_mode,
        "new_count": diff.new_count,
        "updated_count": diff.updated_count,
        "unchanged_count": diff.unchanged_count,
        "total_seen_items": diff.total_seen_items,
        "summary_engine": summary.engine_label,
        "markdown_path": str(artifact.markdown_path) if artifact.markdown_path else "",
        "json_path": str(artifact.json_path) if artifact.json_path else "",
        "eml_path": str(eml_path) if eml_path else "",
        "mail_status": mail_status,
        "warnings": bundle.warnings,
    }


def _cmd_demo(args: argparse.Namespace) -> int:
    config_path = Path(args.config) if args.config else _default_config_path()
    config = load_config(config_path)
    demo_dir = Path(args.output_dir)
    demo_dir.mkdir(parents=True, exist_ok=True)
    db_path = demo_dir / "demo_sentinel.db"
    if db_path.exists():
        db_path.unlink()

    wave1_dir = _default_fixtures_dir()
    wave2_dir = wave1_dir / "updates_wave2"
    lang = args.lang or os.getenv("SENTINEL_LANG", "").strip() or None

    print("=== GitHub Sentinel Agent — Offline Incremental Demo ===")
    print(f"Output dir: {demo_dir.resolve()}")
    print("")

    steps = [
        ("Run 1 (baseline snapshot)", wave1_dir, "demo_run1_baseline"),
        ("Run 2 (identical replay — expect 0 duplicates)", wave1_dir, "demo_run2_dedup"),
        ("Run 3 (wave2 updates — expect 1 updated PR + 1 new release + 1 new HN)", wave2_dir, "demo_run3_wave2"),
    ]
    for label, fx_dir, stem in steps:
        res = execute_single_run(
            config=config,
            db_path=db_path,
            output_dir=demo_dir,
            offline=True,
            fixtures_dir=fx_dir,
            language=lang,
            export_json=True,
            dry_run_mail=True,
            send_mail=False,
            file_stem=stem,
        )
        print(f"[{label}]")
        print(
            f"  run=#{res['run_id']} | new={res['new_count']} | updated={res['updated_count']} "
            f"| unchanged_skipped={res['unchanged_count']} | total_seen={res['total_seen_items']}"
        )
        print(f"  summarizer: {res['summary_engine']}")
        print(f"  report: {res['markdown_path']}")
        print(f"  eml:    {res['eml_path']}")
        print("")

    sample_md = demo_dir / "demo_run3_wave2.md"
    if sample_md.is_file():
        print("--- Sample Brief Preview (demo_run3_wave2.md, first 28 lines) ---")
        preview_lines = sample_md.read_text(encoding="utf-8").splitlines()[:28]
        print("\n".join(preview_lines))
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    if args.offline and args.live:
        print("Error: choose either --offline or --live, not both.", file=sys.stderr)
        return 2
    if args.send_mail and args.dry_run_mail:
        print("Error: choose either --dry-run-mail or --send-mail, not both.", file=sys.stderr)
        return 2

    config_path = Path(args.config) if args.config else _default_config_path()
    config = load_config(config_path)
    offline = True if args.offline else not args.live
    db_path = Path(args.db or os.getenv("SENTINEL_DB_PATH", "data/sentinel_state.db"))
    output_dir = Path(args.output_dir or os.getenv("SENTINEL_OUTPUT_DIR", "output"))
    fixtures_dir = Path(args.fixtures_dir)
    lang = args.lang or os.getenv("SENTINEL_LANG", "").strip() or None

    sched_mode = args.schedule or config.schedule.mode or "once"
    interval_s = args.interval if args.interval is not None else config.schedule.interval_seconds
    daily_utc = args.daily_utc or config.schedule.daily_utc

    def _job(idx: int) -> dict[str, object]:
        res = execute_single_run(
            config=config,
            db_path=db_path,
            output_dir=output_dir,
            offline=offline,
            fixtures_dir=fixtures_dir,
            language=lang,
            export_json=not args.no_json,
            dry_run_mail=args.dry_run_mail,
            send_mail=args.send_mail,
        )
        print(
            f"[tick #{idx} / run #{res['run_id']}] mode={res['source_mode']} "
            f"new={res['new_count']} updated={res['updated_count']} unchanged={res['unchanged_count']} "
            f"total_seen={res['total_seen_items']}"
        )
        print(f"  summarizer: {res['summary_engine']}")
        print(f"  report:     {res['markdown_path']}")
        if res["json_path"]:
            print(f"  json:       {res['json_path']}")
        print(f"  mail:       {res['mail_status']}")
        for warn in res["warnings"]:  # type: ignore[union-attr]
            print(f"  warning:    {warn}")
        return res

    run_scheduled(
        _job,
        mode=sched_mode,
        interval_seconds=interval_s,
        daily_utc=daily_utc,
        max_runs=args.max_runs,
        on_tick=print,
    )
    return 0


def _cmd_history(args: argparse.Namespace) -> int:
    db_path = Path(args.db or os.getenv("SENTINEL_DB_PATH", "data/sentinel_state.db"))
    if not db_path.is_file():
        print(f"No history database found at: {db_path}")
        return 0
    store = DiffStore(db_path)
    runs = store.list_runs(limit=args.limit)
    if not runs:
        print("No runs recorded yet.")
        return 0

    print(
        f"{'RUN':>4}  {'STARTED_AT':<20}  {'MODE':<7}  {'NEW':>3}  {'UPD':>3}  {'SKIP':>4}  {'ENGINE':<24}  REPORT"
    )
    print("-" * 108)
    for row in runs:
        print(
            f"{row['run_id']:>4}  {row['started_at']:<20}  {row['source_mode']:<7}  "
            f"{row['new_count']:>3}  {row['updated_count']:>3}  {row['unchanged_count']:>4}  "
            f"{row['summary_engine'][:24]:<24}  {row['report_path']}"
        )
    print(f"\nTotal unique tracked items in SQLite: {store.count_seen()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="github-sentinel",
        description="Pure-Python automated open-source intelligence brief bot.",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="Optional .env file to load before running (default: .env).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run deterministic 3-step offline incremental demo.")
    p_demo.add_argument("--config", default=None, help="Subscriptions JSON config path.")
    p_demo.add_argument("--output-dir", default="output/demo", help="Directory for demo DB, briefs, and .eml files.")
    p_demo.add_argument("--lang", choices=("zh", "en"), default=None, help="Override report language.")
    p_demo.set_defaults(func=_cmd_demo)

    p_run = sub.add_parser("run", help="Run fetch -> diff -> summarize -> report pipeline.")
    p_run.add_argument("--config", default=None, help="Subscriptions JSON config path.")
    p_run.add_argument("--db", default=None, help="SQLite state DB path.")
    p_run.add_argument("--output-dir", default=None, help="Output directory.")
    p_run.add_argument("--fixtures-dir", default=str(_default_fixtures_dir()), help="Fixtures dir for --offline mode.")
    p_run.add_argument("--offline", action="store_true", help="Replay local fixtures (default when --live is not set).")
    p_run.add_argument("--live", action="store_true", help="Fetch live data from GitHub REST API and HN Firebase API.")
    p_run.add_argument("--lang", choices=("zh", "en"), default=None, help="Report language (zh or en).")
    p_run.add_argument("--no-json", action="store_true", help="Disable JSON report export.")
    p_run.add_argument("--dry-run-mail", action="store_true", help="Write RFC-5322 .eml preview file instead of sending SMTP.")
    p_run.add_argument("--send-mail", action="store_true", help="Send real email via configured TLS SMTP credentials.")
    p_run.add_argument("--schedule", choices=("once", "interval", "daily_utc"), default=None, help="Execution schedule mode.")
    p_run.add_argument("--interval", type=int, default=None, help="Interval in seconds for --schedule interval.")
    p_run.add_argument("--daily-utc", default=None, help="Daily HH:MM UTC time for --schedule daily_utc.")
    p_run.add_argument("--max-runs", type=int, default=None, help="Optional max iterations for scheduled mode.")
    p_run.set_defaults(func=_cmd_run)

    p_hist = sub.add_parser("history", help="Inspect SQLite run history.")
    p_hist.add_argument("--db", default=None, help="SQLite state DB path.")
    p_hist.add_argument("--limit", type=int, default=20, help="Number of recent runs to show.")
    p_hist.set_defaults(func=_cmd_history)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)
    load_dotenv(args.env_file, override=False)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
