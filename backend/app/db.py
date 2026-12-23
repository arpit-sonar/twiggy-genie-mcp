"""Engine, session factory and declarative base."""
from __future__ import annotations

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

IS_POSTGRES = settings.DATABASE_URL.startswith("postgresql")


if IS_POSTGRES:
    connect_args = {
        "connect_timeout": 10,
        "keepalives": 1,
        "keepalives_idle": 10,
        "keepalives_interval": 5,
        "keepalives_count": 3,
    }
else:
    connect_args = {}

engine = create_engine(
    settings.DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=1800,
    pool_timeout=10,
    connect_args=connect_args,
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    """FastAPI dependency: one session per request, always closed.

    On Postgres it also installs the SQL-level wait budgets for this request's
    transaction via SET LOCAL. SET LOCAL is scoped to the transaction (it
    vanishes at commit/rollback, so nothing can leak to the next user of a
    pooled slot) and travels as ordinary SQL -- Neon's pooler REJECTS these
    settings in the connection handshake ("unsupported startup parameter"),
    which is exactly the error that taught us this.
    """
    db = SessionLocal()
    try:
        if IS_POSTGRES:
            db.execute(text("SET LOCAL lock_timeout = 8000"))
            db.execute(text("SET LOCAL statement_timeout = 15000"))
        yield db
    finally:
        db.close()
