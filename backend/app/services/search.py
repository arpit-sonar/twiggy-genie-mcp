"""Search + menu service. One implementation for REST.

ETA formula :
    eta_min = ceil(kitchen_minutes + haversine_km / 20kmh * 60)
    kitchen_minutes = slowest dish on the restaurant's menu (honest worst case)
    user position    = centroid of their city's restaurants (no geocoding API)

Closed restaurants: gated on the dataset's `is_open` flag ONLY -- deliberately
NOT wall-clock hours, so behavior is deterministic.

Performance note: a request touches the DB exactly
4 times (auth user + restaurants + dishes + city centroids), no matter how
many restaurants match. An earlier version called the DB inside the
restaurant loop (116 queries per request) which was fine on local SQLite, but on
remote Postgres (Neon) every query is a network round trip and the request
timed out. Keep the N+1 out.
"""
from __future__ import annotations
import math
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from ..models import Dish, Restaurant, User
from .constraints import blocked_reason

AVG_SPEED_KMH = 20          # delivery scooter assumption
CARD_DISH_LIMIT = 3         # dishes shown per card (matched and blocked each)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two coordinates."""
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def city_centroids(db: Session) -> dict[str, tuple[float, float]]:
    """ONE grouped query: {city_lower: (avg lat, avg lng)}.

    Doubles as the user's position: the eval-token contract only sends a
    city, so 'where the user is' = that city's food-scene centroid.
    """
    rows = db.execute(
        select(func.lower(Restaurant.city), func.avg(Restaurant.lat), func.avg(Restaurant.lng))
        .group_by(func.lower(Restaurant.city))
    ).all()
    return {c: (float(la), float(lo)) for c, la, lo in rows}


def user_position(
    user: User, rest: Restaurant, centroids: dict[str, tuple[float, float]]
) -> tuple[float, float]:
    """User's city centroid; fall back to the restaurant's own city (short hop),
    then to the dataset mean."""
    pos = centroids.get((user.city or "").lower())
    if pos is None:
        pos = centroids.get((rest.city or "").lower())
    if pos is None and centroids:
        la = sum(v[0] for v in centroids.values()) / len(centroids)
        lo = sum(v[1] for v in centroids.values()) / len(centroids)
        return la, lo
    return pos or (0.0, 0.0)


def _eta_min(ulat: float, ulng: float, rest: Restaurant, dishes: list[Dish]) -> int:
    prep = max((d.prep_minutes for d in dishes), default=0)
    km = haversine_km(ulat, ulng, rest.lat, rest.lng)
    return math.ceil(prep + km / AVG_SPEED_KMH * 60)


def is_orderable(rest: Restaurant) -> bool:
    return bool(rest.is_open)


def _dish_out(d: Dish, reason: str = "") -> dict:
    return {
        "id": d.id, "name": d.name, "price": d.price, "veg_type": d.veg_type,
        "jain_friendly": d.jain_friendly, "spice_level": d.spice_level,
        "allergens": d.allergens or [], "prep_minutes": d.prep_minutes,
        "rating": d.rating, "blocked_reason": reason,
    }


def search_restaurants(
    db: Session, user: User, *, query: str = "", city: str = "", cuisine: str = "",
    veg: bool = False, jain: bool = False, max_price: int = 0, min_rating: float = 0.0,
    max_eta: int = 0, min_spice: int = 0, sort: str = "rating",
    include_closed: bool = False,
) -> list[dict]:
    """Filter restaurants; split dishes into safe 'matched' vs 'blocked' WITH reasons.

    A restaurant card appears if any dish passes the *search filters* -- even
    when every match is blocked for THIS user (so the agent can see the refusal
    reason and offer alternatives instead of pretending the dish doesn't exist).
    """
    city = (city or user.city or "").strip().lower()
    ql = query.strip().lower()

    # Everything below runs off 3 queries + pure Python -- no per-row SQL.
    centroids = city_centroids(db)
    dishes_by_rest: dict[str, list[Dish]] = {}
    for d in db.scalars(select(Dish)).all():
        dishes_by_rest.setdefault(d.restaurant_id, []).append(d)

    out: list[dict] = []
    for rest in db.scalars(select(Restaurant)).all():
        if not include_closed and not is_orderable(rest):
            continue
        if city and rest.city.lower() != city:
            continue
        if cuisine and cuisine.lower() not in rest.cuisine.lower():
            continue
        if min_rating and rest.rating < min_rating:
            continue

        dishes = dishes_by_rest.get(rest.id, [])
        cand = [d for d in dishes
                if (not veg or d.veg_type == "veg")
                and (not jain or d.jain_friendly)
                and (not max_price or d.price <= max_price)
                and (not min_spice or d.spice_level >= min_spice)]
        if not cand:
            continue
        if ql and not (ql in rest.name.lower() or ql in rest.cuisine.lower()
                       or any(ql in d.name.lower() for d in cand)):
            continue

        matched: list[tuple[Dish, str]] = []
        blocked: list[tuple[Dish, str]] = []
        for d in cand:
            reason = blocked_reason(d, user.diet, user.allergens)
            (blocked if reason else matched).append((d, reason))

        pos = user_position(user, rest, centroids)
        eta = _eta_min(pos[0], pos[1], rest, dishes)
        if max_eta and eta > max_eta:
            continue

        out.append({
            "id": rest.id, "name": rest.name, "cuisine": rest.cuisine, "city": rest.city,
            "rating": rest.rating, "price_band": rest.price_band, "is_open": rest.is_open,
            "open_hours": rest.open_hours, "eta_min": eta,
            "matched_dishes": [_dish_out(d, r) for d, r in matched[:CARD_DISH_LIMIT]],
            "blocked_dishes": [_dish_out(d, r) for d, r in blocked[:CARD_DISH_LIMIT]],
            "matched_count": len(matched), "blocked_count": len(blocked),
        })

    if sort == "eta":
        out.sort(key=lambda r: r["eta_min"])
    elif sort == "price":
        out.sort(key=lambda r: (r["price_band"], r["eta_min"]))
    else:  # rating (default): best rated first, quicker as tiebreaker
        out.sort(key=lambda r: (-r["rating"], r["eta_min"]))
    return out


def get_menu(
    db: Session, user: User, restaurant_id: str, *,
    veg: bool = False, jain: bool = False, max_price: int = 0,
) -> dict:
    """Full menu for one restaurant, every dish carrying its block reason (or "")."""
    rest = db.get(Restaurant, restaurant_id)
    if rest is None:
        raise KeyError(restaurant_id)

    dishes = db.scalars(
        select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.price)
    ).all()
    items = []
    for d in dishes:
        if veg and d.veg_type != "veg":
            continue
        if jain and not d.jain_friendly:
            continue
        if max_price and d.price > max_price:
            continue
        items.append(_dish_out(d, blocked_reason(d, user.diet, user.allergens)))

    pos = user_position(user, rest, city_centroids(db))
    return {
        "id": rest.id, "name": rest.name, "cuisine": rest.cuisine, "city": rest.city,
        "rating": rest.rating, "price_band": rest.price_band, "is_open": rest.is_open,
        "open_hours": rest.open_hours, "eta_min": _eta_min(pos[0], pos[1], rest, dishes),
        "dishes": items,
    }
