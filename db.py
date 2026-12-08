import json
import sqlite3
import time
from typing import Any


class Database:
    """Lightweight SQLite storage for search cache, subscriptions, and seen jobs."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS search_cache (
                    query_key TEXT PRIMARY KEY,
                    results_json TEXT NOT NULL,
                    fetched_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS subscriptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    query TEXT NOT NULL,
                    location TEXT NOT NULL,
                    job_type TEXT NOT NULL DEFAULT '',
                    work_type TEXT NOT NULL DEFAULT '',
                    time_range TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    UNIQUE(user_id, query, location, job_type, work_type, time_range)
                );

                CREATE TABLE IF NOT EXISTS seen_jobs (
                    sub_id INTEGER NOT NULL,
                    job_id TEXT NOT NULL,
                    seen_at INTEGER NOT NULL,
                    PRIMARY KEY (sub_id, job_id),
                    FOREIGN KEY (sub_id) REFERENCES subscriptions(id) ON DELETE CASCADE
                );
                """
            )
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(subscriptions)").fetchall()]
            if "job_type" not in cols:
                conn.execute("ALTER TABLE subscriptions ADD COLUMN job_type TEXT NOT NULL DEFAULT ''")
            if "work_type" not in cols:
                conn.execute("ALTER TABLE subscriptions ADD COLUMN work_type TEXT NOT NULL DEFAULT ''")
            if "time_range" not in cols:
                conn.execute("ALTER TABLE subscriptions ADD COLUMN time_range TEXT NOT NULL DEFAULT ''")

    def get_cached_jobs(self, query_key: str, ttl_minutes: int) -> list[dict[str, Any]] | None:
        cutoff = int(time.time()) - (ttl_minutes * 60)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT results_json, fetched_at FROM search_cache WHERE query_key = ?",
                (query_key,),
            ).fetchone()
            if not row or row["fetched_at"] < cutoff:
                return None
            return json.loads(row["results_json"])

    def set_cached_jobs(self, query_key: str, jobs: list[dict[str, Any]]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO search_cache (query_key, results_json, fetched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(query_key) DO UPDATE SET
                    results_json = excluded.results_json,
                    fetched_at = excluded.fetched_at
                """,
                (query_key, json.dumps(jobs), int(time.time())),
            )

    def add_subscription(
        self,
        user_id: int,
        query: str,
        location: str,
        job_type: str = "",
        work_type: str = "",
        time_range: str = "",
    ) -> tuple[bool, int]:
        """Returns (created, sub_id). If already exists, created is False."""
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT id FROM subscriptions
                WHERE user_id = ? AND query = ? AND location = ? AND job_type = ? AND work_type = ? AND time_range = ?
                """,
                (user_id, query, location, job_type, work_type, time_range),
            ).fetchone()
            if existing:
                return False, existing["id"]

            cur = conn.execute(
                """
                INSERT INTO subscriptions (user_id, query, location, job_type, work_type, time_range, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, query, location, job_type, work_type, time_range, int(time.time())),
            )
            return True, int(cur.lastrowid)

    def list_subscriptions(self, user_id: int) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT id, query, location, job_type, work_type, time_range, created_at
                FROM subscriptions WHERE user_id = ? ORDER BY id ASC
                """,
                (user_id,),
            ).fetchall()

    def remove_subscription(self, user_id: int, sub_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM subscriptions WHERE id = ? AND user_id = ?",
                (sub_id, user_id),
            )
            return cur.rowcount > 0

    def get_all_subscriptions(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT id, user_id, query, location, job_type, work_type, time_range FROM subscriptions ORDER BY id ASC"
            ).fetchall()

    def get_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            users = conn.execute("SELECT COUNT(DISTINCT user_id) FROM subscriptions").fetchone()[0]
            subs = conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0]
            cache = conn.execute("SELECT COUNT(*) FROM search_cache").fetchone()[0]
            seen = conn.execute("SELECT COUNT(*) FROM seen_jobs").fetchone()[0]
            return {
                "users": users,
                "subscriptions": subs,
                "cache_entries": cache,
                "seen_jobs": seen,
            }

    def filter_and_mark_seen(self, sub_id: int, jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return only unseen jobs for this subscription and record them as seen."""
        if not jobs:
            return []
        now = int(time.time())
        new_jobs: list[dict[str, Any]] = []
        with self._connect() as conn:
            for job in jobs:
                job_id = job["id"]
                exists = conn.execute(
                    "SELECT 1 FROM seen_jobs WHERE sub_id = ? AND job_id = ?",
                    (sub_id, job_id),
                ).fetchone()
                if not exists:
                    new_jobs.append(job)
                    conn.execute(
                        "INSERT OR IGNORE INTO seen_jobs (sub_id, job_id, seen_at) VALUES (?, ?, ?)",
                        (sub_id, job_id, now),
                    )
        return new_jobs

