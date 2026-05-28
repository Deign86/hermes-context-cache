"""
SQLite-backed response cache with TTL and LRU eviction.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import CacheConfig

logger = logging.getLogger(__name__)


@dataclass
class CacheEntry:
    """A cached API response."""

    request_key: str
    response_content: str
    tool_calls: Optional[List[Dict[str, Any]]] = None
    finish_reason: str = "stop"
    usage: Optional[Dict[str, Any]] = None
    created_at: float = 0.0
    expires_at: float = 0.0
    hit_count: int = 0


@dataclass
class CacheStats:
    """Cache statistics."""

    total_entries: int = 0
    expired_entries: int = 0
    total_hits: int = 0
    total_misses: int = 0
    total_puts: int = 0
    hit_rate: float = 0.0
    oldest_entry_age_seconds: Optional[float] = None
    newest_entry_age_seconds: Optional[float] = None


@dataclass
class CacheEntrySummary:
    """Summary of a cached entry for display."""

    request_key: str
    model: str
    provider: str
    created_at: float
    expires_at: float
    hit_count: int
    response_chars: int


class ResponseCache:
    """SQLite-backed response cache with TTL and LRU eviction."""

    def __init__(self, config: CacheConfig) -> None:
        self.config = config
        self._db: Optional[sqlite3.Connection] = None
        self._lock = threading.Lock()
        self._stats = CacheStats()

    def open(self) -> None:
        """Create cache directory and initialize database."""
        self.config.cache_dir.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(
            str(self.config.db_path),
            check_same_thread=False,
            isolation_level=None,  # autocommit
        )
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._create_tables()
        self._load_stats()

    def close(self) -> None:
        """Close database connection."""
        if self._db:
            self._db.close()
            self._db = None

    def _create_tables(self) -> None:
        """Create database tables if they don't exist."""
        with self._lock:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS cache_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_key TEXT NOT NULL UNIQUE,
                    session_key TEXT NOT NULL,
                    model TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    response_content TEXT,
                    tool_calls_json TEXT,
                    finish_reason TEXT,
                    usage_json TEXT,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    hit_count INTEGER DEFAULT 0,
                    last_hit_at REAL,
                    response_chars INTEGER DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS idx_cache_entries_expires
                    ON cache_entries(expires_at);
                CREATE INDEX IF NOT EXISTS idx_cache_entries_session
                    ON cache_entries(session_key);
                CREATE INDEX IF NOT EXISTS idx_cache_entries_model
                    ON cache_entries(model);

                CREATE TABLE IF NOT EXISTS cache_stats (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    total_hits INTEGER DEFAULT 0,
                    total_misses INTEGER DEFAULT 0,
                    total_puts INTEGER DEFAULT 0,
                    total_invalidations INTEGER DEFAULT 0,
                    last_reset_at REAL
                );

                CREATE TABLE IF NOT EXISTS cache_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    event TEXT NOT NULL,
                    request_key TEXT,
                    session_key TEXT,
                    model TEXT,
                    provider TEXT,
                    details TEXT
                );
            """)

            # Ensure stats row exists
            self._db.execute(
                "INSERT OR IGNORE INTO cache_stats (id, last_reset_at) VALUES (1, ?)",
                (time.time(),),
            )

    def _load_stats(self) -> None:
        """Load stats from database."""
        with self._lock:
            row = self._db.execute(
                "SELECT total_hits, total_misses, total_puts FROM cache_stats WHERE id = 1"
            ).fetchone()
            if row:
                self._stats.total_hits = row[0]
                self._stats.total_misses = row[1]
                self._stats.total_puts = row[2]

    def get(self, request_key: str) -> Optional[CacheEntry]:
        """
        Return cached entry if exists and not expired.

        Returns None on miss.
        """
        now = time.time()
        with self._lock:
            row = self._db.execute(
                """
                SELECT request_key, response_content, tool_calls_json,
                       finish_reason, usage_json, created_at, expires_at, hit_count
                FROM cache_entries
                WHERE request_key = ? AND expires_at > ?
                """,
                (request_key, now),
            ).fetchone()

            if row:
                # Update hit count
                self._db.execute(
                    """
                    UPDATE cache_entries
                    SET hit_count = hit_count + 1, last_hit_at = ?
                    WHERE request_key = ?
                    """,
                    (now, request_key),
                )
                self._stats.total_hits += 1
                self._update_stats_db()

                return CacheEntry(
                    request_key=row[0],
                    response_content=row[1],
                    tool_calls=json.loads(row[2]) if row[2] else None,
                    finish_reason=row[3],
                    usage=json.loads(row[4]) if row[4] else None,
                    created_at=row[5],
                    expires_at=row[6],
                    hit_count=row[7] + 1,
                )

            self._stats.total_misses += 1
            self._update_stats_db()
            return None

    def put(
        self,
        request_key: str,
        session_key: str,
        model: str,
        provider: str,
        response_content: str,
        tool_calls: Optional[List[Dict[str, Any]]] = None,
        finish_reason: str = "stop",
        usage: Optional[Dict[str, Any]] = None,
        ttl_seconds: Optional[int] = None,
    ) -> None:
        """Store a response in the cache."""
        if not self.config.enabled:
            return

        # Truncate large responses
        if len(response_content) > self.config.max_cacheable_response_chars:
            response_content = response_content[
                : self.config.max_cacheable_response_chars
            ]

        now = time.time()
        ttl = ttl_seconds or self.config.default_ttl_seconds
        expires_at = now + min(ttl, self.config.max_ttl_seconds)

        with self._lock:
            try:
                self._db.execute(
                    """
                    INSERT OR REPLACE INTO cache_entries
                    (request_key, session_key, model, provider,
                     response_content, tool_calls_json, finish_reason, usage_json,
                     created_at, expires_at, hit_count, response_chars)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        request_key,
                        session_key,
                        model,
                        provider,
                        response_content,
                        json.dumps(tool_calls) if tool_calls else None,
                        finish_reason,
                        json.dumps(usage) if usage else None,
                        now,
                        expires_at,
                        len(response_content),
                    ),
                )
                self._stats.total_puts += 1
                self._update_stats_db()

                # Evict if over max entries
                self._evict_if_needed()

            except sqlite3.Error as e:
                logger.warning("Failed to cache response: %s", e)

    def invalidate(self, request_key: str) -> bool:
        """Delete a specific cache entry. Returns True if existed."""
        with self._lock:
            cursor = self._db.execute(
                "DELETE FROM cache_entries WHERE request_key = ?",
                (request_key,),
            )
            return cursor.rowcount > 0

    def clear(self) -> int:
        """Delete all cache entries. Returns count deleted."""
        with self._lock:
            cursor = self._db.execute("DELETE FROM cache_entries")
            count = cursor.rowcount
            self._log_event("clear", details=f"Deleted {count} entries")
            return count

    def cleanup_expired(self) -> int:
        """Delete expired entries. Returns count deleted."""
        now = time.time()
        with self._lock:
            cursor = self._db.execute(
                "DELETE FROM cache_entries WHERE expires_at <= ?",
                (now,),
            )
            count = cursor.rowcount
            if count > 0:
                self._log_event("cleanup", details=f"Removed {count} expired entries")
            return count

    def stats(self) -> CacheStats:
        """Return cache statistics."""
        now = time.time()
        with self._lock:
            row = self._db.execute(
                """
                SELECT COUNT(*),
                       SUM(CASE WHEN expires_at <= ? THEN 1 ELSE 0 END),
                       MIN(created_at),
                       MAX(created_at)
                FROM cache_entries
                """,
                (now,),
            ).fetchone()

            total = row[0] or 0
            expired = row[1] or 0
            oldest = row[2]
            newest = row[3]

            total_requests = self._stats.total_hits + self._stats.total_misses
            hit_rate = (
                self._stats.total_hits / total_requests if total_requests > 0 else 0.0
            )

            return CacheStats(
                total_entries=total,
                expired_entries=expired,
                total_hits=self._stats.total_hits,
                total_misses=self._stats.total_misses,
                total_puts=self._stats.total_puts,
                hit_rate=hit_rate,
                oldest_entry_age_seconds=(now - oldest) if oldest else None,
                newest_entry_age_seconds=(now - newest) if newest else None,
            )

    def reset_stats(self) -> None:
        """Reset hit/miss counters."""
        with self._lock:
            self._stats = CacheStats()
            self._db.execute(
                """
                UPDATE cache_stats
                SET total_hits = 0, total_misses = 0, total_puts = 0,
                    total_invalidations = 0, last_reset_at = ?
                WHERE id = 1
                """,
                (time.time(),),
            )

    def entries(self, limit: int = 50) -> List[CacheEntrySummary]:
        """List cached entries with metadata."""
        with self._lock:
            rows = self._db.execute(
                """
                SELECT request_key, model, provider, created_at,
                       expires_at, hit_count, response_chars
                FROM cache_entries
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

            return [
                CacheEntrySummary(
                    request_key=row[0],
                    model=row[1],
                    provider=row[2],
                    created_at=row[3],
                    expires_at=row[4],
                    hit_count=row[5],
                    response_chars=row[6],
                )
                for row in rows
            ]

    # ── Internal helpers ──────────────────────────────────────

    def _evict_if_needed(self) -> None:
        """Evict oldest entries if over max_entries."""
        count = self._db.execute("SELECT COUNT(*) FROM cache_entries").fetchone()[0]
        if count > self.config.max_entries:
            # Delete oldest entries (LRU by created_at)
            to_delete = count - self.config.max_entries
            self._db.execute(
                """
                DELETE FROM cache_entries
                WHERE id IN (
                    SELECT id FROM cache_entries
                    ORDER BY created_at ASC
                    LIMIT ?
                )
                """,
                (to_delete,),
            )
            self._log_event("evict", details=f"Evicted {to_delete} entries")

    def _update_stats_db(self) -> None:
        """Update stats in database."""
        self._db.execute(
            """
            UPDATE cache_stats
            SET total_hits = ?, total_misses = ?, total_puts = ?
            WHERE id = 1
            """,
            (self._stats.total_hits, self._stats.total_misses, self._stats.total_puts),
        )

    def _log_event(
        self,
        event: str,
        request_key: str = "",
        session_key: str = "",
        model: str = "",
        provider: str = "",
        details: str = "",
    ) -> None:
        """Log a cache event."""
        try:
            self._db.execute(
                """
                INSERT INTO cache_log
                (timestamp, event, request_key, session_key, model, provider, details)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (time.time(), event, request_key, session_key, model, provider, details),
            )
        except sqlite3.Error:
            pass  # Non-critical
