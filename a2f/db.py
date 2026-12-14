"""Database access.

Every request runs inside one transaction that first sets `app.role` and `app.user_id`.
Row-level security policies in Postgres read those settings, so the database itself
refuses to show SME profiles to the wrong user or unpublished records to external viewers,
even if application code has a bug.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from a2f.config import get_settings

_engines: dict[str, Engine] = {}


def engine(owner: bool = False) -> Engine:
    s = get_settings()
    url = s.database_owner_url if owner else s.database_url
    if url not in _engines:
        if s.serverless:
            # Short-lived functions behind a transaction-mode pooler: no client pool, no server-side prepared statements.
            from sqlalchemy.pool import NullPool
            _engines[url] = create_engine(url, poolclass=NullPool, future=True, connect_args={"prepare_threshold": None})
        else:
            _engines[url] = create_engine(url, pool_pre_ping=True, future=True)
    return _engines[url]


def reset_engines() -> None:
    for e in _engines.values():
        e.dispose()
    _engines.clear()


class DB:
    """Thin wrapper over a Connection with convenience helpers."""

    def __init__(self, conn: Connection, role: str, user_id: str):
        self.conn = conn
        self.role = role
        self.user_id = user_id

    def all(self, sql: str, **params: Any) -> list[dict]:
        return [dict(r) for r in self.conn.execute(text(sql), _prep(params)).mappings().all()]

    def one(self, sql: str, **params: Any) -> dict | None:
        r = self.conn.execute(text(sql), _prep(params)).mappings().first()
        return dict(r) if r else None

    def scalar(self, sql: str, **params: Any) -> Any:
        return self.conn.execute(text(sql), _prep(params)).scalar()

    def exec(self, sql: str, **params: Any) -> int:
        return self.conn.execute(text(sql), _prep(params)).rowcount

    def audit(self, action: str, entity_type: str | None = None, entity_id: str | None = None,
              detail: dict | None = None, ip: str | None = None) -> None:
        self.exec(
            "INSERT INTO audit_log(actor, actor_role, action, entity_type, entity_id, detail, ip) "
            "VALUES (:a, :r, :act, :et, :eid, CAST(:d AS jsonb), :ip)",
            a=self.user_id, r=self.role, act=action, et=entity_type, eid=entity_id,
            d=json.dumps(detail or {}, default=str), ip=ip)


def _prep(params: dict) -> dict:
    out = {}
    for k, v in params.items():
        if isinstance(v, (dict,)):
            out[k] = json.dumps(v, default=str)
        else:
            out[k] = v
    return out


@contextmanager
def session(role: str, user_id: str, owner: bool = False) -> Iterator[DB]:
    with engine(owner).begin() as conn:
        conn.execute(text("SELECT set_config('app.role', :r, true), set_config('app.user_id', :u, true)"),
                     {"r": role, "u": user_id})
        yield DB(conn, role, user_id)


@contextmanager
def system_session(owner: bool = False) -> Iterator[DB]:
    """Session for background jobs and CLI tasks."""
    with session("system", "system", owner=owner) as db:
        yield db
