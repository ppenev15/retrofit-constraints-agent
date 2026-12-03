"""One reused PostGIS connection per thread (read-only callers: tools and the web map).

A new connection costs about 9 ms and the web panel makes about 10 tool queries per home, so
connections are kept per thread instead of being opened per call. Autocommit, so an idle connection
holds no locks (`make load` can drop and rebuild schema `src` under a running server) and every
statement sees the latest committed data. Server-side prepared statements are off for the same
reason: a rebuilt schema must not meet a stale prepared plan.
"""
from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from retrofit_agent.config import DATABASE_URL

_local = threading.local()


def _new() -> psycopg.Connection:
    c = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=True)
    c.prepare_threshold = None
    return c


@contextmanager
def connect() -> Iterator[psycopg.Connection]:
    """`with connect() as c:` yields this thread's connection (dict rows, autocommit). Not closed on
    exit; a broken connection is replaced on the next call."""
    c = getattr(_local, "conn", None)
    if c is None or c.closed or c.broken:
        c = _local.conn = _new()
    yield c
