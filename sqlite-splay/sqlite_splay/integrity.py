"""Run SQLite's own PRAGMA integrity_check via the stdlib driver.

There is no sqlite3 CLI in this environment, so we use Python's bundled sqlite3
module. We open read-only and in immutable mode so checking a restored file
never mutates it.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path


def integrity_check(db_path: str | Path) -> tuple[bool, str]:
    uri = f"file:{Path(db_path).resolve()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
    finally:
        conn.close()
    result = "; ".join(r[0] for r in rows)
    return result.strip().lower() == "ok", result
