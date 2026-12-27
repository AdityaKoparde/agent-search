"""HTTP wrapper for the three calls.

Run: python server.py --port 3000

Two jobs:
  1. The demo page at / (find, inspect, open in a browser).
  2. The benchmark contract agent-search/1: POST /find, /inspect, /open.
"""

from __future__ import annotations

import argparse
from typing import Any

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

import agent_search as engine

app = FastAPI(title="Agent Search", version="0.2")

CONTRACT = "agent-search/1"
LIMIT_FIND = 10


class Account(BaseModel):
    username: str | None = None
    password: str | None = None
    login_url: str | None = None
    cookie: str | None = None


class FindRequest(BaseModel):
    contract: str | None = None
    query: str
    role: str | None = None
    freshness: dict[str, Any] | str | None = None
    limit: int = LIMIT_FIND
    source: dict[str, Any] | None = None
    account: Account | None = None


class InspectRequest(BaseModel):
    contract: str | None = None
    url: str
    query: str = ""
    account: Account | None = None


class OpenRequest(BaseModel):
    contract: str | None = None
    url: str
    slice_id: str
    account: Account | None = None


def _error(code: str, message: str, status: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _warning(detail: str) -> dict[str, str]:
    """Turn our plain note into a contract warning {code, detail}."""
    low = detail.lower()
    if "login wall" in low or "paywall" in low or "login required" in low:
        code = "login_required"
    elif "injection" in low or "hidden text" in low:
        code = "injection"
    elif "no date" in low or "freshness" in low:
        code = "outdated"
    elif "little text" in low or "javascript" in low or "chart" in low or "incomplete" in low:
        code = "partial"
    else:
        code = "other"
    return {"code": code, "detail": detail[:300]}


def _warnings(items: list[str]) -> list[dict[str, str]]:
    return [_warning(item) for item in items[:20]]


def _kind(kind: str) -> str:
    return "table" if kind == "table" else "chart" if kind == "chart" else "section"


def _account(account: Account | None) -> dict[str, Any] | None:
    return account.model_dump() if account else None


DEMO_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Agent Search</title>
<style>
 body{margin:0;padding:32px;background:#0d0f12;color:#e8e8e8;font:15px/1.55 ui-monospace,Menlo,monospace}
 h1{font-size:22px;margin:0 0 4px}p.sub{color:#8b949e;margin:0 0 24px}
 .row{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 16px}
 input,select,button{font:inherit;padding:8px 10px;border-radius:6px;border:1px solid #2b3038;background:#15181d;color:#e8e8e8}
 input{min-width:280px}button{cursor:pointer;border-color:#ff6b35;color:#ff8a5c}button:hover{background:#1f2329}
 pre{background:#15181d;border:1px solid #2b3038;border-radius:8px;padding:14px;overflow:auto;max-height:60vh;white-space:pre-wrap}
 .call{color:#ff8a5c}
</style></head><body>
<h1>Agent Search</h1>
<p class="sub">find &rarr; inspect &rarr; open. Three calls, one slice at a time.</p>
<div class="row">
  <input id="q" value="acme api rate limit requests per minute team">
  <select id="role"><option>engineering</option><option>sales</option><option>security</option><option>research</option></select>
  <button onclick="findIt()">find</button>
</div>
<pre id="out">Press find. Then inspect a link, then open a slice.</pre>
<script>
const out = document.getElementById('out');
function show(title, data){ out.textContent = [title, '', JSON.stringify(data, null, 2)].join(String.fromCharCode(10)); }
async function post(path, body){
  const r = await fetch(path, {method:'POST', headers:{'content-type':'application/json'}, body: JSON.stringify(body)});
  return r.json();
}
let links = [];
async function findIt(){
  const q = document.getElementById('q').value;
  const role = document.getElementById('role').value;
  const res = await post('/find', {contract:'agent-search/1', query:q, role:role, freshness:null, limit:3});
  links = res.results;
  show('find  ->  ' + links.length + ' links', res);
  if(links.length) setTimeout(inspectIt, 40);
}
async function inspectIt(){
  if(!links.length) return;
  const url = links[0].url, q = document.getElementById('q').value;
  const res = await post('/inspect', {url:url, query:q});
  res._next = 'open ' + url + ' ' + (res.best_slices[0] || '');
  show('inspect  ->  ' + url, res);
  if(res.best_slices && res.best_slices.length) setTimeout(() => openIt(url, res.best_slices[0]), 40);
}
async function openIt(url, id){
  const res = await post('/open', {url:url, slice_id:id});
  show('open  ->  ' + id + '  (' + res.tokens + ' tokens of ' + res.full_tokens + ')', res);
}
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def demo() -> str:
    return DEMO_PAGE


@app.get("/health")
def health() -> dict:
    return {"ok": True, "contract": CONTRACT, "engine": engine.__version__ if hasattr(engine, "__version__") else "0.2"}


@app.post("/find")
def find(req: FindRequest) -> Any:
    try:
        results = engine.find(
            req.query,
            req.role,
            req.freshness,
            min(max(req.limit, 1), LIMIT_FIND),
            source=req.source,
            account=_account(req.account),
        )
    except Exception as exc:  # no provider answered
        return _error("internal", f"search failed: {type(exc).__name__}: {exc}"[:300])
    out = []
    for item in results:
        out.append({
            "url": item["url"],
            "title": item["title"],
            "date": item.get("date"),
            "trust": item.get("trust", 0.5),
            "why": (item.get("why") or "")[:300],
            "snippet": item.get("snippet", ""),
            "source": item.get("source", "unknown"),
        })
    return {"results": out, "contract": CONTRACT}


@app.post("/inspect")
def inspect(req: InspectRequest) -> Any:
    try:
        page = engine.inspect(req.url, req.query, account=_account(req.account))
    except Exception as exc:
        return _error("internal", f"inspect failed: {type(exc).__name__}"[:300])
    if page.get("error"):
        code = "not_found" if "404" in str(page["error"]) or "not found" in str(page["error"]).lower() else "blocked"
        return _error(code, str(page["error"])[:300])
    outline = [{
        "slice_id": s["slice_id"],
        "kind": _kind(s["kind"]),
        "title": (s.get("path") or req.url)[:200],
        "tokens": max(0, int(s.get("tokens", 0))),
        "fits": s.get("fits", False),
        "preview": s.get("preview", ""),
    } for s in page.get("outline", [])[:200]]
    return {
        "outline": outline,
        "warnings": _warnings(page.get("warnings", [])),
        "best_slices": page.get("best_slices", []),
        "title": page.get("title", ""),
        "date": page.get("date"),
        "tokens": page.get("full_tokens", 0),
        "content_mode": page.get("content_mode", "html"),
        "contract": CONTRACT,
    }


@app.post("/open")
def open_route(req: OpenRequest) -> Any:
    try:
        opened = engine.open(req.url, req.slice_id, account=_account(req.account))
    except Exception as exc:
        return _error("internal", f"open failed: {type(exc).__name__}"[:300])
    if opened.get("error"):
        return _error("not_found", str(opened["error"])[:300])
    return {
        "slice_id": opened["slice_id"],
        "kind": _kind(opened["kind"]),
        "content": opened.get("content", ""),
        "date": opened.get("date"),
        "warnings": _warnings(opened.get("warnings", [])),
        "title": opened.get("title", ""),
        "path": opened.get("path", []),
        "tokens": opened.get("tokens", 0),
        "full_tokens": opened.get("full_tokens", 0),
        "rows": opened.get("rows"),
        "contract": CONTRACT,
    }


if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser(description="Agent Search HTTP server")
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port)
