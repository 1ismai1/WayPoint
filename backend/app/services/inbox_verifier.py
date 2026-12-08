"""Read job-site verification emails (link or code) from the user's Gmail.

Uses IMAP with a Gmail *app password* saved in the OS keyring under the
credential scope "inbox" (Profile > Keyring Credentials). Read-only: it never
deletes, moves or sends mail, and never logs message bodies or secrets.
"""

from __future__ import annotations

import asyncio
import email
import email.header
import email.utils
import imaplib
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import Message
from html import unescape
from urllib.parse import urlparse

from app.services.credential_store import CredentialStore

logger = logging.getLogger(__name__)

INBOX_SCOPE = "inbox"
IMAP_HOST = "imap.gmail.com"
_FOLDERS = ("INBOX",)

# Hosts that send verification mail on behalf of an employer's career site.
_ATS_MAIL_DOMAINS = (
    "ultipro.com", "ultipro.ca", "ukg.com", "ukg.net", "myworkday.com",
    "myworkdayjobs.com", "workday.com", "icims.com", "greenhouse.io",
    "lever.co", "ashbyhq.com", "smartrecruiters.com", "successfactors.com",
    "successfactors.eu", "sapsf.com", "taleo.net", "oraclecloud.com",
    "jobvite.com", "bamboohr.com", "dayforcehcm.com", "ceridian.com",
    "adp.com", "paylocity.com", "eightfold.ai", "phenompeople.com",
)
_VERIFY_WORDS = re.compile(r"(verif|confirm|activat|validat|registration|one[- ]time|passcode|security code)", re.I)
_LINK_WORDS = re.compile(r"(verif|confirm|activat|validat|registr)", re.I)
_CODE_RE = re.compile(r"\b(?:code|passcode|pin|otp)\b[^0-9]{0,40}?\b([0-9]{4,8})\b", re.I)
_HREF_RE = re.compile(r"""href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)
_URL_RE = re.compile(r"https?://[^\s<>\"')]+")


@dataclass
class VerificationHit:
    link: str | None = None
    code: str | None = None


def base_domain(host: str) -> str:
    """Last two labels, or three for short second levels like co.uk / com.au."""
    parts = [p for p in (host or "").lower().split(".") if p]
    if len(parts) >= 3 and len(parts[-2]) <= 3 and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _trusted_host(host: str, tenant_host: str, _sender_domain: str = "") -> bool:
    host = (host or "").lower()
    allowed = {base_domain(tenant_host), *_ATS_MAIL_DOMAINS}
    return any(d and (host == d or host.endswith("." + d)) for d in allowed)


def _body_parts(msg: Message) -> tuple[str, str]:
    text, html = "", ""
    for part in msg.walk() if msg.is_multipart() else [msg]:
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            decoded = payload.decode(part.get_content_charset() or "utf-8", "replace")
        except (LookupError, AttributeError):
            continue
        if ctype == "text/plain":
            text += decoded
        else:
            html += decoded
    return text, html


def extract_verification(
    msg: Message, tenant_host: str, company: str | None = None
) -> VerificationHit | None:
    """Pull a verification link or code out of one email, if it is one."""
    subject = str(email.header.make_header(email.header.decode_header(msg.get("Subject", ""))))
    sender = email.utils.parseaddr(msg.get("From", ""))[1].lower()
    sender_domain = sender.split("@")[-1] if "@" in sender else ""
    text, html = _body_parts(msg)
    plain = text or re.sub(r"<[^>]+>", " ", unescape(html))
    blob = f"{subject}\n{plain}"

    sender_trusted = _trusted_host(sender_domain, tenant_host)
    related = (
        sender_trusted
        or base_domain(tenant_host) in blob.lower()
        or bool(company and company.lower() in blob.lower())
    )
    if not related or not _VERIFY_WORDS.search(blob):
        return None

    candidates: list[tuple[str, str]] = [
        (unescape(href), re.sub(r"<[^>]+>", " ", anchor)) for href, anchor in _HREF_RE.findall(html)
    ]
    candidates += [(u, "") for u in _URL_RE.findall(text)]
    for href, anchor in candidates:
        parsed = urlparse(href)
        if parsed.scheme != "https":
            continue
        if not (_LINK_WORDS.search(href) or _LINK_WORDS.search(anchor)):
            continue
        # Only trust links pointing to the tenant host or known ATS mail/portal domains
        # when the sender itself is trusted or the target host is the employer tenant.
        link_host = (parsed.hostname or "").lower()
        tenant_base = base_domain(tenant_host)
        if sender_trusted and _trusted_host(link_host, tenant_host):
            return VerificationHit(link=href)
        if tenant_base and (link_host == tenant_base or link_host.endswith("." + tenant_base)):
            return VerificationHit(link=href)

    if not sender_trusted:
        return None
    code = _CODE_RE.search(plain)
    if code:
        return VerificationHit(code=code.group(1))
    return None


class InboxVerifier:
    def __init__(self, credential_store: CredentialStore, host: str = IMAP_HOST) -> None:
        self.credential_store = credential_store
        self.host = host

    def _login(self) -> tuple[str, str] | None:
        # Exact scope only: never fall back to a job-site catch-all login.
        getter = getattr(self.credential_store, "get_exact_credentials", None)
        if getter is not None:
            return getter(INBOX_SCOPE)
        return self.credential_store._read_keyring_scope(INBOX_SCOPE)

    def is_configured(self) -> bool:
        return self._login() is not None

    def _fetch_recent(self, since: datetime) -> list[Message]:
        login = self._login()
        if login is None:
            return []
        user, app_password = login
        messages: list[Message] = []
        with imaplib.IMAP4_SSL(self.host, 993, timeout=20) as imap:
            imap.login(user, app_password)
            day = (since - timedelta(days=1)).strftime("%d-%b-%Y")
            for folder in _FOLDERS:
                try:
                    status, _ = imap.select(folder, readonly=True)
                    if status != "OK":
                        continue
                    status, data = imap.search(None, f"(SINCE {day})")
                except imaplib.IMAP4.error:
                    continue
                if status != "OK" or not data or not data[0]:
                    continue
                for num in reversed(data[0].split()[-15:]):
                    status, parts = imap.fetch(num, "(BODY.PEEK[])")  # PEEK: stays unread
                    if status != "OK" or not parts or not isinstance(parts[0], tuple):
                        continue
                    msg = email.message_from_bytes(parts[0][1])
                    try:
                        sent = email.utils.parsedate_to_datetime(msg.get("Date", ""))
                    except (TypeError, ValueError):
                        continue
                    if sent.tzinfo is None:
                        sent = sent.replace(tzinfo=timezone.utc)
                    if sent >= since - timedelta(seconds=60):
                        messages.append(msg)
        return messages

    async def wait_for_verification(
        self,
        since: datetime,
        tenant_host: str,
        company: str | None = None,
        timeout_s: float = 150,
        poll_s: float = 6,
    ) -> VerificationHit | None:
        """Poll the inbox until a matching verification email arrives."""
        if not self.is_configured():
            return None
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                msgs = await asyncio.to_thread(self._fetch_recent, since)
            except (imaplib.IMAP4.error, OSError) as exc:
                # e.g. wrong app password / IMAP off: give up, the human verifies.
                logger.warning("Inbox check failed: %s", type(exc).__name__)
                return None
            for msg in msgs:
                hit = extract_verification(msg, tenant_host, company)
                if hit is not None:
                    return hit
            await asyncio.sleep(poll_s)
        return None

    def test_login(self) -> bool:
        login = self._login()
        if login is None:
            return False
        try:
            with imaplib.IMAP4_SSL(self.host, 993, timeout=20) as imap:
                imap.login(*login)
            return True
        except (imaplib.IMAP4.error, OSError):
            return False
