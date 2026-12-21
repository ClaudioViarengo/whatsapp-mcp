# WhatsApp MCP — client-independent setup
See [LAN.md](LAN.md) for the systemd deployment with authenticated HTTPS pairing and MCP.

This version exposes 17 tools through standard MCP. Use **stdio** for a local
client, **Streamable HTTP** for clients that accept a server URL, or **SSE** for
older clients. Transport support and configuration keys vary by client; this is
not a claim that every product supports every transport or authentication method.

## Requirements and first start

- Go 1.26.0 or later, a C compiler (SQLite uses CGO), Python 3.11+, and uv.
- FFmpeg is optional, for converting voice messages.
- A WhatsApp account to pair using its **Linked devices** screen.

From the repository root:

```sh
uv sync --project whatsapp-mcp-server --locked
cd whatsapp-bridge
go run .
```

Scan the QR code printed by the bridge. Keep the bridge running. Its REST API
listens only on `127.0.0.1`, preferring port `8080` and automatically selecting
a free port if it is occupied. It is an internal API, not an MCP endpoint.
Do not publish that port. The Python process and bridge need access to the same
message database and media files. The MCP client itself can run elsewhere.
File tools use paths on the server: downloading media does not automatically
transfer its bytes to a remote client.

Port conflicts are handled automatically. To ask the operating system to choose
a free bridge port immediately, start it with:

```sh
WHATSAPP_BRIDGE_PORT=0 go run .
```

The bridge writes its actual API URL to `store/bridge.json`. Python reads this file
on every request, so it follows bridge restarts and port changes automatically.
No fixed `WHATSAPP_BRIDGE_URL` is needed for the normal shared-checkout setup.
The status endpoint is available while waiting for QR pairing.

## Local clients: stdio

Configure the client to launch this command; replace the absolute directory.
The executable can also be the absolute path to `uv` if the client has a limited PATH.

```json
{
  "mcpServers": {
    "whatsapp": {
      "command": "uv",
      "args": [
        "--directory", "/absolute/path/whatsapp-mcp/whatsapp-mcp-server",
        "run", "--locked", "main.py", "--transport", "stdio"
      ]
    }
  }
}
```

Clients such as VS Code use their own configuration envelope (for example
`servers` rather than `mcpServers`). Copy the **command**, **args** and optional
**env** values into the client's MCP configuration, not necessarily this entire
JSON object. This setup has no dependency on Claude Desktop or Cursor.

For a client requiring a direct Python command, run `uv sync` first, then use
`/absolute/path/whatsapp-mcp/whatsapp-mcp-server/.venv/bin/python` as the command
and `/absolute/path/whatsapp-mcp/whatsapp-mcp-server/main.py` as its argument
(`.venv/Scripts/python.exe` on Windows).

## URL-based clients: Streamable HTTP

In a second terminal, from the repository root:

```sh
uv run --project whatsapp-mcp-server --locked whatsapp-mcp-server/main.py \
  --transport streamable-http --host 127.0.0.1 --port 8765
```

Configure the client with transport **Streamable HTTP** and the URL printed in the
startup log. If port 8765 is free, that URL is:

```text
http://127.0.0.1:8765/mcp
```

If 8765 is occupied, the server reserves another free port and reports its actual
URL. Use `--port 0` to choose a free port without first trying 8765. The URL refers
to the machine running the client. A hosted client cannot access
your computer's localhost; it needs a reachable HTTPS endpoint or a supported tunnel.

For deployment behind a TLS reverse proxy, set `WHATSAPP_MCP_TOKEN` to a secret
and bind the MCP process to the required interface. For example:

```sh
uv run --project whatsapp-mcp-server --locked whatsapp-mcp-server/main.py \
  --transport streamable-http --host 0.0.0.0 --port 8765 \
  --allowed-host mcp.example.com --allowed-origin https://mcp.example.com
```

Replace the hostname with your actual endpoint. Configure the client to send
`Authorization: Bearer <the value of WHATSAPP_MCP_TOKEN>`. The token protects all
HTTP endpoints, including SSE's POST endpoint. Non-loopback binding requires a
token; Host/Origin checks remain enabled. Do not send the token over public HTTP.

The built-in authentication is a static bearer token, **not an OAuth server**.
Clients requiring OAuth discovery/login need a compatible authentication gateway.
Clients unable to set authorization headers should use stdio or a local tunnel.
This is a single WhatsApp account server, not a multi-user service.

## Older clients: HTTP + SSE

```sh
uv run --project whatsapp-mcp-server --locked whatsapp-mcp-server/main.py \
  --transport sse --port 8765
```

Configure transport **SSE** using the printed URL; it is
`http://127.0.0.1:8765/sse` only when port 8765 was available.
The client discovers `/messages/` for posting requests. The same token and
Host/Origin settings apply. Run a separate process/port if both HTTP transports
are needed concurrently.

## New and improved tools

| Tool | Purpose |
| --- | --- |
| `list_pending_replies(before?, include_groups=false, limit=20, page=0)` | Candidate chats whose latest stored message is incoming; oldest first. Returns the message ID for replying. |
| `reply_to_message(chat_jid, message_id, message)` | Sends text quoting a message in that exact direct or group chat. |
| `list_messages(..., media_type?, filename?)` | Adds attachment filtering: `image`, `video`, `audio`, `document`, and partial filename matching. |
| `get_connection_status()` | Reports bridge reachability, connection/login, database availability, message count and latest stored timestamp. |
| `get_message_context(..., chat_jid?)` | Resolves duplicate IDs across chats safely and returns chronological context. |

Existing contact, chat, send and download tools remain available. Tool results
are JSON-compatible structured data, with text fallback supplied by the MCP SDK
for older clients. Every returned message includes `id` and `chat_jid`. Read tools
and tools that send/download data expose MCP annotations.

**Behavior changes:** `list_messages` and `get_last_interaction` now return objects
rather than preformatted strings. Search context is nested in each match's
`context.before` and `context.after`, so neighboring messages do not appear as
matches to filters they do not satisfy. Missing chats return null. Invalid input
or database failures produce MCP tool errors rather than an empty success.
Limits are 1–200 messages/chats per page and 0–20 context messages per side.
Dates accept ISO-8601; timestamps without an offset are interpreted as UTC.

Pending replies are a heuristic, not unread receipts or an AI judgment that a
reply is necessary. All queries cover only synchronized local history. A latest
stored timestamp does not certify complete synchronization. Replies quote stored
text/media metadata; thumbnails are not reconstructed. Older history may have
incomplete sender identifiers. New incoming/history messages preserve full JIDs.
Outgoing sends are stored immediately so pending queries do not wait for an echo.

## Authentication inside the MCP client

No separate browser is required when the MCP client renders standard image content.
The server exposes:

- `get_connection_status`: reports `state`, `login_required`, `qr_available`,
  `qr_expires_at` and `next_retry_at` in addition to connection/database information.
- `get_login_qr`: returns text plus a standard MCP `ImageContent` PNG, with
  `structuredContent` containing the status and expiry (without image bytes).
- `reconnect_whatsapp`: wakes the existing recovery worker and returns the same
  login result. It is idempotent and preserves valid credentials and active QR codes.

Typical client flow:

1. Call `get_connection_status` or attempt an operation.
2. If authentication is required, show the QR returned by `get_login_qr` or by
   the blocked operation. The user scans it in **WhatsApp → Linked devices**.
3. Refresh `get_login_qr` after its `qr_expires_at` if it has not been scanned.
   Check `get_connection_status` after scanning; wait for `state=connected`.
4. Retry the intended operation only when its earlier result explicitly says
   `operation_performed=false`. Sends with an unknown outcome are not replayed.

Send, reply and media tools perform an authentication preflight. If offline,
requests return `isError=true`, status with `operation_performed=false`, and the
current QR image when available. They do not enqueue messages. Read-only history
queries remain available offline. Their existing output schemas are preserved;
for the original generic-dictionary tools, FastMCP places structured data inside
`structuredContent.result`.

MCP delivers the QR to the client; the client decides how to render it. The server
cannot force every client to open a login window or update an image already in
chat. Use the expiry to refresh the tool result. Clients without image rendering
can use the bridge's **local** `/login` page at the actual URL printed on startup, which polls and refreshes the QR automatically. Do not expose the
internal bridge port publicly; remote clients receive QR images through the
existing authenticated MCP connection instead.

The bridge stays running during outages and pairing. A single worker monitors
connection health every second and retries with backoff from 2 seconds up to
60 seconds. Existing credentials are reused for network interruptions. After a
WhatsApp logout/unlink event, a new pairing session is created automatically;
message history is retained. Expired QR batches restart automatically and expired
images are removed from responses. Scanning on the phone cannot be automated.
Account restrictions, outdated clients or competing instances are reported as
`action_required` rather than retried indefinitely. Fix the cause and restart the
bridge in those cases. A stopped bridge itself must be restarted by the host or
its service manager; the MCP process does not launch another bridge.

The QR is a temporary login credential: it is excluded from normal status responses
and must not be shared. The terminal still prints the current QR for local setup;
protect the terminal and its logs. Login HTTP responses use `Cache-Control: no-store`.

## Automatic port selection and discovery

Both HTTP services bind and keep their listener open when selecting a port. They
try the preferred port first and fall back to an OS-assigned free port only on an
address-in-use error. Invalid addresses and permission errors are reported rather
than disguised as port conflicts. Port `0` requests automatic allocation directly.
stdio opens no MCP TCP listener; the internal Go bridge still has its own port.

### Bridge address

The Go bridge publishes `store/bridge.json`, for example:

```json
{"url":"http://127.0.0.1:49152/api","pid":1234}
```

The Python resolver uses this order:

1. Explicit `WHATSAPP_BRIDGE_URL`, if configured. This is a fixed override and does
   **not** follow port changes.
2. The JSON file named by `WHATSAPP_BRIDGE_ENDPOINT_FILE`.
3. `bridge.json` next to `WHATSAPP_MESSAGES_DB`, normally inside `whatsapp-bridge/store`.

The bridge honors `WHATSAPP_BRIDGE_ENDPOINT_FILE` too. If using a custom location,
set the same **absolute path** for both processes. JSON discovery accepts local
loopback bridge URLs only; explicit URL overrides remain available for custom
setups. A missing or invalid file produces an actionable error, not a request to
an arbitrary service on a presumed default port. Upgrade both components together:
an older bridge does not publish this file.

### MCP HTTP address

The actual client URL is logged on **stderr** and written after successful app
startup to `.runtime/<transport>-<actual-port>.json` under `whatsapp-mcp-server`.
To choose a predictable file location:

```sh
uv run --project whatsapp-mcp-server --locked whatsapp-mcp-server/main.py \
  --transport streamable-http --port 0 --endpoint-file /absolute/path/mcp-endpoint.json
```

The file contains `url`, `port`, `listen_host`, `transport` and `pid`. It contains no
bearer token. When binding `0.0.0.0` or `::`, the advertised URL is a **local**
loopback URL; configure remote clients with the actual reachable HTTPS hostname.

Endpoint files are updated atomically and removed on normal shutdown. A killed
process may leave a stale file: restart the relevant service to replace it. Each
bridge instance needs its own store/account; multiple MCP HTTP instances use
separate default endpoint files. If assigning `--endpoint-file` manually, give
each concurrent process its own path.

External clients and reverse proxies do not automatically read these files. If
the MCP HTTP port changes, update their URL/upstream, or have your deployment
wrapper read the chosen endpoint file. A preferred port is not a fixed-port
promise. No existing listener is stopped to free a port.

## Environment settings

| Variable | Default | Process |
| --- | --- | --- |
| `WHATSAPP_MESSAGES_DB` | `whatsapp-bridge/store/messages.db` relative to the source | Python |
| `WHATSAPP_BRIDGE_URL` | Unset: discover the bridge from JSON | Python |
| `WHATSAPP_BRIDGE_ENDPOINT_FILE` | Go: `store/bridge.json`; Python: next to the messages DB | Both |
| `WHATSAPP_MCP_TRANSPORT` | `stdio` | Python |
| `WHATSAPP_MCP_HOST` | `127.0.0.1` | Python |
| `WHATSAPP_MCP_PORT` | Preferred `8765`; `0` selects any free port | Python |
| `WHATSAPP_MCP_ENDPOINT_FILE` | `.runtime/<transport>-<actual-port>.json` | Python HTTP |
| `WHATSAPP_MCP_TOKEN` | Unset (local HTTP only) | Python |
| `WHATSAPP_BRIDGE_PORT` | Preferred `8080`; `0` selects any free port | Go bridge |

CLI transport/host/port/endpoint-file options override their environment settings. Database
paths are resolved independently of the MCP client's working directory by default.
The database is opened read-only by Python; start the bridge to initialize it.

## Verification

```sh
uv run --project whatsapp-mcp-server --locked pytest whatsapp-mcp-server/tests -q
cd whatsapp-bridge
go test ./...
go vet ./...
go build -o whatsapp-bridge .
```

Protocol tests use the official MCP SDK client for initialization, discovery,
JSON-schema validation, reads, simulated sends/replies, errors, authentication
and Host checks over all three transports. Go tests cover quote construction,
chat/message ID scoping, own-message participants and offline REST behavior.
Session lifecycle tests additionally simulate network loss, logout, QR expiry, retry backoff, permanent failures and concurrent status requests. MCP tests check login PNGs and blocked sends on all three transports. Port tests additionally hold an unrelated listener open, verify conflict fallback and reservation, connect real MCP clients to the newly selected HTTP/SSE endpoints, and check discovery cleanup. They do not pair with WhatsApp or send real messages. After pairing, verify
`get_connection_status`, then test a quoted reply in a chat you control.
