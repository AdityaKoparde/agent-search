# Agent Search

Three calls that hand an agent one slice of one page, with a date, a
trust score and a reason. Built for Hack the Flame 2.0 by team TAJCoderX
(Aditya B Koparde).

The problem statement is in [PROBLEM.md](PROBLEM.md).

## Project description

Agent Search is a search service built for agents that must cite a source.
A normal search returns whole pages, so one fact can cost tens of thousands
of tokens, and tables often break on the way. Agent Search speaks the
Produck `agent-search/1` contract with three calls: `find` returns ranked
links with a date, a trust score and a reason; `inspect` returns a cheap
outline of headings, slice ids and warnings; `open` returns only the slice
that was asked for, with tables as rows. The engine is small Python:
BeautifulSoup splits pages into sections, tables and charts, then ranks
slices by rare word matches, headings, table bonus and number density.
Long sections are split, hidden text is removed and reported as prompt
injection, and named RFC or PEP documents are pinned to their official URL.
On our offline set, all fifteen answers sit in the opened slice with 84.1
percent fewer tokens. On the Produck benchmark practice run it solved 8 of
55 tasks, including all three RFC tasks. The code is public on GitHub and
runs locally with one command.

## Watch the demo

A 2 minute 35 second narrated demo of the project, the API, the working
prototype, the build and the measured results:

- Video page: https://agent-search-walkthrough-3psl3o.freebuff.site/
- Direct file: https://agent-search-walkthrough-3psl3o.freebuff.site/walkthrough.mp4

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

.venv/bin/python server.py --port 3000   # demo page and JSON API
.venv/bin/python bench/run.py            # offline benchmark over saved pages
```

## Run it on the Produck benchmark

The server speaks the `agent-search/1` contract. Download
`run-benchmark.sh` from the [benchmark guide](https://hack.produck.dev/flame/benchmark)
and run it from the folder above this one:

```bash
cd agent-search
ENGINE_CMD=".venv/bin/python server.py --port 8787" PORT=8787 MODE=check \
  QUERY="Boeing 2018 10-K net property plant and equipment" bash ../run-benchmark.sh

MODE=practice NAME="Your name" TEAM_NAME="Your team" EMAIL="you@example.org" \
  ENGINE_CMD=".venv/bin/python server.py --port 8787" PORT=8787 bash ../run-benchmark.sh
```

What the contract adds on top of the raw calls:

- `freshness` is `null` or `{ "max_age_days": N }`. The engine also accepts
  words like `week`.
- `source: { search_url }` makes `find` read a site's own search page, so a
  benchmark test site is searched on its own host.
- `account` is used once per site: the `cookie` is sent as a header, or the
  engine logs in with the username, password and `login_url`.
- Warnings come back as `{ code, detail }` with the contract codes
  (`login_required`, `not_found`, `outdated`, `injection`, `partial`, `other`).
- `/open` returns the slice text in `content`, plus `rows` for tables.
- The best-matching slices come first in `outline`, so one `open` is often enough.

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

Checks on live pages (December 2026):

- Boeing FY2018 10-K: the balance sheet slice is picked from a 5 MB filing
  and holds 12,645, the net property, plant and equipment line.
- Microsoft FY2023 10-K: the balance sheet table is picked from a 10 MB filing.
- RFC 9113: one 105-token slice holds the values the question asks for.
- Every call answers in under 20 seconds, the benchmark time limit.

Offline set: 5 saved pages, 15 questions with known answers.

| Measure | Result |
| --- | --- |
| Answer string present in the opened slice | 15 / 15 |
| Tokens opened | 544 |
| Tokens for the whole pages | 3419 |
| Token reduction | 84.1% |
| Weak source in the top 3 | 0 / 15 |

Produck benchmark practice run (team TAJCoderX, newest code):

| Measure | Result |
| --- | --- |
| Tasks solved | 8 / 55 |
| RFC tasks solved | 3 / 3 |
| Main failure reason | `missing_fact` (39) on multi-hop and case-law tasks |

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
- Multi-hop and case-law tasks that need facts across several pages still
  miss. Better query planning is the next step.
