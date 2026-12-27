"""The three calls: find, inspect, open."""

from __future__ import annotations

import math
import re
from datetime import date
from typing import Any
from urllib.parse import urlparse

from . import fetch as fetcher
from . import providers, slices as slicer

FRESHNESS_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365, "any": None}

HIGH_TRUST = (
    "docs.", "developer.", "developers.", ".gov", ".edu", ".int",
    "python.org", "mozilla.org", "w3.org", "ietf.org", "rfc-editor.org",
    "nvd.nist.gov", "arxiv.org", "wikipedia.org", "iana.org", "postgresql.org",
    "django", "golang.org", "go.dev", "ruby-lang.org", "sqlite.org", "aclanthology.org",
)
LOW_TRUST = (
    "coupon", "deals", "top10", "best-", "-review", "affiliate", "clickbank",
    "blogspot.", "medium.com/@", "quora.com", "pinterest.",
)
ROLE_HINTS = {
    "security": ("cve", "nvd", "security", "vulnerab", "advisory", "owasp"),
    "sales": ("pricing", "plans", "cost", "price", "buy", "quote"),
    "engineering": ("docs", "api", "reference", "changelog", "sdk", "github"),
    "research": ("paper", "arxiv", "study", "abstract", "journal"),
}


def _domain(url: str) -> str:
    return urlparse(url).netloc.lower()


MAX_SLICE_TOKENS = 900


def _split_long(parsed: dict[str, Any]) -> dict[str, Any]:
    """Cut a long section into numbered parts, so no open returns a whole chapter.

    Tables stay whole: a table split in half loses its header row.
    """
    out: list[dict[str, Any]] = []
    for s in parsed["slices"]:
        text = s.get("text") or ""
        if s.get("kind") == "table" or len(text) <= MAX_SLICE_TOKENS * 4:
            out.append(s)
            continue
        limit = MAX_SLICE_TOKENS * 4
        parts: list[str] = []
        while len(text) > limit:
            cut = text.rfind(" ", limit // 2, limit)
            cut = cut if cut > 0 else limit
            parts.append(text[:cut])
            text = text[cut:].lstrip()
        if text:
            parts.append(text)
        for n, part in enumerate(parts, 1):
            out.append({
                **s,
                "slice_id": f'{s["slice_id"]}-{n}',
                "text": part,
                "rows": None,
                "tokens": max(1, (len(part) + 3) // 4),
                "preview": " ".join(part.split()[:12]),
            })
    parsed["slices"] = out
    return parsed


def _parse_page(page: dict[str, Any]) -> dict[str, Any]:
    """HTML when we have it, markdown when Tavily extract had to read the page."""
    if page.get("format") == "markdown":
        parsed = slicer.parse_markdown(page["html"], page["url"])
        parsed["content_mode"] = "tavily_extract"
        parsed["warnings"].insert(0, "content read by Tavily extract, not the raw page")
        return _split_long(parsed)
    parsed = slicer.parse(page["html"], page["url"])
    parsed["content_mode"] = "html"
    return _split_long(parsed)


def _window_days(freshness: Any) -> int | None:
    """freshness is null, a word like "week", or {max_age_days: 30}."""
    if isinstance(freshness, dict):
        try:
            days = int(freshness.get("max_age_days"))
        except (TypeError, ValueError):
            return None
        return days if days > 0 else None
    if isinstance(freshness, str):
        return FRESHNESS_DAYS.get(freshness.strip().lower())
    return None


def _age_days(published: str | None) -> int | None:
    if not published:
        return None
    try:
        return max(0, (date.today() - date.fromisoformat(published[:10])).days)
    except ValueError:
        return None


def _trust(item: dict[str, Any], role: str, freshness: str) -> tuple[float, list[str]]:
    url = item["url"]
    domain = _domain(url)
    hay = (url + " " + item.get("title", "")).lower()
    score = 0.45
    why: list[str] = []

    if domain.endswith((".gov", ".edu", ".int")) or any(h in domain for h in HIGH_TRUST):
        score += 0.3
        why.append("primary or official source")
    if any(mark in hay for mark in LOW_TRUST):
        score -= 0.35
        why.append("looks like an affiliate or marketing page")

    age = _age_days(item.get("date"))
    window = _window_days(freshness)
    if age is None:
        score -= 0.05
        why.append("no date; freshness unknown")
    elif window is not None and age > window:
        score -= 0.25
        why.append(f"older than the {window} day window ({age} days)")
    elif age <= 30:
        score += 0.1
        why.append(f"dated {item['date']}, recent")
    else:
        why.append(f"dated {item['date']}")

    hints = ROLE_HINTS.get((role or "").lower().strip(), ())
    if hints:
        hit = next((h for h in hints if h in hay), None)
        if hit:
            score += 0.05
            why.append(f"fits the {role} role")
        else:
            why.append(f"no {role} signal")

    return round(max(0.0, min(1.0, score)), 2), why


def _site_links(search_url: str, query: str, cookie: str | None = None) -> list[dict[str, Any]]:
    """Read a site's own search page and return the links it lists, best first."""
    page = fetcher.fetch(search_url, cookie=cookie, use_cache=not cookie)
    if page["error"] or not page["html"]:
        return []
    from urllib.parse import urljoin

    from bs4 import BeautifulSoup

    soup = BeautifulSoup(page["html"], "html.parser")
    base_host = _domain(search_url)
    words = _words(query)
    seen: dict[str, dict[str, Any]] = {}
    for a in soup.find_all("a", href=True):
        url = urljoin(page["url"], a["href"]).split("#")[0]
        if not url.startswith(("http://", "https://")) or _domain(url) != base_host:
            continue
        if url.rstrip("/") == search_url.rstrip("/"):
            continue
        text = (a.get_text(" ", strip=True) + " " + (a.get("title") or "")).strip()
        if not text or len(text) < 3:
            continue
        hay = text.lower()
        score = sum(1 for w in words if w in hay)
        if url in seen:
            seen[url]["_score"] = max(seen[url]["_score"], score)
            continue
        seen[url] = {
            "url": url,
            "title": text[:200],
            "snippet": "",
            "date": None,
            "_score": score,
            "_provider": "site",
        }
    found = sorted(seen.values(), key=lambda r: -r["_score"])
    for item in found:
        item.pop("_score", None)
    return found


def find(query: str, role: str | None = "research", freshness: Any = "any",
         limit: int = 5, local_root: str | None = "fixtures",
         source: dict[str, Any] | None = None,
         account: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Ranked links, each with a date, a trust score and why it fits."""
    cookie = fetcher.cookie_for(account)
    results: list[dict[str, Any]] = []
    search_url = (source or {}).get("search_url") if isinstance(source, dict) else None
    if search_url:
        results = _site_links(search_url, query, cookie)
    if not results:
        results = providers.search(query, limit=limit * 3, local_root=local_root)
    # A named RFC or PEP has one home. Put it first, ahead of blogs about it.
    pinned = providers.pinned(query) if not search_url else []
    if pinned:
        seen = {item["url"].split("#")[0] for item in pinned}
        results = pinned + [r for r in results if r["url"].split("#")[0] not in seen]
    ranked = []
    total = max(1, len(results))
    for index, item in enumerate(results):
        trust, why = _trust(item, role, freshness)
        # Provider order carries the relevance. Trust and role only nudge it,
        # so a rule can demote a spam page but cannot invent a better match.
        relevance = (total - index) / total
        blend = relevance + 0.6 * (trust - 0.5)
        ranked.append({
            "url": item["url"],
            "title": item.get("title") or item["url"],
            "snippet": item.get("snippet", ""),
            "date": item.get("date"),
            "trust": trust,
            "source": item.get("_provider", "unknown"),
            "why": "; ".join(why) or "matched the query",
            "_score": blend,
            "_index": index,
        })
    ranked.sort(key=lambda r: (-r["_score"], r["_index"]))
    for item in ranked:
        item.pop("_index", None)
        item.pop("_score", None)
    return ranked[:limit]


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9$]+", text.lower()) if len(w) > 2}


def _score_slices(query: str, page_slices: list[dict[str, Any]]) -> dict[str, float]:
    """Score each slice for the query. Rare words count more, long slices less."""
    words = _words(query)
    if not words:
        return {}
    hays = {s["slice_id"]: (s["text"] + " " + " ".join(s["path"])).lower() for s in page_slices}
    headings = {s["slice_id"]: " ".join(s["path"]).lower() for s in page_slices}
    sizes = {s["slice_id"]: max(1, int(s.get("tokens") or 1)) for s in page_slices}
    total = max(1, len(page_slices))
    # Small pages are sections of prose. Big pages are filings, manuals and
    # tables, where size, tables and figures help pick the right slice.
    small = sum(sizes.values()) < 2000
    scores: dict[str, float] = {}
    for sid, hay in hays.items():
        body = hay[:40000]
        weight = 0.0
        for word in words:
            count = body.count(word)
            if not count:
                continue
            df = sum(1 for h in hays.values() if word in h) or 1
            weight += min(count, 4) * math.log(1 + total / df)
        # A word in the heading says more than the same word in a long note.
        head_hits = sum(1 for word in words if word in headings[sid])
        if small:
            scores[sid] = weight
            continue
        density = weight / (1.0 + math.log(1 + sizes[sid] / 120.0))
        # Tables of figures answer "how much" questions; prose answers the rest.
        words_in_text = body.split()
        numeric = sum(1 for w in words_in_text if any(c.isdigit() for c in w))
        numeric_share = numeric / max(1, len(words_in_text))
        table = next((s for s in page_slices if s["slice_id"] == sid), {})
        table_bonus = 1.0 if table.get("kind") == "table" and len(table.get("rows") or []) >= 5 else 0.0
        scores[sid] = density + 2.5 * head_hits + table_bonus + 2.0 * min(1.0, numeric_share * 2)
    return scores


def _small_enough(page_slices: list[dict[str, Any]]) -> dict[str, float]:
    """A fit that is huge is not a slice an agent can use."""
    if sum(s["tokens"] for s in page_slices) < 2000:
        return {s["slice_id"]: 1.0 for s in page_slices}
    return {s["slice_id"]: (0.2 if s["tokens"] < 40 else 1.0 if s["tokens"] <= 2500
                            else 0.4 if s["tokens"] <= 6000 else 0.0)
            for s in page_slices}


def inspect(url: str, query: str = "", max_slices: int = 150,
            account: dict[str, Any] | None = None) -> dict[str, Any]:
    """Outline plus warnings. No page text beyond a short preview of each slice."""
    cookie = fetcher.cookie_for(account)
    page = fetcher.fetch(url, cookie=cookie, use_cache=not cookie)
    if page["error"] or not page["html"]:
        return {"url": url, "error": page["error"] or "empty page", "warnings": [], "outline": []}

    parsed = _parse_page(page)
    scores = _score_slices(query, parsed["slices"])
    usable = _small_enough(parsed["slices"])
    ranked = sorted(
        parsed["slices"],
        key=lambda s: (scores.get(s["slice_id"], 0.0) * usable[s["slice_id"]]
                       + (0.5 if s["kind"] == "table" and usable[s["slice_id"]] > 0.5 else 0.0)),
        reverse=True,
    )
    fits = {s["slice_id"] for s in ranked[:3]
            if scores.get(s["slice_id"], 0.0) > 0 and usable[s["slice_id"]] > 0}

    # Document order, cut to max_slices, but never hide a slice we recommend.
    keep = {s["slice_id"] for s in parsed["slices"][:max_slices]} | fits
    by_id = {s["slice_id"]: s for s in parsed["slices"]}
    # The best matches come first, then the rest in document order. A caller that
    # only has time to open one slice gets the one we would pick.
    ordered = [by_id[sid] for sid in [s["slice_id"] for s in ranked] if sid in fits]
    ordered += [s for s in parsed["slices"] if s["slice_id"] in keep and s["slice_id"] not in fits]
    outline = []
    for s in ordered:
        outline.append({
            "slice_id": s["slice_id"],
            "path": " > ".join(s["path"]) or "(no heading)",
            "kind": s["kind"],
            "tokens": s["tokens"],
            "fits": s["slice_id"] in fits,
            "preview": s["preview"],
        })

    return {
        "url": parsed["url"],
        "title": parsed["title"],
        "date": parsed["date"],
        "full_tokens": parsed["full_tokens"],
        "content_mode": parsed["content_mode"],
        "warnings": parsed["warnings"],
        "best_slices": [s["slice_id"] for s in ranked if s["slice_id"] in fits],
        "outline": outline,
    }


def open_slice(url: str, slice_id: str,
               account: dict[str, Any] | None = None) -> dict[str, Any]:
    """One section, table or chart. Never the whole page."""
    cookie = fetcher.cookie_for(account)
    page = fetcher.fetch(url, cookie=cookie, use_cache=not cookie)
    if page["error"] or not page["html"]:
        return {"url": url, "error": page["error"] or "empty page"}

    parsed = _parse_page(page)
    chosen = next((s for s in parsed["slices"] if s["slice_id"] == slice_id), None)
    if chosen is None:
        return {
            "url": url,
            "error": f"no slice {slice_id}",
            "slice_ids": [s["slice_id"] for s in parsed["slices"]],
        }

    out = {
        "url": parsed["url"],
        "title": parsed["title"],
        "date": parsed["date"],
        "slice_id": chosen["slice_id"],
        "kind": chosen["kind"],
        "path": chosen["path"],
        "tokens": chosen["tokens"],
        "full_tokens": parsed["full_tokens"],
        "content_mode": parsed["content_mode"],
        "text": chosen["text"],
        "content": chosen["text"],
        "warnings": parsed["warnings"],
    }
    if chosen.get("rows"):
        out["rows"] = chosen["rows"]
    return out
