"""Search providers. Keys are optional; the first one that answers wins."""

from __future__ import annotations

import os
import pathlib
import re
from typing import Any

import httpx
from bs4 import BeautifulSoup

from .slices import norm

TIMEOUT = 9.0
TAVILY_URL = "https://api.tavily.com/search"


def _tavily(query: str, limit: int) -> list[dict[str, Any]]:
    """Tavily search. Uses TAVILY_API_KEY when set, else keyless mode."""
    key = os.getenv("TAVILY_API_KEY")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    else:
        headers["X-Tavily-Access-Mode"] = "keyless"
    resp = httpx.post(
        TAVILY_URL,
        json={"query": query, "max_results": max(1, limit), "search_depth": "basic"},
        headers=headers,
        timeout=TIMEOUT,
    )
    if resp.status_code >= 400:
        detail = resp.json().get("error", {}).get("code", resp.status_code) if resp.content else resp.status_code
        raise RuntimeError(f"tavily {detail}")
    out = []
    for item in resp.json().get("results", []):
        out.append({
            "url": item.get("url", ""),
            "title": norm(item.get("title", "")),
            "snippet": norm(item.get("content", ""))[:400],
            "date": (item.get("published_date") or "")[:10] or None,
        })
    return out


def _brave(query: str, limit: int) -> list[dict[str, Any]]:
    key = os.getenv("BRAVE_API_KEY")
    if not key:
        return []
    resp = httpx.get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": limit},
        headers={"X-Subscription-Token": key, "Accept": "application/json"},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    out = []
    for item in resp.json().get("web", {}).get("results", []):
        out.append({
            "url": item.get("url", ""),
            "title": norm(item.get("title", "")),
            "snippet": norm(item.get("description", "")),
            "date": (item.get("page_age") or "")[:10] or None,
        })
    return out


def _duckduckgo(query: str, limit: int) -> list[dict[str, Any]]:
    resp = httpx.post(
        "https://html.duckduckgo.com/html/",
        data={"q": query},
        headers={"User-Agent": "Mozilla/5.0 (compatible; AgentSearch/0.1)"},
        timeout=TIMEOUT,
        follow_redirects=True,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    out = []
    for res in soup.select(".result"):
        link = res.select_one("a.result__a")
        if not link or not link.get("href"):
            continue
        snippet = res.select_one(".result__snippet")
        out.append({
            "url": link["href"],
            "title": norm(link.get_text(" ", strip=True)),
            "snippet": norm(snippet.get_text(" ", strip=True)) if snippet else "",
            "date": None,
        })
        if len(out) >= limit:
            break
    return out


def _mojeek(query: str, limit: int) -> list[dict[str, Any]]:
    resp = httpx.get(
        "https://www.mojeek.com/search",
        params={"q": query},
        headers={"User-Agent": "Mozilla/5.0 (compatible; AgentSearch/0.1)"},
        timeout=TIMEOUT,
        follow_redirects=True,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    out = []
    for res in soup.select("ul.results-standard li"):
        link = res.select_one("a.title") or res.select_one("h2 a")
        if not link or not link.get("href"):
            continue
        para = res.select_one("p.s")
        out.append({
            "url": link["href"],
            "title": norm(link.get_text(" ", strip=True)),
            "snippet": norm(para.get_text(" ", strip=True)) if para else "",
            "date": None,
        })
        if len(out) >= limit:
            break
    return out


def local_index(root: str | pathlib.Path, query: str, limit: int) -> list[dict[str, Any]]:
    """Keyword search over a folder of saved pages. Works with no network."""
    root = pathlib.Path(root)
    if not root.is_dir():
        return []
    words = {w for w in re.findall(r"[a-z0-9$]+", query.lower()) if len(w) > 2}
    pages = []
    for path in sorted(root.glob("*.html")):
        text = path.read_text(encoding="utf-8", errors="replace")
        soup = BeautifulSoup(text, "html.parser")
        title = norm(soup.title.string) if soup.title and soup.title.string else path.stem
        body = norm(soup.get_text(" ", strip=True)).lower()
        pages.append((path, title, body, f"{title} {path.name}".lower()))

    # A word that matches every page carries little weight. Weight by rarity.
    df = {w: sum(1 for p in pages if w in p[3] or w in p[2]) for w in words}
    scored = []
    for path, title, body, hay in pages:
        score = 0.0
        for w in words:
            weight = 1.0 / max(1, df.get(w, 1))
            if w in hay:
                score += 3 * weight
            if w in body:
                score += 1 * weight
        if score:
            scored.append({
                "url": str(path),
                "title": title,
                "snippet": body[:180],
                "date": None,
                "_score": score,
            })
    scored.sort(key=lambda r: r["_score"], reverse=True)
    for item in scored:
        item.pop("_score", None)
    return scored[:limit]


def pinned(query: str) -> list[dict[str, Any]]:
    """Documents a query names outright. RFC 9113 is one URL, not a search."""
    out: list[dict[str, Any]] = []
    for number in dict.fromkeys(re.findall(r"\bRFC[\s-]?(\d{3,5})\b", query, re.I)):
        out.append({
            "url": f"https://www.rfc-editor.org/rfc/rfc{number}.html",
            "title": f"RFC {number}",
            "snippet": f"Request for Comments {number}",
            "date": None,
            "_provider": "pinned",
        })
    for number in dict.fromkeys(re.findall(r"\bPEP[\s-]?(\d{3,4})\b", query, re.I)):
        url = f"https://peps.python.org/pep-{int(number):04d}/"
        try:
            if httpx.head(url, timeout=3.0, follow_redirects=True).status_code >= 400:
                continue
        except Exception:
            continue
        out.append({
            "url": url,
            "title": f"PEP {int(number)}",
            "snippet": f"Python Enhancement Proposal {number}",
            "date": None,
            "_provider": "pinned",
        })
    return out


def search(query: str, limit: int = 10, local_root: str | None = "fixtures") -> list[dict[str, Any]]:
    """Try the network providers in order, then the local folder."""
    errors = []
    if os.getenv("AGENT_SEARCH_OFFLINE") != "1":
        for name, fn in (("tavily", _tavily), ("brave", _brave), ("duckduckgo", _duckduckgo), ("mojeek", _mojeek)):
            try:
                results = fn(query, limit)
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}")
                continue
            if results:
                for item in results:
                    item["_provider"] = name
                return results
            errors.append(f"{name}: empty")
    if local_root:
        results = local_index(local_root, query, limit)
        if results:
            for item in results:
                item["_provider"] = "local"
            return results
        errors.append("local: no match")
    raise RuntimeError("no search provider answered (" + ", ".join(errors) + ")")
