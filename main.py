import asyncio
import json
import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager

import redis.asyncio as redis
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ---------------- CONFIG ----------------
load_dotenv()
BASE_URL = os.getenv("BASE_URL", "https://localhost:8000")
secret_key = os.getenv("GHOSTNOTE_SECRET_KEY")
if not secret_key:
    raise RuntimeError("Missing GHOSTNOTE_SECRET_KEY in .env")

cipher_suite = Fernet(secret_key.encode())

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6380")
r = redis.from_url(REDIS_URL, decode_responses=False)

RATE_LIMIT = 5
WINDOW_SECONDS = 60


# ---------------- LIFESPAN ----------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    print("GhostNote API started")
    yield
    await r.aclose()
    print("Redis connection closed")


app = FastAPI(title="GhostNote API", lifespan=lifespan)


# ---------------- WEBSOCKET MANAGER ----------------
class ConnectionManager:
    """Manages WebSocket connections per room. Single-process in-memory broadcast."""

    def __init__(self):
        self.rooms: dict[str, set[WebSocket]] = {}
        self.expiry_tasks: dict[str, asyncio.Task] = {}
        self.message_tasks: dict[str, set[asyncio.Task]] = {}

    async def connect(self, room_id: str, websocket: WebSocket):
        await websocket.accept()
        if room_id not in self.rooms:
            self.rooms[room_id] = set()
        self.rooms[room_id].add(websocket)

    def disconnect(self, room_id: str, websocket: WebSocket):
        self.rooms[room_id].discard(websocket)
        if not self.rooms[room_id]:
            del self.rooms[room_id]

    async def broadcast(self, room_id: str, message: dict):
        if room_id not in self.rooms:
            return
        dead = set()
        for ws in self.rooms[room_id]:
            try:
                await ws.send_json(message)
            except Exception:
                dead.add(ws)
        for ws in dead:
            self.rooms[room_id].discard(ws)


manager = ConnectionManager()


# ---------------- MODELS ----------------
class NoteRequest(BaseModel):
    content: str
    ttl: int = 360


class RoomCreate(BaseModel):
    nickname: str
    ttl: int = 30


class RoomInfo(BaseModel):
    room_id: str
    room_token: str
    message_ttl: int
    link: str


class RoomInfoResponse(BaseModel):
    room_id: str
    created_at: int
    message_ttl: int
    last_active: int
    member_count: int
    active: bool


# ---------------- RATE LIMIT ----------------
async def check_rate_limit(ip: str):
    key = f"rate:{ip}"

    async with r.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.ttl(key)
        current, ttl = await pipe.execute()

    if ttl == -1:
        await r.expire(key, WINDOW_SECONDS)

    if current > RATE_LIMIT:
        raise HTTPException(
            status_code=429, detail="Too many requests. Try again later."
        )


# ---------------- CREATE NOTE ----------------
@app.post("/api/notes")
async def create_note(request: NoteRequest, http_request: Request):
    client = http_request.client
    ip = client.host if client else "unknown"
    await check_rate_limit(ip)

    note_id = str(uuid.uuid4())
    access_token = secrets.token_urlsafe(16)

    payload = {"content": request.content, "token": access_token}
    encrypted_payload = cipher_suite.encrypt(json.dumps(payload).encode())

    await r.set(name=note_id, value=encrypted_payload, ex=request.ttl)

    return {
        "note_id": note_id,
        "access_token": access_token,
        "link": f"{BASE_URL}/notes/{note_id}?token={access_token}",
    }


# ---------------- READ NOTE ----------------
@app.get("/api/notes/{note_id}")
async def read_note(note_id: str, token: str = Query(...)):
    encrypted_payload = await r.execute_command("GETDEL", note_id)

    if encrypted_payload is None:
        raise HTTPException(status_code=404, detail="Note not found or already read.")

    try:
        payload = json.loads(cipher_suite.decrypt(encrypted_payload).decode())
    except Exception:
        raise HTTPException(status_code=500, detail="Decryption failed.")

    if payload["token"] != token:
        raise HTTPException(status_code=404, detail="Note not found or already read.")

    return {"note_id": note_id, "content": payload["content"], "status": "destroyed"}


# ---------------- FRONTEND ----------------
@app.get("/notes/{note_id}")
async def serve_note_page(note_id: str):
    return FileResponse("static/index.html")


@app.get("/rooms/{room_id}")
async def serve_room_page(room_id: str):
    return FileResponse("static/index.html")


# ---------------- ROOMS ----------------
@app.post("/api/rooms")
async def create_room(request: RoomCreate, http_request: Request):
    client = http_request.client
    ip = client.host if client else "unknown"
    await check_rate_limit(ip)

    room_id = str(uuid.uuid4())
    room_token = secrets.token_urlsafe(16)
    now = int(time.time())

    message_ttl = max(10, min(request.ttl, 60))

    await r.hset(
        f"room:{room_id}",
        mapping={
            "created_at": str(now),
            "message_ttl": str(message_ttl),
            "last_active": str(now),
            "destroyed": "0",
        },
    )
    await r.expire(f"room:{room_id}", 3600)
    await r.set(f"room_token:{room_id}", room_token, ex=3600)

    return RoomInfo(
        room_id=room_id,
        room_token=room_token,
        message_ttl=message_ttl,
        link=f"{BASE_URL}/rooms/{room_id}?token={room_token}",
    )


@app.get("/api/rooms/{room_id}")
async def get_room(room_id: str):
    room = await r.hgetall(f"room:{room_id}")
    if not room:
        raise HTTPException(status_code=404, detail="Room not found.")

    members = await r.scard(f"room:{room_id}:members")

    return RoomInfoResponse(
        room_id=room_id,
        created_at=int(room.get(b"created_at", 0)),
        message_ttl=int(room.get(b"message_ttl", 30)),
        last_active=int(room.get(b"last_active", 0)),
        member_count=members or 0,
        active=room.get(b"destroyed", b"0") != b"1",
    )


# ---------------- WEBSOCKET HELPERS ----------------


async def delayed_broadcast(room_id: str, msg_id: str, delay: int):
    """After delay seconds, broadcast message_expired to the room."""
    if delay > 0:
        await asyncio.sleep(delay)
    await manager.broadcast(room_id, {"type": "message_expired", "id": msg_id})


async def room_expiry_watcher(room_id: str):
    """Check room inactivity. If no messages for 5 min, destroy the room."""
    INACTIVITY_TIMEOUT = 300
    CHECK_INTERVAL = 30

    try:
        while True:
            await asyncio.sleep(CHECK_INTERVAL)
            room = await r.hgetall(f"room:{room_id}")
            if not room or room.get(b"destroyed", b"0") == b"1":
                break

            last_active = int(room.get(b"last_active", 0))
            now = int(time.time())
            elapsed = now - last_active

            if elapsed >= INACTIVITY_TIMEOUT:
                await r.hset(f"room:{room_id}", "destroyed", "1")
                await manager.broadcast(room_id, {"type": "room_destroyed"})
                if room_id in manager.rooms:
                    for ws in list(manager.rooms[room_id]):
                        try:
                            await ws.close()
                        except Exception:
                            pass
                break
            elif elapsed >= INACTIVITY_TIMEOUT - 60:
                await manager.broadcast(room_id, {
                    "type": "room_expiring",
                    "seconds_left": INACTIVITY_TIMEOUT - elapsed,
                })
    except asyncio.CancelledError:
        pass
    finally:
        manager.expiry_tasks.pop(room_id, None)


# ---------------- ROOM WEBSOCKET ----------------


@app.websocket("/ws/rooms/{room_id}")
async def room_websocket(websocket: WebSocket, room_id: str, token: str = Query(...)):
    room = await r.hgetall(f"room:{room_id}")
    if not room:
        await websocket.accept()
        await websocket.send_json({"type": "error", "detail": "Room not found."})
        await websocket.close()
        return

    if room.get(b"destroyed", b"0") == b"1":
        await websocket.accept()
        await websocket.send_json({"type": "error", "detail": "Room has been destroyed."})
        await websocket.close()
        return

    stored_token = await r.get(f"room_token:{room_id}")
    if not stored_token or stored_token.decode() != token:
        await websocket.accept()
        await websocket.send_json({"type": "error", "detail": "Invalid room token."})
        await websocket.close()
        return

    nickname = None
    await manager.connect(room_id, websocket)

    try:
        while True:
            data = await websocket.receive_json()

            if data.get("type") == "join":
                nickname = data.get("nickname", "Anonymous")[:20].strip()
                if not nickname:
                    nickname = "Anonymous"

                await r.sadd(f"room:{room_id}:members", nickname)
                await r.hset(f"room:{room_id}", "last_active", str(int(time.time())))

                members = [
                    m.decode() for m in await r.smembers(f"room:{room_id}:members")
                ]
                message_ttl = int(room.get(b"message_ttl", 30))

                await websocket.send_json({
                    "type": "room_state",
                    "room_id": room_id,
                    "nickname": nickname,
                    "members": members,
                    "ttl": message_ttl,
                })

                # Send recent message history (unexpired messages)
                recent = await r.zrevrangebyscore(
                    f"room:{room_id}:msgs",
                    min=int(time.time()) - 120,
                    max="+inf",
                    withscores=True,
                )
                if recent:
                    history = []
                    for msg_bytes, score in reversed(recent):
                        try:
                            decrypted = cipher_suite.decrypt(msg_bytes).decode()
                            msg_data = json.loads(decrypted)
                            msg_data["ts"] = int(score)
                            history.append(msg_data)
                        except Exception:
                            continue
                    await websocket.send_json({"type": "history", "messages": history})

                await manager.broadcast(room_id, {
                    "type": "user_joined",
                    "nickname": nickname,
                    "members": members,
                })

                if room_id not in manager.expiry_tasks:
                    manager.expiry_tasks[room_id] = asyncio.create_task(
                        room_expiry_watcher(room_id)
                    )

            elif data.get("type") == "message" and nickname:
                content = data.get("content", "").strip()
                if content and len(content) <= 5000:
                    message_ttl = int(room.get(b"message_ttl", 30))
                    msg_id = str(uuid.uuid4())
                    now = int(time.time())

                    payload = json.dumps({
                        "id": msg_id,
                        "nickname": nickname,
                        "content": content,
                    })
                    encrypted = cipher_suite.encrypt(payload.encode())
                    await r.zadd(f"room:{room_id}:msgs", {encrypted: now})
                    await r.zremrangebyscore(
                        f"room:{room_id}:msgs", "-inf", now - 120
                    )
                    await r.expire(f"room:{room_id}:msgs", 120)
                    await r.hset(f"room:{room_id}", "last_active", str(now))

                    await manager.broadcast(room_id, {
                        "type": "message",
                        "id": msg_id,
                        "nickname": nickname,
                        "content": content,
                        "ts": now,
                        "ttl": message_ttl,
                    })

                    task = asyncio.create_task(
                        delayed_broadcast(room_id, msg_id, message_ttl)
                    )
                    if room_id not in manager.message_tasks:
                        manager.message_tasks[room_id] = set()
                    manager.message_tasks[room_id].add(task)

            elif data.get("type") == "ping":
                await websocket.send_json({"type": "pong"})

    except Exception:
        pass
    finally:
        if nickname:
            await r.srem(f"room:{room_id}:members", nickname)
            members = [
                m.decode() for m in await r.smembers(f"room:{room_id}:members")
            ]
            await manager.broadcast(room_id, {
                "type": "user_left",
                "nickname": nickname,
                "members": members,
            })
        manager.disconnect(room_id, websocket)


app.mount("/", StaticFiles(directory="static", html=True), name="static")
