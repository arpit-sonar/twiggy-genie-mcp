"""Auth routes: signup, login, profile and eval-token endpoint."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import create_token, get_current_user, hash_password, verify_password
from ..db import get_db
from ..models import User
from ..schemas import EvalTokenRequest, LoginRequest, ProfileOut, SignupRequest, TokenOut

router = APIRouter(prefix="/api/auth", tags=["auth"])
eval_router = APIRouter(prefix="/api/eval", tags=["eval"])


def _profile(user: User) -> ProfileOut:
    return ProfileOut(
        id=user.id, email=user.email, name=user.name, address=user.address,
        city=user.city, diet=user.diet, allergens=user.allergens or [],
        default_budget=user.default_budget,
    )


@router.post("/signup", response_model=TokenOut)
def signup(body: SignupRequest, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == body.email).first():
        raise HTTPException(status_code=409, detail="Email already registered")
    user = User(
        email=body.email,
        password_hash=hash_password(body.password),
        name=body.name, address=body.address, city=body.city,
        diet=body.diet, allergens=body.allergens,
        default_budget=body.default_budget,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return TokenOut(token=create_token(user.id))


@router.post("/login", response_model=TokenOut)
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == body.email).first()
    # Same error for "no such email" and "wrong password":
    # never tell an attacker which half they got right.
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return TokenOut(token=create_token(user.id))


@router.get("/me", response_model=ProfileOut)
def me(user: User = Depends(get_current_user)):
    return _profile(user)


@eval_router.post("/token", response_model=TokenOut)
def eval_token(body: EvalTokenRequest, db: Session = Depends(get_db)):
    """Official test entry point. Contract: POST /api/eval/token
    body: {"diet": "veg|jain|eggetarian|nonveg", "allergens": [...], "city": "...", "budget": 500}
    returns EXACTLY {"token": "..."} -- a fresh user per call, token works as MCP bearer.
    """
    user = User(
        email=f"eval-{uuid.uuid4().hex[:12]}@twiggy.test",
        password_hash=hash_password(uuid.uuid4().hex),
        name="Eval User",
        city=body.city,
        diet=body.diet,
        allergens=body.allergens,
        default_budget=body.budget,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return TokenOut(token=create_token(user.id))
