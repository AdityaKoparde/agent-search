"""Small benchmark: does the opened slice contain the answer, and at what token cost?

Run from the project root:  python bench/run.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import agent_search as engine  # noqa: E402
from agent_search import fetch, slices  # noqa: E402

QUESTIONS = ROOT / "bench" / "questions.json"


def full_page_tokens(url: str) -> int:
    page = fetch.fetch(url)
    if not page["html"]:
        return 0
    return slices.parse(page["html"], url)["full_tokens"]


def main() -> int:
    os.chdir(ROOT)  # fixtures are relative to the project root
    questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    rows = []
    stale_top3 = 0

    for q in questions:
        results = engine.find(q["query"], q["role"], q["freshness"], limit=3)
        if not results:
            rows.append((q["query"], "no results", 0, 0, False))
            continue
        top = results[0]
        info = engine.inspect(top["url"], q["query"])
        if not info.get("best_slices"):
            rows.append((q["query"], "no matching slice", 0, 0, False))
            continue
        opened = engine.open(top["url"], info["best_slices"][0])
        text = opened.get("text", "")
        found = q["expect"].lower() in text.lower()
        right_page = q["expect_url"] in top["url"]
        tokens_out = opened.get("tokens", 0)
        tokens_full = full_page_tokens(top["url"])
        if not right_page or any(r["trust"] < 0.4 for r in results):
            stale_top3 += 1
        rows.append((q["query"], top["url"].split("/")[-1], tokens_out, tokens_full, found))

    ok = sum(1 for r in rows if r[4])
    saved = sum(r[3] - r[2] for r in rows)
    total_full = sum(r[3] for r in rows) or 1
    total_out = sum(r[2] for r in rows)

    width = max(len(r[0]) for r in rows)
    print(f"{'question'.ljust(width)}  {'page'.ljust(28)}  {'slice tok':>9}  {'page tok':>8}  answer")
    for query, page, t_out, t_full, found in rows:
        print(f"{query.ljust(width)}  {page.ljust(28)}  {t_out:>9}  {t_full:>8}  {'yes' if found else 'NO'}")

    print()
    print(f"questions           {len(rows)}")
    print(f"answer in slice     {ok}/{len(rows)}")
    print(f"tokens opened       {total_out}")
    print(f"tokens full page    {total_full}")
    print(f"reduction           {100 * saved / total_full:.1f}%")
    print(f"weak source in top3 {stale_top3}/{len(rows)}")
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
