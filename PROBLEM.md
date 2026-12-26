# Problem statement — Agent Search, v1

## The problem

An agent that must cite a source gets a whole page, flattened to text.
One fact costs tens of thousands of tokens, and the parts that carry the
answer — tables, charts, PDF columns — break on the way.
When the agent does reach the right page, it often reads the wrong part:
an intro, a cookie banner, an old section.

So two failures stack up: **the agent pays for the whole page** and
**the agent reads the wrong slice of it**.

## Who hurts

Any agent that must cite a source: research, price watch, API docs
lookup, compliance and security checks.

## What we build

A search service for agents with three calls:

| Call | Input | Output |
| --- | --- | --- |
| `find` | `query, role, freshness` | Ranked links. Each has a date, a trust score and a short reason it fits. |
| `inspect` | `url, query` | A heading outline with slice ids, plus warnings. No page text. |
| `open` | `url, slice_id` | Only the section, table or chart that was asked for. |

## Why these three calls fix it

- `find` gives the agent a reason to pick a link, and warns about stale or
  low-trust pages before it spends tokens.
- `inspect` is cheap. The agent learns the shape of the page first, then
  chooses the slice, instead of guessing.
- `open` returns one slice. A table comes back as rows, not as scrambled prose.

## How we measure it

For each question in `bench/questions.json` we record:

1. Tokens returned by `open` versus tokens in the whole page.
2. Did the returned slice contain the known answer string.
3. Did `find` rank a stale or low-trust page in the top 3.

Target for v1: at least 90% fewer tokens than a full-page fetch, and every
answer string present in the opened slice.

## Non-goals for v1

- Crawling the web. We use a search provider and a small page set.
- A trained ranking model. Trust is a transparent rule set.
- JavaScript rendering, login walls and PDF layout recovery.
  The engine reports these as warnings instead.

## Out of scope but planned

- Freshness cache: notice when a page changes and mark the slice stale.
- Role profiles: the same words mean different things to a sales,
  security or engineering agent.
