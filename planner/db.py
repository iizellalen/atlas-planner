"""Database connection + a tiny automatic migration.

Usage:
    from planner.db import session_scope
    with session_scope() as s:
        s.add(Task(title="DM"))
    # commits automatically at the end of the `with` block (rolls back on error)
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from planner import config
from planner.models import Base

_engines: dict[str, Engine] = {}


def _to_url(target: Path | str | None) -> str:
    """Accept a SQLAlchemy URL, a SQLite file path, ':memory:' or None (= current mode)."""
    if target is None:
        return config.database_url()
    target = str(target)
    if "://" in target:
        return target
    if target == ":memory:":
        return "sqlite://"
    return f"sqlite:///{target}"


def get_engine(target: Path | str | None = None) -> Engine:
    """One engine per database URL (cached).

    Works with SQLite (default) and PostgreSQL (set DATABASE_URL in .env). Only the
    SQLite-specific bits (foreign-key pragma, same-thread flag) are guarded below.
    """
    url = _to_url(target)
    if url not in _engines:
        is_sqlite = url.startswith("sqlite")
        if is_sqlite and url != "sqlite://":
            Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        kwargs = {"connect_args": {"check_same_thread": False}} if is_sqlite else {"pool_pre_ping": True}
        engine = create_engine(url, **kwargs)

        if is_sqlite:

            @event.listens_for(engine, "connect")
            def _fk_on(dbapi_conn, _record):  # SQLite ignores foreign keys unless asked
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                # The web app and the 5-min tick write to the same file: wait for the
                # other writer instead of failing with "database is locked" after 5 s,
                # and use WAL so readers never block the writer.
                cur.execute("PRAGMA busy_timeout=30000")
                if url != "sqlite://":
                    cur.execute("PRAGMA journal_mode=WAL")
                cur.close()

        init_db(engine)
        _engines[url] = engine
    return _engines[url]


def init_db(engine: Engine) -> None:
    """Create missing tables, then add missing columns (safe, never deletes data)."""
    Base.metadata.create_all(engine)
    _add_missing_columns(engine)


def _add_missing_columns(engine: Engine) -> None:
    """When a later phase adds a column to a model, add it to the existing table.

    `ALTER TABLE ... ADD COLUMN` works the same in SQLite and PostgreSQL. (If the
    app ever needs real schema changes — renames, type changes — switch to Alembic.)
    """
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                col_type = col.type.compile(dialect=engine.dialect)
                default = _sql_default(col, engine)
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col_type}{default}'))


def _sql_default(col, engine: Engine) -> str:
    """' DEFAULT …' for simple Python defaults (0, False, ''), so old rows get a value, not NULL."""
    d = col.default
    if d is None or not getattr(d, "is_scalar", False):
        return ""
    v = d.arg
    if isinstance(v, bool):
        lit = ("TRUE" if v else "FALSE") if engine.dialect.name == "postgresql" else ("1" if v else "0")
    elif isinstance(v, (int, float)):
        lit = str(v)
    elif isinstance(v, str):
        lit = "'" + v.replace("'", "''") + "'"
    else:
        return ""
    return f" DEFAULT {lit}"


@contextmanager
def session_scope(target: Path | str | None = None) -> Iterator[Session]:
    """Open a session, commit on success, roll back on error."""
    factory = sessionmaker(bind=get_engine(target), expire_on_commit=False)
    s = factory()
    try:
        yield s
        s.commit()
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


def reset_engines() -> None:
    """Forget cached engines (used when switching demo/real mode, and in tests)."""
    for eng in _engines.values():
        eng.dispose()
    _engines.clear()
