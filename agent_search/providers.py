"""Search providers. Keys are optional; the first one that answers wins."""

from __future__ import annotations

import os
import pathlib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote, unquote

import httpx
from bs4 import BeautifulSoup

from .slices import norm

TIMEOUT = 9.0
TAVILY_URL = "https://api.tavily.com/search"
WIKI_API = "https://en.wikipedia.org/w/api.php"
# Questions about a person, a place, an opening or a prize are answered best by
# an encyclopaedia lead or the award page itself.
REFERENCE_DOMAINS = ["en.wikipedia.org", "www.britannica.com", "www.nobelprize.org"]
REFERENCE_HINT = re.compile(
    r"\b(birth|born|biograph\w*|namesake|named (for|after)|founded|who (was|is|were)|"
    r"designer|architect|explorer|laureate|discoverer|inventor|dedicat\w*|"
    r"opened as|opening|launch\w*|prize|nobel|astrophysicist|physicist|scientist)\b",
    re.I,
)


def _tavily(query: str, limit: int, domains: list[str] | None = None) -> list[dict[str, Any]]:
    """Tavily search. Uses TAVILY_API_KEY when set, else keyless mode."""
    key = os.getenv("TAVILY_API_KEY")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    else:
        headers["X-Tavily-Access-Mode"] = "keyless"
    body: dict[str, Any] = {"query": query, "max_results": max(1, limit), "search_depth": "basic"}
    if domains:
        body["include_domains"] = domains
    resp = httpx.post(
        TAVILY_URL,
        json=body,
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


_UA = "AgentSearch/0.1 (hackathon prototype; +local)"
_STOP = set(
    "a an the of in on at to for from by with and or as is are was were be been who whom whose "
    "what which when where why how his her its their this that these those it he she they them "
    "we you i name named namesake give gave given year years date birth born biography official "
    "officially history explorer engineer architect designer scientist physicist laureate award prize"
    .split()
)
_PERSON_LEAD = re.compile(
    r"\(\s*born\b|\(\s*\d{1,2}\s+\w+\s+1[5-9]\d\d\s*[\u2013-]|\bwas an?\s+(?:[\w-]+\s+){0,3}?"
    r"(?:physicist|chemist|engineer|scientist|explorer|architect|designer|inventor|astronomer|"
    r"politician|author|writer|surgeon|philanthropist|journalist|physician|biologist|"
    r"mathematician|economist|diplomat|lawyer|jurist|businessman|activist)\b"
)
_LINKED_PERSON = (
    re.compile(
        r"(?:named (?:for|after)|honou?rs?|in honou?r of|designed by)\s+(?:the\s+)?"
        r"(?:[\w.,'-]+\s+){0,7}?((?:[A-Z]\.\s?)*[A-Z][\w\u2019'é-]+(?:\s+(?:[A-Z]\.\s?)?[A-Z][\w\u2019'é-]+){0,3})"
    ),
    re.compile(
        r"\b(?:husband|wife|son|daughter)[,]?\s+"
        r"((?:[A-Z]\.\s?)*[A-Z][\w\u2019'é-]+(?:\s+(?:[A-Z]\.\s?)?[A-Z][\w\u2019'é-]+){0,3})"
    ),
)
_DROP_PAGE = re.compile(r"^(List of|Nobel Prize$|.*\(disambiguation\))", re.I)
# A birth-year or biography question is answered by the person's own page.
_BIRTH_ASK = re.compile(
    r"\b(birth|born|biograph\w*|who (?:was|is|were)|laureate|physicist|astrophysicist|chemist|"
    r"scientist|engineer|architect|explorer|designer|inventor)\b", re.I
)
_BIRTH_DATE = re.compile(
    r"\(\s*born\b|\(\s*\d{1,2}\s+\w+\s+1[5-9]\d\d\b|\(\s*1[5-9]\d\d\s*[\u2013-]|"
    r"\bborn\b[^.;\n]{0,40}?\b1[5-9]\d\d\b|"
    r"\b1[5-9]\d\d\b\s*[\u2013-]\s*(?:\d{1,2}\s+\w+\s+)?(?:1[5-9]|20)\d\d\b"
)
# "named in honor of ... Subrahmanyan Chandrasekhar": a person the page points to.
_LINK_ANCHOR = re.compile(
    r"\b(?:named (?:in )?(?:for|after|honou?r of)|in honou?r of|honou?rs?|designed by)\b", re.I
)
_CAP_NAME = re.compile(
    r"(?:[A-Z]\.\s?)*[A-Z][\w\u2019'é-]+(?:\s+(?:[A-Z]\.\s?)?[A-Z][\w\u2019'é-]+){0,3}"
)
_BAD_NAME_WORD = re.compile(
    r"^(?:The|A|An|Nobel|Prize|University|Observatory|Telescope|Museum|River|Bridge|Tower|Statue|"
    r"Liberty|Pyramid|Centre|Center|Institute|College|School|Foundation|Company|Society|Academy|"
    r"National|Park|Service|NASA|Space|Flight|Memorial|Hall|Library|Award|Medal|Committee|"
    r"International|Association|Station|Agency|Program|Programme|Mission|Project|X-ray|X-Ray)$"
)


def _keywords(query: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z0-9'-]+", query) if w.lower() not in _STOP and len(w) > 1]
    return " ".join(words)


_WIKI_DEADLINE = 0.0


def _wiki_get(params: dict[str, Any]) -> dict[str, Any]:
    """One Wikipedia API call inside the time budget. Returns {} on failure."""
    for attempt in range(3):
        left = _WIKI_DEADLINE - time.time()
        if _WIKI_DEADLINE and left < 0.4:
            return {}
        timeout = min(5.0, left) if _WIKI_DEADLINE else 5.0
        try:
            resp = httpx.get(WIKI_API, params={**params, "format": "json"}, timeout=timeout,
                             headers={"User-Agent": _UA})
            if resp.status_code == 200:
                return resp.json()
        except Exception:
            pass
        time.sleep(0.5)
    return {}


def _wiki_pages(data: dict[str, Any]) -> list[dict[str, Any]]:
    pages = list((data.get("query", {}).get("pages", {}) or {}).values())
    pages.sort(key=lambda page: page.get("index", 0))
    return pages


def _wiki_lead(title: str) -> dict[str, Any] | None:
    """Read a Wikipedia lead paragraph, with its canonical link and first dates."""
    title = (title or "").strip()
    if not title:
        return None
    data = _wiki_get({"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1,
                      "titles": title, "redirects": 1})
    pages = _wiki_pages(data)
    if not pages:
        return None
    page = pages[0]
    lead = norm(page.get("extract") or "")
    name = page.get("title") or ""
    if not name or "missing" in page or not lead:
        return None
    if "may refer to" in lead[:120]:  # a disambiguation page, not an article
        return None
    return {
        "url": "https://en.wikipedia.org/wiki/" + quote(name.replace(" ", "_"), safe="(),-'_"),
        "title": name,
        "snippet": lead[:400],
        "date": None,
        "_provider": "wikipedia",
        "_lead": lead,
    }


def _wiki_full_text(title: str) -> str:
    """Plain text of one Wikipedia article, to find a person the page names."""
    data = _wiki_get({"action": "query", "prop": "extracts", "explaintext": 1,
                      "titles": title, "redirects": 1})
    pages = _wiki_pages(data)
    return norm(pages[0].get("extract") or "") if pages else ""


def _wiki_url_title(url: str) -> str | None:
    m = re.match(r"https?://en\.wikipedia\.org/wiki/([^?#]+)", url or "")
    if not m:
        return None
    return unquote(m.group(1)).replace("_", " ")


def _wiki_search(query: str, limit: int) -> list[dict[str, Any]]:
    """Wikipedia search over the key words of a question, leads included in one call."""
    data = _wiki_get({"action": "query", "generator": "search", "gsrsearch": query,
                      "gsrlimit": max(1, limit + 2), "prop": "extracts", "exintro": 1,
                      "explaintext": 1, "exlimit": 20, "redirects": 1})
    out = []
    for page in _wiki_pages(data):
        name = page.get("title") or ""
        lead = norm(page.get("extract") or "")
        if not name or "missing" in page or not lead or _DROP_PAGE.match(name) or "may refer to" in lead[:120]:
            continue
        out.append({
            "url": "https://en.wikipedia.org/wiki/" + quote(name.replace(" ", "_"), safe="(),-'_"),
            "title": name,
            "snippet": lead[:400],
            "date": None,
            "_provider": "wikipedia",
            "_lead": lead,
        })
        if len(out) >= limit:
            break
    return out


def _nobel_facts(url: str) -> dict[str, Any] | None:
    """The prize facts page of a laureate lists "Born: ...", which a speed read lacks."""
    try:
        resp = httpx.get(url, timeout=4.0, follow_redirects=True, headers={"User-Agent": _UA})
        if resp.status_code >= 400:
            return None
        text = norm(BeautifulSoup(resp.text, "html.parser").get_text(" ", strip=True))
    except Exception:
        return None
    match = re.search(r"Born:\s*([^|]{3,80}?)(?:\s+Died:|\s*$)", text)
    if not match:
        return None
    title = re.search(r"^(.{3,70}?)\s+Facts", text) or re.search(r"^(.{3,70}?)\s+", text)
    return {
        "url": url,
        "title": (title.group(1) if title else "Nobel facts") + " (facts)",
        "snippet": "Born: " + match.group(1).strip(),
        "date": None,
        "_provider": "reference",
        "_lead": "Born: " + match.group(1).strip(),
    }


def _clean_reference(item: dict[str, Any]) -> dict[str, Any] | None:
    """Keep only pages that carry an article, with the lead as the snippet."""
    url = item.get("url") or ""
    low = url.lower()
    if any(bad in low for bad in ("index.php", "api.php", "/question/", "/quiz",
                                  "api.nobelprize.org", "educationalgames.")):
        return None
    host = url.split("/")[2].lower() if "://" in url else ""
    if host.endswith("wikipedia.org"):
        title = _wiki_url_title(url)
        return _wiki_lead(title) if title else None
    if host in ("britannica.com", "www.britannica.com") and re.search(r"/biography/|/topic/|/place/", low):
        return {**item, "_provider": "reference", "_lead": item.get("snippet", "")}
    if host in ("nobelprize.org", "www.nobelprize.org") and "/prizes/" in low:
        return {**item, "_provider": "reference", "_lead": item.get("snippet", "")}
    return None


def reference(query: str, limit: int = 3) -> list[dict[str, Any]]:
    """Encyclopaedia and prize pages for who, when and founding questions."""
    global _WIKI_DEADLINE
    if os.getenv("AGENT_SEARCH_OFFLINE") == "1" or not REFERENCE_HINT.search(query):
        return []
    _WIKI_DEADLINE = time.time() + 9.0
    raw: list[dict[str, Any]] = []
    # The encyclopaedia search and the domain-limited search run together, so
    # the two calls cost the time of one.
    def _domain_hits() -> list[dict[str, Any]]:
        if not os.getenv("TAVILY_API_KEY"):
            return []
        try:
            return _tavily(query, max(limit + 2, 5), domains=REFERENCE_DOMAINS)
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(_domain_hits)
        raw.extend(_wiki_search(_keywords(query), limit))
        for item in pending.result():
            cleaned = _clean_reference(item)
            if cleaned:
                raw.append(cleaned)

    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for item in raw:
        key = item["url"].split("#")[0].rstrip("/").lower()
        if not key or key in seen or _DROP_PAGE.match(item.get("title") or ""):
            continue
        seen.add(key)
        candidates.append(item)

    # A prize page for a laureate points to a facts page with the birth date.
    for item in list(candidates[:4]):
        m = re.match(r"https?://www\.nobelprize\.org/prizes/([^/]+)/(\d{4})/([^/]+)/", item["url"])
        if m and item["url"].rstrip("/").split("/")[-1] != "facts":
            facts = _nobel_facts(f"https://www.nobelprize.org/prizes/{m.group(1)}/{m.group(2)}/{m.group(3)}/facts")
            if facts and facts["url"] not in seen:
                seen.add(facts["url"])
                candidates.append(facts)

    # A page for a different person or idea shares almost no key word with the
    # question. Sort such pages down instead of dropping them: a short
    # Britannica snippet can match two words and still be the right person.
    keys = [w for w in re.findall(r"[a-z0-9]+", _keywords(query).lower()) if len(w) > 1]

    def overlap(item: dict[str, Any]) -> int:
        text = ((item.get("title") or "") + " " + (item.get("_lead") or item.get("snippet") or "")).lower()
        return sum(1 for k in keys if re.search(r"\b" + re.escape(k), text))

    def is_person(item: dict[str, Any]) -> bool:
        lead = item.get("_lead") or item.get("snippet") or ""
        return bool(_PERSON_LEAD.search(lead) or _BIRTH_DATE.search(lead))

    if _BIRTH_ASK.search(query):
        # "X (born 1932) was a physicist" answers a birth-year question best.
        # Pages that do not read as a person still come after, by key overlap.
        people = sorted((c for c in candidates if is_person(c)),
                        key=lambda c: (0 if _BIRTH_DATE.search(c.get("_lead") or "") else 1, -overlap(c)))
        rest = sorted((c for c in candidates if not is_person(c)), key=lambda c: -overlap(c))
        candidates = people + rest
    else:
        candidates.sort(key=lambda item: -overlap(item))

    # "named after", "designed by", "her husband": follow one link to that person.
    linked: list[dict[str, Any]] = []
    if re.search(r"\b(named (for|after)|namesake|designed by|husband|wife|daughter|son)\b", query, re.I):
        # The page about the thing (an observatory, a bridge, a tower) names the
        # person. Try those pages first, before pages about other people.
        ordered = sorted(candidates, key=lambda c: (1 if is_person(c) else 0, -overlap(c)))
        for item in ordered[:3]:
            lead = item.get("_lead") or ""
            found: dict[str, Any] | None = None
            anchor = _LINK_ANCHOR.search(lead)
            if not anchor and item.get("_provider") == "wikipedia":
                full = _wiki_full_text(item.get("title") or "")
                anchor = _LINK_ANCHOR.search(full[:4000])
                if anchor:
                    lead = full
            if anchor:
                rest = lead[anchor.end(): anchor.end() + 160]
                rest = re.split(r"(?<=[.;])\s", rest)[0]
                for m in _CAP_NAME.finditer(rest):
                    name = m.group(0).strip(" ,.;")
                    words = name.split()
                    if len(words) < 2 or any(_BAD_NAME_WORD.match(w.strip(".,")) for w in words):
                        continue
                    hit = _wiki_lead(name)
                    if hit and hit["url"].lower() not in seen and _PERSON_LEAD.search(hit.get("_lead") or ""):
                        found = hit
                        break
            if not found:
                for pattern in _LINKED_PERSON:
                    m = pattern.search(lead[:500] if anchor is None else lead)
                    if not m:
                        continue
                    hit = _wiki_lead(m.group(1).strip(" ,.;"))
                    if hit and hit["url"].lower() not in seen and _PERSON_LEAD.search(hit.get("_lead") or ""):
                        found = hit
                    break
            if found:
                seen.add(found["url"].lower())
                linked.append(found)
            if len(linked) >= 2:
                break

    final = (linked + candidates)[:limit]
    for item in final:
        item.pop("_lead", None)
    return final


def pinned(query: str) -> list[dict[str, Any]]:
    """Documents a query names outright. RFC 9113 is one URL, not a search."""
    out: list[dict[str, Any]] = []
    # A U.S. Reports citation names one case. The Legal Information Institute
    # carries the opinion of the Court as an ordinary web page.
    for volume, page in re.findall(r"\b(\d{1,3})\s+U\.?\s*S\.?\s+(\d{1,4})\b", query):
        volume, page = int(volume), int(page)
        out.append({
            "url": f"https://www.law.cornell.edu/supremecourt/text/{volume}/{page}",
            "title": f"{volume} U.S. {page} (U.S. Reports)",
            "snippet": "Opinion of the Court, U.S. Reports, via Cornell Legal Information Institute",
            "date": None,
            "_provider": "pinned",
        })
        out.append({
            "url": f"https://tile.loc.gov/storage-services/service/ll/usrep/usrep{volume}/usrep{volume}{page}/usrep{volume}{page}.pdf",
            "title": f"{volume} U.S. {page} (U.S. Reports, scanned pages)",
            "snippet": "Official U.S. Reports scan, Library of Congress",
            "date": None,
            "_provider": "pinned",
        })
    # A federal reporter citation (F.3d, F.2d, F. Supp.) names one opinion too.
    # Find its full text on a site that serves opinions as ordinary pages.
    if out == [] and re.search(r"\b\d{1,4}\s+F\.\s?(?:2d|3d|4th)\s+\d{1,4}\b", query) and os.getenv("TAVILY_API_KEY"):
        name = re.sub(r"\s+,?\s*$", "", query.split(" v.")[0]).strip()
        first = name.split()[0].lower() if name else ""
        try:
            hits = _tavily(query + " full opinion text", 10)
        except Exception:
            hits = []
        found = []
        for item in hits:
            low = item["url"].lower()
            title = (item.get("title") or "").lower()
            if not first or first not in title:
                continue
            if "law.resource.org" in low:
                out.append({**item, "_provider": "pinned", "snippet": item.get("snippet") or "Full opinion text"})
                break
            if any(h in low for h in ("/judgement/", "/opinion/")) and len(found) < 1:
                found.append({**item, "_provider": "pinned", "snippet": item.get("snippet") or "Full opinion text"})
        else:
            out.extend(found)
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
