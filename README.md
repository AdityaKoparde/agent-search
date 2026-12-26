# Agent Search

Three calls that hand an agent one slice of one page, with a date, a
trust score and a reason. Built for Hack the Flame 2.0.

The problem statement is in [PROBLEM.md](PROBLEM.md).

## Watch the walkthrough

A 48-second screen recording of a real browser using the demo page:

- Video page: https://agent-search-walkthrough-3psl3o.freebuff.site/
- Direct file: https://agent-search-walkthrough-3psl3o.freebuff.site/walkthrough.mp4

It shows one query going through `find`, `inspect` and `open`, first on the
pricing page and then on a table.

## The three calls

| Call | Input | Output |
| --- | --- | --- |
| `find` | `query, role, freshness` | Ranked links. Each has `date`, `trust`, `source` and `why`. |
| `inspect` | `url, query` | Heading outline with slice ids, warnings, and the best slices. No page text. |
| `open` | `url, slice_id` | One section, table or chart. Tables also come back as `rows`. |

## Run it

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

.venv/bin/python server.py        # demo page and JSON API on port 3000
.venv/bin/python bench/run.py     # offline benchmark over saved pages
```

Optional key: set `TAVILY_API_KEY` in the environment. Search uses Tavily
first, then Brave (`BRAVE_API_KEY`), then the free DuckDuckGo and Mojeek
endpoints. Without any key the engine still searches, but keyless Tavily is
rate-limited per IP.

## What is in the box

- `agent_search/slices.py` turns a page into sections and tables, and reports
  warnings: no date, login wall, hidden text, prompt injection, unreadable
  chart, affiliate content. Hidden text is kept out of the slices.
- `agent_search/fetch.py` reads a page. If the page is a PDF, a blocked page or
  an empty JavaScript shell, it asks Tavily extract for markdown.
- `agent_search/providers.py` is the search chain, with a local folder fallback.
- `agent_search/engine.py` holds `find`, `inspect` and `open`.
- `server.py` exposes the calls over HTTP, plus a demo page that runs all three.

## Measured today

Offline set: 5 saved pages, 15 questions with known answers.

| Measure | Result |
| --- | --- |
| Answer string present in the opened slice | 15 / 15 |
| Tokens opened | 544 |
| Tokens for the whole pages | 3419 |
| Token reduction | 84.1% |
| Weak source in the top 3 | 0 / 15 |

Live checks:

- `docs.python.org/3/whatsnew/3.13.html`: one slice of 2,852 tokens from a
  37,757 token page.
- `arxiv.org/pdf/1706.03762` (PDF): read through Tavily extract as markdown,
  39 slices, tables kept.

## Known limits

- JavaScript rendering, paywalls and some PDF layouts still fail. They show as
  warnings, not as data.
- Charts return a caption, not the values.
- Web search providers rarely give a publish date, so many links show
  "freshness unknown".
- Slice ids are positional. A changed page can move them, so call `inspect`
  again after a page changes.
