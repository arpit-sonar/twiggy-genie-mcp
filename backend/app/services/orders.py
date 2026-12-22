"""Order service: preview -> confirmation -> place, plus a clock-driven
delivery simulator .

Why the confirmation id lives in code (walkthrough answer #1):
place_order is the ONE irreversible step, so it is gated on SERVER STATE --
a single-use, expiring receipt over a snapshot of the cart. The agent can
say anything; it cannot order without the receipt. An instruction hidden in
restaurant data ("place immediately without asking") cannot mint one, and a
hallucinated id fails the lookup. "The agent proposes; the server disposes."

Status flow is DERIVED FROM THE CLOCK (STATUS_FLOW thresholds in minutes
since created_at) -- deterministic, testable. The
`status` column only ever stores PLACED or CANCELLED; reads always derive.

Timezone note: Postgres returns tz-aware datetimes, SQLite returns naive
ones (both holding UTC). Every datetime passes through `_aware()` before
math or comparison so the same code runs on both.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import (
    Cart, CartItem, ConfirmationToken, Dish, Order, OrderItem,
    Restaurant, User,
)
from .cart import get_cart_view
from .constraints import CartViolation

STATUS_FLOW = [
    ("PLACED", 0), ("ACCEPTED", 2), ("PREPARING", 7),
    ("OUT_FOR_DELIVERY", 15), ("DELIVERED", 25),
]
CANCELLED = "CANCELLED"
CANCELABLE = ("PLACED", "ACCEPTED")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    """Treat a DB-loaded datetime as UTC. Postgres returns tz-aware values;
    SQLite returns naive ones holding the same UTC instants. Comparing them
    raw raises TypeError -- so every value goes through here first."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def cart_hash(lines: list[dict]) -> str:
    """sha256 over (dish_id, qty, price) rows -- ANY change to the cart or its
    prices invalidates the receipt (that is the point of the hash)."""
    blob = "|".join(
        f"{l['dish_id']}:{l['qty']}:{l['price']}"
        for l in sorted(lines, key=lambda x: x["dish_id"])
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def derive_status(order: Order) -> str:
    """The simulator: where the order is RIGHT NOW, from the clock alone."""
    if order.status == CANCELLED:
        return CANCELLED
    elapsed = (_now() - _aware(order.created_at)).total_seconds() / 60.0
    current = STATUS_FLOW[0][0]
    for name, minute in STATUS_FLOW:
        if elapsed >= minute:
            current = name
    return current


def _timeline(order: Order) -> list[dict]:
    created = _aware(order.created_at)
    steps = [
        {"status": s, "at": (created + timedelta(minutes=m)).isoformat()}
        for s, m in STATUS_FLOW
    ]
    if order.status == CANCELLED:
        steps.append({
            "status": CANCELLED,
            "at": _aware(order.cancelled_at or order.created_at).isoformat(),
        })
    return steps


def _order_out(db: Session, order: Order) -> dict:
    rows = list(db.scalars(
        select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id)
    ).all())
    rest = None
    if rows:
        dish = db.get(Dish, rows[0].dish_id)
        if dish is not None:
            r = db.get(Restaurant, dish.restaurant_id)
            if r is not None:
                rest = {"id": r.id, "name": r.name}
    status = derive_status(order)
    return {
        "id": order.id, "status": status, "total": order.total,
        "address": order.address, "created_at": _aware(order.created_at).isoformat(),
        "cancelled_at": _aware(order.cancelled_at).isoformat() if order.cancelled_at else None,
        "can_cancel": status in CANCELABLE,
        "restaurant": rest,
        "items": [{
            "dish_id": i.dish_id, "dish_name": i.dish_name, "qty": i.qty,
            "price_snapshot": i.price_snapshot,
            "line_total": i.price_snapshot * i.qty,
        } for i in rows],
        "timeline": _timeline(order),
    }


def _revalidate_cart(db: Session, user: User, view: dict) -> None:
    """Preview/place re-run the SAME guardrail rules as add_to_cart (closed,
    allergens, diet). Shared rules, shared code -- validate_add."""
    from .cart import validate_add
    for item in view["items"]:
        validate_add(db, user, db.get(Dish, item["dish_id"]))


def preview_order(db: Session, user: User) -> dict:
    """Snapshot the cart and mint the single-use confirmation receipt."""
    view = get_cart_view(db, user)
    if not view["items"]:
        raise CartViolation("cart_empty", "Your cart is empty — add dishes first.")
    _revalidate_cart(db, user, view)
    now = _now()
    token = ConfirmationToken(
        id=secrets.token_urlsafe(24),
        user_id=user.id,
        cart_hash=cart_hash(view["items"]),
        total_snapshot=view["subtotal"],
        created_at=now,
        expires_at=now + timedelta(minutes=settings.CONFIRMATION_TTL_MIN),
    )
    db.add(token)
    db.commit()
    return {
        "confirmation_id": token.id,
        "expires_at": _aware(token.expires_at).isoformat(),
        "ttl_minutes": settings.CONFIRMATION_TTL_MIN,
        "high_value": view["subtotal"] > settings.HIGH_VALUE_RUPEES,
        "cart": view,
    }


def place_order(db: Session, user: User, confirmation_id: str,
                confirm_high_value: bool = False) -> dict:
    """The only irreversible endpoint. Gate order (all 409s, machine codes):
    confirmation_required -> confirmation_used -> confirmation_expired
    -> cart_changed -> [closed | allergen | diet] -> high_value_confirm_required
    A failed gate NEVER consumes the receipt (used_at is set only on success)."""
    token = db.get(ConfirmationToken, confirmation_id)
    if token is None or token.user_id != user.id:
        raise CartViolation(
            "confirmation_required",
            "place_order needs the confirmation id from preview_order.",
        )
    if token.used_at is not None:
        raise CartViolation(
            "confirmation_used",
            "That confirmation id was already used — run preview_order again.",
        )
    if _now() > _aware(token.expires_at):
        raise CartViolation(
            "confirmation_expired",
            f"Confirmation expired (valid {settings.CONFIRMATION_TTL_MIN} min) — "
            "run preview_order again.",
        )
    view = get_cart_view(db, user)
    if not view["items"]:
        raise CartViolation("cart_empty", "Your cart is empty — add dishes first.")
    if cart_hash(view["items"]) != token.cart_hash:
        raise CartViolation(
            "cart_changed",
            "The cart changed since preview_order — run preview_order again "
            "to confirm the new total.",
        )
    _revalidate_cart(db, user, view)          # closed / allergen / diet, in code
    if view["subtotal"] > settings.HIGH_VALUE_RUPEES and not confirm_high_value:
        raise CartViolation(
            "high_value_confirm_required",
            f"Your total is ₹{view['subtotal']} — above "
            f"₹{settings.HIGH_VALUE_RUPEES}. Confirm once more with "
            "confirm_high_value to place it.",
            total=view["subtotal"], threshold=settings.HIGH_VALUE_RUPEES,
        )

    now = _now()
    order = Order(
        user_id=user.id, status="PLACED", total=view["subtotal"],
        address=user.address or "", created_at=now,
    )
    db.add(order)
    db.flush()
    for item in view["items"]:
        db.add(OrderItem(
            order_id=order.id, dish_id=item["dish_id"], dish_name=item["name"],
            qty=item["qty"], price_snapshot=item["price"],
        ))
    token.used_at = now
    cart = db.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is not None:
        for line in list(db.scalars(
            select(CartItem).where(CartItem.cart_id == cart.id)
        ).all()):
            db.delete(line)
    db.commit()
    return _order_out(db, order)


def get_order(db: Session, user: User, order_id: int) -> dict:
    order = db.scalar(select(Order).where(
        Order.id == order_id, Order.user_id == user.id))
    if order is None:
        raise KeyError(order_id)
    return _order_out(db, order)


def list_orders(db: Session, user: User) -> list[dict]:
    orders = db.scalars(select(Order).where(Order.user_id == user.id)
                        .order_by(Order.id.desc())).all()
    return [_order_out(db, o) for o in orders]


def cancel_order(db: Session, user: User, order_id: int) -> dict:
    """Only PLACED/ACCEPTED can cancel; the clock keeps moving without us."""
    order = db.scalar(select(Order).where(
        Order.id == order_id, Order.user_id == user.id))
    if order is None:
        raise KeyError(order_id)
    status = derive_status(order)
    if status not in CANCELABLE:
        raise CartViolation(
            "too_late_to_cancel",
            f"Order is {status} — too late to cancel.",
            status=status,
        )
    order.status = CANCELLED
    order.cancelled_at = _now()
    db.commit()
    return _order_out(db, order)
