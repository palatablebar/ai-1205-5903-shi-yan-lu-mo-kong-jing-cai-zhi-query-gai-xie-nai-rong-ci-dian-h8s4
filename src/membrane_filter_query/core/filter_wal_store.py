"""SQLite WAL revision store, optimistic locking, and atomic JSON snapshot helpers."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class WalRevisionConflictError(RuntimeError):
    """Raised when a concurrent writer advances active_revision before commit."""


@dataclass(frozen=True)
class ActiveDictionaryState:
    """Snapshot of the currently active hot-reloaded compatibility dictionary."""

    active_revision: int
    active_version: str
    config_hash: str
    updated_at: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class DictionaryRevisionRecord:
    """Immutable historical record of a published dictionary revision."""

    revision: int
    version: str
    config_hash: str
    author: str
    changelog: str
    created_at: str
    payload: dict[str, Any]


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def compute_config_hash(payload: dict[str, Any], version: str) -> str:
    """Compute a deterministic SHA-256 hash binding version and dictionary payload."""
    envelope = {"version": version, "payload": payload}
    canonical = json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def load_json_file(path: str | Path) -> Any:
    """Load UTF-8 JSON content from disk."""
    target = Path(path)
    with target.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def atomic_write_json(path: str | Path, data: Any) -> Path:
    """Atomically write JSON via temp file, fsync, and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_filter_", suffix=".json", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target


class FilterWalStore:
    """SQLite WAL persistence engine with BEGIN IMMEDIATE optimistic concurrency control."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _ensure_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS filter_dict_revisions (
                    revision INTEGER PRIMARY KEY AUTOINCREMENT,
                    version TEXT UNIQUE NOT NULL,
                    config_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    author TEXT NOT NULL,
                    changelog TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS filter_dict_state (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    active_revision INTEGER NOT NULL,
                    active_version TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (active_revision) REFERENCES filter_dict_revisions(revision)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS filter_query_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    query_hash TEXT NOT NULL,
                    raw_query TEXT NOT NULL,
                    dict_version TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    blocked_count INTEGER NOT NULL,
                    is_ood INTEGER NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def bootstrap_default_dictionary(
        self,
        version: str,
        payload: dict[str, Any],
        author: str = "system_bootstrap",
        changelog: str = "initial membrane dictionary seed",
    ) -> ActiveDictionaryState:
        """Seed revision 1 if the store has no active dictionary yet."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            existing = conn.execute(
                "SELECT active_revision FROM filter_dict_state WHERE singleton_id = 1;"
            ).fetchone()
            if existing is None:
                now = utc_now_iso()
                cfg_hash = compute_config_hash(payload, version)
                payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
                cur = conn.execute(
                    """
                    INSERT INTO filter_dict_revisions
                        (version, config_hash, payload_json, author, changelog, created_at)
                    VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (version, cfg_hash, payload_json, author, changelog, now),
                )
                rev_id = int(cur.lastrowid)
                conn.execute(
                    """
                    INSERT INTO filter_dict_state
                        (singleton_id, active_revision, active_version, config_hash, updated_at)
                    VALUES (1, ?, ?, ?, ?);
                    """,
                    (rev_id, version, cfg_hash, now),
                )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
        return self.get_active_state()

    def get_active_state(self) -> ActiveDictionaryState:
        """Fetch the currently active dictionary revision and payload."""
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT s.active_revision, s.active_version, s.config_hash, s.updated_at, r.payload_json
                FROM filter_dict_state s
                JOIN filter_dict_revisions r ON r.revision = s.active_revision
                WHERE s.singleton_id = 1;
                """
            ).fetchone()
            if row is None:
                raise RuntimeError("Dictionary store is not initialized; call bootstrap_default_dictionary first")
            return ActiveDictionaryState(
                active_revision=int(row["active_revision"]),
                active_version=str(row["active_version"]),
                config_hash=str(row["config_hash"]),
                updated_at=str(row["updated_at"]),
                payload=json.loads(str(row["payload_json"])),
            )
        finally:
            conn.close()

    def commit_new_revision(
        self,
        expected_revision: int,
        version: str,
        payload: dict[str, Any],
        author: str,
        changelog: str,
    ) -> ActiveDictionaryState:
        """Atomically publish a new dictionary version guarded by expected_revision CAS."""
        now = utc_now_iso()
        cfg_hash = compute_config_hash(payload, version)
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            state_row = conn.execute(
                "SELECT active_revision FROM filter_dict_state WHERE singleton_id = 1;"
            ).fetchone()
            if state_row is None:
                raise RuntimeError("Cannot publish revision before dictionary bootstrap")
            current_rev = int(state_row["active_revision"])
            if current_rev != expected_revision:
                raise WalRevisionConflictError(
                    f"Optimistic lock mismatch: expected_revision={expected_revision}, actual={current_rev}"
                )
            dup = conn.execute(
                "SELECT revision FROM filter_dict_revisions WHERE version = ?;",
                (version,),
            ).fetchone()
            if dup is not None:
                raise ValueError(f"Dictionary version already exists: {version}")
            cur = conn.execute(
                """
                INSERT INTO filter_dict_revisions
                    (version, config_hash, payload_json, author, changelog, created_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (version, cfg_hash, payload_json, author, changelog, now),
            )
            new_rev = int(cur.lastrowid)
            upd = conn.execute(
                """
                UPDATE filter_dict_state
                SET active_revision = ?, active_version = ?, config_hash = ?, updated_at = ?
                WHERE singleton_id = 1 AND active_revision = ?;
                """,
                (new_rev, version, cfg_hash, now, expected_revision),
            )
            if upd.rowcount != 1:
                raise WalRevisionConflictError(
                    f"Concurrent state update detected for expected_revision={expected_revision}"
                )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
        return self.get_active_state()

    def rollback_to_version(self, target_version: str, expected_revision: int) -> ActiveDictionaryState:
        """Switch active pointer back to an existing historical version using CAS guard."""
        now = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            state_row = conn.execute(
                "SELECT active_revision FROM filter_dict_state WHERE singleton_id = 1;"
            ).fetchone()
            if state_row is None:
                raise RuntimeError("Dictionary store not bootstrapped")
            current_rev = int(state_row["active_revision"])
            if current_rev != expected_revision:
                raise WalRevisionConflictError(
                    f"Optimistic lock mismatch during rollback: expected={expected_revision}, actual={current_rev}"
                )
            target_row = conn.execute(
                "SELECT revision, version, config_hash FROM filter_dict_revisions WHERE version = ?;",
                (target_version,),
            ).fetchone()
            if target_row is None:
                raise KeyError(f"Target dictionary version not found: {target_version}")
            upd = conn.execute(
                """
                UPDATE filter_dict_state
                SET active_revision = ?, active_version = ?, config_hash = ?, updated_at = ?
                WHERE singleton_id = 1 AND active_revision = ?;
                """,
                (
                    int(target_row["revision"]),
                    str(target_row["version"]),
                    str(target_row["config_hash"]),
                    now,
                    expected_revision,
                ),
            )
            if upd.rowcount != 1:
                raise WalRevisionConflictError("Concurrent update interrupted rollback")
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
        return self.get_active_state()

    def list_revisions(self, limit: int = 20) -> list[DictionaryRevisionRecord]:
        """List historical dictionary revisions ordered newest first."""
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT revision, version, config_hash, author, changelog, created_at, payload_json
                FROM filter_dict_revisions
                ORDER BY revision DESC
                LIMIT ?;
                """,
                (max(1, limit),),
            ).fetchall()
            return [
                DictionaryRevisionRecord(
                    revision=int(r["revision"]),
                    version=str(r["version"]),
                    config_hash=str(r["config_hash"]),
                    author=str(r["author"]),
                    changelog=str(r["changelog"]),
                    created_at=str(r["created_at"]),
                    payload=json.loads(str(r["payload_json"])),
                )
                for r in rows
            ]
        finally:
            conn.close()

    def append_query_event(
        self,
        query_hash: str,
        raw_query: str,
        dict_version: str,
        config_hash: str,
        blocked_count: int,
        is_ood: bool,
        result_payload: dict[str, Any],
    ) -> int:
        """Persist an audit trail event for a processed filter query."""
        now = utc_now_iso()
        serialized = json.dumps(result_payload, ensure_ascii=False, sort_keys=True)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute(
                """
                INSERT INTO filter_query_events
                    (query_hash, raw_query, dict_version, config_hash, blocked_count, is_ood, result_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (query_hash, raw_query, dict_version, config_hash, blocked_count, 1 if is_ood else 0, serialized, now),
            )
            event_id = int(cur.lastrowid)
            conn.execute("COMMIT;")
            return event_id
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def fetch_recent_events(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent audit events ordered newest first."""
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT event_id, query_hash, raw_query, dict_version, config_hash,
                       blocked_count, is_ood, result_json, created_at
                FROM filter_query_events
                ORDER BY event_id DESC
                LIMIT ?;
                """,
                (max(1, limit),),
            ).fetchall()
            return [
                {
                    "event_id": int(r["event_id"]),
                    "query_hash": str(r["query_hash"]),
                    "raw_query": str(r["raw_query"]),
                    "dict_version": str(r["dict_version"]),
                    "config_hash": str(r["config_hash"]),
                    "blocked_count": int(r["blocked_count"]),
                    "is_ood": bool(r["is_ood"]),
                    "result": json.loads(str(r["result_json"])),
                    "created_at": str(r["created_at"]),
                }
                for r in rows
            ]
        finally:
            conn.close()
