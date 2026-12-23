"""the MCP bridge (Streamable HTTP at /mcp).

"""
from __future__ import annotations

from contextvars import ContextVar

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.types import ASGIApp, Receive, Scope, Send

from .auth import decode_token
from .db import SessionLocal
from .models import User
from .services import orders as orders_svc
from .services.cart import get_cart_view, upsert_item
from .services.constraints import CartViolation
from .services.search import get_menu as get_menu_svc
from .services.search import search_restaurants as search_svc

mcp = FastMCP("Twiggy Genie")

_current_user_id: ContextVar[int | None] = ContextVar("mcp_user_id", default=None)


class BearerAuthMiddleware:
    """Resolve the bearer token ONCE per request into a contextvar.

    The MCP protocol carries auth in ordinary HTTP headers, so this ASGI
    layer is the standard place to check it, tools then run inside the
    request's context and read `_current_user_id`.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in scope.get("headers", [])
            }
            authz = headers.get("authorization", "")
            token = authz.removeprefix("Bearer ").strip() if authz else ""
            _current_user_id.set(decode_token(token) if token else None)
        await self.app(scope, receive, send)


def _call(fn, *args, **kwargs):
    """Run one service call as the authenticated user.

    CartViolation codes surface VERBATIM (`allergen_blocked: ...`) -- the
    agent's refusal vocabulary is identical on both doors.
    """
    user_id = _current_user_id.get()
    if user_id is None:
        raise ToolError(
            "missing_or_invalid_token: send Authorization: Bearer <eval-token> "
            "on every request (mint one via POST /api/eval/token, see README)"
        )
    db = SessionLocal()
    try:
        user = db.get(User, user_id)
        if user is None:
            raise ToolError("missing_or_invalid_token: unknown user")
        return fn(db, user, *args, **kwargs)
    except CartViolation as e:
        raise ToolError(f"{e.code}: {e.detail}")
    except KeyError as e:
        raise ToolError(f"not_found: {e}")
    finally:
        db.close()


# The EXACT eight tools from the brief.
@mcp.tool()
def search_restaurants(
    query: str = "", city: str = "", cuisine: str = "", veg: bool = False,
    jain: bool = False, max_price: int = 0, min_rating: float = 0.0,
    max_eta: int = 0, min_spice: int = 0, sort: str = "rating",
    include_closed: bool = False,
) -> dict:
    """Search restaurants for THIS user's profile. Each card carries safe
    `matched_dishes` and `blocked_dishes` WITH reasons (e.g. "allergen:peanut")
    so you can explain refusals and offer substitutes instead of hiding them.
    `eta_min` = slowest dish prep + travel at 20 km/h from the user's city.
    Prefer sort='rating'; use max_eta to honour 'arrives in N minutes'."""
    return {
        "restaurants": _call(
            search_svc, query=query, city=city, cuisine=cuisine, veg=veg,
            jain=jain, max_price=max_price, min_rating=min_rating,
            max_eta=max_eta, min_spice=min_spice, sort=sort,
            include_closed=include_closed,
        )
        or []
    }


@mcp.tool()
def get_menu(
    restaurant_id: str, veg: bool = False, jain: bool = False, max_price: int = 0,
) -> dict:
    """Full menu of one restaurant. Every dish carries `blocked_reason`
    ("" = safe for this user; otherwise e.g. "allergen:peanut; diet:veg").
    Call this to explain why a requested dish must be refused."""
    return _call(get_menu_svc, restaurant_id, veg=veg, jain=jain, max_price=max_price)


@mcp.tool()
def add_to_cart(dish_id: str, qty: int = 1) -> dict:
    """Add or EDIT a cart line. This SETS the quantity (not increments):
    qty=2 means 'make it two'; qty=0 removes the line. Refuses unsafe or
    impossible adds with codes: restaurant_closed, allergen_blocked,
    diet_blocked, cart_cross_restaurant. Returns the full cart view."""
    return _call(upsert_item, dish_id, qty)


@mcp.tool()
def view_cart() -> dict:
    """Show the cart: priced lines, restaurant, order-level eta_min, subtotal
    and `over_budget` (true when the user's budget is exceeded). Always show
    this before previewing an order."""
    return _call(get_cart_view)


@mcp.tool()
def preview_order() -> dict:
    """Freeze the cart and mint the single-use confirmation receipt
    (`confirmation_id`, valid 10 minutes). `high_value: true` means the total
    exceeds 2000 rupees and you MUST ask the user for an explicit second yes
    before calling place_order with confirm_high_value=true."""
    return _call(orders_svc.preview_order)


@mcp.tool()
def place_order(confirmation_id: str, confirm_high_value: bool = False) -> dict:
    """Place the order -- ONLY with the confirmation_id from preview_order.
    Never invent one; never place without the user's explicit yes. Errors:
    confirmation_required, confirmation_used, confirmation_expired,
    cart_changed, high_value_confirm_required. On success returns the order
    (items are price snapshots; status is derived from the clock)."""
    return _call(orders_svc.place_order, confirmation_id, confirm_high_value)


@mcp.tool()
def track_order(order_id: int) -> dict:
    """Track one order: derived status (PLACED -> ACCEPTED -> PREPARING ->
    OUT_FOR_DELIVERY -> DELIVERED, or CANCELLED), items, timeline, can_cancel."""
    return _call(orders_svc.get_order, order_id)


@mcp.tool()
def cancel_order(order_id: int) -> dict:
    """Cancel one of the user's orders. Only possible while PLACED or ACCEPTED;
    later stages return too_late_to_cancel."""
    return _call(orders_svc.cancel_order, order_id)