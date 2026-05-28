"""
Hook callbacks for hermes-context-cache plugin.

Registers pre/post API request hooks for caching.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Optional

from config import CacheConfig
from cache import ResponseCache
from resolver import CacheKeyResolver

logger = logging.getLogger(__name__)


class ContextCacheHooks:
    """Manages all hook registrations and callbacks."""

    def __init__(
        self,
        config: CacheConfig,
        cache: ResponseCache,
        resolver: CacheKeyResolver,
    ) -> None:
        self.config = config
        self.cache = cache
        self.resolver = resolver
        self._session_keys: Dict[str, str] = {}  # session_id -> session_key
        self._pending_requests: Dict[str, Dict[str, Any]] = {}  # task_id -> request info

    def register(self, ctx: Any) -> None:
        """Register all hooks with the plugin context."""
        ctx.register_hook("pre_llm_call", self.on_pre_llm_call)
        ctx.register_hook("post_llm_call", self.on_post_llm_call)
        ctx.register_hook("pre_api_request", self.on_pre_api_request)
        ctx.register_hook("post_api_request", self.on_post_api_request)
        ctx.register_hook("on_session_start", self.on_session_start)
        ctx.register_hook("on_session_end", self.on_session_end)

    # ── Hook callbacks ────────────────────────────────────────

    def on_pre_llm_call(
        self,
        *,
        session_id: str = "",
        user_message: str = "",
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        is_first_turn: bool = False,
        model: str = "",
        platform: str = "",
        sender_id: str = "",
        **kwargs: Any,
    ) -> Optional[Dict[str, str]]:
        """
        Pre-LLM call hook.

        Computes and caches the session key for later use.
        Returns context to inject into user message (for observability).
        """
        if not self.config.enabled:
            return None

        # Compute session key
        session_key = self.resolver.resolve_session_key(
            session_id=session_id,
            sender_id=sender_id,
        )
        self._session_keys[session_id] = session_key

        return None  # Don't inject context - preserve prompt caching

    def on_post_llm_call(
        self,
        *,
        session_id: str = "",
        user_message: str = "",
        assistant_response: str = "",
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        model: str = "",
        platform: str = "",
        **kwargs: Any,
    ) -> None:
        """Post-LLM call hook. Logs turn completion."""
        if not self.config.enabled:
            return

        # Cleanup pending requests for this session
        task_id = kwargs.get("task_id", "")
        if task_id in self._pending_requests:
            del self._pending_requests[task_id]

    def on_pre_api_request(
        self,
        *,
        session_id: str = "",
        task_id: str = "",
        model: str = "",
        provider: str = "",
        base_url: str = "",
        api_mode: str = "chat_completions",
        request_messages: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[Dict[str, Any]]:
        """
        Pre-API request hook.

        1. Checks local SQLite cache for hit → returns cached response
        2. Injects provider-specific headers for prefix caching
        """
        if not self.config.enabled:
            return None

        if not request_messages:
            return None

        # Get session key
        session_key = self._session_keys.get(session_id, "")
        if not session_key:
            session_key = self.resolver.resolve_session_key(session_id=session_id)
            self._session_keys[session_id] = session_key

        # Compute request key
        request_key = self.resolver.compute_request_key(
            messages=request_messages,
            model=model,
            provider=provider,
            max_tokens=max_tokens,
            api_mode=api_mode,
        )

        # Store request info for post-hook
        self._pending_requests[task_id] = {
            "request_key": request_key,
            "session_key": session_key,
            "model": model,
            "provider": provider,
            "api_mode": api_mode,
        }

        # Check cache
        entry = self.cache.get(request_key)
        if entry:
            if self.config.log_cache_hits:
                logger.info(
                    "Cache HIT for model=%s provider=%s key=%s",
                    model,
                    provider,
                    request_key[:16],
                )

            # Return cached response to short-circuit API call
            return {
                "action": "cached",
                "response": {
                    "content": entry.response_content,
                    "tool_calls": entry.tool_calls,
                    "finish_reason": entry.finish_reason,
                    "usage": entry.usage,
                },
            }

        if self.config.log_cache_hits:
            logger.debug(
                "Cache MISS for model=%s provider=%s key=%s",
                model,
                provider,
                request_key[:16],
            )

        # On cache miss: inject session key into multiple headers for prefix caching
        # This matches the opencode-context-cache approach: inject into ALL standard
        # session headers to maximize provider compatibility
        if session_key:
            headers = {
                "x-session-id": session_key,
                "conversation_id": session_key,
                "session_id": session_key,
            }
            
            # Also inject prompt_cache_key into request body for providers that support it
            # (xAI, relay providers, etc.)
            extra_body = {
                "prompt_cache_key": session_key,
            }
            
            return {
                "action": "inject_headers",
                "headers": headers,
                "extra_body": extra_body,
            }

        return None

    def on_post_api_request(
        self,
        *,
        session_id: str = "",
        task_id: str = "",
        model: str = "",
        provider: str = "",
        api_mode: str = "chat_completions",
        response: Any = None,
        assistant_message: Any = None,
        usage: Any = None,
        finish_reason: str = "",
        **kwargs: Any,
    ) -> None:
        """
        Post-API request hook.

        Caches the response for future retrieval.
        """
        if not self.config.enabled:
            return

        # Get pending request info
        request_info = self._pending_requests.pop(task_id, None)
        if not request_info:
            return

        # Extract response content
        content, tool_calls = self._extract_response(response, assistant_message)
        if not content and not tool_calls:
            return

        # Extract usage
        usage_dict = None
        if usage:
            if isinstance(usage, dict):
                usage_dict = usage
            elif hasattr(usage, "__dict__"):
                usage_dict = {
                    k: v
                    for k, v in usage.__dict__.items()
                    if not k.startswith("_")
                }

        # Cache the response
        self.cache.put(
            request_key=request_info["request_key"],
            session_key=request_info["session_key"],
            model=model,
            provider=provider,
            response_content=content or "",
            tool_calls=tool_calls,
            finish_reason=finish_reason or "stop",
            usage=usage_dict,
        )

        logger.debug(
            "Cached response for model=%s provider=%s key=%s",
            model,
            provider,
            request_info["request_key"][:16],
        )

    def on_session_start(self, *, session_id: str = "", **kwargs: Any) -> None:
        """Initialize per-session state."""
        if session_id:
            self._session_keys[session_id] = ""

    def on_session_end(self, *, session_id: str = "", **kwargs: Any) -> None:
        """Cleanup per-session state."""
        self._session_keys.pop(session_id, None)

    # ── Internal helpers ──────────────────────────────────────

    def _extract_response(
        self,
        response: Any,
        assistant_message: Any,
    ) -> tuple[Optional[str], Optional[List[Dict[str, Any]]]]:
        """
        Extract content and tool_calls from response.

        Handles both dict and object responses.
        """
        content = None
        tool_calls = None

        # Try assistant_message first (more reliable)
        if assistant_message:
            if isinstance(assistant_message, dict):
                content = assistant_message.get("content")
                tool_calls = assistant_message.get("tool_calls")
            elif hasattr(assistant_message, "content"):
                content = assistant_message.content
                if hasattr(assistant_message, "tool_calls"):
                    tc = assistant_message.tool_calls
                    if tc:
                        tool_calls = [
                            {
                                "function": {
                                    "name": tc_item.function.name,
                                    "arguments": tc_item.function.arguments,
                                }
                            }
                            for tc_item in tc
                        ]

        # Fallback to response
        if not content and response:
            if isinstance(response, dict):
                choices = response.get("choices", [])
                if choices:
                    msg = choices[0].get("message", {})
                    content = msg.get("content")
                    tool_calls = msg.get("tool_calls")
            elif hasattr(response, "choices"):
                choices = response.choices
                if choices:
                    msg = choices[0].message
                    content = msg.content
                    if hasattr(msg, "tool_calls") and msg.tool_calls:
                        tool_calls = [
                            {
                                "function": {
                                    "name": tc.function.name,
                                    "arguments": tc.function.arguments,
                                }
                            }
                            for tc in msg.tool_calls
                        ]

        return content, tool_calls

    def get_session_key(self, session_id: str) -> str:
        """Get the current session key for a session."""
        return self._session_keys.get(session_id, "")
