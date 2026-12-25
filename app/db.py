"""Two lazily created sync psycopg pools. Connections are built from keyword arguments,
never from a URL, because passwords may contain special characters.

app_pool()      POSTGRES_USER. Run tables and PostgresSaver.
readonly_pool() RECON_READONLY_USER, max 4 connections. Investigation tools and rule engine.
"""
from __future__ import annotations

import os
import threading

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

import app.settings  # noqa: F401  (must load before any langgraph import)

_lock = threading.Lock()
_pools: dict[str, ConnectionPool] = {}


def _require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set in .env")
    return value


def _connection_kwargs(user_var: str, password_var: str) -> dict:
    return {
        "host": os.getenv("POSTGRES_HOST", "localhost").strip(),
        "port": int(os.getenv("POSTGRES_PORT", "5432")),
        "dbname": _require("POSTGRES_DB"),
        "user": _require(user_var),
        "password": _require(password_var),
        "autocommit": True,
        "row_factory": dict_row,
    }


def _pool(name: str, user_var: str, password_var: str, max_size: int | None) -> ConnectionPool:
    with _lock:
        pool = _pools.get(name)
        if pool is None:
            options = {} if max_size is None else {"max_size": max_size}
            pool = ConnectionPool(
                kwargs=_connection_kwargs(user_var, password_var),
                open=True,
                **options,
            )
            _pools[name] = pool
        return pool


def app_pool() -> ConnectionPool:
    return _pool("app", "POSTGRES_USER", "POSTGRES_PASSWORD", max_size=None)


def readonly_pool() -> ConnectionPool:
    return _pool("readonly", "RECON_READONLY_USER", "RECON_READONLY_PASSWORD", max_size=4)


def close_pools() -> None:
    with _lock:
        for pool in _pools.values():
            pool.close()
        _pools.clear()
