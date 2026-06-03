# GhostNote

![Python](https://img.shields.io/badge/Python-3.9+-blue.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green.svg)
![Redis](https://img.shields.io/badge/Redis-7.0+-red.svg)
![License](https://img.shields.io/badge/License-MIT-yellow.svg)

A secure, self-destructing messaging service and ephemeral chat room platform built with **FastAPI** and **Redis**.

**Live Demo:** [https://ghostnote-xa32.onrender.com](https://ghostnote-xa32.onrender.com)

## Features

### Secret Notes
- **End-to-End Encryption:** Notes are encrypted (AES-128) using `cryptography.fernet` before storage.
- **Self-Destruct:** Uses Redis `GETDEL` for atomic read-and-destroy operations.
- **Time-Limited:** Notes automatically expire after a configurable TTL (default 360s).

### Ephemeral Chat Rooms
- **Real-Time Messaging:** WebSocket-based chat rooms with in-memory broadcasting.
- **Auto-Destructing Messages:** Messages fade out and are permanently removed after a configurable TTL (10-60s).
- **Encrypted at Rest:** All message content is encrypted with Fernet before Redis storage.
- **Room Expiry:** Rooms are automatically destroyed after 5 minutes of inactivity.
- **Late-Joiner History:** New joiners receive recent unexpired messages from Redis.
- **Free-Text Nicknames:** Pick any nickname on join; no authentication required.

## Tech Stack

- **Backend:** FastAPI, Python, WebSockets
- **Database:** Redis (In-memory store + TTL, Pub/Sub ready for scaling)
- **Security:** `cryptography.fernet` (Encryption)
- **Frontend:** Vanilla HTML/CSS/JS (no frameworks)
- **Design:** Linear.app-inspired dark theme (near-black canvas, typography-only UI)
- **Deployment:** Docker, Render

## Getting Started

### Prerequisites

- Python 3.9+
- Redis Server

### Installation

1.  **Clone the repo**

    ```bash
    git clone https://github.com/codenewbie09/ghostnote.git
    cd ghostnote
    ```

2.  **Install dependencies**

    ```bash
    pip install -r requirements.txt
    ```

3.  **Configure Environment Variables**
    Create a `.env` file:

    ```text
    GHOSTNOTE_SECRET_KEY=your_generated_fernet_key_here
    REDIS_URL=redis://localhost:6379
    BASE_URL=http://localhost:8000
    ```

    _To generate a secret key, run: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`_

4.  **Run Redis**

    ```bash
    docker run -d -p 6379:6379 redis
    ```

5.  **Start the server**
    ```bash
    uvicorn main:app --reload
    ```

## How it Works

### Secret Notes

1.  **Create:** User enters a secret. The backend encrypts it and stores it in Redis with a TTL.
2.  **Share:** The user receives a unique link containing a Note ID and an Access Token.
3.  **Read:** Recipient opens the link. The backend validates the token, decrypts the message, and **immediately deletes** it from Redis (`GETDEL`).

### Chat Rooms

1.  **Create:** User creates a room with their nickname and a message TTL selection (10s/30s/60s).
2.  **Share:** A unique room link is returned containing a Room ID and Access Token.
3.  **Join:** Recipients open the link, enter a nickname, and connect via WebSocket.
4.  **Chat:** Messages are encrypted, stored in a Redis sorted set, and broadcast to all connected clients. Each message auto-destructs after its TTL.
5.  **Expiry:** Rooms with no activity for 5 minutes are automatically destroyed.

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/notes` | Create a secret note |
| GET | `/api/notes/{id}?token=` | Read and destroy a note |
| POST | `/api/rooms` | Create a chat room |
| GET | `/api/rooms/{id}` | Get room info and member count |
| WS | `/ws/rooms/{id}?token=` | WebSocket chat connection |

## Deployment

This project is deployed on Render:

- **Backend (FastAPI):** [ghostnote-xa32.onrender.com](https://ghostnote-xa32.onrender.com)
- **Database:** Render Redis (Free Tier)

## License

MIT License

---

**Built by [Prateek Agrawal](https://github.com/codenewbie09)**
