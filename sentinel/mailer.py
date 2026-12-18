"""TLS SMTP sender and safe RFC-5322 .eml preview dry-run writer."""

from __future__ import annotations

import html
import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any, Callable

from .config import parse_bool


@dataclass(frozen=True)
class MailConfig:
    host: str = ""
    port: int = 465
    use_ssl: bool = True
    use_starttls: bool = False
    username: str = ""
    password: str = ""
    sender: str = ""
    recipients: tuple[str, ...] = ()
    subject_prefix: str = "[GitHub Sentinel]"

    @classmethod
    def from_env(cls) -> "MailConfig":
        raw_to = os.getenv("SMTP_TO", "")
        recipients = tuple(addr.strip() for addr in raw_to.split(",") if addr.strip())
        username = os.getenv("SMTP_USERNAME", "").strip()
        sender = os.getenv("SMTP_FROM", "").strip() or username
        return cls(
            host=os.getenv("SMTP_HOST", "").strip(),
            port=int(os.getenv("SMTP_PORT", "465")),
            use_ssl=parse_bool(os.getenv("SMTP_USE_SSL"), default=True),
            use_starttls=parse_bool(os.getenv("SMTP_USE_STARTTLS"), default=False),
            username=username,
            password=os.getenv("SMTP_PASSWORD", ""),
            sender=sender,
            recipients=recipients,
            subject_prefix=os.getenv("SMTP_SUBJECT_PREFIX", "[GitHub Sentinel]").strip(),
        )

    def is_ready_for_smtp(self) -> bool:
        return bool(self.host and self.sender and self.recipients and self.port > 0)


@dataclass(frozen=True)
class MailResult:
    mode: str  # "dry_run" | "sent" | "skipped"
    status_text: str
    eml_path: Path | None = None


def _markdown_to_simple_html(markdown_text: str) -> str:
    escaped = html.escape(markdown_text)
    return (
        "<!doctype html><html><head><meta charset='utf-8'></head>"
        "<body style='font-family: -apple-system, BlinkMacSystemFont, \"Microsoft YaHei\", sans-serif; "
        "line-height: 1.6; color: #1f2937; max-width: 820px; margin: 0 auto; padding: 16px;'>"
        f"<pre style='white-space: pre-wrap; font-family: inherit; background: #f8fafc; "
        f"border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px;'>{escaped}</pre>"
        "</body></html>"
    )


def render_email_message(
    subject: str,
    markdown_body: str,
    sender: str,
    recipients: tuple[str, ...] | list[str],
    attachment_path: Path | None = None,
) -> EmailMessage:
    """Build a standards-compliant RFC-5322 multipart EmailMessage."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="github-sentinel.local")
    msg["X-Mailer"] = "github-sentinel-agent/0.1"

    msg.set_content(markdown_body, subtype="plain", charset="utf-8")
    msg.add_alternative(_markdown_to_simple_html(markdown_body), subtype="html", charset="utf-8")

    if attachment_path is not None and attachment_path.is_file():
        data = attachment_path.read_bytes()
        msg.add_attachment(
            data,
            maintype="text",
            subtype="markdown",
            filename=attachment_path.name,
        )
    return msg


def write_eml_preview(message: EmailMessage, eml_path: Path | str) -> Path:
    """Persist an RFC-5322 .eml preview file locally without touching the network."""
    target = Path(eml_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(message.as_bytes())
    return target


SmtpFactory = Callable[..., Any]


def send_smtp_message(
    config: MailConfig,
    message: EmailMessage,
    smtp_ssl_cls: SmtpFactory = smtplib.SMTP_SSL,
    smtp_cls: SmtpFactory = smtplib.SMTP,
    timeout: float = 20.0,
) -> None:
    """Send an EmailMessage over verified TLS (SMTP_SSL or STARTTLS)."""
    if not config.is_ready_for_smtp():
        raise ValueError(
            "Incomplete SMTP config: require SMTP_HOST, SMTP_PORT, SMTP_FROM (or SMTP_USERNAME), and SMTP_TO."
        )
    context = ssl.create_default_context()
    if config.use_ssl:
        with smtp_ssl_cls(config.host, config.port, timeout=timeout, context=context) as server:
            if config.username:
                server.login(config.username, config.password)
            server.send_message(message)
    else:
        with smtp_cls(config.host, config.port, timeout=timeout) as server:
            server.ehlo()
            if config.use_starttls:
                server.starttls(context=context)
                server.ehlo()
            if config.username:
                server.login(config.username, config.password)
            server.send_message(message)


def deliver_report(
    subject: str,
    markdown_body: str,
    mail_config: MailConfig,
    *,
    dry_run: bool = True,
    send_real: bool = False,
    eml_path: Path | str | None = None,
    attachment_path: Path | None = None,
) -> MailResult:
    """Safety-first mail delivery: never sends real email unless send_real=True and dry_run=False."""
    full_subject = f"{mail_config.subject_prefix} {subject}".strip()
    sender = mail_config.sender or "sentinel-dryrun@example.local"
    recipients = mail_config.recipients or ("preview@example.local",)
    message = render_email_message(
        subject=full_subject,
        markdown_body=markdown_body,
        sender=sender,
        recipients=recipients,
        attachment_path=attachment_path,
    )

    if dry_run or not send_real:
        if eml_path is None:
            return MailResult(mode="skipped", status_text="dry-run skipped (no eml path)")
        saved = write_eml_preview(message, eml_path)
        return MailResult(mode="dry_run", status_text=f"dry-run eml: {saved}", eml_path=saved)

    send_smtp_message(mail_config, message)
    return MailResult(
        mode="sent",
        status_text=f"sent to {', '.join(mail_config.recipients)} via {mail_config.host}:{mail_config.port}",
    )
