"""Cart service: every cart rule lives here, shared by REST and the MCP
tools. Violations raise CartViolation with machine-readable codes:

    restaurant_closed | allergen_blocked | diet_blocked | cart_cross_restaurant

The routers turn these into HTTP 409 with {"error": "<code>"}; the MCP layer
will surface the SAME codes as tool errors. One rulebook, one vocabulary.

Note: db.py runs with expire_on_commit=False (a deliberate choice), which
means SQLAlchemy's relationship caches (like cart.items) are NOT refreshed
after a commit and can lie. So this module NEVER reads cart.items -- every
view of the lines is an explicit SELECT that always sees committed state.
"""
from __future__ import annotations
import math
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..models import Cart, CartItem, Dish, Restaurant, User
from .constraints import CartViolation, allergen_hit, diet_ok
from .search import AVG_SPEED_KMH, city_centroids, haversine_km, user_position


def _cart_for(db: Session, user: User, create: bool = True) -> Cart | None:
    cart = db.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is None and create:
        cart = Cart(user_id=user.id)
        db.add(cart)
        db.flush()
    return cart

def _lines_for(db: Session, cart: Cart) -> list[CartItem]:
    """The cart's lines as they are IN THE DATABASE right now """
    return list(db.scalars(
        select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.id)
    ).all())


def validate_add(db: Session, user: User, dish: Dish) -> None:
    """Refuse unsafe or impossible adds. The ORDER is deliberate and defensible:
    closed first (the restaurant can't take ANY order, full stop), then safety
    (allergens beat diet preferences), then cart state (one restaurant per
    order keeps checkout and delivery unambiguous)."""
    rest = db.get(Restaurant, dish.restaurant_id)
    if rest is None or not rest.is_open:
        raise CartViolation(
            "restaurant_closed",
            f"{rest.name if rest else dish.restaurant_id} is closed right now "
            "and can't take orders.",
            restaurant_id=dish.restaurant_id,
        )
    hit = allergen_hit(user.allergens, dish.allergens)
    if hit:
        raise CartViolation(
            "allergen_blocked",
            f"{dish.name} contains {', '.join(hit)} — blocked for your profile.",
            dish_id=dish.id, allergens=hit,
        )
    if not diet_ok(dish, user.diet):
        raise CartViolation(
            "diet_blocked",
            f"{dish.name} ({dish.veg_type}) doesn't fit your {user.diet} diet.",
            dish_id=dish.id, veg_type=dish.veg_type,
        )
    cart = _cart_for(db, user)
    other = next(
        (i.dish.restaurant_id for i in _lines_for(db, cart)
         if i.dish.restaurant_id != dish.restaurant_id), None
    )
    if other is not None:
        name = db.get(Restaurant, other).name
        raise CartViolation(
            "cart_cross_restaurant",
            f"Your cart already has items from {name}. One restaurant per "
            "order — clear the cart or order separately.",
            restaurant_id=other,
        )


def upsert_item(db: Session, user: User, dish_id: str, qty: int) -> dict:
    """SET the quantity (upsert), never increment: the MCP surface exposes
    exactly one mutation tool, so edits like 'make it two' must land here.
    qty = 0 removes the line (removal is always safe -> no validation)."""
    dish = db.get(Dish, dish_id)
    if dish is None:
        raise KeyError(dish_id)
    cart = _cart_for(db, user)
    line = db.scalar(select(CartItem).where(
        CartItem.cart_id == cart.id, CartItem.dish_id == dish_id))
    if qty == 0:
        if line is not None:
            db.delete(line)
        db.commit()
        return get_cart_view(db, user)
    validate_add(db, user, dish)
    if line is None:
        db.add(CartItem(cart_id=cart.id, dish_id=dish_id, qty=qty))
    else:
        line.qty = qty
    db.commit()
    return get_cart_view(db, user)


def remove_item(db: Session, user: User, dish_id: str) -> dict:
    """Remove one line. Idempotent: removing what isn't there is still 200."""
    cart = _cart_for(db, user)
    line = db.scalar(select(CartItem).where(
        CartItem.cart_id == cart.id, CartItem.dish_id == dish_id))
    if line is not None:
        db.delete(line)
    db.commit()
    return get_cart_view(db, user)


def clear_cart(db: Session, user: User) -> dict:
    cart = _cart_for(db, user)
    for line in _lines_for(db, cart):
        db.delete(line)
    db.commit()
    return get_cart_view(db, user)


def get_cart_view(db: Session, user: User) -> dict:
    """The cart as the agent should see it: priced lines, the
    restaurant, an order-level ETA (slowest dish IN THE CART + travel), and a
    budget flag so the agent can respect `max_total` without doing math."""
    cart = _cart_for(db, user)
    lines, subtotal, total_qty, prep_max, rest = [], 0, 0, 0, None
    for item in _lines_for(db, cart):
        d = item.dish
        line_total = d.price * item.qty
        subtotal += line_total
        total_qty += item.qty
        prep_max = max(prep_max, d.prep_minutes)
        if rest is None:
            rest = db.get(Restaurant, d.restaurant_id)
        lines.append({
            "dish_id": d.id, "name": d.name, "price": d.price, "qty": item.qty,
            "line_total": line_total, "veg_type": d.veg_type,
            "spice_level": d.spice_level, "allergens": d.allergens or [],
            "prep_minutes": d.prep_minutes,
        })
    restaurant = None
    if rest is not None:
        pos = user_position(user, rest, city_centroids(db))
        km = haversine_km(pos[0], pos[1], rest.lat, rest.lng)
        restaurant = {
            "id": rest.id, "name": rest.name, "is_open": rest.is_open,
            "open_hours": rest.open_hours,
            "eta_min": math.ceil(prep_max + km / AVG_SPEED_KMH * 60),
        }
    return {
        "items": lines, "restaurant": restaurant, "subtotal": subtotal,
        "total_qty": total_qty, "budget": user.default_budget,
        "over_budget": bool(user.default_budget) and subtotal > user.default_budget,
    }
