""" smoke test for auth + eval-token contract.
"""
from __future__ import annotations

import sys
import uuid

import httpx

API = "http://127.0.0.1:8000"

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}  {detail}")


def main() -> int:
    c = httpx.Client(base_url=API, timeout=10)

    r = c.get("/health")
    check("health", r.status_code == 200 and r.json().get("status") == "ok")

    r = c.post("/api/eval/token", json={
        "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
    ok = r.status_code == 200 and set(r.json().keys()) == {"token"}
    check("eval-token returns {token} only", ok, r.text[:120])
    tok = r.json().get("token", "")

    r = c.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"})
    j = r.json()
    check("me: fresh eval user profile",
          r.status_code == 200 and j.get("diet") == "veg"
          and j.get("allergens") == ["peanut"] and j.get("city") == "Bengaluru",
          r.text[:120])

    r = c.post("/api/eval/token", json={
        "diet": "jain", "allergens": ["Tree-Nut"], "city": "Mumbai", "budget": 300})
    tok2 = r.json().get("token", "")
    r = c.get("/api/auth/me", headers={"Authorization": f"Bearer {tok2}"})
    check("allergens normalized to tree_nut", r.json().get("allergens") == ["tree_nut"],
          r.text[:120])

    # every eval call mints a FRESH user (different emails)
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

    # correct login -> token
    r = c.post("/api/auth/login", json={"email": email, "password": "secret123"})
    check("login -> token", r.status_code == 200 and "token" in r.json())

    # no token -> 401
    r = c.get("/api/auth/me")
    check("me without token -> 401", r.status_code == 401, str(r.status_code))

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
