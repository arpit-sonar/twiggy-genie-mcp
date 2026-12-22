"""Cart routes. Error bodies are flat and machine-readable:
    409 -> {"error": "<code>", "detail": "...", ...extras}
These are the exact codes the MCP tools will surface as tool errors.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..db import get_db
from ..models import User
from ..schemas import CartItemIn, CartView
from ..services.cart import clear_cart, get_cart_view, remove_item, upsert_item
from ..services.constraints import CartViolation

router = APIRouter(prefix="/api/cart", tags=["cart"])


def _run(fn, *args):
    """Map service outcomes to HTTP: KeyError -> 404, CartViolation -> 409."""
    try:
        return fn(*args)
    except KeyError:
        raise HTTPException(status_code=404, detail="Dish not found")
    except CartViolation as e:
        return JSONResponse(status_code=409, content=e.payload)


@router.get("", response_model=CartView)
def view_cart(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    return get_cart_view(db, user)


@router.post("/items", response_model=CartView)
def add_item(
    body: CartItemIn,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Upsert a cart line. qty sets the quantity; qty=0 removes it."""
    return _run(upsert_item, db, user, body.dish_id, body.qty)


@router.delete("/items/{dish_id}", response_model=CartView)
def remove_item_route(
    dish_id: str,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    return remove_item(db, user, dish_id)


@router.delete("", response_model=CartView)
def clear_cart_route(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    return clear_cart(db, user)
