"""SQLAlchemy engine and session helpers."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

from sqlalchemy import MetaData, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


PRIVATE_SCHEMA = "agent_private"


class Base(DeclarativeBase):
    # A schema token plus schema_translate_map keeps SQLite tests simple while
    # ensuring every production table is schema-qualified and not exposed by
    # Supabase's default public Data API.
    metadata = MetaData(schema=PRIVATE_SCHEMA)


def _ensure_sqlite_parent(url: str) -> None:
    if url.startswith("sqlite:///"):
        path = Path(url.removeprefix("sqlite:///"))
        if path.parent and str(path.parent) not in (".", ""):
            path.parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(url: str | None = None):
    settings = get_settings()
    database_url = url or settings.database_url
    _ensure_sqlite_parent(database_url)
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    if database_url.startswith("postgresql") and settings.database_pool_mode == "transaction":
        # Supavisor transaction mode does not support prepared statements.
        connect_args["prepare_threshold"] = None
    raw_engine = create_engine(
        database_url,
        connect_args=connect_args,
        future=True,
        pool_pre_ping=not is_sqlite,
        pool_recycle=300 if not is_sqlite else -1,
    )
    engine = raw_engine.execution_options(
        schema_translate_map={PRIVATE_SCHEMA: None if is_sqlite else PRIVATE_SCHEMA}
    )

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


settings = get_settings()
engine = create_db_engine()
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    from . import models  # noqa: F401

    settings.data_path.mkdir(parents=True, exist_ok=True)
    Path(settings.logs_dir).mkdir(parents=True, exist_ok=True)
    if engine.dialect.name == "postgresql":
        # The connection role owns this private schema. Supabase's browser roles
        # are explicitly denied even when a project has broadened API settings.
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{PRIVATE_SCHEMA}"'))
            connection.execute(text(
                "DO $$ BEGIN "
                "IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN "
                f'REVOKE ALL ON SCHEMA "{PRIVATE_SCHEMA}" FROM anon; END IF; '
                "IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN "
                f'REVOKE ALL ON SCHEMA "{PRIVATE_SCHEMA}" FROM authenticated; END IF; '
                "END $$"
            ))
    Base.metadata.create_all(bind=engine)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
