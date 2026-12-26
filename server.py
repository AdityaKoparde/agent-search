"""HTTP wrapper for the three calls. Run: python server.py"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import agent_search as engine

app = FastAPI(title="Agent Search", version="0.1")


class FindRequest(BaseModel):
    query: str
    role: str = "research"
    freshness: str = "any"
    limit: int = 5


class InspectRequest(BaseModel):
    url: str
    query: str = ""


class OpenRequest(BaseModel):
    url: str
    slice_id: str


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
  const res = await post('/find', {query:q, role:role, freshness:'any', limit:3});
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
    return {"ok": True}


@app.post("/find")
def find(req: FindRequest) -> dict:
    return {"results": engine.find(req.query, req.role, req.freshness, req.limit)}


@app.post("/inspect")
def inspect(req: InspectRequest) -> dict:
    return engine.inspect(req.url, req.query)


@app.post("/open")
def open_route(req: OpenRequest) -> dict:
    return engine.open(req.url, req.slice_id)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=3000)
