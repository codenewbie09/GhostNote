# GhostNote — Agent Guide

## Stack

- **Python 3.9+** / **FastAPI** (single-module backend in `main.py`, ~410 lines)
- **Redis 7.0+** (GETDEL for notes, HSET for room metadata, ZSET for messages, SET for members)
- **Vanilla HTML/CSS/JS** frontend in `static/index.html` — no build step
- **cryptography.fernet** for AES-128 encryption (notes + chat messages at rest)
- **WebSockets** via FastAPI for real-time chat broadcasting

## Commands

```bash
pip install -r requirements.txt     # install deps
uvicorn main:app --reload           # dev server
```

No test, lint, typecheck, or format infrastructure exists. Do not add any without explicit request.

## Required env vars (in `.env` or environment)

```
GHOSTNOTE_SECRET_KEY=<fernet_key>   # generate: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
REDIS_URL=redis://localhost:6379     # default: redis://localhost:6380
BASE_URL=http://localhost:8000
```

## Architecture notes

### Notes (existing)
- `main.py` imports `redis.asyncio` directly (no pool abstraction). Redis connection is module-level, closed via FastAPI lifespan.
- Rate limiting: 5 req / 60s per IP, enforced via Redis INCR+TTL pipeline.
- Create: `POST /api/notes` — encrypts `{content, token}` JSON → key is `uuid4`, value is Fernet ciphertext with Redis TTL.
- Read: `GET /api/notes/{note_id}?token=...` — `GETDEL` atomically reads and deletes. Decrypts, validates token, returns content. 404 if missing.

### Chat Rooms (new in v2)
- **Room creation:** `POST /api/rooms` — stores room metadata in Redis hash `room:{id}` with fields: `created_at`, `message_ttl`, `last_active`, `destroyed`. Room token stored separately as `room_token:{id}` with 1h TTL.
- **Room info:** `GET /api/rooms/{id}` — reads room hash and member count (SCARD on `room:{id}:members`).
- **WebSocket lifecycle:** Clients connect to `WS /ws/rooms/{id}?token=`. The endpoint validates the room exists, isn't destroyed, and the token is valid.
- **Join protocol:** Client sends `{"type":"join","nickname":"..."}`. Server adds nickname to `room:{id}:members` (SET), returns `room_state` with members list and TTL, then sends `user_joined` broadcast to all.
- **Message flow:** Client sends `{"type":"message","content":"..."}`. Server encrypts with Fernet, stores in Redis sorted set `room:{id}:msgs` (score = unix timestamp), broadcasts `message` to all connections, and schedules `delayed_broadcast()` to send `message_expired` after TTL seconds.
- **History:** On join, server queries `room:{id}:msgs` for entries with score > now-120s, decrypts them, and sends as `history` to the joining client.
- **Broadcasting:** In-memory `ConnectionManager` class tracks WebSocket sets per room. Single-process only — Redis Pub/Sub would be needed for multi-process scaling.
- **Room expiry:** Background task `room_expiry_watcher` runs every 30s per room. If `last_active` > 300s ago, sets `destroyed=1`, broadcasts `room_destroyed`, and closes all connections.
- **Message TTL:** Configurable per room (10-60s, default 30s). Messages fade out in the UI 2s before TTL expiry.

### Frontend
- **Routing:** `GET /` → note creation / room creation (tabbed). `/notes/{id}?token=` → note reader (showSecret). `/rooms/{id}?token=` → chat room (showChatRoom).
- **Design:** Linear.app-inspired tokens in `:root` (`--canvas: #010102`, `--surface-1: #0f1011`, etc.). No chat bubbles, no avatars, no icons. Messages rendered as `name timestamp content` text lines.
- **Note views:** `showCreate()`, `createNote()`, `showSecret()`, `startCountdown()`, `copyToClipboard()`.
- **Room views:** `showCreateRoom()` (nickname + TTL selector), `createRoom()` (POST to /api/rooms), `showChatRoom()` (join prompt), `joinRoom()` (builds chat UI, opens WebSocket), `connectWebSocket()`, `sendMessage()`, `addMessage()`, `addSystemMessage()`, `fadeMessage()`, `updateMemberCount()`.
- **WebSocket client:** Sends `ping` every 25s for keepalive. Message fade-out scheduled 2s before TTL (CSS transition over 2s). Expired messages get `display: none`.

### Redis key schema
| Key | Type | Purpose | TTL |
|-----|------|---------|-----|
| `{note_id}` | String | Encrypted note content | Note TTL |
| `room:{id}` | Hash | Room metadata | 1h (from create) |
| `room_token:{id}` | String | Room access token | 1h |
| `room:{id}:members` | Set | Nicknames in room | None (cleaned on expiry) |
| `room:{id}:msgs` | Sorted Set | Encrypted messages (score = ts) | 120s sliding |
| `rate:{ip}` | String | Request counter | 60s sliding |

## Frontend routing

- `/` → note creation view with tab bar (Secret Notes | Chat Rooms)
- `/notes/{note_id}` → note reading page (showSecret)
- `/rooms/{room_id}?token=` → chat room join/chat page (showChatRoom)

## Design tokens

```css
--canvas: #010102;       --surface-1: #0f1011;
--surface-2: #141516;    --primary: #5e6ad2;
--ink: #f7f8f8;          --ink-muted: #d0d6e0;
--ink-subtle: #8a8f98;   --ink-tertiary: #62666d;
--hairline: #23252a;     --hairline-strong: #34343a;
```

## Deployment

- Deployed on Render (PaaS). No CI/CD, Dockerfile, or compose files in repo.
