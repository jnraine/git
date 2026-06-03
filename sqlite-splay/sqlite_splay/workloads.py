"""Generate versioned SQLite databases for the benchmark.

Each workload produces an ordered list of database *versions* (vNNN.db) that
model a real database changing over time. We operate on a single file and copy
it after each committed version, so the snapshots reflect natural file
evolution (page reuse, b-tree growth) rather than a defragmented backup.

All randomness is seeded for reproducibility. Sizes are kept modest so the
whole benchmark runs in a few seconds while still spanning many pages.
"""

from __future__ import annotations

import os
import random
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

PAGE_SIZE = 4096


@dataclass
class Workload:
    name: str
    versions: list  # ordered list of Path to vNNN.db
    note: str


def _connect(path: Path, wal: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA page_size={PAGE_SIZE}")
    conn.execute("PRAGMA journal_mode=WAL" if wal else "PRAGMA journal_mode=DELETE")
    return conn


def _payload(rng: random.Random, n: int) -> str:
    # Compressible-ish text payload of roughly n characters.
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf"]
    out = []
    total = 0
    while total < n:
        w = rng.choice(words)
        out.append(w)
        total += len(w) + 1
    return " ".join(out)


def _snapshot(db: Path, idx: int) -> Path:
    """Copy the current db file to a stable versioned snapshot.

    Snapshots go in a per-database subdirectory (named after the db file's
    stem) so names from different workloads never collide.
    """
    versions_dir = db.parent / db.stem
    versions_dir.mkdir(parents=True, exist_ok=True)
    dest = versions_dir / f"v{idx:03d}.db"
    shutil.copy2(db, dest)
    return dest


def workload_append(work: Path, n_versions: int = 10, seed: int = 1) -> Workload:
    rng = random.Random(seed)
    db = work / "append.db"
    db.unlink(missing_ok=True)
    versions = []
    conn = _connect(db)
    conn.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, "
        "payload TEXT NOT NULL)"
    )
    next_id = 1
    for v in range(1, n_versions + 1):
        count = 10000 if v == 1 else 1000
        conn.executemany(
            "INSERT INTO events (id, created_at, payload) VALUES (?,?,?)",
            [
                (next_id + i, f"2026-01-{(i % 28) + 1:02d}", _payload(rng, 120))
                for i in range(count)
            ],
        )
        next_id += count
        conn.commit()
        versions.append(_snapshot(db, v))
    conn.close()
    return Workload("append", versions, "append-only inserts")


def workload_random_update(work: Path, n_versions: int = 10, seed: int = 2) -> Workload:
    rng = random.Random(seed)
    db = work / "update.db"
    db.unlink(missing_ok=True)
    versions = []
    conn = _connect(db)
    conn.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, "
        "payload TEXT NOT NULL)"
    )
    n_rows = 20000
    conn.executemany(
        "INSERT INTO events (id, created_at, payload) VALUES (?,?,?)",
        [(i, f"2026-01-{(i % 28) + 1:02d}", _payload(rng, 120)) for i in range(1, n_rows + 1)],
    )
    conn.commit()
    versions.append(_snapshot(db, 1))
    for v in range(2, n_versions + 1):
        for _ in range(500):
            rid = rng.randint(1, n_rows)
            conn.execute(
                "UPDATE events SET payload=? WHERE id=?", (_payload(rng, 120), rid)
            )
        conn.commit()
        versions.append(_snapshot(db, v))
    conn.close()
    return Workload("random_update", versions, "update ~500 random rows per version")


def workload_indexed_update(work: Path, n_versions: int = 10, seed: int = 3) -> Workload:
    rng = random.Random(seed)
    db = work / "indexed.db"
    db.unlink(missing_ok=True)
    versions = []
    conn = _connect(db)
    conn.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, "
        "payload TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX index_events_created_at ON events(created_at)")
    conn.execute("CREATE INDEX index_events_payload ON events(payload)")
    n_rows = 20000
    conn.executemany(
        "INSERT INTO events (id, created_at, payload) VALUES (?,?,?)",
        [(i, f"2026-01-{(i % 28) + 1:02d}", _payload(rng, 120)) for i in range(1, n_rows + 1)],
    )
    conn.commit()
    versions.append(_snapshot(db, 1))
    next_id = n_rows + 1
    for v in range(2, n_versions + 1):
        conn.executemany(
            "INSERT INTO events (id, created_at, payload) VALUES (?,?,?)",
            [(next_id + i, f"2026-02-{(i % 28) + 1:02d}", _payload(rng, 120)) for i in range(200)],
        )
        next_id += 200
        for _ in range(300):
            rid = rng.randint(1, next_id - 1)
            conn.execute(
                "UPDATE events SET payload=? WHERE id=?", (_payload(rng, 120), rid)
            )
        conn.commit()
        versions.append(_snapshot(db, v))
    conn.close()
    return Workload("indexed_update", versions, "insert+update with two secondary indexes")


def workload_blob(work: Path, n_versions: int = 10, seed: int = 4) -> Workload:
    rng = random.Random(seed)
    db = work / "blob.db"
    db.unlink(missing_ok=True)
    versions = []
    conn = _connect(db)
    conn.execute("CREATE TABLE blobs (id INTEGER PRIMARY KEY, data BLOB NOT NULL)")
    next_id = 1
    for v in range(1, n_versions + 1):
        count = 400 if v == 1 else 60
        rows = []
        for i in range(count):
            size = rng.randint(2000, 8000)  # spills onto overflow pages
            rows.append((next_id + i, rng.randbytes(size)))
        conn.executemany("INSERT INTO blobs (id, data) VALUES (?,?)", rows)
        next_id += count
        # Also rewrite a few existing blobs to churn overflow pages.
        if v > 1:
            for _ in range(20):
                rid = rng.randint(1, next_id - 1)
                conn.execute(
                    "UPDATE blobs SET data=? WHERE id=?",
                    (rng.randbytes(rng.randint(2000, 8000)), rid),
                )
        conn.commit()
        versions.append(_snapshot(db, v))
    conn.close()
    return Workload("blob", versions, "random BLOBs with overflow-page churn")


def workload_vacuum(work: Path, seed: int = 5) -> Workload:
    """Worst case: populate, then VACUUM/REINDEX which rewrites most pages."""
    rng = random.Random(seed)
    db = work / "vacuum.db"
    db.unlink(missing_ok=True)
    versions = []
    conn = _connect(db)
    conn.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, "
        "payload TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX index_events_created_at ON events(created_at)")
    conn.executemany(
        "INSERT INTO events (id, created_at, payload) VALUES (?,?,?)",
        [(i, f"2026-01-{(i % 28) + 1:02d}", _payload(rng, 120)) for i in range(1, 20001)],
    )
    conn.commit()
    versions.append(_snapshot(db, 1))
    # v2: delete half the rows (creates free pages) then commit.
    conn.execute("DELETE FROM events WHERE id % 2 = 0")
    conn.commit()
    versions.append(_snapshot(db, 2))
    # v3: VACUUM + REINDEX rewrites/relocates nearly everything.
    conn.execute("VACUUM")
    conn.execute("REINDEX")
    conn.commit()
    versions.append(_snapshot(db, 3))
    conn.close()
    return Workload("vacuum", versions, "populate, delete-half, then VACUUM+REINDEX")


def workload_wal(work: Path, seed: int = 6) -> dict:
    """WAL-mode database; returns snapshots for the two packing strategies.

    Strategy 1 ("dirty"): copy the main .db while uncheckpointed changes still
    live in the -wal sidecar -> packing the main file alone misses them.
    Strategy 2 ("clean"): checkpoint (TRUNCATE) first, producing a stable
    self-contained main file.
    """
    rng = random.Random(seed)
    db = work / "wal.db"
    for suffix in ("", "-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    conn = _connect(db, wal=True)
    conn.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, "
        "payload TEXT NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO events (id, created_at, payload) VALUES (?,?,?)",
        [(i, f"2026-01-{(i % 28) + 1:02d}", _payload(rng, 120)) for i in range(1, 5001)],
    )
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    # Now write more WITHOUT checkpointing so changes sit in the WAL.
    conn.executemany(
        "INSERT INTO events (id, created_at, payload) VALUES (?,?,?)",
        [(i, f"2026-02-{(i % 28) + 1:02d}", _payload(rng, 120)) for i in range(5001, 8001)],
    )
    conn.commit()

    wal_size = Path(str(db) + "-wal").stat().st_size if Path(str(db) + "-wal").exists() else 0
    dirty = work / "wal_dirty.db"
    shutil.copy2(db, dirty)  # main file only -- misses uncheckpointed rows

    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    clean = work / "wal_clean.db"
    shutil.copy2(db, clean)  # fully checkpointed, self-contained

    return {"dirty": dirty, "clean": clean, "wal_bytes_at_dirty_copy": wal_size}


def generate_all(workdir: str | os.PathLike, n_versions: int = 10) -> dict:
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    return {
        "append": workload_append(work, n_versions),
        "random_update": workload_random_update(work, n_versions),
        "indexed_update": workload_indexed_update(work, n_versions),
        "blob": workload_blob(work, n_versions),
        "vacuum": workload_vacuum(work),
        "wal": workload_wal(work),
    }
