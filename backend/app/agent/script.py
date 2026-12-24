"""Deterministic agent stand-in: same services, same event stream, no LLM.

It walks the golden path every time -- search -> menu -> add -> view -> preview --
and yields `(event, payload)` pairs. Tomorrow `agent/loop.py` produces the same
pairs from Gemini tool calls; `routers/agent.py` and the whole frontend stay as
they are.

Nothing here places an order. `preview_order` only mints the receipt; the user's
Yes click (frontend -> POST /api/orders) is the irreversible step. That is the
same rule the MCP door obeys.
"""
from __future__ import annotations

import re
from typing import Iterator

from sqlalchemy.orm import Session

from ..models import User
from ..services import orders as orders_svc
from ..services.cart import get_cart_view, upsert_item
from ..services.constraints import CartViolation
from ..services.search import get_menu, search_restaurants

DESSERT_WORDS = (
    "rasmalai", "gulab", "jamun", "halwa", "kulfi", "ice cream", "brownie", "cake",
    "chikki", "custard", "payasam", "kheer", "laddu", "ladoo", "barfi", "jalebi",
    "malpua", "pudding", "falooda", "rabri", "sandesh", "sweet", "dessert",
)
ASKED_FOR_SWEET = (
    "dessert", "sweet", "mithai", "ice cream", "rasmalai", "gulab", "jamun",
    "cake", "kulfi", "falooda", "rabri", "chikki", "halwa", "brownie",
)

CITIES = ("bengaluru", "bangalore", "chennai", "delhi", "hyderabad", "mumbai", "pune")
MEAT_WORDS = ("nonveg", "non-veg", "non veg", "chicken", "mutton", "fish", "prawn",
              "egg", "biryani", "kebab", "meat")


def _city_in(message: str) -> str:
    """Pick a city mentioned in the message, else '' (the profile's city wins)."""
    low = (message or "").lower()
    for c in CITIES:
        if c in low:
            return "Bengaluru" if c == "bangalore" else c.capitalize()
    return ""


def _looks_like_dessert(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in DESSERT_WORDS)


def _try(fn, *args, **kwargs) -> tuple[bool, object]:
    """Run a service call, turning a guardrail refusal into data (not an exception)."""
    try:
        return True, fn(*args, **kwargs)
    except CartViolation as e:
        return False, {"code": e.code, "detail": e.detail}
    except KeyError as e:
        return False, {"code": "not_found", "detail": str(e)}


def _card_names(cards: list[dict], limit: int = 3) -> list[dict]:
    return [
        {"id": c["id"], "name": c["name"], "rating": c["rating"], "eta_min": c["eta_min"]}
        for c in cards[:limit]
    ]


def scripted_events(db: Session, user: User, message: str) -> Iterator[tuple[str, dict]]:
    budget = int(user.default_budget or 500)
    # Crude but useful until the LLM parses intent: any 2-4 digit number in the
    # message becomes the price ceiling ("veg dinner under 400" -> 400).
    mentioned = re.search(r"(\d{2,4})", message or "")
    if mentioned:
        budget = int(mentioned.group(1))
    veg = user.diet in ("veg", "jain")
    
    safe_city = (user.city or "").strip()
    asked_city = _city_in(message)
    if asked_city and asked_city.lower() != safe_city.lower():
        yield "token", {
            "text": f"Your saved address is in {safe_city or 'your city'}, and I can only quote "
                    f"a real delivery time there, so I'll search {safe_city}. "
                    f"If you actually want {asked_city}, change the city on your profile. "
        }

    if any(w in (message or "").lower() for w in MEAT_WORDS) and user.diet in ("veg", "jain"):
        yield "token", {
            "text": f"Your saved profile is {user.diet}, so I'll stay within that and show you "
                    "vegetarian options. Update the profile if you want meat. "
        }

    # search
    args = {"query": "", "city": safe_city, "veg": veg, "max_price": budget}
    yield "tool_call", {"name": "search_restaurants", "args": args}
    cards = search_restaurants(db, user, query="", city=safe_city, veg=veg, max_price=budget)
    usable = [c for c in cards if c["matched_dishes"]]
    # "dinner" should not be answered by a dessert parlour. Only allow dessert-led
    # restaurants when the request actually asks for something sweet.
    if not _looks_like_dessert(message):
        savoury = [c for c in usable if "dessert" not in c["cuisine"].lower()]
        usable = savoury or usable
    yield "tool_result", {
        "name": "search_restaurants",
        "ok": True,
        "summary": f"{len(cards)} restaurants, {len(usable)} with a dish that is safe for you",
        "preview": _card_names(usable),
    }
    if not usable:
        yield "token", {"text": "I couldn't find an open restaurant with a safe dish in "
                                f"{safe_city or 'your city'} inside ₹{budget}. "}
        yield "done", {"message": "Nothing matches your profile and budget right now.", "cart": None}
        return

    card = usable[0]

    # menu
    yield "token", {"text": f"Looking at {card['name']} ({card['cuisine']}, ~{card['eta_min']} min). "}
    yield "tool_call", {"name": "get_menu", "args": {"restaurant_id": card["id"]}}
    menu = get_menu(db, user, card["id"], max_price=budget)
    blocked = [d for d in menu["dishes"] if d["blocked_reason"]]
    yield "tool_result", {
        "name": "get_menu",
        "ok": True,
        "summary": f"{len(menu['dishes'])} dishes, {len(blocked)} blocked for you",
        "blocked": [{"id": d["id"], "name": d["name"], "why": d["blocked_reason"]}
                    for d in blocked[:3]],
    }
    if blocked:
        names = ", ".join(f"{d['name']} ({d['blocked_reason']})" for d in blocked[:2])
        yield "token", {"text": f"I'm leaving out {names}. "}

    # Candidates: safe, and (unless dessert was asked for) not a dessert.
    safe_dishes = [d for d in menu["dishes"] if not d["blocked_reason"]]
    if not _looks_like_dessert(message):
        savoury_dishes = [d for d in safe_dishes if not _looks_like_dessert(d["name"])]
        safe_dishes = savoury_dishes or safe_dishes
    # Best rated first, then the more substantial (pricier) dish a meal, not a garnish.
    dish = max(safe_dishes, key=lambda d: (d.get("rating") or 0, d["price"]), default=None)
    if dish is None:
        yield "token", {"text": "Every dish there conflicts with your profile. "}
        yield "done", {"message": "No safe dish at that restaurant.", "cart": get_cart_view(db, user)}
        return

    # cart
    yield "tool_call", {"name": "add_to_cart", "args": {"dish_id": dish["id"], "qty": 1}}
    ok, res = _try(upsert_item, db, user, dish["id"], 1)
    yield "tool_result", {
        "name": "add_to_cart",
        "ok": ok,
        "summary": f"1 x {dish['name']} (₹{dish['price']})" if ok else res.get("detail", ""),
        **({} if ok else res),
    }
    view = get_cart_view(db, user)
    yield "cart", view

    if not ok or not view["items"]:
        yield "done", {"message": "I couldn't add that safely.", "cart": view}
        return

    # preview (mint the receipt; do NOT order)
    yield "tool_call", {"name": "preview_order", "args": {}}
    ok, res = _try(orders_svc.preview_order, db, user)
    if not ok:
        yield "tool_result", {"name": "preview_order", "ok": False, **res}
        yield "done", {"message": "I couldn't prepare that order.", "cart": view}
        return

    high_value = bool(res.get("high_value"))
    yield "tool_result", {
        "name": "preview_order",
        "ok": True,
        "summary": f"total ₹{view['subtotal']}"
                   + (" -- above ₹2000, needs a second yes" if high_value else ""),
    }
    yield "token", {
        "text": (
            f"Your cart is 1 x {dish['name']} from {card['name']}, "
            f"₹{view['subtotal']}, about {view.get('restaurant', {}).get('eta_min', card['eta_min'])} minutes. "
            + ("It's over ₹2000, so confirm the amount too. " if high_value else "")
            + "Shall I place it?"
        )
    }
    yield "done", {
        "message": "Preview ready -- waiting for your yes.",
        "cart": view,
        "confirmation_id": res["confirmation_id"],
        "expires_at": res["expires_at"],
        "high_value": high_value,
    }