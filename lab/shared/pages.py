"""The full text of a fetched page, kept with the run so code can check a number against the whole page and not only
against the excerpt the search tool returned."""
import hashlib
import html
import ipaddress
import logging
import os
import re
import socket
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)
SEC_UA = os.environ.get("SEC_USER_AGENT", "")
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
MAX_BYTES = 8_000_000
MAX_CHARS = 400_000


def public(url):
    """True for an http(s) URL whose host resolves only to public addresses."""
    try:
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return False
        for info in socket.getaddrinfo(u.hostname, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except (OSError, ValueError):
        return False


def text_of(raw):
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    t = re.sub(r"(?s)<[^>]+>", "\n", t)
    return re.sub(r"[ \t]+", " ", html.unescape(t))[:MAX_CHARS]


def full_text(url):
    """The text of the page at url, or '' when it cannot be fetched. Redirects are followed only to public hosts."""
    try:
        for _ in range(5):
            if not public(url):
                logger.warning("page %s: host is not public, not fetched", url[:120])
                return ""
            ua = SEC_UA if "sec.gov" in (urlparse(url).hostname or "") and SEC_UA else BROWSER_UA
            with httpx.stream("GET", url, headers={"User-Agent": ua}, timeout=25, follow_redirects=False) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    url = str(r.url.join(r.headers["location"]))
                    continue
                if r.status_code != 200:
                    logger.info("page %s: status %s", url[:120], r.status_code)
                    return ""
                raw = b""
                for chunk in r.iter_bytes():
                    raw += chunk
                    if len(raw) > MAX_BYTES:
                        break
                return text_of(raw.decode(r.encoding or "utf-8", "ignore"))
    except Exception as exc:
        logger.info("page %s: not fetched (%s)", url[:120], type(exc).__name__)
    return ""


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()
