"""Restaurant search + menu routes."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..db import get_db
from ..models import User
from ..schemas import MenuOut, RestaurantCard
from ..services.search import get_menu, search_restaurants

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])


@router.get("", response_model=list[RestaurantCard])
def list_restaurants(
    query: str = "",
    city: str = "",
    cuisine: str = "",
    veg: bool = False,
    jain: bool = False,
    max_price: int = Query(0, ge=0),
    min_rating: float = Query(0.0, ge=0, le=5),
    max_eta: int = Query(0, ge=0),
    min_spice: int = Query(0, ge=0, le=5),
    sort: str = "rating",
    include_closed: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Search restaurants. Defaults to the user's own city.

    Each card carries safe `matched_dishes` and `blocked_dishes` WITH reasons,
    so a refusal (allergen/diet) is visible instead of silently missing.
    """
    return search_restaurants(
        db, user, query=query, city=city, cuisine=cuisine, veg=veg, jain=jain,
        max_price=max_price, min_rating=min_rating, max_eta=max_eta,
        min_spice=min_spice, sort=sort, include_closed=include_closed,
    )


@router.get("/{restaurant_id}/menu", response_model=MenuOut)
def menu(
    restaurant_id: str,
    veg: bool = False,
    jain: bool = False,
    max_price: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Menu of one restaurant. Every dish carries `blocked_reason` ("" = safe)."""
    try:
        return get_menu(db, user, restaurant_id, veg=veg, jain=jain, max_price=max_price)
    except KeyError:
        raise HTTPException(status_code=404, detail="Restaurant not found")
