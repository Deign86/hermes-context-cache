# hermes-context-cache

SHA256-based prompt caching for non-Anthropic models in Hermes Agent.

## How It Works

This plugin provides **two layers of caching**:

### 1. Provider-Level Prefix Caching (Recommended — ~99% Hit Rate)

Like the [opencode-context-cache](https://github.com/JackDrogon/opencode-context-cache) plugin, this generates a **stable session key** from `user@host:cwd` and injects it as provider-specific headers. The provider caches the prompt prefix and reuses it across requests.

**This is how you get 99% hit rates.**

| Provider | Header/Field | Example |
|----------|--------------|---------|
| OpenRouter | `X-OpenRouter-Cache: true` | Enables prefix caching |
| xAI / Grok | `x-grok-conv-id: <session_key>` | Routes to same server |
| Anthropic | `x-session-id: <session_key>` | Relay/gateway setups |
| DeepSeek | `x-session-id`, `conversation_id` | Relay/gateway setups |
| OpenAI | `x-session-id: <session_key>` | Relay/gateway setups |
| Google | `x-session-id: <session_key>` | Relay/gateway setups |
| Generic | `x-session-id`, `conversation_id`, `session_id` | OpenAI-compatible providers |

**How it works:**
1. Plugin generates stable key: `user@host:cwd` → SHA256
2. Injects key as headers into API request
3. Provider recognizes same key → caches prompt prefix
4. Even with different messages, prefix is reused → **~99% hit rate**

### 2. Local SQLite Response Caching (Optional — Exact Match)

Stores actual API responses in a local SQLite database. Useful for:
- Repeated identical queries
- Offline/cached responses
- Cost savings on exact duplicates

**Note:** This gives lower hit rates than provider prefix caching because it requires exact request matching.

## Installation

### Option 1: Copy to Hermes plugins directory

```bash
# Find your HERMES_HOME
hermes status | grep "Project:"

# Copy plugin (replace with your HERMES_HOME)
cp -r plugins/hermes-context-cache $HERMES_HOME/plugins/

# Enable in config
hermes plugins enable hermes-context-cache
```

### Option 2: Manual installation

1. Copy `plugins/hermes-context-cache/` to `~/.hermes/plugins/` (or `$HERMES_HOME/plugins/`)
2. Add to `config.yaml`:
   ```yaml
   plugins:
     enabled:
       - hermes-context-cache
   ```

### Apply Core Change (Required)

The plugin requires a small core change to `agent/conversation_loop.py` to make `pre_api_request` returnable. See `conversation_loop.py.patch` for the diff.

## Configuration

All configuration is via environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `HERMES_CONTEXT_CACHE_ENABLED` | `true` | Enable/disable the cache |
| `HERMES_CONTEXT_CACHE_DEBUG` | `false` | Enable debug logging |
| `HERMES_CACHE_SESSION_KEY` | (auto) | Manual session key override |
| `HERMES_CACHE_TTL` | `3600` | Cache TTL in seconds |
| `HERMES_CACHE_DIR` | `$HERMES_HOME/cache/context-cache/` | Cache directory |
| `HERMES_CACHE_MAX_ENTRIES` | `10000` | Maximum cache entries |

## Verifying Hit Rate

### Check OpenRouter Hit Rate

After making a few requests, check the response headers:

```bash
# First request (cache miss)
curl -i https://openrouter.ai/api/v1/chat/completions \
  -H "Authorization: Bearer $OPENROUTER_API_KEY" \
  -H "Content-Type: application/json" \
  -H "X-OpenRouter-Cache: true" \
  -d '{"model": "openai/gpt-4o-mini", "messages": [{"role": "user", "content": "Hello"}]}'

# Response headers should show:
# X-OpenRouter-Cache-Status: MISS

# Second request (cache hit)
curl -i https://openrouter.ai/api/v1/chat/completions \
  -H "Authorization: Bearer $OPENROUTER_API_KEY" \
  -H "Content-Type: application/json" \
  -H "X-OpenRouter-Cache: true" \
  -d '{"model": "openai/gpt-4o-mini", "messages": [{"role": "user", "content": "Hello"}]}'

# Response headers should show:
# X-OpenRouter-Cache-Status: HIT
# X-OpenRouter-Cache-Age: 12
# X-OpenRouter-Cache-TTL: 288
```

### Check Local Cache Stats

```
/cc-stats
```

### Check xAI Hit Rate

xAI returns `cached_tokens` in the usage object:

```json
{
  "usage": {
    "prompt_tokens_details": {
      "cached_tokens": 100
    }
  }
}
```

## Slash Commands

| Command | Description |
|---------|-------------|
| `/cc-stats` | Show cache statistics (hits, misses, hit rate) |
| `/cc-clear` | Clear all cached entries |
| `/cc-list [N]` | List cached entries (default: 20) |
| `/cc-toggle` | Enable/disable caching |

## CLI Commands

```bash
hermes context-cache stats      # Show statistics
hermes context-cache clear      # Clear all entries
hermes context-cache list [--limit N]  # List entries
hermes context-cache toggle     # Enable/disable
hermes context-cache cleanup    # Remove expired entries
```

## Cache Storage

Responses are stored in SQLite at `$HERMES_HOME/cache/context-cache/context-cache.db`:

- **WAL mode** for concurrent read/write performance
- **Automatic cleanup** of expired entries
- **LRU eviction** when max entries exceeded
- **Thread-safe** with proper locking

## Architecture

```
hermes-context-cache/
├── plugin.yaml      # Plugin manifest
├── __init__.py      # Entry point (register(ctx))
├── config.py        # Configuration from env vars
├── resolver.py      # SHA256 key generation
├── cache.py         # SQLite storage (TTL, LRU)
├── hooks.py         # Hook callbacks + provider detection
├── commands.py      # Slash commands
└── README.md        # This file
```

## Comparison with opencode-context-cache

| Feature | opencode-context-cache | hermes-context-cache |
|---------|----------------------|---------------------|
| Runtime | OpenCode (Node.js) | Hermes Agent (Python) |
| Provider prefix caching | ✅ (via headers) | ✅ (via headers) |
| Local response caching | ❌ | ✅ (SQLite) |
| Session key generation | SHA256 (user@host:cwd) | SHA256 (user@host:cwd) |
| Provider support | All (generic headers) | All (provider-specific) |
| Slash commands | ❌ | ✅ |
| CLI commands | ❌ | ✅ |

## Provider-Specific Notes

### OpenRouter

- Requires `X-OpenRouter-Cache: true` header
- TTL defaults to 300 seconds (5 minutes)
- Check `X-OpenRouter-Cache-Status` in response headers

### xAI / Grok

- Chat Completions API: `x-grok-conv-id` header
- Responses API: `prompt_cache_key` field in request body
- Check `cached_tokens` in usage object

### Anthropic (via OpenRouter or relay)

- `cache_control: {"type": "ephemeral"}` in content blocks
- 5-minute or 1-hour TTL
- Check `cached_tokens` in usage object

### DeepSeek

- Session headers for relay/gateway setups
- `x-session-id` and `conversation_id` headers

## Troubleshooting

### Plugin not loading

```bash
# Check if plugin is enabled
hermes plugins list | grep context-cache

# Enable if not
hermes plugins enable hermes-context-cache

# Check debug logs
export HERMES_PLUGINS_DEBUG=1
hermes chat -q "test"
```

### Low hit rate

1. **Check provider support**: Not all providers support prefix caching
2. **Check headers**: Ensure correct headers are being injected
3. **Check session key**: Use `HERMES_CACHE_SESSION_KEY` for stable key
4. **Check TTL**: Provider may have short TTL (OpenRouter: 300s)

### Cache not working

```bash
# Check cache directory
ls -la $HERMES_HOME/cache/context-cache/

# Check database
sqlite3 $HERMES_HOME/cache/context-cache/context-cache.db "SELECT COUNT(*) FROM cache_entries;"

# Check stats
/cc-stats
```

## License

MIT
