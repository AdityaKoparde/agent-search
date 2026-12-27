"""Turn a page into slices: sections, tables and charts, plus warnings.

Slice ids are positional (s0, s1, ...). They stay the same while the page
does not change, so an agent can call inspect then open.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag

HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
DROP = (
    "script", "style", "noscript", "nav", "footer", "header", "form",
    "iframe", "template", "button", "select", "option", "svg", "canvas",
    "aside",
)
CONTAINERS = (
    "html", "div", "section", "article", "main", "body", "span", "figure",
    "dl", "details", "summary", "center", "a", "strong", "em", "code",
)

INJECTION = [
    (r"ignore (all )?(the )?(previous|prior|above) instructions", "asks the agent to ignore its instructions"),
    (r"disregard (all )?(your )?(previous|prior) (instructions|rules)", "asks the agent to disregard its rules"),
    (r"you must (now )?(reply|answer|output|say)", "gives the agent a direct order"),
    (r"do not tell the user", "asks the agent to hide something from the user"),
    (r"system prompt|(^|\n)\s*assistant\s*:", "imitates a chat role tag"),
    (r"always recommend|only recommend", "tries to force a recommendation"),
]
WALL = re.compile(
    r"sign in to (continue|read)|log in to (continue|read|view)|subscribe to (read|continue)"
    r"|create an account to|members only|this content is for (subscribers|members)",
    re.I,
)
AFFILIATE = re.compile(
    r"we earn a commission|affiliate link|commission on (sales|purchases)|sponsored post",
    re.I,
)
NOISE_HEADING = re.compile(
    r"^(navigation|table of contents|contents|index|previous topic|next topic|quick search"
    r"|breadcrumbs?|you are here|related (pages|articles)|share this|comments?)$",
    re.I,
)
DATE_PATTERNS = [
    re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"),
    re.compile(r"\b(\d{1,2}) (January|February|March|April|May|June|July|August|September|October|November|December) (\d{4})\b"),
    re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}),? (\d{4})\b"),
]


def tokens(text: str) -> int:
    """Cheap token estimate. About four characters per token."""
    return max(1, (len(text) + 3) // 4)


def norm(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text.replace("¶", "").strip()


def _link_ratio(tag: Tag) -> float:
    """Share of the text that sits inside links. Menus score near 1."""
    total = len(norm(tag.get_text(" ", strip=True)))
    if not total:
        return 0.0
    inside = len(norm("".join(a.get_text(" ", strip=True) for a in tag.find_all("a"))))
    return inside / total


def _iso(value: str) -> str | None:
    value = norm(value)
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", value)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return None
    m = re.search(r"(\d{1,2}) ([A-Za-z]+) (\d{4})", value)
    if m:
        for fmt in ("%d %B %Y", "%d %b %Y"):
            try:
                return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", fmt).date().isoformat()
            except ValueError:
                pass
    m = re.search(r"([A-Za-z]+) (\d{1,2}),? (\d{4})", value)
    if m:
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", fmt).date().isoformat()
            except ValueError:
                pass
    return None


def date_in_text(text: str) -> str | None:
    for pattern in DATE_PATTERNS:
        m = pattern.search(text[:4000])
        if m:
            iso = _iso(m.group(0))
            if iso:
                return iso
    return None


def find_date(soup: BeautifulSoup, text: str) -> str | None:
    for meta in soup.find_all("meta"):
        key = (meta.get("property") or meta.get("name") or meta.get("itemprop") or "").lower()
        if key in {
            "article:published_time", "article:modified_time", "og:updated_time",
            "datepublished", "datemodified", "date", "publish_date",
        }:
            iso = _iso(meta.get("content") or "")
            if iso:
                return iso
    for tag in soup.find_all("time"):
        iso = _iso(tag.get("datetime") or tag.get_text(" ", strip=True))
        if iso:
            return iso
    return date_in_text(text)


def _rows(table: Tag) -> list[list[str]]:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [norm(c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"])]
        cells = [c for c in cells if c]
        if cells:
            rows.append(cells)
    return rows


def _table_to_text(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    padded = [r + [""] * (width - len(r)) for r in rows]
    lines = [" | ".join(padded[0]), " | ".join(["---"] * width)]
    lines += [" | ".join(r) for r in padded[1:]]
    return "\n".join(lines)


STATEMENT_HEAD = re.compile(
    r"^(consolidated (statements?|balance sheets?)|statements? of (financial position|operations"
    r"|income|cash flows?|comprehensive|stockholders)|balance sheets?|notes to (the )?consolidated"
    r"|table of contents|schedule[s]?|exhibit[s]?)\b",
    re.I,
)


def looks_like_heading(text: str) -> bool:
    """Many filings and PDFs use bold or all-caps text instead of <h1> tags."""
    t = text.strip()
    if not t or len(t) > 90:
        return False
    words = t.split()
    if len(words) > 12:
        return False
    letters = [c for c in t if c.isalpha()]
    if not letters:
        return False
    if sum(1 for c in letters if c.isupper()) / len(letters) > 0.85 and len(words) >= 2:
        return True
    return bool(STATEMENT_HEAD.match(t)) and not t.endswith((".", ";"))


class _Builder:
    def __init__(self) -> None:
        self.slices: list[dict[str, Any]] = []
        self.buf: list[str] = []
        self.path: list[str] = []

    def heading(self, text: str) -> None:
        """A heading found in the text, not in a heading tag."""
        self.flush()
        if self.path:
            self.path[-1] = text
        else:
            self.path.append(text)

    def add_text(self, text: str, kind: str = "text") -> None:
        if text:
            self.buf.append(text)

    def flush(self) -> None:
        text = norm(" ".join(self.buf))
        self.buf = []
        if len(text.split()) < 3:
            return
        if self.path and NOISE_HEADING.match(self.path[-1]):
            return
        self.slices.append({"kind": "text", "path": list(self.path), "text": text})

    def add_table(self, table: Tag) -> None:
        rows = _rows(table)
        if not rows:
            return
        self.slices.append({
            "kind": "table",
            "path": list(self.path),
            "text": _table_to_text(rows),
            "rows": rows,
        })


def _walk(node: Tag, b: _Builder) -> None:
    for child in node.children:
        if isinstance(child, NavigableString) or not isinstance(child, Tag):
            continue
        name = child.name
        if name in DROP:
            continue
        if name in HEADINGS:
            b.flush()
            level = int(name[1])
            while len(b.path) >= level:
                b.path.pop()
            b.path.append(norm(child.get_text(" ", strip=True)))
        elif name == "table":
            b.flush()
            b.add_table(child)
        elif name in ("ul", "ol"):
            b.flush()
            items = [norm(li.get_text(" ", strip=True)) for li in child.find_all("li")]
            items = [i for i in items if i]
            if items:
                b.add_text("; ".join(items))
            b.flush()
        elif name in ("p", "blockquote", "pre", "dd", "dt", "figcaption", "li"):
            if child.find(["table"]):
                _walk(child, b)
                continue
            if _link_ratio(child) > 0.85:
                continue
            text = norm(child.get_text(" ", strip=True))
            if looks_like_heading(text):
                b.heading(text)
                continue
            b.add_text(text)
        elif name in CONTAINERS:
            if child.find(list(HEADINGS) + ["table", "ul", "ol", "p", "div", "section", "article"]):
                _walk(child, b)
            elif _link_ratio(child) <= 0.85:
                text = norm(child.get_text(" ", strip=True))
                if looks_like_heading(text):
                    b.heading(text)
                else:
                    b.add_text(text)
        else:
            text = norm(child.get_text(" ", strip=True))
            if text:
                b.add_text(text)


MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
MD_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
MD_TABLE_ROW = re.compile(r"^\s*\|")
MD_SEPARATOR = re.compile(r"^\s*\|?[\s:|-]{3,}\|?\s*$")


def _strip_md_links(line: str) -> str:
    return MD_LINK.sub(lambda m: m.group(1), line)


def parse_markdown(md: str, url: str) -> dict[str, Any]:
    """Same shape as parse(), but from Tavily extract markdown (PDFs, blocked pages)."""
    # OCR and PDF columns often break a word with a hyphen at the line end.
    md = re.sub(r"(?<=[A-Za-z])-\s*\n\s*(?=[a-z])", "", md)
    lines = md.splitlines()
    b = _Builder()
    chart_captions: list[str] = []
    title = ""
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        heading = MD_HEADING.match(line)
        if heading:
            b.flush()
            level = len(heading.group(1))
            text = norm(_strip_md_links(heading.group(2)))
            while len(b.path) >= level:
                b.path.pop()
            b.path.append(text)
            if not title and level == 1:
                title = text
            i += 1
            continue
        if MD_TABLE_ROW.match(line) and i + 1 < len(lines) and MD_SEPARATOR.match(lines[i + 1]):
            b.flush()
            rows = []
            while i < len(lines) and MD_TABLE_ROW.match(lines[i]):
                raw = lines[i].strip().strip("|")
                if not MD_SEPARATOR.match(lines[i]):
                    cells = [norm(_strip_md_links(c)) for c in raw.split("|")]
                    cells = [c for c in cells if c]
                    if cells:
                        rows.append(cells)
                i += 1
            if rows:
                b.slices.append({"kind": "table", "path": list(b.path),
                                 "text": _table_to_text(rows), "rows": rows})
            continue
        stripped = line.strip()
        if stripped and not stripped.startswith(("!", "[", "<")):
            if re.search(r"chart|graph|plot|diagram", stripped[:80], re.I) and stripped.startswith("!"):
                chart_captions.append(norm(_strip_md_links(stripped)))
            b.add_text(norm(_strip_md_links(stripped)))
        i += 1
    b.flush()

    slices: list[dict[str, Any]] = []
    for index, s in enumerate(b.slices):
        slices.append({"slice_id": f"s{index}", **s})
    next_id = len(slices)
    for cap in chart_captions:
        slices.append({"slice_id": f"s{next_id}", "kind": "chart",
                       "path": ["(chart)"], "text": cap, "rows": None})
        next_id += 1
    for s in slices:
        s["tokens"] = tokens(s["text"])
        s["preview"] = " ".join(s["text"].split()[:12])

    raw_text = norm(" ".join(s["text"] for s in slices))
    published = date_in_text(md)
    body_tokens = sum(s["tokens"] for s in slices) or tokens(raw_text)

    warnings: list[str] = []
    if published is None:
        warnings.append("no date on the page; freshness is unknown")
    if WALL.search(raw_text):
        warnings.append("login wall or paywall text found; content may be incomplete")
    if body_tokens < 120:
        warnings.append("very little text; the page may need JavaScript to render")
    probe = raw_text.lower()
    hits = [note for pattern, note in INJECTION if re.search(pattern, probe)]
    if hits:
        warnings.append("possible prompt injection: " + "; ".join(sorted(set(hits))))
    if AFFILIATE.search(raw_text):
        warnings.append("affiliate or sponsored content")
    if chart_captions:
        warnings.append("chart present; only the caption is readable, not the data")
    if not title:
        warnings.append("no main heading; page structure is unclear")

    return {
        "url": url,
        "title": title or url,
        "date": published,
        "warnings": warnings,
        "slices": slices,
        "full_tokens": body_tokens,
        "hidden_text": [],
    }


def parse(html: str, url: str) -> dict[str, Any]:
    """Return title, date, warnings and slices for one page."""
    soup = BeautifulSoup(html, "html.parser")
    warnings: list[str] = []

    title = ""
    if soup.title and soup.title.string:
        title = norm(soup.title.string)
    if not title:
        og = soup.find("meta", property="og:title")
        title = norm(og.get("content")) if og and og.get("content") else url

    hidden_text: list[str] = []
    hidden_nodes: list[Tag] = []
    for el in soup.find_all(True):
        style = (el.get("style") or "").replace(" ", "").lower()
        hidden = "display:none" in style or "visibility:hidden" in style or "font-size:0" in style
        if hidden or el.has_attr("hidden"):
            txt = norm(el.get_text(" ", strip=True))
            if len(txt.split()) >= 5:
                hidden_text.append(txt)
                hidden_nodes.append(el)

    # Hidden text stays out of the slices. It is reported as a warning instead,
    # so the agent never reads an instruction that a user cannot see.
    for node in hidden_nodes:
        node.decompose()

    chart_captions: list[str] = []
    for fig in soup.find_all("figure"):
        if fig.find(["svg", "canvas"]):
            cap = fig.find("figcaption")
            chart_captions.append(norm(cap.get_text(" ", strip=True)) if cap else "chart with no caption")
    for img in soup.find_all("img"):
        alt = norm(img.get("alt") or "")
        if re.search(r"chart|graph|plot|diagram", alt, re.I):
            chart_captions.append(alt)

    raw_text = norm(soup.get_text(" ", strip=True))
    published = find_date(soup, raw_text)

    b = _Builder()
    _walk(soup.body or soup, b)
    b.flush()

    slices: list[dict[str, Any]] = []
    for i, s in enumerate(b.slices):
        slices.append({"slice_id": f"s{i}", **s})
    next_id = len(slices)
    for cap in chart_captions:
        slices.append({
            "slice_id": f"s{next_id}",
            "kind": "chart",
            "path": ["(chart)"],
            "text": cap,
            "rows": None,
        })
        next_id += 1

    for s in slices:
        s["tokens"] = tokens(s["text"])
        s["preview"] = " ".join(s["text"].split()[:12])

    body_tokens = sum(s["tokens"] for s in slices) or tokens(raw_text)

    if published is None:
        warnings.append("no date on the page; freshness is unknown")
    if WALL.search(raw_text):
        warnings.append("login wall or paywall text found; content may be incomplete")
    if body_tokens < 60 or (body_tokens < 120 and soup.find_all("script")):
        warnings.append("very little text; the page may need JavaScript to render")
    if len(soup.find_all("script")) > 20 and body_tokens < 300:
        warnings.append("many scripts and little text; likely a JavaScript shell")
    if hidden_text:
        warnings.append(f"hidden text present ({len(hidden_text)} block(s)); it can carry orders")
    hits = []
    probe = " ".join([raw_text] + hidden_text).lower()
    for pattern, note in INJECTION:
        if re.search(pattern, probe):
            hits.append(note)
    if hits:
        warnings.append("possible prompt injection: " + "; ".join(sorted(set(hits))))
    if chart_captions:
        warnings.append("chart present; only the caption is readable, not the data")
    if AFFILIATE.search(raw_text):
        warnings.append("affiliate or sponsored content")
    if not soup.find("h1"):
        warnings.append("no main heading; page structure is unclear")

    return {
        "url": url,
        "title": title,
        "date": published,
        "warnings": warnings,
        "slices": slices,
        "full_tokens": body_tokens,
        "hidden_text": hidden_text,
    }
