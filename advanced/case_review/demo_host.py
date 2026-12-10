# ruff: noqa: E501  (embedded host HTML/JS page)
"""Minimal MCP Apps host for the demo (bonus 1).

It plays the "host" role of the ext-apps spec: renders ``ui://case-review/review.html`` in a
sandboxed iframe (``sandbox="allow-scripts"``, no same-origin), answers ``ui/initialize``, pushes
``ui/notifications/tool-input`` / ``tool-result`` and proxies the iframe's ``tools/call``
to the case-review MCP server through an in-process MCP client.

    python -m advanced.case_review.demo_host --root . --port 8765   # open http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import UI_URI, create_server

HOST_PAGE = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>case-review · demo host</title>
<style>
 body{margin:0;font:14px system-ui,sans-serif;background:#f2f4f7}
 header{padding:10px 16px;background:#1a3355;color:#fff;display:flex;gap:12px;align-items:center}
 header select,header button{font:inherit;padding:3px 8px}
 #log{white-space:pre-wrap;font:12px ui-monospace,monospace;color:#475467;padding:4px 16px;height:54px;overflow:auto}
 iframe{display:block;width:calc(100% - 32px);margin:0 16px 16px;border:1px solid #d0d5dd;
        border-radius:8px;background:#fff;height:600px}
</style></head><body>
<header><b>MCP Apps demo host</b><span>model gọi</span><code>review_case</code>
<select id="case"></select><button id="go">Mở case</button></header>
<div id="log"></div>
<iframe id="app" sandbox="allow-scripts" title="case-review app"></iframe>
<script>
const frame = document.getElementById("app");
const log = (m) => { const d = document.getElementById("log"); d.textContent += m + "\\n"; d.scrollTop = 1e9; };
let ready = false, queued = null;
async function api(name, args) {
  const r = await fetch("/api/call", {method: "POST", headers: {"content-type": "application/json"},
                                      body: JSON.stringify({name, arguments: args})});
  return r.json();
}
function post(msg) { frame.contentWindow.postMessage({jsonrpc: "2.0", ...msg}, "*"); }
window.addEventListener("message", async (event) => {
  if (event.source !== frame.contentWindow) return;
  const msg = event.data || {};
  if (msg.method === "ui/initialize") {
    log("← ui/initialize " + JSON.stringify(msg.params.protocolVersion));
    post({id: msg.id, result: {protocolVersion: msg.params.protocolVersion,
          hostInfo: {name: "demo-host", version: "1.0"}, hostCapabilities: {serverTools: {}},
          hostContext: {theme: "light"}}});
  } else if (msg.method === "ui/notifications/initialized") {
    ready = true; log("← initialized"); if (queued) { const q = queued; queued = null; openCase(q); }
  } else if (msg.method === "tools/call") {
    log("← tools/call " + msg.params.name + " " + JSON.stringify(msg.params.arguments));
    const result = await api(msg.params.name, msg.params.arguments);
    post(result.error ? {id: msg.id, error: {code: -32000, message: result.error}} : {id: msg.id, result});
  } else if (msg.method === "ui/notifications/size-changed") {
    frame.style.height = Math.max(300, msg.params.height + 8) + "px";
  }
});
async function openCase(caseId) {
  if (!ready) { queued = caseId; return; }
  const args = {case_id: caseId};
  post({method: "ui/notifications/tool-input", params: {arguments: args}});
  const result = await api("review_case", args);
  log("→ tool-result " + caseId);
  post({method: "ui/notifications/tool-result", params: result});
}
(async () => {
  const res = await (await fetch("/api/resource")).json();
  log("resource " + res.uri + " (" + res.mimeType + ")");
  frame.srcdoc = res.text;
  const cases = (await api("list_cases", {})).structuredContent.cases;
  const sel = document.getElementById("case");
  cases.forEach((c) => { const o = document.createElement("option"); o.value = c.case_id;
    o.textContent = c.case_id + " · " + c.primary_issue; sel.appendChild(o); });
  const wanted = new URLSearchParams(location.search).get("case");
  if (wanted) sel.value = wanted;
  document.getElementById("go").onclick = () => openCase(sel.value);
  openCase(sel.value);
})();
</script></body></html>"""

ALLOWED_FROM_UI = {"review_case", "flag_case", "list_cases", "list_flagged"}


def build_app(root: Path) -> Starlette:
    server = create_server(root)

    async def page(_: Request) -> HTMLResponse:
        return HTMLResponse(HOST_PAGE)

    async def resource(_: Request) -> JSONResponse:
        async with Client(server) as client:
            content = (await client.read_resource(UI_URI)).contents[0]
        return JSONResponse({"uri": UI_URI, "mimeType": content.mime_type, "text": content.text})

    async def call(request: Request) -> JSONResponse:
        body = await request.json()
        name = body.get("name")
        if name not in ALLOWED_FROM_UI:
            return JSONResponse({"error": f"tool {name!r} not allowed"}, status_code=400)
        async with Client(server) as client:
            result = await client.call_tool(name, body.get("arguments") or {})
        if result.is_error:
            return JSONResponse({"error": result.content[0].text if result.content else "error"})
        return JSONResponse(result.model_dump(mode="json", by_alias=True, exclude_none=True))

    return Starlette(routes=[Route("/", page), Route("/api/resource", resource),
                             Route("/api/call", call, methods=["POST"])])


def main() -> None:
    parser = argparse.ArgumentParser(description="demo MCP Apps host for case-review")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    uvicorn.run(build_app(Path(args.root)), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
