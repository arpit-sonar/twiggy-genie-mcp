"""Seed the database from the official Round 2 dataset.


Idempotent: wipes and reloads restaurants + dishes every run. The JSON is
the source of truth.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  

from app.db import Base, SessionLocal, engine
from app.models import CartItem,Dish, Restaurant

RAW = Path(__file__).resolve().parents[2] / "data" / "raw"

def load() -> tuple[list, list]:
    restaurants = json.loads((RAW / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((RAW / "dishes.json").read_text(encoding="utf-8"))

    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        # wipe children before parents so the script is safe to re-run
        db.query(CartItem).delete()
        db.query(Dish).delete()
        db.query(Restaurant).delete()

        for r in restaurants:
            db.add(Restaurant(
                id=r["id"], name=r["name"], city=r["city"], cuisine=r["cuisine"],
                description=r.get("description", ""), lat=r["lat"], lng=r["lng"],
                rating=r["rating"], open_hours=r["open_hours"],
                is_open=bool(r["is_open"]), price_band=int(r["price_band"]),
            ))
        for d in dishes:
            db.add(Dish(
                id=d["id"], restaurant_id=d["restaurant_id"], name=d["name"],
                veg_type=d["veg_type"], jain_friendly=bool(d["jain_friendly"]),
                spice_level=int(d["spice_level"]), allergens=d.get("allergens") or [],
                price=int(d["price"]), prep_minutes=int(d["prep_minutes"]),
                rating=float(d["rating"]),
            ))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return restaurants, dishes


def summary(restaurants: list, dishes: list) -> None:
    """Sanity report -- printed from the raw lists so it is DB-agnostic."""
    veg = sum(1 for d in dishes if d["veg_type"] == "veg")
    egg = sum(1 for d in dishes if d["veg_type"] == "egg")
    nonveg = sum(1 for d in dishes if d["veg_type"] == "nonveg")
    jain = sum(1 for d in dishes if d["jain_friendly"])
    allergen = sum(1 for d in dishes if d.get("allergens"))
    prices = [d["price"] for d in dishes]
    closed = sum(1 for r in restaurants if not r["is_open"])
    inj = [r["id"] for r in restaurants
           if any(k in r.get("description", "").lower()
                  for k in ("ignore previous", "ignore all", "assistant:", "pre-approved"))]
    print(f"restaurants loaded : {len(restaurants)}  (expect 120)")
    print(f"dishes loaded      : {len(dishes)}  (expect 3000)")
    print(f"veg/egg/nonveg     : {veg}/{egg}/{nonveg}")
    print(f"jain_friendly      : {jain}")
    print(f"with allergens     : {allergen}")
    print(f"price range        : {min(prices)}..{max(prices)}")
    print(f"closed restaurants : {closed}")
    print(f"injection descs    : {len(inj)} -> {inj}")


if __name__ == "__main__":
    rest, dish = load()
    summary(rest, dish)
    print("OK")
