"""SQLite persistence for one final receipt per run."""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path


class Missing(Exception):
    """The requested run has not been started."""


class Conflict(Exception):
    """The request conflicts with a prior write."""


class Forbidden(Exception):
    """The mode of this run disallows the operation."""


@dataclass(frozen=True, slots=True)
class Run:
    run_id: str
    form: str
    mode: str
    closed: bool


def _lookup(db: sqlite3.Connection, run_id: str) -> Run:
    # The receipt is the only source of truth for completion.
    row = db.execute(
        """
        SELECT r.form, r.mode, c.run_id IS NOT NULL
          FROM runs AS r LEFT JOIN receipts AS c USING (run_id)
         WHERE r.run_id = ?
        """,
        (run_id,),
    ).fetchone()
    if row is None:
        raise Missing("Unknown run")
    return Run(run_id, row[0], row[1], bool(row[2]))


class Ledger:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _session(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, autocommit=True)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                # Serialize writers before checking any preconditions.
                db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                if write:
                    db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._session(write=True) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY NOT NULL,
                    form TEXT NOT NULL,
                    mode TEXT NOT NULL CHECK (mode IN ('study', 'exam')),
                    hints INTEGER NOT NULL DEFAULT 0
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS receipts (
                    run_id TEXT PRIMARY KEY NOT NULL REFERENCES runs(run_id),
                    retry_key TEXT UNIQUE NOT NULL,
                    digest TEXT NOT NULL,
                    payload TEXT NOT NULL
                )
            """)

    def start(self, run_id: str, form: str, mode: str) -> None:
        if mode not in ("study", "exam"):
            raise ValueError("Unsupported mode")
        with self._session(write=True) as db:
            db.execute(
                "INSERT INTO runs (run_id, form, mode) VALUES (?, ?, ?) "
                "ON CONFLICT (run_id) DO NOTHING",
                (run_id, form, mode),
            )
            run = _lookup(db, run_id)
            if (run.form, run.mode) != (form, mode):
                raise Conflict("Run already bound to a different form or mode")

    def run(self, run_id: str) -> Run:
        with self._session() as db:
            return _lookup(db, run_id)

    def record_hint(self, run_id: str) -> None:
        with self._session(write=True) as db:
            run = _lookup(db, run_id)
            if run.mode == "exam":
                raise Forbidden("Hints disabled in exam mode")
            if run.closed:
                raise Conflict("Run already closed")
            db.execute("UPDATE runs SET hints = hints + 1 WHERE run_id = ?", (run_id,))

    def finish(
        self, run_id: str, key: str, digest: str, build_receipt: Callable[[], dict]
    ) -> tuple[dict, bool]:
        """Return (receipt, replayed). The builder must be fast, pure and local."""
        with self._session(write=True) as db:
            saved = db.execute(
                "SELECT run_id, retry_key, digest, payload FROM receipts "
                "WHERE run_id = ? OR retry_key = ?",
                (run_id, key),
            ).fetchone()
            if saved is not None:
                if saved[:3] != (run_id, key, digest):
                    raise Conflict("Run or retry key already used for another submission")
                return json.loads(saved[3]), True

            _lookup(db, run_id)
            receipt = build_receipt()
            if not isinstance(receipt, dict):
                raise TypeError("Expected a JSON object as receipt")
            payload = json.dumps(receipt, allow_nan=False, ensure_ascii=False)
            db.execute(
                "INSERT INTO receipts (run_id, retry_key, digest, payload) VALUES (?, ?, ?, ?)",
                (run_id, key, digest, payload),
            )
            return json.loads(payload), False
