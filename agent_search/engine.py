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
    "python.org", "mozilla.org", "w3.org", "ietf.org", "nvd.nist.gov",
    "arxiv.org", "wikipedia.org", "github.com",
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


def _parse_page(page: dict[str, Any]) -> dict[str, Any]:
    """HTML when we have it, markdown when Tavily extract had to read the page."""
    if page.get("format") == "markdown":
        parsed = slicer.parse_markdown(page["html"], page["url"])
        parsed["content_mode"] = "tavily_extract"
        parsed["warnings"].insert(0, "content read by Tavily extract, not the raw page")
        return parsed
    parsed = slicer.parse(page["html"], page["url"])
    parsed["content_mode"] = "html"
    return parsed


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
    window = FRESHNESS_DAYS.get(freshness, None)
    if age is None:
        score -= 0.05
        why.append("no date; freshness unknown")
    elif window is not None and age > window:
        score -= 0.25
        why.append(f"older than the {freshness} window ({age} days)")
    elif age <= 30:
        score += 0.1
        why.append(f"dated {item['date']}, recent")
    else:
        why.append(f"dated {item['date']}")

    hints = ROLE_HINTS.get(role.lower().strip(), ())
    if hints:
        hit = next((h for h in hints if h in hay), None)
        if hit:
            score += 0.05
            why.append(f"fits the {role} role")
        else:
            why.append(f"no {role} signal")

    return round(max(0.0, min(1.0, score)), 2), why


def find(query: str, role: str = "research", freshness: str = "any",
         limit: int = 5, local_root: str | None = "fixtures") -> list[dict[str, Any]]:
    """Ranked links, each with a date, a trust score and why it fits."""
    results = providers.search(query, limit=limit * 3, local_root=local_root)
    ranked = []
    total = max(1, len(results))
    for index, item in enumerate(results):
        trust, why = _trust(item, role, freshness)
        # Provider order carries the relevance. Trust and role only nudge it,
        # so a rule can demote a spam page but cannot invent a better match.
        relevance = (total - index) / total
        blend = relevance + 0.3 * (trust - 0.5)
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
    """Score each slice for the query. Rare words and repeats count for more."""
    words = _words(query)
    if not words:
        return {}
    hays = {s["slice_id"]: (s["text"] + " " + " ".join(s["path"])).lower() for s in page_slices}
    total = max(1, len(page_slices))
    scores: dict[str, float] = {}
    for sid, hay in hays.items():
        score = 0.0
        for word in words:
            count = hay.count(word)
            if not count:
                continue
            df = sum(1 for h in hays.values() if word in h) or 1
            score += (1 + min(count, 3)) * math.log(1 + total / df)
        scores[sid] = score
    return scores


def inspect(url: str, query: str = "", max_slices: int = 40) -> dict[str, Any]:
    """Outline plus warnings. No page text beyond a short preview of each slice."""
    page = fetcher.fetch(url)
    if page["error"] or not page["html"]:
        return {"url": url, "error": page["error"] or "empty page", "warnings": [], "outline": []}

    parsed = _parse_page(page)
    scores = _score_slices(query, parsed["slices"])
    ranked = sorted(
        parsed["slices"],
        key=lambda s: (scores.get(s["slice_id"], 0.0), s["kind"] == "table"),
        reverse=True,
    )
    fits = {s["slice_id"] for s in ranked[:3] if scores.get(s["slice_id"], 0.0) > 0}

    # Document order, cut to max_slices, but never hide a slice we recommend.
    keep = {s["slice_id"] for s in parsed["slices"][:max_slices]} | fits
    outline = []
    for s in parsed["slices"]:
        if s["slice_id"] not in keep:
            continue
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


def open_slice(url: str, slice_id: str) -> dict[str, Any]:
    """One section, table or chart. Never the whole page."""
    page = fetcher.fetch(url)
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
        "warnings": parsed["warnings"],
    }
    if chosen.get("rows"):
        out["rows"] = chosen["rows"]
    return out
