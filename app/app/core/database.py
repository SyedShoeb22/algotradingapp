"""Database engine and session factory (SQLite)."""

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from app.core.config import DATABASE_URL

connect_args = {"check_same_thread": False}
if DATABASE_URL.startswith("sqlite"):
    connect_args["timeout"] = 30

engine = create_engine(DATABASE_URL, connect_args=connect_args)

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)

Base = declarative_base()


def get_db():
    """FastAPI dependency that yields a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def initialize_database():
    """Create all tables (idempotent)."""
    from app.core import models  # noqa: F401  (register tables)

    Base.metadata.create_all(bind=engine)

    # SQLite create_all does not add columns to existing tables.
    with engine.begin() as conn:
        columns = {
            row[1] for row in conn.exec_driver_sql("PRAGMA table_info(candles)")
        }
        if "source" not in columns:
            conn.exec_driver_sql(
                "ALTER TABLE candles ADD COLUMN source VARCHAR(20) "
                "NOT NULL DEFAULT 'legacy'"
            )

        conn.exec_driver_sql(
            "UPDATE candles SET source='legacy' "
            "WHERE source IS NULL OR source=''"
        )

        # Strong fingerprint of the old synthetic warm-up seed.
        conn.exec_driver_sql(
            "UPDATE candles SET source='simulated' "
            "WHERE source='legacy' AND tick_count=25 AND volume=100000"
        )
