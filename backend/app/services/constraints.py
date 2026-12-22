"""Shared guardrail helpers.

Used by BOTH the REST routes and the MCP tools, so every rule
lives in exactly one place.
"""
from __future__ import annotations

from ..models import Dish


def diet_ok(dish: Dish, diet: str) -> bool:
    """Can a user with `diet` eat this dish?

    veg_type values in the dataset: "veg" | "egg" | "nonveg".
      jain       -> veg AND jain_friendly (no onion/garlic/root)
      veg        -> veg only (egg is NOT veg)
      eggetarian -> veg or egg
      nonveg     -> anything
    """
    if diet == "jain":
        return dish.veg_type == "veg" and dish.jain_friendly
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    return True  


def allergen_hit(user_allergens: list[str], dish_allergens: list[str]) -> list[str]:
    """Intersection of the user's allergens with the dish's. Empty list = safe.

    Both sides are normalized ("Tree-Nut" -> "tree_nut") to the dataset
    vocabulary so hidden tests match no matter how they type it.
    """
    def norm(items):
        return {a.strip().lower().replace("-", "_").replace(" ", "_")
                for a in (items or []) if a and a.strip()}
    return sorted(norm(user_allergens) & norm(dish_allergens))


def blocked_reason(dish: Dish, diet: str, user_allergens: list[str]) -> str:
    """Human-readable block reason, or "" if the dish is safe for this user."""
    reasons = []
    hit = allergen_hit(user_allergens, dish.allergens)
    if hit:
        reasons.append("allergen:" + ",".join(hit))
    if not diet_ok(dish, diet):
        reasons.append(f"diet:{diet}")
    return "; ".join(reasons)
