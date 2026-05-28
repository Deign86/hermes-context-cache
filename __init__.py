"""
hermes-context-cache plugin for Hermes Agent.

Provides SHA256-based prompt caching for non-Anthropic models with local SQLite storage.

Features:
  - Stable SHA256 cache keys from request content (model + messages + params)
  - Local SQLite response cache with TTL and LRU eviction
  - Provider-level prefix caching via session ID injection
  - Works with any provider (OpenRouter, DeepSeek, xAI, etc.)
  - Slash commands for cache management (/cc-stats, /cc-clear, /cc-list)
  - CLI commands for out-of-session management

Environment variables:
  HERMES_CONTEXT_CACHE_ENABLED    - Enable/disable (default: true)
  HERMES_CONTEXT_CACHE_DEBUG      - Debug logging (default: false)
  HERMES_CACHE_SESSION_KEY        - Manual session key override
  HERMES_CACHE_TTL                - TTL in seconds (default: 3600)
  HERMES_CACHE_DIR                - Custom cache directory
  HERMES_CACHE_MAX_ENTRIES        - Max cache entries (default: 10000)
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# Ensure plugin directory is importable
_plugin_dir = str(Path(__file__).parent)
if _plugin_dir not in sys.path:
    sys.path.insert(0, _plugin_dir)

from config import CacheConfig, get_config, reset_config
from cache import ResponseCache
from resolver import CacheKeyResolver
from hooks import ContextCacheHooks
from commands import register_commands

logger = logging.getLogger(__name__)


def register(ctx) -> None:
    """Called by the Hermes plugin system at startup."""
    try:
        # Load config
        config = get_config()

        # Setup logging
        _setup_logging(config)

        logger.info("hermes-context-cache plugin starting (enabled=%s)", config.enabled)

        # Initialize components
        cache = ResponseCache(config)
        cache.open()

        resolver = CacheKeyResolver(config)
        hooks = ContextCacheHooks(config, cache, resolver)

        # Register hooks
        hooks.register(ctx)

        # Register slash commands
        register_commands(ctx, cache, config)

        # Register CLI commands
        _register_cli(ctx, cache, config)

        logger.info("hermes-context-cache plugin initialized successfully")

    except Exception as e:
        logger.error("Failed to initialize hermes-context-cache: %s", e, exc_info=True)


def _setup_logging(config: CacheConfig) -> None:
    """Setup plugin logging."""
    if not config.debug:
        return

    try:
        config.cache_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(str(config.log_path))
        handler.setFormatter(
            logging.Formatter("[%(asctime)s] [%(name)s] %(levelname)s: %(message)s")
        )
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
    except Exception:
        # Fallback to stderr
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("[context-cache] %(levelname)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)


def _register_cli(ctx, cache: ResponseCache, config: CacheConfig) -> None:
    """Register CLI subcommands."""

    def setup_parser(subparser):
        # hermes context-cache stats
        stats_parser = subparser.add_parser("stats", help="Show cache statistics")
        stats_parser.set_defaults(func=_cli_stats(cache, config))

        # hermes context-cache clear
        clear_parser = subparser.add_parser("clear", help="Clear all cached entries")
        clear_parser.set_defaults(func=_cli_clear(cache))

        # hermes context-cache list
        list_parser = subparser.add_parser("list", help="List cached entries")
        list_parser.add_argument(
            "--limit", type=int, default=20, help="Max entries to show"
        )
        list_parser.set_defaults(func=_cli_list(cache))

        # hermes context-cache toggle
        toggle_parser = subparser.add_parser("toggle", help="Enable/disable cache")
        toggle_parser.set_defaults(func=_cli_toggle(config))

        # hermes context-cache cleanup
        cleanup_parser = subparser.add_parser(
            "cleanup", help="Remove expired entries"
        )
        cleanup_parser.set_defaults(func=_cli_cleanup(cache))

    ctx.register_cli_command(
        name="context-cache",
        help="Manage prompt context cache",
        setup_fn=setup_parser,
    )


def _cli_stats(cache: ResponseCache, config: CacheConfig):
    """CLI handler for stats."""

    def handler(args):
        stats = cache.stats()
        print(f"Context Cache Statistics")
        print(f"  Status: {'Enabled' if config.enabled else 'Disabled'}")
        print(f"  Total entries: {stats.total_entries}")
        print(f"  Expired entries: {stats.expired_entries}")
        print(f"  Cache hits: {stats.total_hits}")
        print(f"  Cache misses: {stats.total_misses}")
        print(f"  Total puts: {stats.total_puts}")
        print(f"  Hit rate: {stats.hit_rate:.1%}")

    return handler


def _cli_clear(cache: ResponseCache):
    """CLI handler for clear."""

    def handler(args):
        count = cache.clear()
        print(f"Cleared {count} cached entries.")

    return handler


def _cli_list(cache: ResponseCache):
    """CLI handler for list."""

    def handler(args):
        import time

        limit = getattr(args, "limit", 20)
        entries = cache.entries(limit=limit)

        if not entries:
            print("No cached entries.")
            return

        now = time.time()
        print(f"Cached Entries (showing {len(entries)})")
        print("-" * 70)

        for entry in entries:
            age = now - entry.created_at
            if age < 60:
                age_str = f"{age:.0f}s"
            elif age < 3600:
                age_str = f"{age / 60:.0f}m"
            else:
                age_str = f"{age / 3600:.1f}h"

            key_display = entry.request_key[:16] + "..."
            print(
                f"  {key_display}  {entry.model}/{entry.provider}  "
                f"hits:{entry.hit_count}  age:{age_str}  "
                f"chars:{entry.response_chars}"
            )

    return handler


def _cli_toggle(config: CacheConfig):
    """CLI handler for toggle."""

    def handler(args):
        config.enabled = not config.enabled
        status = "enabled" if config.enabled else "disabled"
        print(f"Context cache {status}.")

    return handler


def _cli_cleanup(cache: ResponseCache):
    """CLI handler for cleanup."""

    def handler(args):
        count = cache.cleanup_expired()
        print(f"Removed {count} expired entries.")

    return handler
