"""
Slash commands for hermes-context-cache plugin.

Provides:
  /cc-stats   - Show cache statistics
  /cc-clear   - Clear all cached entries
  /cc-list    - List cached entries
  /cc-toggle  - Enable/disable caching
"""

from __future__ import annotations

import time
from typing import Any

from config import CacheConfig
from cache import ResponseCache


def register_commands(ctx: Any, cache: ResponseCache, config: CacheConfig) -> None:
    """Register slash commands for cache management."""
    ctx.register_command(
        "cc-stats",
        handle_stats(cache, config),
        description="Show context cache statistics",
    )
    ctx.register_command(
        "cc-clear",
        handle_clear(cache),
        description="Clear all cached responses",
    )
    ctx.register_command(
        "cc-list",
        handle_list(cache),
        description="List cached responses",
    )
    ctx.register_command(
        "cc-toggle",
        handle_toggle(config),
        description="Toggle context cache on/off",
    )


def handle_stats(cache: ResponseCache, config: CacheConfig):
    """Return a handler for /cc-stats."""

    def handler(args: str = "") -> str:
        stats = cache.stats()
        lines = [
            "📊 Context Cache Statistics",
            "─" * 40,
            f"Status: {'✅ Enabled' if config.enabled else '❌ Disabled'}",
            f"Total entries: {stats.total_entries}",
            f"Expired entries: {stats.expired_entries}",
            f"Cache hits: {stats.total_hits}",
            f"Cache misses: {stats.total_misses}",
            f"Total puts: {stats.total_puts}",
            f"Hit rate: {stats.hit_rate:.1%}",
        ]

        if stats.oldest_entry_age_seconds is not None:
            age = stats.oldest_entry_age_seconds
            if age < 60:
                lines.append(f"Oldest entry: {age:.0f}s ago")
            elif age < 3600:
                lines.append(f"Oldest entry: {age / 60:.0f}m ago")
            else:
                lines.append(f"Oldest entry: {age / 3600:.1f}h ago")

        if stats.newest_entry_age_seconds is not None:
            age = stats.newest_entry_age_seconds
            if age < 60:
                lines.append(f"Newest entry: {age:.0f}s ago")
            elif age < 3600:
                lines.append(f"Newest entry: {age / 60:.0f}m ago")
            else:
                lines.append(f"Newest entry: {age / 3600:.1f}h ago")

        lines.append("─" * 40)
        lines.append("TTL: {}s | Max entries: {}".format(
            config.default_ttl_seconds,
            config.max_entries,
        ))

        return "\n".join(lines)

    return handler


def handle_clear(cache: ResponseCache):
    """Return a handler for /cc-clear."""

    def handler(args: str = "") -> str:
        count = cache.clear()
        return f"🗑️ Cleared {count} cached entries."

    return handler


def handle_list(cache: ResponseCache):
    """Return a handler for /cc-list."""

    def handler(args: str = "") -> str:
        # Parse limit from args
        limit = 20
        if args.strip():
            try:
                limit = int(args.strip())
                limit = max(1, min(limit, 100))
            except ValueError:
                pass

        entries = cache.entries(limit=limit)
        if not entries:
            return "📭 No cached entries."

        now = time.time()
        lines = [
            f"📋 Cached Entries (showing {len(entries)})",
            "─" * 60,
        ]

        for entry in entries:
            # Format age
            age = now - entry.created_at
            if age < 60:
                age_str = f"{age:.0f}s"
            elif age < 3600:
                age_str = f"{age / 60:.0f}m"
            else:
                age_str = f"{age / 3600:.1f}h"

            # Truncate key for display
            key_display = entry.request_key[:16] + "..."

            lines.append(
                f"  {key_display}  {entry.model}/{entry.provider}  "
                f"hits:{entry.hit_count}  age:{age_str}  "
                f"chars:{entry.response_chars}"
            )

        lines.append("─" * 60)
        lines.append("Use /cc-stats for summary, /cc-clear to clear all.")

        return "\n".join(lines)

    return handler


def handle_toggle(config: CacheConfig):
    """Return a handler for /cc-toggle."""

    def handler(args: str = "") -> str:
        config.enabled = not config.enabled
        status = "enabled" if config.enabled else "disabled"
        emoji = "✅" if config.enabled else "❌"
        return f"{emoji} Context cache {status}."

    return handler
