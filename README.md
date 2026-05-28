# hermes-context-cache

SHA256-based prompt caching for non-Anthropic models in Hermes Agent.

## How It Works

This plugin provides two layers of caching:

### 1. Provider-Level Prefix Caching

Like the opencode-context-cache plugin, this generates a stable session key from `user@host:cwd` and injects it as session headers. The provider caches the prompt prefix and reuses it across requests.

This is how you get high cache hit rates (75%+ with most providers, 99% with OpenRouter/xAI).

| Provider | Headers Injected |
|----------|------------------|
| OpenRouter | `X-OpenRouter-Cache: true` |
| xAI / Grok | `x-grok-conv-id: <session_key>` |
| OpenAI | `x-session-id: <session_key>` |
| Anthropic (via relay) | `x-session-id: <session_key>` |
| Generic | `x-session-id`, `conversation_id`, `session_id` |

### 2. Local SQLite Response Caching

Stores actual API responses in a local SQLite database. Useful for:
- Repeated identical queries
- Offline/cached responses
- Cost savings on exact duplicates

## Installation

### Step 1: Find your HERMES_HOME

Run this command to find your Hermes installation directory:

```bash
hermes status | grep "Project:"
```

This will output something like:

```
Project: C:\Users\YourName\AppData\Local\hermes
```

### Step 2: Copy the plugin

Copy the entire `hermes-context-cache` folder to your Hermes plugins directory:

```bash
# Windows (replace with your actual path from Step 1)
cp -r hermes-context-cache C:\Users\YourName\AppData\Local\hermes\plugins\

# macOS/Linux
cp -r hermes-context-cache ~/.hermes/plugins/
```

### Step 3: Enable the plugin

Edit your `config.yaml` file (located in your HERMES_HOME directory) and add the plugin to the enabled list:

```yaml
plugins:
  enabled:
    - agentmemory
    - hermes-context-cache
```

### Step 4: Restart Hermes

Close and restart Hermes for the plugin to take effect.

### Step 5: Verify installation

Run this command to confirm the plugin is loaded:

```bash
hermes plugins list | grep context-cache
```

You should see:

```
hermes-context-cache | enabled | 1.0.0 | SHA256-based prompt caching... | user
```

## Configuration

All configuration is via environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `HERMES_CONTEXT_CACHE_ENABLED` | `true` | Enable/disable the cache |
| `HERMES_CONTEXT_CACHE_DEBUG` | `false` | Enable debug logging |
| `HERMES_CACHE_SESSION_KEY` | (auto) | Manual session key override |
| `HERMES_CACHE_TTL` | `3600` | Cache TTL in seconds |
| `HERMES_CACHE_MAX_ENTRIES` | `10000` | Maximum cache entries |

## Verifying Cache Hit Rate

### Check provider-side caching

Make a request and check the response for `cached_tokens`:

```bash
curl -s https://api.openai.com/v1/chat/completions \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 10}' \
  | python -m json.tool | grep cached_tokens
```

You should see:

```json
"prompt_tokens_details": {
  "cached_tokens": 192
}
```

### Check local cache stats

```
/cc-stats
```

## Slash Commands

| Command | Description |
|---------|-------------|
| `/cc-stats` | Show cache statistics |
| `/cc-clear` | Clear all cached entries |
| `/cc-list` | List cached entries |
| `/cc-toggle` | Enable/disable caching |

## CLI Commands

```bash
hermes context-cache stats
hermes context-cache clear
hermes context-cache list
hermes context-cache toggle
hermes context-cache cleanup
```

## Architecture

```
hermes-context-cache/
  plugin.yaml      # Plugin manifest
  __init__.py      # Entry point
  config.py        # Configuration
  resolver.py      # SHA256 key generation
  cache.py         # SQLite storage
  hooks.py         # Hook callbacks
  commands.py      # Slash commands
```

## Core Change Required

This plugin requires a small change to `agent/conversation_loop.py` to make the `pre_api_request` hook returnable. The change is approximately 80 lines and allows plugins to:

1. Return cached responses to short-circuit API calls
2. Inject headers into API requests
3. Inject extra body fields into API requests

See the diff in the repository for the exact changes.

## How the Original opencode-context-cache Achieves 99%

The original plugin achieves 97.99% hit rate because:

1. It operates in a coding context with a very large system prompt (~160K tokens)
2. The system prompt includes tools, project context, and rules
3. User messages are relatively small (~3K tokens)
4. The provider caches the prefix and reuses it

With Hermes, your system prompt size depends on:
- Number of enabled toolsets (more tools = larger prompt)
- Skills loaded
- Memory context
- Project rules (AGENTS.md, CLAUDE.md)

## License

MIT
