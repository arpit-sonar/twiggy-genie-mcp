"""Order routes. Same error vocabulary as the cart: 409 -> {"error": code}."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..db import get_db
from ..models import User
from ..schemas import OrderOut, PlaceIn, PreviewOut
from ..services.constraints import CartViolation
from ..services.orders import (
    cancel_order, get_order, list_orders, place_order, preview_order,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])


def _run(fn, *args):
    try:
        return fn(*args)
    except KeyError:
        raise HTTPException(status_code=404, detail="Order not found")
    except CartViolation as e:
        return JSONResponse(status_code=409, content=e.payload)


@router.post("/preview", response_model=PreviewOut)
def preview(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Snapshot the cart and mint the single-use confirmation receipt."""
    return _run(preview_order, db, user)


@router.post("", response_model=OrderOut, status_code=201)
def place(
    body: PlaceIn,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Place the order. ONLY succeeds with a valid, unexpired, unused
    confirmation id whose cart snapshot still matches."""
    return _run(place_order, db, user, body.confirmation_id, body.confirm_high_value)


@router.get("", response_model=list[OrderOut])
def history(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    return list_orders(db, user)


@router.get("/{order_id}", response_model=OrderOut)
def track(
    order_id: int,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    return _run(get_order, db, user, order_id)


@router.post("/{order_id}/cancel", response_model=OrderOut)
def cancel(
    order_id: int,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    return _run(cancel_order, db, user, order_id)
