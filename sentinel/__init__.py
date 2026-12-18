"""GitHub Sentinel Agent — pure-Python open-source intelligence brief bot."""

from .config import AppConfig, RepoTarget, load_config, load_dotenv
from .diff_store import DiffStore
from .fetchers import FetchBundle, GitHubFetcher, HackerNewsFetcher, OfflineFixtureFetcher
from .mailer import MailConfig, MailResult, deliver_report, render_email_message, write_eml_preview
from .report import ReportArtifact, build_report
from .scheduler import next_daily_utc_delay, run_scheduled
from .summarizer import BaseSummarizer, LLMConfig, SummaryResult, create_summarizer

__version__ = "0.1.0"

__all__ = [
    "AppConfig",
    "BaseSummarizer",
    "DiffStore",
    "FetchBundle",
    "GitHubFetcher",
    "HackerNewsFetcher",
    "LLMConfig",
    "MailConfig",
    "MailResult",
    "OfflineFixtureFetcher",
    "RepoTarget",
    "ReportArtifact",
    "SummaryResult",
    "__version__",
    "build_report",
    "create_summarizer",
    "deliver_report",
    "load_config",
    "load_dotenv",
    "next_daily_utc_delay",
    "render_email_message",
    "run_scheduled",
    "write_eml_preview",
]
