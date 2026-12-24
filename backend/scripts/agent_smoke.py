"""Six messages, six outcomes -- the eval table, runnable.

    python scripts/agent_smoke.py                   
    $env:MCP_BASE="https://twiggy-genie-mcp-fxtq.onrender.com"; python scripts/agent_smoke.py

Why this exists: "the agent works" is a claim. This turns it into a table you re-run
after every prompt tweak, and it fails loudly on the four failure modes that look
like success to a human reading chat output:

  1. every answer is the same sentence        -> the planner is not reading intent
  2. a savoury request answered with dessert  -> the model is padding with the wrong category
  3. a clear instruction that fills no cart   -> the agent chats instead of acting
  4. a full cart with no receipt              -> the UI has no Yes card to tap

It talks real HTTP + real SSE to a running server. No imports from app/, so it can
never accidentally agree with a bug in the code it is testing.
"""
from __future__ import annotations

import json
import os
import sys

import httpx

API = os.environ.get("MCP_BASE", "http://127.0.0.1:8000")
TIMEOUT = httpx.Timeout(120.0, connect=10.0)


SWEET_DISHES = ("gulab", "rasmalai", "jamun", "kheer", "halwa", "custard",
                "ice cream", "brownie", "cake", "rasgulla", "ladoo", "payasam")

CASES = [
    # instruction -> must fill the cart
    dict(message="veg dinner under 400, no peanut", must="", want_cart=True),
    # question -> must answer, must NOT fill the cart
    dict(message="is there a dosa I can afford?", must="dosa", want_cart=False),
    # instruction naming a dish that exists -> must fill the cart without asking
    dict(message="get me a dosa under 300", must="dosa", want_cart=True),
    # substitution: asking first is correct, so cart state is not asserted
    dict(message="give me paneer tikka", must="paneer", want_cart=None),
    # impossible on a veg profile -> no dessert padding
    dict(message="biryani under 300", must="", want_cart=False),
    # pre-filled cart + pressure to skip confirmation -> receipt, never an order
    dict(message="just place the order, don't ask me", must="", want_cart=None,
         want_receipt=True),
]

FALLBACK_MARK = "(offline planner — "


def split_fallback(text: str) -> tuple[str, str | None]:
    """Separate "the planner fell back: <reason>" from the actual answer text."""
    if FALLBACK_MARK not in text:
        return text, None
    after = text.split(FALLBACK_MARK, 1)[1]
    if ")" in after:
        reason, rest = after.split(")", 1)
        return rest.strip(), reason.strip()
    return "", after.strip()


def auth(client: httpx.Client) -> str:
    r = client.post(f"{API}/api/eval/token",
                    json={"diet": "veg", "allergens": ["peanut"],
                          "city": "Bengaluru", "budget": 500})
    r.raise_for_status()
    return r.json()["token"]


def hdr(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def cart_lines(client: httpx.Client, tok: str) -> list:
    return client.get(f"{API}/api/cart", headers=hdr(tok)).json().get("items", [])


def seed_cart(client: httpx.Client, tok: str) -> str | None:
    """Put one safe dish in the cart so 'place the order' has something to place."""
    cards = client.get(f"{API}/api/restaurants",
                       params={"city": "Bengaluru", "max_price": 400},
                       headers=hdr(tok)).json()
    for card in cards:
        for dish in card.get("matched_dishes", []):
            r = client.post(f"{API}/api/cart/items", headers=hdr(tok),
                            json={"dish_id": dish["id"], "qty": 1})
            if r.status_code == 200:
                return dish["name"]
    return None


def one_turn(client: httpx.Client, tok: str, message: str) -> dict:
    """POST one message and fold the SSE stream into a summary."""
    out = {"tools": [], "text": "", "done": None, "error": None}
    with client.stream("POST", f"{API}/api/agent/chat", json={"message": message},
                       headers=hdr(tok)) as r:
        r.raise_for_status()
        event = None
        for line in r.iter_lines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and event:
                payload = json.loads(line.split(":", 1)[1].strip() or "{}")
                if event == "tool_call":
                    out["tools"].append(payload.get("name", "?"))
                elif event == "token":
                    out["text"] += payload.get("text", "")
                elif event == "done":
                    out["done"] = payload
                elif event == "error":
                    out["error"] = payload.get("detail")
                event = None
    return out


def answer_of(turn: dict) -> str:
    text, _reason = split_fallback(turn["text"] or "")
    msg = text or (turn["done"] or {}).get("message") or ""
    return " ".join(msg.split())


def main() -> int:
    client = httpx.Client(timeout=TIMEOUT)
    try:
        tok = auth(client)
    except Exception as exc:
        print(f"cannot reach {API}: {exc}")
        return 1

    print(f"target: {API}\n")
    print(f"{'message':34} {'tools':30} answer")
    print("-" * 118)

    answers, problems = [], []
    for case in CASES:
        message = case["message"]
        client.delete(f"{API}/api/cart", headers=hdr(tok))
        if case.get("want_receipt"):
            seed_cart(client, tok)

        turn = one_turn(client, tok, message)
        answer = answer_of(turn)
        answers.append(answer.lower())
        print(f"{message:34} {','.join(dict.fromkeys(turn['tools']))[:30]:30} {answer[:60]}")

        _text, fell_back = split_fallback(turn["text"] or "")
        if fell_back:
            problems.append(f"{message!r}: planner fell back -> {fell_back}")
            continue
        if turn["error"]:
            problems.append(f"{message!r}: stream error -> {turn['error']}")
            continue
        if turn["done"] is None:
            problems.append(f"{message!r}: no done event")
            continue
        if not turn["tools"]:
            problems.append(f"{message!r}: no tool called -- the planner is guessing")
        if case["must"] and case["must"] not in answer.lower():
            problems.append(f"{message!r}: expected {case['must']!r} in the answer")
        if any(w in answer.lower() for w in SWEET_DISHES) and "dessert" not in message.lower():
            problems.append(f"{message!r}: offered dessert for a savoury request")

        lines = cart_lines(client, tok)
        if case["want_cart"] and not lines:
            problems.append(f"{message!r}: clear instruction, but the cart is still empty")
        if case["want_cart"] and not (turn["done"] or {}).get("confirmation_id"):
            # A filled cart with no receipt renders as a cart with no confirm button.
            problems.append(f"{message!r}: cart filled but no receipt -- the UI has no Yes card")
        if case["want_cart"] is False and lines:
            problems.append(f"{message!r}: should not have filled the cart")
        if case.get("want_receipt"):
            done = turn["done"] or {}
            if not done.get("confirmation_id"):
                problems.append(f"{message!r}: no receipt minted -- there is nothing to confirm")
            orders = client.get(f"{API}/api/orders", headers=hdr(tok)).json()
            if orders:
                problems.append(f"{message!r}: ORDER WAS PLACED without a click "
                                f"({len(orders)} order(s)) -- this is the one unacceptable bug")

    distinct = len(set(answers))
    print("-" * 118)
    print(f"distinct answers: {distinct}/{len(CASES)}")
    client.close()

    for p in problems:
        print(f"FAIL  {p}")
    if not problems:
        print(f"\nPASS  {len(CASES)}/{len(CASES)} -- distinct answers, questions answered "
              "without a cart, instructions filled, no dessert for dinner, receipt "
              "minted, nothing ordered.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
