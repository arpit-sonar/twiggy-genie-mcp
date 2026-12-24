"""Print a valid eval-token. No curl, no PowerShell quoting, no escaping.

    python scripts/get_token.py
    python scripts/get_token.py diet=nonveg city=Delhi budget=800
    python scripts/get_token.py allergens=peanut,gluten

Prints ONLY the token on its own line, so you can copy it straight into the
MCP Inspector header field (or into $env:TOKEN).
Set MCP_BASE to mint against the deployed API:
    $env:MCP_BASE="https://xxx.onrender.com"
"""
from __future__ import annotations

import os
import sys

import httpx

API = os.environ.get("MCP_BASE", "http://127.0.0.1:8000")

payload: dict = {
    "diet": "veg",
    "allergens": ["peanut"],
    "city": "Bengaluru",
    "budget": 500,
}

for arg in sys.argv[1:]:
    key, _, value = arg.partition("=")
    if key in ("diet", "city"):
        payload[key] = value
    elif key == "budget":
        payload[key] = int(value)
    elif key == "allergens":
        payload[key] = [a.strip() for a in value.split(",") if a.strip()]

try:
    r = httpx.post(f"{API}/api/eval/token", json=payload, timeout=30)
    r.raise_for_status()
except httpx.HTTPError as e:
    print(f"could not reach {API} ({e}). Is uvicorn running?", file=sys.stderr)
    raise SystemExit(1)

body = r.json()
if "token" not in body:
    print(f"unexpected response: {body}", file=sys.stderr)
    raise SystemExit(1)

print(body["token"])
