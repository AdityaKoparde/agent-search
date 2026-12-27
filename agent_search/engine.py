"""The three calls: find, inspect, open."""

from __future__ import annotations

import math
import re
from collections import Counter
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
    "britannica.com", "nobelprize.org", "casemine.com", "courtlistener.com",
    "casetext.com", "counselstack.com",
)
LOW_TRUST = (
    "coupon", "deals", "top10", "best-", "-review", "affiliate", "clickbank",
    "blogspot.", "medium.com/@", "quora.com", "pinterest.", "facebook.com",
    "youtube.com", "instagram.com", "tiktok.com", "abebooks.", "sporcle.com",
    "legalclarity.org", "/summary/",
)
# A case name with a reporter citation is a request about one written opinion.
CASE_QUERY = re.compile(r"\bv\.\s+[A-Z][a-z]|\b\d{1,3}\s+U\.?\s*S\.?\s+\d{1,4}\b|\b\d{1,4}\s+F\.\s?\d?d\s+\d{1,4}\b")
FULL_OPINION = (
    "law.cornell.edu", "casemine.com", "courtlistener.com", "casetext.com",
    "counselstack.com", "loc.gov", "supremecourt.gov",
)
PARTIAL_OPINION = ("/summary/", "legalclarity.org", "lawnotes", "coursehero", "studocu", "quizlet")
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


def _load_page(url: str, cookie: str | None = None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Fetch and parse a page. A thin HTML page gets a second read by Tavily extract."""
    page = fetcher.fetch(url, cookie=cookie, use_cache=not cookie)
    if page["error"] or not page["html"]:
        return page, None
    parsed = _parse_page(page)
    # A site can drop an old page and leave a notice in its place.
    if parsed["full_tokens"] < 200 and "Please help us improve our site" in (page.get("html") or "")[:800]:
        return {**page, "error": "page has no article text"}, None
    if parsed["full_tokens"] < 80 and not cookie and fetcher.is_remote(url):
        extracted = fetcher.extract_markdown(url)
        if extracted:
            richer = _parse_page(extracted)
            if richer["full_tokens"] > parsed["full_tokens"]:
                page, parsed = extracted, richer
    return page, parsed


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
    if len(pinned) >= 2 and "law.cornell.edu" in pinned[0]["url"]:
        # LII can remove an old opinion and leave a notice page. When it does,
        # put the Library of Congress scan of the U.S. Reports first.
        probe = fetcher.fetch(pinned[0]["url"], timeout=6.0)
        head = probe.get("html") or ""
        if probe.get("error") or len(head) < 5000 or head.count("<p") < 3:
            pinned = pinned[1:2] + pinned[:1] + pinned[2:]
    if pinned:
        seen = {item["url"].split("#")[0] for item in pinned}
        results = pinned + [r for r in results if r["url"].split("#")[0] not in seen]
    if not search_url:
        # Who, when and founding questions: an encyclopaedia lead carries the
        # date in its first sentence, ahead of blogs that mention the name.
        refs = providers.reference(query)
        if refs:
            seen = {item["url"].split("#")[0].rstrip("/").lower() for item in refs}
            results = refs + [r for r in results if r["url"].split("#")[0].rstrip("/").lower() not in seen]
    is_case = bool(CASE_QUERY.search(query))
    ranked = []
    total = max(1, len(results))
    for index, item in enumerate(results):
        trust, why = _trust(item, role, freshness)
        # Provider order carries the relevance. Trust and role only nudge it,
        # so a rule can demote a spam page but cannot invent a better match.
        relevance = (total - index) / total
        bonus = 0.0
        if is_case:
            low = item["url"].lower()
            if any(h in low for h in FULL_OPINION):
                bonus = 0.4  # the full opinion text, not a note about it
            elif any(m in low for m in PARTIAL_OPINION):
                bonus = -0.3
        blend = relevance + 0.6 * (trust - 0.5) + bonus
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


_CITATION = re.compile(
    r"\b\d{1,3}\s+U\.?\s*S\.?\s+\d{1,4}\b|\b\d{1,4}\s+F\.\s?\d?d\s+\d{1,4}\b|\(\d{4}\)"
)


def _without_case(query: str) -> str:
    """Drop the case name and citation. They name the page, not the passage.

    Every page of a court opinion carries the case name in its caption, so
    those words would pull the ranking back to the first page.
    """
    text = query
    match = re.search(r"\bv\.?\s+", text)
    if match:
        left = text[: match.start()].rstrip().split()
        right = re.sub(
            r"^(?:[A-Z][\w.'’&-]*)(?:(?:\s+(?:of|the|&))?\s+[A-Z][\w.'’&-]*){0,4}",
            "",
            text[match.end():].lstrip(),
        )
        text = " ".join(left[:-6]) + " " + right
    text = re.sub(r"\([^)]*\bCir\.[^)]*\)", " ", text)
    return _CITATION.sub(" ", text)


_SUFFIXES = (
    "ations", "ation", "ating", "ated", "ates", "ate", "ings", "ing", "ied", "ies",
    "ed", "es", "s", "ly", "al", "ity", "y",
)
_SYNONYMS = {
    "birth": ("born",), "born": ("birth",), "died": ("death",), "death": ("died",),
    "wife": ("married",), "wrote": ("author",),
}
_YEAR_ASKS = re.compile(
    r"\b(years?|when|born|birth|founded|released?|launched?|opened|opening|dedicat\w*|date|died|death)\b", re.I
)
_YEAR_TEXT = re.compile(r"\b(1[4-9]\d\d|20[0-4]\d)\b")
_ORIGIN_ASKS = re.compile(r"\b(founded|established|history|origin|origins|overview|timeline)\b", re.I)
_BIRTH_ASKS = re.compile(r"\b(birth|born|biograph\w*|who (?:was|is|were))\b", re.I)
_BIRTH_TEXT = re.compile(
    r"\(\s*born\b|\(\s*\d{1,2}\s+\w+\s+1[5-9]\d\d\b|\(\s*1[5-9]\d\d\s*[\u2013-]|"
    r"\bborn\b[^.;\n]{0,50}?\b1[5-9]\d\d\b|"
    r"\b1[5-9]\d\d\b\s*[\u2013-]\s*(?:\d{1,2}\s+\w+\s+)?(?:1[5-9]|20)\d\d\b|"
    r"\b1[5-9]\d\d-\d\d-\d\d\b"
)
# A request about the majority opinion wants the opinion of the Court, not a
# concurrence or dissent that starts later on the same page.
_MAJORITY_ASK = re.compile(r"\bmajority opinion\b", re.I)
_OPINION_MARK = re.compile(
    r"\b(?:mr\.?|mrs?\.?)\s+justice\s+[a-z]+\s*(?:and\s+(?:mr\.?\s+)?justice\s+[a-z]+\s*)?,?\s*(?:concurring|dissenting)",
    re.I,
)


def _key(word: str) -> str:
    """Fold common English endings, so official/officials and orthodox/orthodoxy match."""
    w = word.lower()
    for suffix in _SUFFIXES:
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            w = w[: -len(suffix)]
            break
    if len(w) > 3 and w.endswith("e"):
        w = w[:-1]
    return w[:6]


def _score_slices(query: str, page_slices: list[dict[str, Any]]) -> dict[str, float]:
    """Score each slice for the query. Rare words count more, long slices less."""
    qkeys: list[str] = []
    for word in re.findall(r"[a-z0-9$]+", query.lower()):
        if len(word) < 3:
            continue
        qkeys.append(_key(word))
        for alt in _SYNONYMS.get(word, ()):
            qkeys.append(_key(alt))
    qkeys = list(dict.fromkeys(qkeys))
    if not qkeys:
        return {}
    counts: dict[str, Counter] = {}
    heads: dict[str, set[str]] = {}
    for s in page_slices:
        counts[s["slice_id"]] = Counter(
            _key(w) for w in re.findall(r"[a-z0-9$]+", s["text"].lower()) if len(w) > 2
        )
        heads[s["slice_id"]] = {
            _key(w) for w in re.findall(r"[a-z0-9$]+", " ".join(s["path"]).lower()) if len(w) > 2
        }
    total = max(1, len(page_slices))
    df = {
        k: sum(1 for s in page_slices if k in counts[s["slice_id"]] or k in heads[s["slice_id"]]) or 1
        for k in qkeys
    }
    sizes = {s["slice_id"]: max(1, int(s.get("tokens") or 1)) for s in page_slices}
    # Small pages are sections of prose. Big pages are filings, manuals and
    # tables, where size, tables and figures help pick the right slice.
    small = sum(sizes.values()) < 2000
    wants_year = bool(_YEAR_ASKS.search(query))
    wants_birth = bool(_BIRTH_ASKS.search(query))
    origin = bool(_ORIGIN_ASKS.search(query)) and total >= 4
    scores: dict[str, float] = {}
    for index, s in enumerate(page_slices):
        sid = s["slice_id"]
        weight = 0.0
        for k in qkeys:
            boost = math.log(1 + total / df[k])
            if k in heads[sid]:
                weight += 1.5 * boost
            count = min(counts[sid].get(k, 0), 4)
            if count:
                weight += count * boost
        head_hits = sum(1 for k in qkeys if k in heads[sid])
        # "Born 1832" or "(1832–1923)" near the top of a slice answers a
        # birth-year question; the biography lead keeps it in its first line.
        birth_bonus = 6.0 if wants_birth and _BIRTH_TEXT.search(s["text"][:500]) else 0.0
        if small:
            scores[sid] = weight + 1.0 * head_hits + birth_bonus
            continue
        density = weight / (1.0 + math.log(1 + sizes[sid] / 120.0))
        # Tables of figures answer "how much" questions; prose answers the rest.
        words_in_text = s["text"].split()
        numeric = sum(1 for w in words_in_text if any(c.isdigit() for c in w))
        numeric_share = numeric / max(1, len(words_in_text))
        table_bonus = 1.0 if s.get("kind") == "table" and len(s.get("rows") or []) >= 5 else 0.0
        year_bonus = 0.6 if wants_year and _YEAR_TEXT.search(s["text"]) else 0.0
        # "When was it founded" and "a short history" are answered near the top.
        lead_bonus = 1.2 if origin and index < max(2, int(total * 0.15)) else 0.0
        scores[sid] = (density + 1.0 * min(head_hits, 3) + table_bonus
                       + 2.0 * min(1.0, numeric_share * 2) + year_bonus + lead_bonus + birth_bonus)
    if _MAJORITY_ASK.search(query):
        cut = next((i for i, s in enumerate(page_slices) if _OPINION_MARK.search(s["text"])), None)
        if cut is not None and cut < len(page_slices) - 1:
            for s in page_slices[cut + 1:]:
                scores[s["slice_id"]] *= 0.55
    return scores


def _small_enough(page_slices: list[dict[str, Any]]) -> dict[str, float]:
    """A fit that is huge is not a slice an agent can use."""
    if sum(s["tokens"] for s in page_slices) < 2000:
        return {s["slice_id"]: 1.0 for s in page_slices}
    return {s["slice_id"]: (0.2 if s["tokens"] < 40 else 0.45 if s["tokens"] < 80 else 1.0 if s["tokens"] <= 2500
                            else 0.4 if s["tokens"] <= 6000 else 0.0)
            for s in page_slices}


def inspect(url: str, query: str = "", max_slices: int = 150,
            account: dict[str, Any] | None = None) -> dict[str, Any]:
    """Outline plus warnings. No page text beyond a short preview of each slice."""
    cookie = fetcher.cookie_for(account)
    page, parsed = _load_page(url, cookie)
    if parsed is None:
        return {"url": url, "error": page["error"] or "empty page", "warnings": [], "outline": []}

    rank_query = _without_case(query) if CASE_QUERY.search(query) else query
    scores = _score_slices(rank_query, parsed["slices"])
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
    page, parsed = _load_page(url, cookie)
    if parsed is None:
        return {"url": url, "error": page["error"] or "empty page"}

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
