"""Twiggy Commerce API :application entry point.
"""
from __future__ import annotations
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from .config import settings
from .db import Base, engine
from .routers.auth import eval_router, router as auth_router
from .routers.cart import router as cart_router
from .routers.restaurants import router as restaurants_router
from .routers.agent import router as agent_router
from .routers.orders import router as orders_router
from .mcp_server import BearerAuthMiddleware, mcp as mcp_server

# The catalog tables are filled by scripts/load_dataset.py.
Base.metadata.create_all(engine)

mcp_app = mcp_server.http_app(path="/mcp", stateless_http=True)
app = FastAPI(title="Twiggy Commerce API", version="0.1.0",
lifespan = mcp_app.lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(eval_router)
app.include_router(restaurants_router)
app.include_router(cart_router)
app.include_router(orders_router)
app.include_router(agent_router)

@app.get("/health")
def health():
    return {"status": "ok"}



app.mount("/", BearerAuthMiddleware(mcp_app))
