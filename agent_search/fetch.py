"""Fetch a URL or a local file. Keep a small on-disk cache."""

from __future__ import annotations

import hashlib
import os
import pathlib
from typing import Any

import httpx

CACHE_DIR = pathlib.Path(os.getenv("AGENT_SEARCH_CACHE", ".cache"))
USER_AGENT = "AgentSearch/0.1 (hackathon prototype; +local)"
EXTRACT_URL = "https://api.tavily.com/extract"


def _extract_markdown(url: str) -> dict[str, Any] | None:
    """Ask Tavily to read the page. Keeps headings and tables as markdown."""
    key = os.getenv("TAVILY_API_KEY")
    if not key:
        return None
    try:
        resp = httpx.post(
            EXTRACT_URL,
            json={"urls": [url], "format": "markdown"},
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            timeout=20.0,
        )
        if resp.status_code >= 400:
            return None
        results = resp.json().get("results") or []
    except Exception:
        return None
    if not results:
        return None
    markdown = results[0].get("raw_content") or ""
    if len(markdown.strip()) < 200:
        return None
    return {
        "status": 200,
        "url": results[0].get("url") or url,
        "html": markdown,
        "format": "markdown",
        "error": None,
    }


_LOGIN_CACHE: dict[tuple, str] = {}


def cookie_for(account: dict[str, Any] | None) -> str | None:
    """Cookie for a site account. Logs in once if only a password was given."""
    if not account:
        return None
    cookie = (account.get("cookie") or "").strip()
    if cookie:
        return cookie
    login_url = (account.get("login_url") or "").strip()
    username = (account.get("username") or "").strip()
    password = account.get("password") or ""
    if not (login_url and username and password):
        return None
    key = (login_url, username)
    if key in _LOGIN_CACHE:
        return _LOGIN_CACHE[key] or None
    jar = ""
    try:
        with httpx.Client(follow_redirects=True, timeout=15.0,
                          headers={"User-Agent": USER_AGENT}) as client:
            client.post(login_url, data={"username": username, "email": username,
                                         "password": password})
            jar = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
    except Exception:
        jar = ""
    _LOGIN_CACHE[key] = jar
    return jar or None


def _short(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def _read_local(url: str) -> dict[str, Any] | None:
    raw = url[7:] if url.startswith("file://") else url
    path = pathlib.Path(raw)
    if not path.exists():
        return None
    return {
        "status": 200,
        "url": url,
        "html": path.read_text(encoding="utf-8", errors="replace"),
        "format": "html",
        "error": None,
    }


def _is_local(url: str) -> bool:
    if url.startswith("file://"):
        return True
    if url.startswith(("http://", "https://")):
        return False
    return pathlib.Path(url).exists()


def fetch(url: str, timeout: float = 12.0, use_cache: bool = True,
          cookie: str | None = None) -> dict[str, Any]:
    """Return {status, url, html, error}. Never raises for a plain HTTP error.

    A cookie from a site account is sent when given. Pages that need a login are
    never cached, so a logged-in copy cannot leak to another caller.
    """
    if _is_local(url):
        local = _read_local(url)
        if local:
            return local
        return {"status": 404, "url": url, "html": "", "error": "local file not found"}

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"{_short(url)}.html"
    if use_cache and not cookie and cache_file.exists():
        cached = cache_file.read_text(encoding="utf-8", errors="replace")
        return {
            "status": 200,
            "url": url,
            "html": cached,
            "format": "markdown" if cache_file.suffix == ".md" else "html",
            "error": None,
        }

    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,*/*"}
    if cookie:
        headers["Cookie"] = cookie
    try:
        resp = httpx.get(
            url,
            timeout=timeout,
            follow_redirects=True,
            headers=headers,
        )
    except Exception as exc:  # network, DNS, TLS
        extracted = _extract_markdown(url)
        if extracted:
            return extracted
        return {"status": 0, "url": url, "html": "", "format": "html",
                "error": f"{type(exc).__name__}: {exc}"}

    content_type = resp.headers.get("content-type", "").lower()
    readable = "html" in content_type or "xml" in content_type or "text" in content_type
    html = resp.text if resp.status_code < 400 and readable else ""
    if not html or len(html) < 500:
        # A PDF, a blocked page or an empty JavaScript shell. Try Tavily extract.
        extracted = _extract_markdown(url)
        if extracted:
            cache_file.with_suffix(".md").write_text(extracted["html"], encoding="utf-8")
            return extracted
    if use_cache and html and not cookie:
        cache_file.write_text(html, encoding="utf-8")
    return {
        "status": resp.status_code,
        "url": str(resp.url),
        "html": html,
        "format": "html",
        "error": None if resp.status_code < 400 else f"HTTP {resp.status_code}",
    }
