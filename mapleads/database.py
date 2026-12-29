import os
from sqlalchemy import create_engine, URL, text
from redis import Redis

env = os.environ
db = create_engine(
    URL.create(
        "postgresql+psycopg",
        username="postgres",
        password=env["POSTGRES_PASSWORD"],
        host="db",
        port=int(env["PG_PORT"]),
        database="postgres",
    ),
    pool_pre_ping=True,
)
broker = f"redis://cache:{env['REDIS_PORT']}/0"
cache = Redis.from_url(broker, decode_responses=True)


def query(sql, **params):
    with db.begin() as c:
        result = c.execute(text(sql), params)
        return [dict(r) for r in result.mappings()] if result.returns_rows else []


def scalar(sql, **params):
    rows = query(sql, **params)
    return next(iter(rows[0].values())) if rows else None


def settings():
    return scalar("select d from settings where id=1") or {}


import re
from contextvars import ContextVar
from sqlalchemy import event
from alembic.migration import MigrationContext
from alembic.operations import Operations
from migrations.versions import initial, indexes

workspace = ContextVar("workspace", default=None)


@event.listens_for(db, "begin")
def set_path(conn):
    ws = workspace.get()
    if ws:
        conn.exec_driver_sql(f'SET LOCAL search_path TO "{ws}", public')


def schemas():
    return [r["nspname"] for r in query(
        "select nspname from pg_namespace where nspname ~ '^ws_[0-9a-f]{40}$'"
    )]


def bind(ws):
    if not re.fullmatch("ws_[0-9a-f]{40}", ws):
        raise ValueError("Invalid workspace")
    workspace.set(ws)
    with db.begin() as conn:
        exists = text("select 1 from pg_namespace where nspname=:ws")
        if not conn.scalar(exists, {"ws": ws}):
            conn.execute(text("select pg_advisory_xact_lock(hashtext(:ws))"), {"ws": ws})
            if not conn.scalar(exists, {"ws": ws}):
                conn.exec_driver_sql(f'CREATE SCHEMA "{ws}"')
                with Operations.context(MigrationContext.configure(conn)):
                    initial.upgrade()
                    indexes.upgrade()
