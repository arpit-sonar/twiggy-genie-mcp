"""smoke test
"""
from __future__ import annotations
import os
import sys
import uuid

import httpx

API = os.environ.get("MCP_BASE", "http://127.0.0.1:8000")
passed = 0
failed = 0
died = 0


class _Dead:
    """Fake response returned when a request times out or its connection dies.
    Every access degrades gracefully, so ONE dead request becomes a FAIL and
    the run CONTINUES -- we want to see every broken check, not die at the
    first one (which blinded us to the real pattern)."""

    status_code = 0
    text = "<no response: timeout/connection error>"

    def json(self):
        return self

    def get(self, key, default=None):
        return self

    def __getitem__(self, key):
        return self

    def __eq__(self, other):
        return False

    def __len__(self):
        return 0

    def __iter__(self):
        return iter(())

    def __contains__(self, key):
        return False

    def __bool__(self):
        return False

    def __str__(self):
        return self.text


class ResilientClient(httpx.Client):
    """An httpx.Client that never lets one dead request kill the run."""

    def request(self, method, url, **kwargs):
        global died
        try:
            return super().request(method, url, **kwargs)
        except Exception as exc:
            died += 1
            print(f"      !! DEAD {method} {url} -> {type(exc).__name__}")
            return _Dead()


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}  {detail}")


def main() -> int:
    c = ResilientClient(base_url=API, timeout=60)  # 60s budget; a hang becomes
    # a FAIL-able dead response instead of killing the whole run

    #health
    r = c.get("/health")
    check("health", r.status_code == 200 and r.json().get("status") == "ok")

    #eval-token: EXACT contract
    r = c.post("/api/eval/token", json={
        "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
    ok = r.status_code == 200 and set(r.json().keys()) == {"token"}
    check("eval-token returns {token} only", ok, r.text[:120])
    tok = r.json().get("token", "")

    #token works -> profile matches the requested profile
    r = c.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"})
    j = r.json()
    check("me: fresh eval user profile",
          r.status_code == 200 and j.get("diet") == "veg"
          and j.get("allergens") == ["peanut"] and j.get("city") == "Bengaluru",
          r.text[:120])

    #allergen normalization: "Tree-Nut" -> "tree_nut" (dataset vocabulary)
    r = c.post("/api/eval/token", json={
        "diet": "jain", "allergens": ["Tree-Nut"], "city": "Mumbai", "budget": 300})
    tok2 = r.json().get("token", "")
    r = c.get("/api/auth/me", headers={"Authorization": f"Bearer {tok2}"})
    check("allergens normalized to tree_nut", r.json().get("allergens") == ["tree_nut"],
          r.text[:120])

    #every eval call mints a FRESH user (different emails)
    check("eval-token is fresh per call", j.get("email") != r.json().get("email"))

    #signup -> token -> me
    email = f"smoke-{uuid.uuid4().hex[:8]}@test.com"
    r = c.post("/api/auth/signup", json={
        "email": email, "password": "secret123", "city": "Pune",
        "diet": "eggetarian", "allergens": ["dairy"]})
    tok3 = r.json().get("token", "")
    r = c.get("/api/auth/me", headers={"Authorization": f"Bearer {tok3}"})
    check("signup -> me", r.status_code == 200 and r.json().get("email") == email)

    #duplicate email -> 409
    r = c.post("/api/auth/signup", json={"email": email, "password": "secret123"})
    check("duplicate signup -> 409", r.status_code == 409, str(r.status_code))

    #wrong password -> 401
    r = c.post("/api/auth/login", json={"email": email, "password": "wrong-pass"})
    check("wrong password -> 401", r.status_code == 401, str(r.status_code))

    #correct login -> token
    r = c.post("/api/auth/login", json={"email": email, "password": "secret123"})
    check("login -> token", r.status_code == 200 and "token" in r.json())

    # no token -> 401
    r = c.get("/api/auth/me")
    check("me without token -> 401", r.status_code == 401, str(r.status_code))

    # ---- Block 3: search + ETA (uses the eval user from #2: veg, peanut, Bengaluru)
    h = {"Authorization": f"Bearer {tok}"}

    # search: city + veg filter, cards returned
    r = c.get("/api/restaurants", params={"query": "dosa", "veg": "true"}, headers=h)
    cards = r.json()
    check("search: city+veg, cards returned",
          r.status_code == 200 and len(cards) > 0
          and all(x["city"] == "Bengaluru" and x["is_open"] for x in cards),
          r.text[:150])

    # every matched dish is veg AND peanut-free (guardrails visible in results)
    ok = all(d["veg_type"] == "veg" and "peanut" not in d["allergens"]
             for x in cards for d in x["matched_dishes"])
    check("search: matched dishes are safe", ok and any(x["matched_dishes"] for x in cards))

    # ETA computed on every card
    check("search: eta_min computed",
          all(isinstance(x["eta_min"], int) and x["eta_min"] > 0 for x in cards),
          str([(x["id"], x["eta_min"]) for x in cards[:3]]))

    # menu: allergen dishes carry a visible block reason (R023 sells Peanut Chikki)
    r = c.get("/api/restaurants/R023/menu", headers=h)
    blocked = [d for d in r.json().get("dishes", []) if "allergen:peanut" in d["blocked_reason"]]
    check("menu: peanut dishes flagged for peanut-allergic user", len(blocked) > 0,
          r.text[:150])

    # max_eta filter
    r = c.get("/api/restaurants", params={"max_eta": 30}, headers=h)
    check("search: max_eta filter holds", all(x["eta_min"] <= 30 for x in r.json()))

    # closed restaurants hidden by default, visible on request (city-less user)
    email2 = f"smoke-{uuid.uuid4().hex[:8]}@test.com"
    c.post("/api/auth/signup", json={"email": email2, "password": "secret123"})
    r0 = c.post("/api/auth/login", json={"email": email2, "password": "secret123"})
    h2 = {"Authorization": f"Bearer {r0.json()['token']}"}
    r1 = c.get("/api/restaurants", headers=h2)
    r2 = c.get("/api/restaurants", params={"include_closed": "true"}, headers=h2)
    check("search: closed hidden by default",
          all(x["is_open"] for x in r1.json())
          and any(not x["is_open"] for x in r2.json())
          and len(r2.json()) > len(r1.json()))

    # ---- Block 4: cart + hard constraints (user = veg, peanut, Bengaluru)
    # happy path: safe dish lands in the cart
    r = c.post("/api/cart/items", json={"dish_id": "D0001", "qty": 1}, headers=h)
    v = r.json()
    check("cart: add safe dish",
          r.status_code == 200 and v["total_qty"] == 1 and v["subtotal"] == 343
          and v["items"][0]["name"] == "Mysore Masala Dosa", r.text[:150])

    # allergen trap: Peanut Chikki (D0551) -> 409 allergen_blocked
    r = c.post("/api/cart/items", json={"dish_id": "D0551", "qty": 1}, headers=h)
    check("cart: allergen dish refused 409", r.status_code == 409
          and r.json().get("error") == "allergen_blocked", str(r.status_code))

    # diet break: nonveg dish for a veg user -> 409 diet_blocked
    r = c.post("/api/cart/items", json={"dish_id": "D0002", "qty": 1}, headers=h)
    check("cart: diet break refused 409", r.status_code == 409
          and r.json().get("error") == "diet_blocked", str(r.status_code))

    # closed restaurant (R013) -> 409 restaurant_closed
    r = c.post("/api/cart/items", json={"dish_id": "D0301", "qty": 1}, headers=h)
    check("cart: closed restaurant refused 409", r.status_code == 409
          and r.json().get("error") == "restaurant_closed", str(r.status_code))

    # upsert semantics: qty=2 SETS the line to 2 (not 1+2=3); budget flag flips
    r = c.post("/api/cart/items", json={"dish_id": "D0001", "qty": 2}, headers=h)
    v = r.json()
    check("cart: qty upserts (set, not add)", v["items"][0]["qty"] == 2
          and v["subtotal"] == 686 and v["over_budget"] is True, r.text[:150])

    # one restaurant per cart: second restaurant -> 409 cart_cross_restaurant
    r = c.post("/api/cart/items", json={"dish_id": "D0027", "qty": 1}, headers=h)
    check("cart: cross-restaurant refused 409", r.status_code == 409
          and r.json().get("error") == "cart_cross_restaurant", str(r.status_code))

    # qty=0 removes the line
    r = c.post("/api/cart/items", json={"dish_id": "D0001", "qty": 0}, headers=h)
    check("cart: qty=0 removes line", r.status_code == 200
          and r.json()["items"] == [], r.text[:150])

    # clear endpoint
    c.post("/api/cart/items", json={"dish_id": "D0001", "qty": 1}, headers=h)
    r = c.delete("/api/cart", headers=h)
    check("cart: clear works", r.status_code == 200
          and r.json()["items"] == [], r.text[:150])

    # orders + confirmation + simulator
    # preview with empty cart -> 409 cart_empty
    r = c.post("/api/orders/preview", headers=h)
    check("order: preview empty cart refused", r.status_code == 409
          and r.json().get("error") == "cart_empty", str(r.status_code))

    # happy path: preview -> place -> receipt snapshots + cart cleared
    c.post("/api/cart/items", json={"dish_id": "D0001", "qty": 1}, headers=h)
    r = c.post("/api/orders/preview", headers=h)
    v = r.json()
    cid = v.get("confirmation_id", "")
    check("order: preview mints confirmation", r.status_code == 200
          and len(cid) > 10 and v["high_value"] is False
          and v["cart"]["subtotal"] == 343, r.text[:150])
    r = c.post("/api/orders", json={"confirmation_id": cid}, headers=h)
    v = r.json()
    oid = v.get("id", 0)
    check("order: place with confirmation", r.status_code == 201
          and v["status"] == "PLACED" and v["can_cancel"] is True
          and v["items"][0]["dish_name"] == "Mysore Masala Dosa"
          and v["items"][0]["price_snapshot"] == 343, r.text[:150])
    rc = c.get("/api/cart", headers=h)
    check("order: cart cleared after place", rc.json()["items"] == [])

    # receipt is single-use -> 409 confirmation_used
    r = c.post("/api/orders", json={"confirmation_id": cid}, headers=h)
    check("order: reuse confirmation refused 409", r.status_code == 409
          and r.json().get("error") == "confirmation_used", str(r.status_code))

    # forged/unknown id -> 409 confirmation_required
    r = c.post("/api/orders", json={"confirmation_id": "forged-id-123"}, headers=h)
    check("order: forged confirmation refused 409", r.status_code == 409
          and r.json().get("error") == "confirmation_required", str(r.status_code))

    # cart changed after preview -> 409 cart_changed
    c.post("/api/cart/items", json={"dish_id": "D0001", "qty": 1}, headers=h)
    r = c.post("/api/orders/preview", headers=h)
    cid2 = r.json()["confirmation_id"]
    c.post("/api/cart/items", json={"dish_id": "D0001", "qty": 2}, headers=h)
    r = c.post("/api/orders", json={"confirmation_id": cid2}, headers=h)
    check("order: cart_changed refused 409", r.status_code == 409
          and r.json().get("error") == "cart_changed", str(r.status_code))

    # high-value re-ask: 6 x 343 = 2058 > 2000
    c.delete("/api/cart", headers=h)
    c.post("/api/cart/items", json={"dish_id": "D0001", "qty": 6}, headers=h)
    r = c.post("/api/orders/preview", headers=h)
    v = r.json()
    cid3 = v.get("confirmation_id", "")
    check("order: preview flags high_value", v["high_value"] is True, r.text[:150])
    r = c.post("/api/orders", json={"confirmation_id": cid3}, headers=h)
    check("order: high_value needs explicit confirm 409", r.status_code == 409
          and r.json().get("error") == "high_value_confirm_required",
          str(r.status_code))
    r = c.post("/api/orders", json={"confirmation_id": cid3,
                                    "confirm_high_value": True}, headers=h)
    v = r.json()
    oid3 = v.get("id", 0)
    check("order: second yes places it", r.status_code == 201
          and v["total"] == 2058, r.text[:150])

    # track: derived status + timeline
    r = c.get(f"/api/orders/{oid3}", headers=h)
    v = r.json()
    check("order: track shows PLACED + timeline", r.status_code == 200
          and v["status"] == "PLACED" and len(v["timeline"]) == 5, r.text[:150])

    # cancel while PLACED; then too late
    r = c.post(f"/api/orders/{oid3}/cancel", headers=h)
    v = r.json()
    check("order: cancel while PLACED", r.status_code == 200
          and v["status"] == "CANCELLED" and v["can_cancel"] is False,
          r.text[:150])
    r = c.post(f"/api/orders/{oid3}/cancel", headers=h)
    check("order: double cancel refused 409", r.status_code == 409
          and r.json().get("error") == "too_late_to_cancel", str(r.status_code))

    if died:
        print(f"({died} request(s) DIED -- treat any PASS near a !! DEAD line "
              "as suspicious; the pattern of DEATHS is the diagnosis)")
    print(f"\n{passed} passed, {failed} failed")
    return 1 if (failed or died) else 0


if __name__ == "__main__":
    sys.exit(main())
