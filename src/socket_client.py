#!/usr/bin/env python3
"""
socket_client.py — Socket.IO client wrapper for FarmTown realtime.

Connects to wss://realtime.farmtown.online with auth (accessToken + walletSessionToken),
joins the farm, and provides a clean API for game actions.

Mirrors src/socket.js from the v1 Node bot.
"""

import asyncio
import json
import os
import threading
import time

import socketio


REALTIME_URL = os.environ.get("FARMTOWN_REALTIME_URL", "https://realtime.farmtown.online")
PLAY_URL = os.environ.get("FARMTOWN_PLAY_URL", "https://play.farmtown.online")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)

_sio = None
_loop = None
_handlers = {}
_known_events = [
    "farm:snapshot", "farm:state/sync", "farm:state/update",
    "player:farmState/sync", "tile:update", "tile:bulkUpdate",
    "game:actionResult", "game:error", "farm:error", "farm:toast",
    "farm:join", "farm:ping",
    "roomJoined", "playerList", "playerJoined", "playerLeft", "playerMoved",
    "chatMessage", "chatMessageSent",
    "network:quality",
    "game:snapshot", "game:state",
]


def create_socket(realtime_url=None):
    """Create a Socket.IO client with browser-like headers."""
    global _sio
    url = realtime_url or REALTIME_URL
    _sio = socketio.AsyncClient(
        reconnection=True,
        reconnection_attempts=5,
        reconnection_delay=2,
        reconnection_delay_max=15,
        logger=False,
        engineio_logger=False,
    )

    @_sio.event
    async def connect():
        print(f"[WS] connected: {await _sio.sid if hasattr(_sio, 'sid') else 'ok'}")

    @_sio.event
    async def disconnect():
        print("[WS] disconnected")

    @_sio.event
    async def connect_error(err):
        print(f"[WS] connect_error: {err}")

    @_sio.on("*")
    async def on_any(event, *args):
        if event in _known_events:
            handler = _handlers.get(event)
            if handler:
                try:
                    handler(*args)
                except Exception as e:
                    print(f"[WS] handler error for {event}: {e}")

    if os.environ.get("DEBUG_MODE") == "1":
        @_sio.on("*")
        async def on_any_debug(event, *args):
            if event in ("pong", "farm:ping", "presence:list", "playerList") or event.startswith("connect"):
                return
            summary = (json.dumps(args[0])[:200] if args and isinstance(args[0], dict)
                       else json.dumps(args[0])[:80] if args else "")
            print(f"  [evt] {event} {summary}")

    return _sio


def on(event, handler):
    _handlers[event] = handler


async def connect_async(realtime_url=None, auth=None, headers=None):
    """Connect to the realtime server.

    `auth` is a dict sent in the Socket.IO handshake payload (server reads
    via socket.handshake.auth). We also forward `accessToken` as an
    `Authorization: Bearer ...` header — that's the primary auth channel
    the FarmTown realtime server checks (mirrors the web client's
    `Authorization: Bearer ${accessToken}` from Supabase realtime SDK).

    Without these, server rejects with "Missing Supabase access token"
    connect_error and bot falls back to REST-only mode.
    """
    if _sio is None:
        create_socket(realtime_url)
    url = realtime_url or REALTIME_URL
    extra_headers = dict(headers or {
        "User-Agent": USER_AGENT,
        "Origin": PLAY_URL,
        "Referer": PLAY_URL + "/",
    })
    handshake_auth = auth or {}
    # Inject Authorization Bearer if we have an access token — server uses
    # this to validate the Supabase session.
    if handshake_auth.get("accessToken") and "Authorization" not in extra_headers:
        extra_headers["Authorization"] = f"Bearer {handshake_auth['accessToken']}"
    # BUGFIX (v2.3): forward both `auth` payload AND Authorization header.
    # Previously auth was accepted but never forwarded, so server saw neither.
    await _sio.connect(
        url,
        auth=handshake_auth,
        headers=extra_headers,
        wait=True,
        transports=["websocket"],
    )


def disconnect():
    if _sio and _sio.connected:
        _sio.disconnect()


def emit(event, data):
    if _sio is None or not _sio.connected:
        raise RuntimeError("socket not connected")
    # Emit synchronously through the event loop — caller must be in async context
    return _sio.emit(event, data)


async def emit_async(event, data):
    if _sio is None or not _sio.connected:
        raise RuntimeError("socket not connected")
    return await _sio.emit(event, data)


async def wait_event(event, timeout=10):
    """Await a single occurrence of an event."""
    future = asyncio.get_event_loop().create_future()
    prev = _handlers.get(event)
    def cb(*args):
        if not future.done():
            future.set_result(args)
        if prev:
            try:
                prev(*args)
            except Exception:
                pass
    on(event, cb)
    try:
        return await asyncio.wait_for(future, timeout=timeout)
    finally:
        # restore previous handler
        if prev:
            on(event, prev)
        else:
            _handlers.pop(event, None)


def get_socket():
    return _sio
