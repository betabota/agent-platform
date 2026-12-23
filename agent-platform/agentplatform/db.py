from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_Session: sessionmaker | None = None


def configure(url: str) -> Engine:
    global _engine, _Session
    kwargs: dict = {"future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    else:
        kwargs["pool_pre_ping"] = True
    _engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(_engine, "connect")
        def _fk(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()
    _Session = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def engine() -> Engine:
    if _engine is None:
        from .config import get_settings

        configure(get_settings().database_url)
    assert _engine is not None
    return _engine


def session_factory() -> sessionmaker:
    engine()
    assert _Session is not None
    return _Session


@contextmanager
def session_scope() -> Iterator[Session]:
    s = session_factory()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


APPEND_ONLY_TABLES = ("audit_log", "messages")


def init_db() -> None:
    from . import models  # noqa: F401  (register tables)

    eng = engine()
    Base.metadata.create_all(eng)
    with eng.begin() as conn:
        if eng.dialect.name == "postgresql":
            conn.execute(text(
                """
                CREATE OR REPLACE FUNCTION ap_append_only() RETURNS trigger AS $$
                BEGIN RAISE EXCEPTION 'table % is append-only', TG_TABLE_NAME; END;
                $$ LANGUAGE plpgsql;
                """
            ))
            for t in APPEND_ONLY_TABLES:
                conn.execute(text(f"DROP TRIGGER IF EXISTS {t}_append_only ON {t}"))
                conn.execute(text(
                    f"CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} "
                    f"FOR EACH ROW EXECUTE FUNCTION ap_append_only()"
                ))
        elif eng.dialect.name == "sqlite":
            for t in APPEND_ONLY_TABLES:
                for op in ("UPDATE", "DELETE"):
                    conn.execute(text(
                        f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                        f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END;"
                    ))
