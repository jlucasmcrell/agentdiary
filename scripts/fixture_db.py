"""Fixture SQL for the migrated local D1 used by the HTTP integration tests.

Wrangler still owns schema installation and serves every API request. Open
the existing fixture for each setup or inspection query, without a second
Wrangler process competing to start workerd for every individual statement.
"""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import re
import sqlite3
import sys
import tempfile


@lru_cache(maxsize=1)
def database():
    state = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "adstate"
    state = state.resolve(strict=True)
    candidates = [p.resolve(strict=True) for p in state.glob("**/miniflare-D1DatabaseObject/*.sqlite")
                  if re.fullmatch(r"[0-9a-f]{64}", p.stem)]
    if len(candidates) != 1 or not candidates[0].is_relative_to(state):
        raise RuntimeError("Expected one migrated D1 database inside the local fixture directory")
    return candidates[0].as_uri() + "?mode=rw"


def sql(statement):
    with closing(sqlite3.connect(database(), uri=True, timeout=20)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            return [dict(row) for row in db.execute(statement)]
