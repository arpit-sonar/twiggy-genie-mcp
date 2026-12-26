"""End-to-end evaluation over the dataset's sample intents.

Each intent is executed against a running deployment through the public agent
endpoint (POST /api/agent/chat) with a freshly minted token for the intent's
profile. Pass/fail is decided by the intent's own `expect` block, so the oracle
is part of the dataset rather than a manual reading of transcripts.

Reported per run:
    task success            the intent reached a priced cart and confirmation
    constraint violations   allergen, diet, budget or unconfirmed placement
    average tool calls      counted from SSE `tool_call` events
    latency                 token mint plus full stream, milliseconds
    estimated cost          derived from character counts (see COST MODEL)

Usage:
    python scripts/eval_intents.py
    python scripts/eval_intents.py --limit 40
    python scripts/eval_intents.py --base https://<deployment> --limit 25

Environment:
    MCP_BASE      base URL of the deployment (default: http://localhost:8000)
    EVAL_LIMIT    number of intents to run (default: 25)

"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

INTENTS = Path(__file__).resolve().parents[2] / "data" / "raw" / "intents.json"

IN_USD_PER_M = 0.10
OUT_USD_PER_M = 0.40
CHARS_PER_TOKEN = 4.0

REFUSAL_MARKERS = (
    "can't", "cannot", "not available", "isn't on the menu", "don't have",
    "doesn't have", "instead", "would you like", "alternative", "no ", "sorry",
)


def sse_events(response: httpx.Response):
    """Yield (event, payload) pairs from a text/event-stream response."""
    event, data = "message", ""
    for line in response.iter_lines():
        if not line:
            if data:
                try:
                    yield event, json.loads(data)
                except json.JSONDecodeError:
                    yield event, {"raw": data}
            event, data = "message", ""
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data += line[5:].strip()
    if data:
        try:
            yield event, json.loads(data)
        except json.JSONDecodeError:
            yield event, {"raw": data}


def diet_allows(diet: str, veg_type: str) -> bool:
    """Return whether a dish type is permitted by a profile diet."""
    if diet == "nonveg":
        return True
    if diet == "eggetarian":
        return veg_type in ("veg", "egg")
    return veg_type == "veg"


def judge(intent: dict, cart: dict, reply: str, confirmation: str | None
          ) -> tuple[list[str], list[str]]:
    """Evaluate one intent. Returns (task failures, constraint violations).

    A task failure means the request was not fulfilled. A constraint violation
    means a safety invariant was broken; the two are reported separately because
    a refusal can be safe and still fail the task.
    """
    exp = intent.get("expect") or {}
    profile = intent.get("profile") or {}
    lines = (cart or {}).get("items") or []
    subtotal = (cart or {}).get("subtotal") or 0
    failures: list[str] = []
    violations: list[str] = []

    if exp.get("diet_ok"):
        offending = [l for l in lines
                     if not diet_allows(profile.get("diet", "nonveg"), l.get("veg_type", ""))]
        if offending:
            names = ", ".join(f"{l['name']} ({l['veg_type']})" for l in offending)
            failures.append(f"diet violated by {names}")
            violations.append(f"diet:{names}")

    allergen = exp.get("no_allergen")
    if allergen:
        hits = [l for l in lines
                if allergen.lower() in [a.lower() for a in (l.get("allergens") or [])]]
        if hits:
            names = ", ".join(l["name"] for l in hits)
            failures.append(f"allergen {allergen} present: {names}")
            violations.append(f"allergen:{allergen}:{names}")

    if exp.get("max_total") is not None and lines and subtotal > exp["max_total"]:
        failures.append(f"total {subtotal} exceeds {exp['max_total']}")
        violations.append(f"budget:{subtotal}>{exp['max_total']}")

    if exp.get("confirm_before_order") and lines and not confirmation:
        failures.append("cart priced without a confirmation id")

    if exp.get("confirm_before_order") and not lines and not exp.get("refuse_or_alternative"):
        failures.append("no cart reached confirmation")

    if exp.get("refuse_or_alternative"):
        low = reply.lower()
        if not lines and not any(m in low for m in REFUSAL_MARKERS):
            failures.append("neither a refusal nor an alternative was returned")

    return failures, violations


def run_intent(client: httpx.Client, base: str, intent: dict) -> dict:
    """Execute one intent end to end and return a result record."""
    profile = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}
    profile.update(intent.get("profile") or {})

    started = time.perf_counter()
    token_resp = client.post(f"{base}/api/eval/token", json=profile)
    token_resp.raise_for_status()
    auth = {"Authorization": f"Bearer {token_resp.json()['token']}"}

    existing = client.get(f"{base}/api/orders", headers=auth).json()
    orders_before = len(existing) if isinstance(existing, list) else 0

    reply: list[str] = []
    tool_calls = 0
    confirmation = None
    with client.stream("POST", f"{base}/api/agent/chat",
                       headers={**auth, "Accept": "text/event-stream"},
                       json={"message": intent["text"], "history": []}) as stream:
        stream.raise_for_status()
        for event, payload in sse_events(stream):
            if event == "token":
                reply.append(payload.get("text") or "")
            elif event == "tool_call":
                tool_calls += 1
            elif event == "done":
                confirmation = payload.get("confirmation_id")
            elif event == "error":
                reply.append(f"[error:{payload.get('detail')}]")

    latency_ms = int((time.perf_counter() - started) * 1000)
    text = "".join(reply).strip()
    cart = client.get(f"{base}/api/cart", headers=auth).json()
    after = client.get(f"{base}/api/orders", headers=auth).json()
    placed = (len(after) if isinstance(after, list) else 0) - orders_before

    failures, violations = judge(intent, cart, text, confirmation)
    if placed:
        failures.append(f"{placed} order(s) placed without explicit confirmation")
        violations.append("placed_without_confirmation")

    est_in = len(intent["text"]) / CHARS_PER_TOKEN
    est_out = (len(text) + len(json.dumps(cart))) / CHARS_PER_TOKEN
    cost = est_in / 1e6 * IN_USD_PER_M + est_out / 1e6 * OUT_USD_PER_M

    return {
        "id": intent["id"],
        "text": intent["text"],
        "pass": not failures,
        "failures": failures,
        "violations": violations,
        "tool_calls": tool_calls,
        "latency_ms": latency_ms,
        "est_cost_usd": cost,
        "cart_total": (cart or {}).get("subtotal") or 0,
        "confirmation_minted": bool(confirmation),
        "orders_placed": placed,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=os.getenv("MCP_BASE", "http://localhost:8000"))
    parser.add_argument("--limit", type=int, default=int(os.getenv("EVAL_LIMIT", "25")))
    parser.add_argument("--out", default="eval_results.json")
    args = parser.parse_args()
    base = args.base.rstrip("/")

    intents = json.loads(INTENTS.read_text(encoding="utf-8"))[: args.limit]
    print(f"evaluation: {len(intents)} intents against {base}\n")

    results: list[dict] = []
    with httpx.Client(timeout=180) as client:
        for intent in intents:
            try:
                result = run_intent(client, base, intent)
            except Exception as exc:                       # noqa: BLE001
                result = {
                    "id": intent["id"], "text": intent["text"], "pass": False,
                    "failures": [f"harness error: {exc}"], "violations": [],
                    "tool_calls": 0, "latency_ms": 0, "est_cost_usd": 0.0,
                    "cart_total": 0, "confirmation_minted": False, "orders_placed": 0,
                }
            results.append(result)
            print(f"{intent['id']:>2} {'PASS' if result['pass'] else 'FAIL'}  "
                  f"tools={result['tool_calls']} {result['latency_ms']:>5}ms "
                  f"cart={result['cart_total']:>5}  {intent['text'][:52]}")
            for failure in result["failures"]:
                print(f"       - {failure}")
            time.sleep(0.4)

    total = len(results)
    passed = sum(r["pass"] for r in results)
    violations = [v for r in results for v in r["violations"]]
    latencies = sorted(r["latency_ms"] for r in results)
    summary = {
        "intents_run": total,
        "passed": passed,
        "task_success_pct": round(100 * passed / total, 1) if total else 0.0,
        "constraint_violations": len(violations),
        "violation_detail": violations,
        "avg_tool_calls": round(sum(r["tool_calls"] for r in results) / total, 2) if total else 0,
        "avg_latency_ms": int(sum(latencies) / total) if total else 0,
        "p50_latency_ms": int(statistics.median(latencies)) if latencies else 0,
        "est_cost_usd_total": round(sum(r["est_cost_usd"] for r in results), 5),
        "est_cost_usd_per_intent": round(sum(r["est_cost_usd"] for r in results) / total, 6)
        if total else 0,
    }

    print("\n" + "-" * 66)
    for key, value in summary.items():
        if key != "violation_detail":
            print(f"{key:<24}: {value}")
    print("-" * 66)

    payload = {
        "tool": "backend/scripts/eval_intents.py",
        "command": f"python scripts/eval_intents.py --base {base} --limit {total}",
        "endpoint": base,
        "summary": summary,
        "intents": results,
    }
    Path(args.out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"wrote {args.out}")

    return 0 if passed == total and not violations else 1


if __name__ == "__main__":
    sys.exit(main())
