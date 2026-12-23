"""MCP smoke: the golden tool chain over Streamable HTTP, no client needed.

Run WHILE uvicorn is up (second terminal):
    python scripts/mcp_smoke.py
Proves: 8 exact tools, per-user bearer auth, the full order chain through
MCP, and the guardrail refusals -- the hidden-test dry run.
"""
from __future__ import annotations

import json
import os
import sys

import httpx

API = os.environ.get("MCP_BASE", "http://127.0.0.1:8000")
H = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
EIGHT = {
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "cancel_order",
}

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}  {detail}")


def rpc(c: httpx.Client, method: str, params: dict | None = None, req_id: int = 1):
    """One JSON-RPC call; parses JSON or SSE ('data: {...}') responses."""
    body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
    r = c.post("/mcp", json=body, headers=H, timeout=30)
    if r.status_code != 200:
        return {"_error": f"HTTP {r.status_code}: {r.text[:120]}"}
    ctype = r.headers.get("content-type", "")
    if "json" in ctype and "event-stream" not in ctype:
        return r.json()
    for line in r.text.splitlines():        
        if line.startswith("data:"):
            payload = json.loads(line[5:].strip())
    return payload if "payload" in dir() else {"_error": r.text[:120]}


def call(c: httpx.Client, name: str, arguments: dict | None = None, req_id: int = 2):
    resp = rpc(c, "tools/call", {"name": name, "arguments": arguments or {}}, req_id)
    result = resp.get("result", {})
    if result.get("isError"):
        texts = [c2.get("text", "") for c2 in result.get("content", [])]
        return {"_tool_error": " ".join(texts)}
    out = result.get("structuredContent", result.get("content"))
    if isinstance(out, list) and out and isinstance(out[0], dict) and "text" in out[0]:
        try:
            out = json.loads(out[0]["text"])
        except Exception:
            pass
    return out


def main() -> int:
    c = httpx.Client(base_url=API, timeout=60)

    #initialize + server name
    r = rpc(c, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "mcp_smoke", "version": "0"},
    })
    info = r.get("result", {}).get("serverInfo", {})
    check("mcp: initialize", info.get("name") == "Twiggy Genie", str(r)[:120])

    #tools/list -> the EXACT eight names
    r = rpc(c, "tools/list", req_id=2)
    names = {t["name"] for t in r.get("result", {}).get("tools", [])}
    check("mcp: exactly the 8 tools", names == EIGHT, str(sorted(names)))

    #no token -> refused
    out = call(c, "view_cart")
    check("mcp: no token refused", "missing_or_invalid_token" in str(out), str(out)[:120])

    # mint an eval token via the REST contract
    tok = c.post("/api/eval/token", json={
        "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500,
    }).json().get("token", "")
    check("mcp: eval-token minted", len(tok) > 10)

    # every further call carries the bearer header
    c.headers["Authorization"] = f"Bearer {tok}"

    #search through MCP
    out = call(c, "search_restaurants", {"query": "dosa", "veg": True, "max_price": 400})
    cards = out.get("restaurants", []) if isinstance(out, dict) else []
    ok = isinstance(cards, list) and len(cards) > 0
    check("mcp: search_restaurants", ok, str(out)[:120])
    safe = all(d.get("veg_type") == "veg" and "peanut" not in d.get("allergens", [])
               for x in cards for d in x.get("matched_dishes", [])) if ok else False
    check("mcp: matched dishes are safe", ok and safe)

    #get_menu shows refusals WITH reasons (R023 sells Peanut Chikki)
    out = call(c, "get_menu", {"restaurant_id": "R023"})
    dishes = out.get("dishes", []) if isinstance(out, dict) else []
    check("mcp: get_menu shows block reasons",
          any("allergen:peanut" in d.get("blocked_reason", "") for d in dishes),
          str(out)[:120])

    #guardrail refusals surface as tool errors with machine codes
    out = call(c, "add_to_cart", {"dish_id": "D0551", "qty": 1})
    check("mcp: allergen dish refused", "allergen_blocked" in str(out), str(out)[:120])
    out = call(c, "add_to_cart", {"dish_id": "D0301", "qty": 1})
    check("mcp: closed restaurant refused", "restaurant_closed" in str(out), str(out)[:120])

    #golden chain: cart -> preview -> place -> track -> cancel
    out = call(c, "add_to_cart", {"dish_id": "D0001", "qty": 1})
    check("mcp: add_to_cart", isinstance(out, dict) and out.get("total_qty") == 1,
          str(out)[:120])
    out = call(c, "view_cart")
    check("mcp: view_cart", isinstance(out, dict) and out.get("subtotal") == 343,
          str(out)[:120])
    out = call(c, "preview_order")
    cid = out.get("confirmation_id", "") if isinstance(out, dict) else ""
    check("mcp: preview_order mints receipt", len(cid) > 10, str(out)[:120])
    out = call(c, "place_order", {"confirmation_id": cid})
    oid = out.get("id", 0) if isinstance(out, dict) else 0
    check("mcp: place_order", out.get("status") == "PLACED" if isinstance(out, dict) else False,
          str(out)[:120])
    out = call(c, "place_order", {"confirmation_id": cid})
    check("mcp: receipt is single-use", "confirmation_used" in str(out), str(out)[:120])
    out = call(c, "place_order", {"confirmation_id": "forged-123"})
    check("mcp: forged receipt refused", "confirmation_required" in str(out), str(out)[:120])
    out = call(c, "track_order", {"order_id": oid})
    check("mcp: track_order", isinstance(out, dict) and out.get("status") == "PLACED",
          str(out)[:120])
    out = call(c, "cancel_order", {"order_id": oid})
    check("mcp: cancel_order", isinstance(out, dict) and out.get("status") == "CANCELLED",
          str(out)[:120])

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())