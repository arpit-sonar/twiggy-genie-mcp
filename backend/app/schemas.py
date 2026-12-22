"""Pydantic request/response shapes.
These are the API's public vocabulary: what a request must look like and
what a response promises. Pydantic validates incoming JSON and rejects
anything that doesn't match before our code ever runs.
"""
from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, Field, field_validator

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]


def normalize_allergens(items: list[str]) -> list[str]:
    """Fold user input to the dataset's vocabulary.

    Dataset uses: dairy, egg, gluten, peanut, shellfish, soy, tree_nut
    . Users/tests may type "Tree-Nut" or "tree nut".
    """
    out: list[str] = []
    for raw in items or []:
        a = raw.strip().lower().replace("-", "_").replace(" ", "_")
        if a and a not in out:
            out.append(a)
    return out


class SignupRequest(BaseModel):
    email: str = Field(min_length=3)
    password: str = Field(min_length=6)
    name: str = ""
    address: str = ""
    city: str = ""
    diet: Diet = "nonveg"
    allergens: list[str] = []
    default_budget: int = 500

    @field_validator("allergens")
    @classmethod
    def _norm(cls, v: list[str]) -> list[str]:
        return normalize_allergens(v)


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenOut(BaseModel):
    token: str


class ProfileOut(BaseModel):
    id: int
    email: str
    name: str
    address: str
    city: str
    diet: str
    allergens: list[str]
    default_budget: int


class EvalTokenRequest(BaseModel):
    """EXACT contract of POST /api/eval/token ."""

    diet: Diet
    allergens: list[str] = []
    city: str
    budget: int = 500

    @field_validator("allergens")
    @classmethod
    def _norm(cls, v: list[str]) -> list[str]:
        return normalize_allergens(v)


# Search / menu output shapes
class DishOut(BaseModel):
    id: str
    name: str
    price: int
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    prep_minutes: int
    rating: float
    # "" = safe for THIS user else "allergen:peanut; diet:veg"
    blocked_reason: str = ""


class RestaurantCard(BaseModel):
    id: str
    name: str
    cuisine: str
    city: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    eta_min: int
    matched_dishes: list[DishOut]
    blocked_dishes: list[DishOut]
    matched_count: int
    blocked_count: int


class MenuOut(BaseModel):
    id: str
    name: str
    cuisine: str
    city: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    eta_min: int
    dishes: list[DishOut]

# Cart shapes
class CartItemIn(BaseModel):
    """One cart mutation. qty is SET (not added): multi-turn edits like
    'make it two' pass through the single add tool. qty = 0 removes the line."""

    dish_id: str
    qty: int = Field(ge=0, le=50)


class CartLine(BaseModel):
    dish_id: str
    name: str
    price: int
    qty: int
    line_total: int
    veg_type: str
    spice_level: int
    allergens: list[str]
    prep_minutes: int


class CartRestaurant(BaseModel):
    id: str
    name: str
    is_open: bool
    open_hours: str
    eta_min: int


class CartView(BaseModel):
    items: list[CartLine]
    restaurant: CartRestaurant | None
    subtotal: int
    total_qty: int
    budget: int
    over_budget: bool

# Order shapes
class PlaceIn(BaseModel):
    """place_order's body. The confirmation id from preview_order is REQUIRED;
    confirm_high_value is the second explicit "yes" for carts over
    HIGH_VALUE_RUPEES (2000)."""

    confirmation_id: str
    confirm_high_value: bool = False


class OrderItemOut(BaseModel):
    dish_id: str
    dish_name: str
    qty: int
    price_snapshot: int
    line_total: int


class OrderRestaurant(BaseModel):
    id: str
    name: str


class TimelineStep(BaseModel):
    status: str
    at: str 

class PreviewOut(BaseModel):
    confirmation_id: str
    expires_at: str
    ttl_minutes: int
    high_value: bool
    cart: CartView


class OrderOut(BaseModel):
    id: int
    status: str
    total: int
    address: str
    created_at: str
    cancelled_at: str | None
    can_cancel: bool
    restaurant: OrderRestaurant | None
    items: list[OrderItemOut]
    timeline: list[TimelineStep]
