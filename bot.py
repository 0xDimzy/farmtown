#!/usr/bin/env python3
"""
bot.py — FarmTown.online Python orchestrator (replaces src/bot.js v1.0)

Safe-mode: sequential harvest, no exploit-race. Replicates the full
v1 Node behavior: auth, socket connect, snapshot→cycle loop with
humanized pacing, auto token refresh, background refresh.

Environment (.env):
  WALLET_PRIVATE_KEY=...         (base58 / hex / JSON / base64)
  FARMTOWN_BASE_URL=https://farmtown-three.vercel.app
  SUPABASE_URL=https://irarxwyrpmmxacrbvpnz.supabase.co
  SUPABASE_ANON_KEY=eyJ...
  RESIDENTIAL_PROXY_URL=http://user:pass@proxy-seller.com:10000
  ANTICAPTCHA_API_KEY=...
  DRY_RUN=false
  DISPLAY_NAME=KusumaBot
  PREFERRED_CROPS=potato,carrot,corn,tomato,onion,wheat

CLI:
  python bot.py                   # run forever
  python bot.py --once            # one cycle then exit
  python bot.py --check           # sanity check (imports + auth) then exit
  python bot.py --no-socket       # REST-only (skip realtime socket)
"""

import argparse
import asyncio
import os
import secrets
import signal
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

# IMPORTANT: load .env BEFORE importing src.* modules, because src.net reads
# RESIDENTIAL_PROXY_URL and SUPABASE_URL at module import time.
_PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(dotenv_path=_PROJECT_ROOT / ".env", override=False)

# Now safe to import src modules — they will see env vars
sys.path.insert(0, str(_PROJECT_ROOT))
from src import auth, game, humanize, net, socket_client  # noqa: E402
from src.crops import CROPS, describe_crop, explain_crop_choice  # noqa: E402
from src.game import GameState, TILE_OWNER, new_action_id, tool_for_blocker  # noqa: E402
from src.wallet import get_public_key, load_wallet  # noqa: E402


# Defaults pulled from env at runtime in main() — module-level os.environ.get
# reads happen too early (before load_dotenv above).
ROOM_ID = None  # set on join

__version__ = "1.0.0"


def _banner():
    print("════════════════════════════════════════════════════════════════════")
    print(f"[BOT] FarmTown Python bot v{__version__} (otak + onboarding + pool-debug + pool-contribute: gold-safe/level-allin/fp-allin via .env)")
    print(f"[BOT] wallet: {get_public_key()}")
    print(f"[BOT] DRY_RUN: {os.environ.get('DRY_RUN', 'false')}  DISPLAY_NAME: {os.environ.get('DISPLAY_NAME', 'KusumaBot')}")
    print(f"[BOT] PREFERRED_CROPS: {os.environ.get('PREFERRED_CROPS', '(default)')}")
    print(f"[BOT] proxy: {'ON' if net.PROXY_URL else 'OFF'}")
    print(f"[BOT] CYCLE_INTERVAL_MS: {os.environ.get('CYCLE_INTERVAL_MS', '(default 45s)')}")
    print(f"[BOT] LONG_CROP_GROW_M: {os.environ.get('LONG_CROP_GROW_M', '(default 15)')}")
    print("════════════════════════════════════════════════════════════════════")


def _cycle_timing(crop_grow_m: float) -> tuple:
    """Pick jitter params based on crop grow time.

    Dimzy rule: "kurangi delay kecuali tanaman mahal dan menunggu waktu lama".
    Fast crops (potato/carrot/corn/tomato/onion) — aggressive jitter (400/200ms).
    Long crops (wheat/pumpkin/melon/...) — keep original 800/400ms for safety.

    Returns (harvest_jitter, clear_jitter, hoe_jitter, plant_jitter, post_batch_sleep).
    """
    threshold = float(os.environ.get("LONG_CROP_GROW_M", "15") or 15)
    is_long = crop_grow_m >= threshold
    if is_long:
        return (800, 400), (800, 400), (600, 300), (700, 300), 1.5
    return (400, 200), (400, 200), (300, 150), (400, 200), 1.0


# ----------------------------------------------------------------------
# Socket event handlers (registered once after connect)
# ----------------------------------------------------------------------

state = GameState()

# Global flags for action dispatch
NO_SOCKET = False  # set by --no-socket CLI flag
_REST_FALLBACK_OK = True  # always allow REST POST /api/game/action path


def register_handlers():
    socket_client.on("farm:snapshot", lambda *args: _on_snapshot(args[0] if args else {}))
    socket_client.on("farm:state/sync", lambda *args: _on_snapshot(args[0] if args else {}))
    socket_client.on("farm:state/update", lambda *args: state.apply_from_action_result(args[0] if args else {}))
    socket_client.on("player:farmState/sync", lambda *args: state.apply_from_action_result(args[0] if args else {}))
    socket_client.on("game:actionResult", lambda *args: state.apply_from_action_result(args[0] if args else {}))
    socket_client.on("farm:error", lambda *args: print(f"[WS] farm:error → {args[0] if args else None}"))
    socket_client.on("farm:toast", lambda *args: print(f"[WS] farm:toast → {args[0] if args else None}"))
    socket_client.on("farm:join", lambda *args: print(f"[WS] farm:join → {args[0] if args else None}"))
    socket_client.on("tile:update", lambda *args: state.apply_from_action_result({"changedTiles": [args[0]] if args else []}))
    socket_client.on("tile:bulkUpdate", lambda *args: state.apply_from_action_result({"changedTiles": args[0] if args else []}))


def _on_snapshot(snap):
    state.apply_snapshot(snap)
    print(f"[SNAP] tiles={len(state.tiles)} gold={state.gold} xp={state.xp} lvl={state.level} stars={state.stars}")


# ----------------------------------------------------------------------
# Action helpers — REST-only (mirrors v1 bot.js sendAction)
# ----------------------------------------------------------------------
#
# FarmTown uses Supabase Realtime (NOT socket.io) on the server. The Python
# bot used to emit actions via socket.io, but those emits silently no-op
# when the socket isn't connected — meaning the bot has been running cycles
# and printing "harvest 18 ready tiles" without actually doing anything.
#
# The correct path (same as the working v1 bot) is POST /api/game/action
# over REST. Socket is best-effort for state updates only.
#
# Each action maps to a socket-style event (e.g. "crop:harvest/request") +
# a server-side `action` name (e.g. "harvest") used in the REST body. We
# derive selectedTool/selectedSeedId from the action type, mirroring the
# web client's behavior.

# Map socket event → server action name + default selectedTool
_EVENT_TO_ACTION = {
    "crop:hoe/request":         ("hoe", "hoe"),
    "crop:plant/request":       ("plant", "seed_bag"),
    "crop:harvest/request":     ("harvest", "hand"),
    "crop:clear/request":       ("clear", "hoe"),
    "crop:clearDead/request":   ("clearDead", "hoe"),
    "store:buySeed/request":    ("buySeed", "hand"),
    "store:buyItem/request":    ("buyItem", "hand"),
    "plot:buy/request":         ("buyPlot", "hand"),
    "order:complete/request":   ("completeOrder", "hand"),
    "farmJob:claim/request":    ("claimFarmJob", "hand"),
    "starter:complete/request": ("completeStarterTask", None),  # no override
}


async def _rest_action(action_name, payload):
    """POST /api/game/action — the canonical action endpoint.

    Body shape (from v1 bot.js sendAction):
      {
        playerId, action, actionId, clientSentAt, farmSlug,
        selectedTool, selectedSeedId, ...action-specific
      }
    Returns parsed JSON dict on success, or {ok: False, reason: ...} on failure.
    """
    state_auth = auth.get_auth_state() or {}
    access = state_auth.get("accessToken")
    wst = state_auth.get("walletSessionToken")
    player_id = state.player_id or state_auth.get("playerId")
    farm_slug = state.farm_slug

    if not access or not wst or not player_id or not farm_slug:
        return {"ok": False, "reason": "no-auth", "action": action_name}

    action_id = payload.get("actionId") or new_action_id()
    body = dict(payload)
    body.pop("roomId", None)  # REST uses farmSlug, not roomId
    body.update({
        "playerId": player_id,
        "action": action_name,
        "actionId": action_id,
        "clientSentAt": body.get("clientSentAt") or int(time.time() * 1000),
        "farmSlug": farm_slug,
    })
    # Apply selectedTool/selectedSeedId defaults if caller didn't set them
    action_name_norm, default_tool = _EVENT_TO_ACTION.get(
        (action_name,), (action_name, None)
    )
    # ^ unused (we already have action_name); just keeping the lookup symmetric

    try:
        r = await asyncio.to_thread(
            net.farm_fetch_auth,
            "/api/game/action",
            method="POST",
            token=access,
            wallet_session_token=wst,
            body=body,
            timeout=60,
            extra_headers={"Connection": "close"},  # avoid stuck keep-alive
        )
    except Exception as e:
        print(f"[BOT] {action_name} HTTP error: {e}")
        return {"ok": False, "reason": "http-error", "error": str(e), "action": action_name}

    if not r.get("ok"):
        msg = ""
        if r.get("data") and isinstance(r["data"], dict):
            msg = r["data"].get("message", "")
        print(f"[BOT] {action_name} HTTP {r.get('status')}: {msg[:120]}")
        return {"ok": False, "reason": "http", "status": r.get("status"),
                "result": r.get("data"), "actionId": action_id, "action": action_name}

    data = r.get("data") or {}
    # Update local state from action result (server returns fresh playerFarmState)
    if data.get("playerFarmState") or data.get("changedTiles") or data.get("tile") or data.get("resources"):
        try:
            state.apply_from_action_result(data)
        except Exception as e:
            print(f"[BOT] apply_from_action_result error: {e}")
    return {"ok": True, "result": data, "actionId": action_id, "action": action_name}


async def _emit(event, payload):
    """Dispatch a game action via REST (socket is best-effort state only).

    Converts socket-style event ("crop:harvest/request") to REST action name
    ("harvest") and POSTs to /api/game/action. Always uses REST — socket
    only for state updates via the register_handlers path. This mirrors the
    working v1 bot.js architecture.
    """
    if NO_SOCKET and not _REST_FALLBACK_OK:
        return
    action_name, default_tool = _EVENT_TO_ACTION.get(event, (event, None))
    rest_payload = dict(payload)
    if default_tool and "selectedTool" not in rest_payload:
        rest_payload["selectedTool"] = default_tool
    if action_name == "plant" and "selectedSeedId" not in rest_payload:
        rest_payload["selectedSeedId"] = rest_payload.get("seedId")
    return await _rest_action(action_name, rest_payload)


async def action_hoe(x, y):
    return await _emit("crop:hoe/request", {"roomId": ROOM_ID, "tileX": x, "tileY": y, "clientSentAt": int(time.time() * 1000)})


async def action_plant(x, y, crop_id):
    seed_id = CROPS.get(crop_id, {}).get("seedId")
    return await _emit("crop:plant/request", {"roomId": ROOM_ID, "tileX": x, "tileY": y, "seedId": seed_id, "clientSentAt": int(time.time() * 1000)})


async def action_harvest(x, y):
    return await _emit("crop:harvest/request", {"roomId": ROOM_ID, "tileX": x, "tileY": y, "clientSentAt": int(time.time() * 1000)})


async def action_clear(x, y, tool=None):
    """Clear blocker (rocks/weeds/stumps) on tile.

    Different blocker types need different tools. Without `tool`, _emit defaults
    to 'hoe' (line 137), but the server returns 409 'Need Axe/Pickaxe' for
    trees/rocks. Caller should pass the tool from BLOCKER_TO_TOOL map.
    """
    payload = {"roomId": ROOM_ID, "tileX": x, "tileY": y, "clientSentAt": int(time.time() * 1000)}
    if tool:
        # _emit won't override selectedTool if already present
        payload["selectedTool"] = tool
    return await _emit("crop:clear/request", payload)


async def action_clear_dead(x, y):
    return await _emit("crop:clearDead/request", {"roomId": ROOM_ID, "tileX": x, "tileY": y, "clientSentAt": int(time.time() * 1000)})


# Tools the server recognizes in 409 "Need X" messages. Used to extract the
# required tool from an error response so we can retry with the right one.
# Order matters: longer names first (e.g. 'pickaxe' before 'axe', 'handsaw'
# before 'saw') to avoid partial matches.
_KNOWN_TOOLS = [
    "pickaxe", "handsaw", "watering_can", "shovel", "scythe", "sickle",
    "hammer", "axe", "hoe",
]


def _extract_required_tool(err):
    """Parse 409 error response and return the tool id the server wants, or None.

    Handles message formats like:
      - "Need Axe"            → "axe"
      - "Need pickaxe"        → "pickaxe"
      - "Need an Axe tool"    → "axe"
      - "Axe required"        → "axe"
    """
    if not err:
        return None
    msg = ""
    if isinstance(err, dict):
        msg = err.get("message") or ""
        if not msg and "result" in err and isinstance(err["result"], dict):
            msg = err["result"].get("message", "")
    elif isinstance(err, str):
        msg = err
    if not msg:
        return None
    msg_lower = str(msg).lower()
    for t in _KNOWN_TOOLS:
        if t in msg_lower:
            return t
    return None


async def action_clear_with_retry(x, y, blocker_type, max_attempts=2):
    """Clear a tile's blocker, retrying once with the server's required tool on 409.

    First attempt uses BLOCKER_TO_TOOL mapping (best guess). If server returns
    409, extract the tool name from the error message and retry once. If second
    attempt also fails, return the last response so caller can skip + log.

    Returns (response_dict, attempts_used, last_tool_tried).
    """
    from src.game import tool_for_blocker  # local to avoid circular if any

    first_tool = tool_for_blocker(blocker_type)
    r = await action_clear(x, y, tool=first_tool)
    if r and r.get("ok"):
        return r, 1, first_tool
    if not r or r.get("status") != 409 or max_attempts < 2:
        return r, 1, first_tool
    needed = _extract_required_tool(r)
    if not needed or needed == first_tool:
        return r, 1, first_tool
    r2 = await action_clear(x, y, tool=needed)
    return r2, 2, needed


async def action_buy_seed(crop_id, qty=1):
    seed_id = CROPS.get(crop_id, {}).get("seedId")
    return await _emit("store:buySeed/request", {"roomId": ROOM_ID, "seedId": seed_id, "quantity": qty, "actionId": new_action_id(), "clientSentAt": int(time.time() * 1000)})


async def action_buy_plot(x, y):
    return await _emit("plot:buy/request", {"roomId": ROOM_ID, "tileX": x, "tileY": y, "actionId": new_action_id(), "clientSentAt": int(time.time() * 1000)})


async def action_complete_order(order_id):
    return await _emit("order:complete/request", {"roomId": ROOM_ID, "orderId": order_id, "actionId": new_action_id(), "clientSentAt": int(time.time() * 1000)})


async def action_claim_job(job_id):
    return await _emit("farmJob:claim/request", {"roomId": ROOM_ID, "jobId": job_id, "actionId": new_action_id(), "clientSentAt": int(time.time() * 1000)})


async def action_complete_starter(task_id):
    return await _emit("starter:complete/request", {"roomId": ROOM_ID, "taskId": task_id, "actionId": new_action_id(), "clientSentAt": int(time.time() * 1000)})


# ----------------------------------------------------------------------
# Main cycle
# ----------------------------------------------------------------------

async def join_farm(access_token, wallet_session_token, farm_slug):
    global ROOM_ID
    if NO_SOCKET:
        ROOM_ID = farm_slug or "rest-only"
        return
    s = socket_client.get_socket()
    if not s or not s.connected:
        # BUGFIX (v2.3): pass tokens to connect() so server validates them
        # during socket.io handshake. Without this, server returns
        # "Missing Supabase access token" connect_error.
        await socket_client.connect_async(auth={
            "accessToken": access_token,
            "walletSessionToken": wallet_session_token,
            "farmSlug": farm_slug,
        })
    payload = {
        "roomId": farm_slug,
        "name": DISPLAY_NAME,
        "persistentPlayerId": auth.get_auth_state().get("walletAddress") if auth.get_auth_state() else None,
        "accessToken": access_token,
        "walletSessionToken": wallet_session_token,
        "farmSlug": farm_slug,
    }
    await socket_client.emit_async("joinFarm", payload)
    print(f"[BOT] joinFarm sent (roomId={farm_slug})")
    await asyncio.sleep(2.0)
    if state.last_snapshot:
        ROOM_ID = farm_slug
        print(f"[BOT] ✓ joined farm {farm_slug}")
    else:
        print("[BOT] WARN: no snapshot yet — continuing in REST-only mode")
        ROOM_ID = farm_slug
        await _rest_snapshot(access_token)


async def _rest_snapshot(access_token, retries=3):
    """Fallback REST snapshot if socket didn't deliver one.

    Uses the proper snapshot endpoint: GET /api/game/snapshot?farm=<slug>.
    Note: /api/farms/my returns {player, farm} (no tiles/state); we need the
    game snapshot endpoint for tiles, playerFarmState, starterTasks, etc.
    REQUIRES X-FarmTown-Wallet-Session header (same as actions) — server
    returns 0/network-error without it.

    Server can be slow (10-20s under load) — retry with backoff on status 0.
    """
    if not state.farm_slug:
        print("[SNAP] no farm_slug — skipping REST snapshot")
        return
    state_auth = auth.get_auth_state() or {}
    wst = state_auth.get("walletSessionToken")
    import time as _t
    for attempt in range(1, retries + 1):
        r = await asyncio.to_thread(
            net.farm_fetch, f"/api/game/snapshot?farm={state.farm_slug}",
            token=access_token, wallet_session_token=wst, timeout=60
        )
        if r["ok"] and r.get("data") and r["data"].get("snapshot"):
            snap = r["data"]["snapshot"]
            state.apply_snapshot(snap)
            # BUGFIX DEBUG: confirm player_id set after snapshot
            print(f"[SNAP] state.player_id={state.player_id} (from localPlayerId={state.local_player_id})")
            print(f"[SNAP] REST snapshot: tiles={len(state.tiles)} gold={state.gold} lvl={state.level} xp={state.xp} ({attempt}/{retries}, {r.get('elapsed','?')}s)")
            return
        if r.get("status") == 0 and attempt < retries:
            wait = 3 * attempt
            print(f"[SNAP] REST snapshot transient (status 0) — retry {attempt+1}/{retries} in {wait}s")
            await asyncio.sleep(wait)
            continue
        print(f"[SNAP] REST snapshot failed: {r.get('status')} {r.get('data', {}).get('message', '') if r.get('data') else ''}")
        return


async def _try_join_and_create_farm(state, auth_state):
    """v2.9.6: POST /api/join — auto-creates farm if player has none.

    Called from the streak-2 empty-snapshot recovery path. The web client
    uses this same endpoint to enter the game; for a brand-new wallet it
    creates the farm server-side. body: {persistentPlayerId, name}.
    On success, populates state.farm_slug from the snapshot.
    """
    access = auth_state.get("accessToken")
    wst = auth_state.get("walletSessionToken")
    if not access or not wst:
        print("[JOIN] no accessToken / walletSessionToken — cannot call /api/join")
        return
    persistent_id = state.player_id
    display_name = "Farmer"
    # Try to read displayName from profile (saved in auth state)
    try:
        prof = await asyncio.to_thread(
            net.farm_fetch, "/api/auth/profile",
            token=access, wallet_session_token=wst, timeout=20
        )
        if prof.get("ok") and prof.get("data", {}).get("profile"):
            p = prof["data"]["profile"]
            persistent_id = persistent_id or p.get("id")
            display_name = p.get("displayName") or display_name
    except Exception as e:
        print(f"[JOIN] profile fetch exception: {e}")
    if not persistent_id:
        print("[JOIN] no persistentPlayerId — cannot call /api/join")
        return
    try:
        r = await asyncio.to_thread(
            net.farm_fetch, "/api/join", method="POST",
            token=access, wallet_session_token=wst,
            body={"persistentPlayerId": persistent_id, "name": display_name},
            timeout=30
        )
        if r.get("ok"):
            snap = (r.get("data") or {}).get("snapshot") or {}
            farm_slug = (snap.get("roomId")
                         or (snap.get("farm") or {}).get("slug")
                         or snap.get("farmSlug")
                         or (snap.get("farm") or {}).get("id"))
            if farm_slug:
                state.farm_slug = farm_slug
                print(f"[JOIN] ✓ /api/join auto-created/joined farm — slug={farm_slug}")
            else:
                print(f"[JOIN] /api/join OK but no farm slug in snapshot — keys: {list(snap.keys())[:8]}")
        else:
            print(f"[JOIN] /api/join failed: {r.get('status')} {((r.get('data') or {}).get('message') or '')[:120]}")
    except Exception as e:
        print(f"[JOIN] /api/join exception: {e}")


# ----------------------------------------------------------------------
# v2.9 OTAK: Smart reward claim phase (priority-sorted)
# ----------------------------------------------------------------------

async def _rest_pool_status():
    """GET /api/rewards/farmer-pool/status — read-only, safe to call often."""
    sa = auth.get_auth_state() or {}
    access = sa.get("accessToken")
    wst = sa.get("walletSessionToken")
    if not access or not wst:
        return None
    try:
        return await asyncio.to_thread(
            net.farm_fetch_auth, "/api/rewards/farmer-pool/status",
            method="GET", token=access, wallet_session_token=wst,
            timeout=30, extra_headers={"Connection": "close"},
        )
    except Exception as e:
        print(f"[POOL] status err: {e}")
        return None


async def _rest_pool_claim(action_id=None):
    """POST /api/rewards/farmer-pool/claim — claim today's pool."""
    sa = auth.get_auth_state() or {}
    access = sa.get("accessToken")
    wst = sa.get("walletSessionToken")
    if not access or not wst:
        return None
    body = {}
    if action_id:
        body["actionId"] = action_id
    try:
        return await asyncio.to_thread(
            net.farm_fetch_auth, "/api/rewards/farmer-pool/claim",
            method="POST", token=access, wallet_session_token=wst,
            body=body, timeout=30, extra_headers={"Connection": "close"},
        )
    except Exception as e:
        print(f"[POOL] claim err: {e}")
        return None


async def _rest_pool_contribute(body):
    """POST /api/rewards/farmer-pool/contribute — add power to today's pool.

    body shape (server-side TBD; will probe on first non-503 response):
      { goldPower, levelPower, farmPointPower }
    All three optional; bot computes from .env strategy.
    """
    sa = auth.get_auth_state() or {}
    access = sa.get("accessToken")
    wst = sa.get("walletSessionToken")
    if not access or not wst:
        return None
    try:
        return await asyncio.to_thread(
            net.farm_fetch_auth, "/api/rewards/farmer-pool/contribute",
            method="POST", token=access, wallet_session_token=wst,
            body=body, timeout=30, extra_headers={"Connection": "close"},
        )
    except Exception as e:
        print(f"[POOL] contribute err: {e}")
        return None


def _bool_env(name, default=False):
    return os.environ.get(name, "true" if default else "false").lower() in ("1", "true", "yes")


def _int_env(name, default=0):
    try:
        return int(os.environ.get(name, str(default)))
    except Exception:
        return default


async def _contribute_pool_phase(cycle_index, pool_status_payload):
    """v2.9.4: auto-contribute to farmer pool per .env strategy.

    Called every CLAIM_POOL_EVERY cycles (after status fetch). Honors:
      POOL_CONTRIBUTE_GOLD   (default true) — spend spare gold as power
      POOL_GOLD_RESERVE      (default 250000) — keep this much gold untouched
      POOL_MAX_GOLD_POWER    (default 0 = unlimited) — cap gold→power
      POOL_CONTRIBUTE_LEVEL  (default true) — burn levels (irreversible!)
      POOL_MAX_LEVEL_BURN    (default 0 = unlimited)
      POOL_CONTRIBUTE_FP     (default true) — spend farm points (irreversible!)
      POOL_MAX_FP_POWER      (default 0 = unlimited)

    Skips if status is "paused" or player has already contributed today
    (server-side dedupe; contributing twice in one day usually rejected).
    """
    if not pool_status_payload or not pool_status_payload.get("ok"):
        return
    pdata = pool_status_payload.get("data", {}) or {}
    pool = pdata.get("pool", {}) or {}
    player = pdata.get("player", {}) or {}
    cfg = pdata.get("config", {}) or {}

    if pool.get("status") == "paused":
        return
    if player.get("hasContributionToday") or (player.get("contributedClaimPowerToday") or 0) > 0:
        return  # already contributed today; server rejects double-contribute

    body = {}
    notes = []

    # ---- GOLD → power ----
    if _bool_env("POOL_CONTRIBUTE_GOLD", True):
        gold_per = int(cfg.get("goldPerPower") or 250000)
        reserve = _int_env("POOL_GOLD_RESERVE", 250000)
        cap = _int_env("POOL_MAX_GOLD_POWER", 0)  # 0 = unlimited
        spare = max(0, state.gold - reserve)
        gold_power = spare // gold_per
        if cap > 0:
            gold_power = min(gold_power, cap)
        if gold_power > 0:
            body["goldPower"] = gold_power
            notes.append(f"gold={gold_power}P ({gold_power * gold_per:,}g)")

    # ---- LEVEL → power (burn levels, irreversible) ----
    if _bool_env("POOL_CONTRIBUTE_LEVEL", True):
        per_lvl = int(cfg.get("claimPowerPerBurnedLevel") or 3)
        burnable = int(player.get("burnableLevels") or 0)
        cap = _int_env("POOL_MAX_LEVEL_BURN", 0)
        lvl_burn = burnable if cap <= 0 else min(burnable, cap)
        if lvl_burn > 0:
            body["levelPower"] = lvl_burn * per_lvl
            body["burnLevels"] = lvl_burn
            notes.append(f"lvl={lvl_burn}burn ({lvl_burn * per_lvl}P)")

    # ---- FARM POINTS → power (spend, irreversible) ----
    if _bool_env("POOL_CONTRIBUTE_FP", True):
        fp_per = int(cfg.get("farmPointsPerPower") or 100)
        avail = int(player.get("availableFarmPoints") or 0)
        cap = _int_env("POOL_MAX_FP_POWER", 0)
        fp_power = avail // fp_per
        if cap > 0:
            fp_power = min(fp_power, cap)
        if fp_power > 0:
            body["farmPointPower"] = fp_power
            notes.append(f"fp={fp_power}P ({fp_power * fp_per:,}pt)")

    if not body:
        return  # nothing to contribute

    print(f"[CYCLE #{cycle_index}] [POOL] contributing: {', '.join(notes)}")
    r = await _rest_pool_contribute(body)
    if r and r.get("ok"):
        d = r.get("data", {}) or {}
        pwr = d.get("contributedClaimPowerToday") or d.get("claimPowerAdded") or "?"
        print(f"[CYCLE #{cycle_index}] [POOL] ✓ contributed (+{pwr}P)")
    else:
        msg = (r or {}).get("message") or "unknown"
        print(f"[CYCLE #{cycle_index}] [POOL] ✗ contribute failed: {msg}  body={body}")


# v2.9.3 NEW-ACCOUNT ONBOARDING CROPS — only Fast tier, lvl 1 unlock, cheapest first.
ONBOARDING_CROPS = ["potato", "carrot", "corn"]


async def _onboarding_cycle(cycle_index, started):
    """v2.9.3: simplified cycle for fresh accounts.

    Goal: bootstrap a new wallet from 0 to lvl 5+ / 16+ plots / 200+ gold.

    Steps per cycle:
      1. Claim starter tasks (they give gold as reward — main bootstrap)
      2. Harvest any ready tiles (potato grow 0.75 min — almost always ready)
      3. Clear any dead tiles
      4. Buy cheap seeds (potato) if gold >= 5 and seeds < owned plots
      5. Hoe + plant all empty owned tiles
      6. Buy 1 more plot if gold >= 200 (covers most plot tiers)

    Returns started time (for cycle duration print).
    """
    # v2.9.4 BUGFIX: MAX_PLANT_PER_CYCLE / MAX_SEED_QTY are .env config, not
    # module-level constants. Read at call time so onboarding honors tuning.
    _max_plant = int(os.environ.get("MAX_PLANT_PER_CYCLE", "6") or 6)
    _max_seed = int(os.environ.get("MAX_SEED_QTY", "8") or 8)
    owned = state.owned_plot_count()
    print(f"[CYCLE #{cycle_index}] 🆕 onboarding (lvl={state.level} plots={owned} gold={state.gold})")

    # 1. Claim all (orders/jobs don't exist for new accounts, but starter does)
    await _claim_all_phase(cycle_index)

    # 2. Harvest (potato grows in 45s — usually 1-2 ready per cycle)
    ready = state.get_ready_tiles()[:_max_plant]
    for t in ready:
        await action_harvest(t["x"], t["y"])
        await humanize.short_jitter(200, 100)

    # 3. Clear dead
    dead = state.get_dead_tiles()[:_max_plant]
    for t in dead:
        await action_clear(t["x"], t["y"])
        await humanize.short_jitter(200, 100)

    # 4. Buy potato seeds (cheapest, lvl 1 unlock, fastest grow)
    potato_cost = CROPS["potato"]["cost"]   # 5g
    seeds_have = state.seeds.get("potato_seed", 0) or 0
    if state.gold >= potato_cost and seeds_have < owned:
        buy_n = min(_max_seed, owned - seeds_have, state.gold // potato_cost)
        if buy_n > 0:
            r = await action_buy_seed("potato", buy_n)
            if r and r.get("ok"):
                print(f"[CYCLE #{cycle_index}]   bought {buy_n} potato seeds")
            await humanize.short_jitter()

    # 5. Hoe + plant empty tiles
    empty = state.empty_owned_tiles()[:_max_plant]
    planted = 0
    for t in empty:
        if (state.seeds.get("potato_seed", 0) or 0) > 0:
            await action_hoe(t["x"], t["y"])
            await humanize.short_jitter(300, 200)
            r = await action_plant(t["x"], t["y"], "potato")
            if r and r.get("ok"):
                planted += 1
            await humanize.short_jitter(300, 200)
    if planted:
        print(f"[CYCLE #{cycle_index}]   planted {planted} potato")

    # 6. Buy 1 more plot if we can afford (100g per plot from API)
    PLOT_COST = 100
    if state.gold >= PLOT_COST * 2:  # keep 100g buffer for seeds
        # Find next unowned plot adjacent to owned
        # for now just call buyPlot with next free coord
        nx, ny = _next_unowned_coord()
        if nx is not None:
            r = await action_buy_plot(nx, ny)
            if r and r.get("ok"):
                print(f"[CYCLE #{cycle_index}]   bought plot ({nx},{ny})")

    return started


def _next_unowned_coord():
    """Find first unowned plot adjacent to owned cluster, return (x, y) or (None, None)."""
    owned = [t for t in state.tiles if t.get("ownerState") == TILE_OWNER["OWNED"]]
    if not owned:
        return 0, 0
    unowned = {f"{t['x']},{t['y']}": t for t in state.tiles
               if t.get("ownerState") != TILE_OWNER["OWNED"]}
    for o in owned:
        for dx, dy in [(0, 1), (0, -1), (1, 0), (-1, 0)]:
            nx, ny = o["x"] + dx, o["y"] + dy
            if f"{nx},{ny}" in unowned:
                return nx, ny
    # fallback: first unowned
    if unowned:
        first = next(iter(unowned.values()))
        return first["x"], first["y"]
    return None, None


async def _claim_all_phase(cycle_index):
    """v2.9 OTAK: claim ALL free rewards, priority-sorted for max gold/cycle.

    Priority order (max reward first):
      1. Order completion (often +200-500g +xp per order)
      2. Highest-reward farm jobs (sort by rewardGold + rewardXp*5)
      3. Starter task (one-time, big gold bonus)
      4. Farmer pool (every CLAIM_POOL_EVERY cycles, gated by payoutReady)

    Returns list of "label" strings for logging.
    """
    claimed = []

    # Priority 1: Order completion (full reward + bonus items)
    order = state.get_completable_order()
    if order:
        oid = order.get("id")
        if not state._was_recent("order", oid):
            gold = (order.get("rewards") or {}).get("gold", 0)
            xp = (order.get("rewards") or {}).get("xp", 0)
            print(f"[CYCLE #{cycle_index}] 🎯 order '{order.get('title')}' (+{gold}g +{xp}xp)")
            await action_complete_order(oid)
            state.mark_order_complete(oid)
            claimed.append(f"order+{gold}g")
            await humanize.short_jitter(1500, 500)

    # Priority 2: Farm jobs — sorted by reward value, claim top 2 max
    claimable_jobs = [
        j for j in (state.farm_jobs or [])
        if (j.get("current", 0) or 0) >= (j.get("target", 0) or 0)
        and j.get("id")
        and not state._was_recent("job", j.get("id"))
    ]
    claimable_jobs.sort(key=lambda j: -(
        (j.get("rewards") or {}).get("gold", 0)
        + (j.get("rewards") or {}).get("xp", 0) * 5
    ))
    for j in claimable_jobs[:2]:
        jid = j.get("id")
        gold = (j.get("rewards") or {}).get("gold", 0)
        print(f"[CYCLE #{cycle_index}] 🎯 job '{j.get('title')}' (+{gold}g)")
        await action_claim_job(jid)
        state._record_action("job", jid)
        claimed.append(f"job+{gold}g")
        await humanize.short_jitter(1500, 500)

    # Priority 3: Starter task (one-time big bonus)
    nxt = state.get_next_starter_task()
    if nxt and not state._was_recent("starter", nxt):
        print(f"[CYCLE #{cycle_index}] 🎯 starter '{nxt}'")
        await action_complete_starter(nxt)
        state.mark_starter_complete(nxt)
        claimed.append(f"starter+{nxt}")
        await humanize.short_jitter(1000, 300)

    # Priority 4: Farmer pool — check every cycle if POOL_DEBUG=1, else gated
    claim_every = int(os.environ.get("CLAIM_POOL_EVERY", "20") or 20)
    pool_debug = os.environ.get("POOL_DEBUG", "1").lower() in ("1", "true", "yes")
    if cycle_index > 0 and (pool_debug or cycle_index % claim_every == 0):
        try:
            ps = await _rest_pool_status()
            if ps and ps.get("ok") and ps.get("data"):
                pdata = ps["data"]
                player = pdata.get("player", {}) or {}
                pool = pdata.get("pool", {}) or {}
                pool_date = pool.get("poolDate", "?")
                pool_status = pool.get("status", "?")
                payout_ready = pool.get("payoutReady", False)
                contributed = player.get("contributedClaimPowerToday", 0) or 0
                # POOL_DEBUG=1 → log state every cycle (lightweight, lets user see live pool state)
                if pool_debug and cycle_index % claim_every == 0:
                    print(f"[POOL] date={pool_date} status={pool_status} payoutReady={payout_ready} contributedPower={contributed}")
                # v2.9.4 NEW: auto-contribute per .env strategy BEFORE claiming
                await _contribute_pool_phase(cycle_index, ps)
                if pool_status == "paused":
                    if pool_debug and cycle_index % claim_every == 0:
                        print(f"[POOL] ⏸ paused — skipping (date={pool_date})")
                elif payout_ready and contributed > 0:
                    pc = await _rest_pool_claim()
                    if pc and pc.get("ok"):
                        print(f"[CYCLE #{cycle_index}] 🎯 farmerPool claimed (date={pool_date})")
                        claimed.append("pool")
                    elif pc and pc.get("data"):
                        msg = (pc["data"] or {}).get("message", "")
                        if msg:
                            print(f"[CYCLE #{cycle_index}] farmerPool skip: {msg}")
                elif pool_debug and cycle_index % claim_every == 0:
                    why = "payoutReady=false" if not payout_ready else f"contributedPower={contributed} (need >0)"
                    print(f"[POOL] not claimable: {why}")
            elif pool_debug and cycle_index % claim_every == 0:
                print(f"[POOL] status fetch failed: {ps}")
        except Exception as e:
            print(f"[CYCLE #{cycle_index}] farmerPool exception: {e}")

    return claimed


async def run_cycle(cycle_index):
    started = time.time()
    print(f"\n[CYCLE #{cycle_index}] starting ({len(state.tiles)} tiles, gold={state.gold})")

    # BUGFIX (v2.9.5): if state is empty (no player_id, no tiles), categorize
    # the failure and apply progressive recovery. Prevents infinite sleep-30
    # loop when wallet has no farm / tokens are stale / profile fetch failed.
    #
    # Streak 1: snapshot reload (cheap — uses cached accessToken)
    # Streak 2: re-run auth.full_auth() (recover from token expiry)
    # Streak 3+: print fatal diagnostic and exit (surface actionable error)
    if not state.player_id or len(state.tiles) == 0:
        state._empty_streak = getattr(state, "_empty_streak", 0) + 1
        auth_state = auth.get_auth_state() or {}
        has_access = bool(auth_state.get("accessToken"))
        has_wst = bool(auth_state.get("walletSessionToken"))

        # Categorize for actionable error message
        if not has_access:
            reason = "no accessToken (auth not run yet?)"
        elif not has_wst:
            reason = "no walletSessionToken (auth incomplete)"
        elif not state.player_id:
            reason = "no playerId (profile fetch failed — token may be expired)"
        elif not state.farm_slug:
            reason = (
                "no farm_slug — wallet has no farm yet. "
                "Create one in-game first (visit farmtown-three.vercel.app, "
                "log in with this wallet, click 'Create Farm'). "
                "Bot auto-detects farms via /api/farms/my once it exists, "
                "but cannot create farms itself (no API endpoint for farm creation)."
            )
        else:
            reason = "snapshot endpoint returned 0 tiles (server issue?)"

        print(f"[CYCLE #{cycle_index}] ⚠ snapshot empty (streak={state._empty_streak}, reason={reason})")

        # Streak 1: snapshot retry (cheap)
        if state._empty_streak == 1:
            await _rest_snapshot(auth_state.get("accessToken", ""), retries=3)

        # Streak 2: re-run full auth (recover from token expiry / new farm)
        elif state._empty_streak == 2:
            print(f"[CYCLE #{cycle_index}] 🔄 re-running auth.full_auth() to recover tokens/farm")
            try:
                auth_result = await auth.full_auth()
                if auth_result.get("ok"):
                    state.farm_slug = auth_result.get("farmSlug") or auth_result.get("farmId")
                    state.player_id = auth_result.get("playerId") or state.player_id
                    if state.farm_slug:
                        print(f"[CYCLE #{cycle_index}] ✓ re-auth OK — farm_slug={state.farm_slug}, playerId={state.player_id}")
                        # Now try snapshot with fresh tokens
                        await _rest_snapshot(auth_state.get("accessToken", ""), retries=3)
                    else:
                        # v2.9.6: full_auth already tries /api/join which auto-creates farms.
                        # If still no slug, the join endpoint likely returned an error — try
                        # /api/join directly as a last-ditch.
                        print(f"[CYCLE #{cycle_index}] ✗ re-auth OK but still no farm_slug — trying /api/join directly")
                        await _try_join_and_create_farm(state, auth_state)
                        if state.farm_slug:
                            await _rest_snapshot(auth_state.get("accessToken", ""), retries=3)
                else:
                    print(f"[CYCLE #{cycle_index}] ✗ re-auth failed: stage={auth_result.get('stage')} err={auth_result.get('error')}")
            except Exception as e:
                print(f"[CYCLE #{cycle_index}] ✗ re-auth exception: {e}")

        # Check if recovery succeeded
        if state.player_id and len(state.tiles) > 0:
            state._empty_streak = 0
            print(f"[CYCLE #{cycle_index}] ✓ snapshot recovered, continuing cycle")
            # Fall through to normal cycle execution
        elif state._empty_streak >= 3:
            # Fatal: stop the bot to surface the issue instead of looping forever
            print(f"\n{'='*60}")
            print(f"[FATAL] snapshot empty for {state._empty_streak} consecutive cycles — stopping bot")
            print(f"[FATAL] root cause: {reason}")
            print(f"[FATAL] state: playerId={state.player_id} farmSlug={state.farm_slug} tiles={len(state.tiles)}")
            print(f"[FATAL] fix: address the reason above (usually: create a farm in-game), then restart bot")
            print(f"{'='*60}\n")
            # Use os._exit to avoid asyncio cleanup loops
            import os as _os
            _os._exit(2)
        else:
            # Backoff: 30s → 60s → ... (cap at 5min)
            backoff = min(30 * (2 ** (state._empty_streak - 1)), 300)
            print(f"[CYCLE #{cycle_index}] ⏸ snapshot still empty — skipping cycle, sleep {backoff}s")
            await asyncio.sleep(backoff)
            return started

    # BUGFIX (v2.9.3): new-account onboarding — override normal cycle for fresh
    # accounts (lvl < 5, < 16 plots, or < 200 gold). Plant only cheap Fast tier
    # seeds, complete starter tasks, buy first plots.
    if state.is_new_account():
        return await _onboarding_cycle(cycle_index, started)

    if DRY_RUN:
        # Just print what we'd do
        return await _dry_run_cycle(cycle_index, started)

    # Compute timing params (based on next crop we'll plant)
    ready = state.get_ready_tiles()
    pick_for_timing = state.pick_best_crop(PREFERRED_CROPS)
    crop_grow_m = (CROPS.get(pick_for_timing["id"], {}) or {}).get("growM", 0) if pick_for_timing else 0
    (h_base, h_spread), (c_base, c_spread), (hoe_base, hoe_spread), (p_base, p_spread), post_batch = _cycle_timing(crop_grow_m)
    timing_tag = "LONG" if crop_grow_m >= float(os.environ.get("LONG_CROP_GROW_M", "15") or 15) else "FAST"
    if pick_for_timing:
        # BUGFIX (v2.9.1): pick_best_crop returns {id, reason} only, no 'name'.
        # Use crop dict for the name.
        _pft = CROPS.get(pick_for_timing["id"], {}) or {}
        print(f"[CYCLE #{cycle_index}] timing={timing_tag} crop={_pft.get('name', pick_for_timing['id'])}({crop_grow_m}min)")

    # BUGFIX (v2.9.1): was wrapped in `if pick_for_timing:` — when pick is None
    # (no preferred crop has seeds AND is affordable), NO phase ran at all. Now
    # each phase runs independently.

    # PHASE 1 (v2.9 OTAK): Claim all free rewards (priority-sorted)
    claimed = await _claim_all_phase(cycle_index)
    if claimed:
        print(f"[CYCLE #{cycle_index}] 💰 claimed: {', '.join(claimed)}")

    # PHASE 2: Harvest ready tiles (always run — free gold)
    ready = state.get_ready_tiles()
    if ready:
        print(f"[CYCLE #{cycle_index}] harvest {len(ready)} ready tiles")
        for t in ready[:6]:
            await action_harvest(t["x"], t["y"])
            await humanize.short_jitter(h_base, h_spread)
        await asyncio.sleep(post_batch * 0.7)

    # PHASE 3: Clear dead tiles (always run — frees tiles)
    dead = state.get_dead_tiles()
    if dead:
        print(f"[CYCLE #{cycle_index}] clearDead {len(dead)} dead tiles")
        for t in dead[:6]:
            await action_clear_dead(t["x"], t["y"])
            await humanize.short_jitter(c_base, c_spread)
        await asyncio.sleep(post_batch * 0.7)

    # PHASE 3.5: Clear blockers (rocks/weeds/stumps — required before hoe/plant)
    # Server returns 409 'Need Axe/Pickaxe/...' if we send the wrong tool.
    # Use action_clear_with_retry: first attempt uses BLOCKER_TO_TOOL mapping,
    # on 409 we extract the required tool from the error message and retry once.
    # Persistent 409 (likely missing tool from inventory) → skip + log.
    blockers = state.tiles_with_blockers()
    if blockers:
        cleared = 0
        skipped_for_tool = []
        for t in blockers[:6]:
            blocker_type = t.get("blocker", "") or ""
            r, attempts, last_tool = await action_clear_with_retry(
                t["x"], t["y"], blocker_type
            )
            if r and r.get("ok"):
                cleared += 1
            else:
                # Log full detail for diagnosis
                status = (r or {}).get("status")
                msg = _extract_required_tool(r) or (r or {}).get("reason", "?")
                skipped_for_tool.append((t["x"], t["y"], blocker_type, last_tool, status, msg))
            await humanize.short_jitter(c_base, c_spread)
        msg = f"[CYCLE #{cycle_index}] clearBlocker cleared={cleared}"
        if skipped_for_tool:
            msg += f" skipped={len(skipped_for_tool)} (need tool: {[(b[2], b[3]) for b in skipped_for_tool]})"
        print(msg)
        await asyncio.sleep(post_batch * 0.7)

    # PHASE 4: Decide what to plant (smart, allow None → buy seeds)
    pick = state.pick_best_crop(PREFERRED_CROPS)
    if not pick:
        # No preferred crop has seeds AND is affordable. Try a buyable preferred
        # (one where cost <= gold, even if no seeds yet) — we'll buy seeds.
        for cid in [c.strip() for c in PREFERRED_CROPS.split(",") if c.strip()]:
            c = CROPS.get(cid)
            if c and c["cost"] <= state.gold and state.level >= c["unlock"]:
                pick = {"id": c["id"], "reason": f"buy-first ({c['name']}, cost {c['cost']}g)"}
                break

    empty = state.get_empty_tiles()
    tilled = state.get_tilled_tiles()
    plant_targets = (tilled + empty)[:6]

    # BUGFIX (v2.9.1): removed `state.gold > 100` gate — too restrictive when
    # bot is broke. Now: only plant if we can afford the seeds.
    if pick and plant_targets:
        crop = CROPS[pick["id"]]
        seeds_available = state.seeds.get(crop["seedId"], 0) or 0
        if seeds_available <= 0:
            # Buy seeds for pick crop
            buy_qty = min(6, max(1, len(plant_targets)))
            if crop["cost"] * buy_qty <= state.gold:
                print(f"[CYCLE #{cycle_index}] buySeed {buy_qty}× {crop['name']} (cost {crop['cost']*buy_qty}g)")
                await action_buy_seed(pick["id"], buy_qty)
                await asyncio.sleep(0.3 if timing_tag == "FAST" else 0.5)
            else:
                print(f"[CYCLE #{cycle_index}] plant skip: need {crop['cost']*buy_qty}g, have {state.gold}g")
                pick = None
                crop = None
        if crop:
            # Hoe empty tiles
            hoe_count = 0
            for t in plant_targets[:6]:
                if t.get("groundState") in ("grass", "cleared", "dead"):
                    await action_hoe(t["x"], t["y"])
                    hoe_count += 1
                    await humanize.short_jitter(hoe_base, hoe_spread)
            if hoe_count:
                await asyncio.sleep(post_batch * 0.7)
            # Plant
            plant_done = 0
            for t in plant_targets[:6]:
                if (state.seeds.get(crop["seedId"], 0) or 0) > 0:
                    await action_plant(t["x"], t["y"], pick["id"])
                    plant_done += 1
                    await humanize.short_jitter(p_base, p_spread)
            if plant_done:
                print(f"[CYCLE #{cycle_index}] plant {plant_done} {crop['name']} — {pick['reason']}")

    # PHASE 5: Buy plot (occasionally)
    if humanize.chance(0.15):
        buyable = state.get_buyable_plots()
        if buyable:
            t = buyable[0]
            print(f"[CYCLE #{cycle_index}] buyPlot ({t['x']}, {t['y']})")
            await action_buy_plot(t["x"], t["y"])

    # NOTE (v2.9): order/job/starter/farmer-pool claims moved to _claim_all_phase (Phase 1).

    elapsed = time.time() - started
    print(f"[CYCLE #{cycle_index}] done in {elapsed:.1f}s — gold={state.gold} lvl={state.level}")


async def _dry_run_cycle(cycle_index, started):
    """Dry-run mode: print planned actions without executing."""
    # v2.9 OTAK preview: show what claim phase WOULD do
    order = state.get_completable_order()
    claimable_jobs = [
        j for j in (state.farm_jobs or [])
        if (j.get("current", 0) or 0) >= (j.get("target", 0) or 0)
        and j.get("id")
    ]
    claimable_jobs.sort(key=lambda j: -(
        (j.get("rewards") or {}).get("gold", 0)
        + (j.get("rewards") or {}).get("xp", 0) * 5
    ))
    starter_nxt = state.get_next_starter_task()
    ready = state.get_ready_tiles()
    dead = state.get_dead_tiles()
    empty = state.get_empty_tiles()
    tilled = state.get_tilled_tiles()
    pick = state.pick_best_crop(PREFERRED_CROPS)
    print(f"[DRY #{cycle_index}] ready={len(ready)} dead={len(dead)} empty={len(empty)} tilled={len(tilled)}")
    print(f"[DRY #{cycle_index}] 🧠 OTAK claims: order={'YES ' + (order.get('title') or '?') if order else 'no'}  "
          f"jobs={len(claimable_jobs)}  starter={starter_nxt or 'none'}")
    if claimable_jobs:
        for j in claimable_jobs[:2]:
            print(f"[DRY #{cycle_index}]    → job '{j.get('title')}' ({j.get('rewards',{}).get('gold',0)}g)")
    if pick:
        print(f"[DRY #{cycle_index}] → would plant {pick['id']} — {pick['reason']}")
    else:
        print(f"[DRY #{cycle_index}] → no crop selected (gold={state.gold} lvl={state.level})")
    if state.gold < 100:
        print(f"[DRY #{cycle_index}] ⚠ low gold ({state.gold}) — buy cycles may fail")
    elapsed = time.time() - started
    print(f"[DRY #{cycle_index}] done in {elapsed:.1f}s")


# ----------------------------------------------------------------------
# Background refresh scheduler
# ----------------------------------------------------------------------

async def background_refresh():
    while True:
        await asyncio.sleep(4 * 3600)  # 4h
        print("[REFRESH] scheduled background refresh...")
        try:
            await auth.refresh_both_tokens()
        except Exception as e:
            print(f"[REFRESH] background refresh failed: {e}")


# ----------------------------------------------------------------------
# Signal handling
# ----------------------------------------------------------------------

_shutdown = asyncio.Event()


def _on_signal(sig):
    def _h():
        print(f"\n[BOT] signal {sig} received, shutting down...")
        _shutdown.set()
    return _h


# ----------------------------------------------------------------------
# Main entry
# ----------------------------------------------------------------------

async def main(once=False, check_only=False, no_socket=False, socket_mode="poll"):
    global NO_SOCKET, DISPLAY_NAME, DRY_RUN, PREFERRED_CROPS, ROOM_ID, _REST_FALLBACK_OK
    NO_SOCKET = no_socket
    _REST_FALLBACK_OK = True  # always allow REST action path (v1 bot was REST-only)
    DISPLAY_NAME = os.environ.get("DISPLAY_NAME", "KusumaBot")
    DRY_RUN = os.environ.get("DRY_RUN", "false").lower() in ("1", "true", "yes")
    PREFERRED_CROPS = os.environ.get("PREFERRED_CROPS", "potato,carrot,corn,tomato,onion,wheat")
    ROOM_ID = None
    auth._load_dotenv()
    _banner()

    # 1. Load wallet
    try:
        load_wallet()
    except Exception as e:
        print(f"[BOT] ✗ wallet load failed: {e}")
        return 1

    # 2. Sanity check imports
    print(f"[BOT] Python deps OK; socketio={__import__('socketio').__name__}; requests={__import__('requests').__version__}")

    if check_only:
        print("[BOT] --check: skipping auth/network")
        return 0

    # 3. Auth
    print("[BOT] running full auth...")
    auth_result = await auth.full_auth()
    if not auth_result["ok"]:
        print(f"[BOT] ✗ auth failed at {auth_result.get('stage')}: {auth_result.get('error')}")
        return 2

    print(f"[BOT] ✓ auth OK — wallet={auth_result.get('profile', {}).get('walletAddress', '?')[:8]}...")
    print(f"[BOT]   playerId={auth_result.get('playerId')} farmId={auth_result.get('farmId')} slug={auth_result.get('farmSlug')}")

    # Propagate farm_slug to state so REST snapshot fallback can use it
    state.farm_slug = auth_result.get("farmSlug") or auth_result.get("farmId")
    state.player_id = auth_result.get("playerId") or state.player_id  # BUGFIX: don't overwrite snapshot's localPlayerId

    # 4. Socket setup — persistent mode connects once; poll mode connects per-cycle
    if not no_socket and socket_mode == "persistent":
        register_handlers()
        await join_farm(
            auth_result["accessToken"],
            auth_result["walletSessionToken"],
            auth_result["farmSlug"] or auth_result["farmId"] or "default",
        )
    elif not no_socket:
        print(f"[BOT] socket mode: poll (connect/disconnect per cycle)")

    if once:
        if not no_socket and socket_mode == "poll":
            register_handlers()
            try:
                await join_farm(
                    auth_result["accessToken"],
                    auth_result["walletSessionToken"],
                    auth_result["farmSlug"] or auth_result["farmId"] or "default",
                )
            except Exception as e:
                print(f"[BOT] poll-mode connect failed: {e} — falling back to REST-only")
                NO_SOCKET = True
                await _rest_snapshot(auth_result["accessToken"])
        elif no_socket:
            # --no-socket: explicit REST-only mode — must fetch snapshot to populate state
            await _rest_snapshot(auth_result["accessToken"])
        await run_cycle(0)
        if not no_socket and socket_mode == "poll":
            socket_client.disconnect()
        return 0

    # 5. Run forever with pacing
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _on_signal(sig))
        except NotImplementedError:
            pass

    bg = asyncio.create_task(background_refresh())
    cycle_index = 0
    print(f"[BOT] entering main loop (DRY_RUN={DRY_RUN})")

    # BUGFIX (v2.9): long-running mode needs initial snapshot — was missing
    if no_socket:
        try:
            await _rest_snapshot(auth_result["accessToken"])
        except Exception as e:
            print(f"[BOT] initial snapshot failed: {e} — state may be empty")

    while not _shutdown.is_set():
        # Poll mode: ensure socket connected before cycle
        if not no_socket and socket_mode == "poll":
            register_handlers()
            try:
                await join_farm(
                    auth_result["accessToken"],
                    auth_result["walletSessionToken"],
                    auth_result["farmSlug"] or auth_result["farmId"] or "default",
                )
            except Exception as e:
                print(f"[BOT] poll-mode connect failed: {e} — running cycle in REST-only fallback")
                NO_SOCKET = True  # fallback for this cycle
                # BUGFIX: explicitly fetch REST snapshot since socket never delivered one
                await _rest_snapshot(auth_result["accessToken"])

        try:
            await run_cycle(cycle_index)
        except Exception as e:
            import traceback
            print(f"[BOT] cycle #{cycle_index} error: {e}")
            traceback.print_exc()
        cycle_index += 1

        # Poll mode: drain pending socket events then disconnect
        if not no_socket and socket_mode == "poll":
            await asyncio.sleep(1.0)  # let server flush actionResult events
            socket_client.disconnect()
            print(f"[BOT] poll-mode: socket disconnected (idle)")

        # Cycle interval — pacing (use CYCLE_INTERVAL_MS from env if set, else 45s)
        pacing_state = humanize.get_pacing_state(prev_state=None)
        base_ms = int(os.environ.get("CYCLE_INTERVAL_MS", 45000))
        interval = humanize.paced_cycle_interval(pacing_state, base_ms=base_ms)
        print(f"[PACING] state={pacing_state} next cycle in {interval/1000:.1f}s")
        try:
            await asyncio.wait_for(_shutdown.wait(), timeout=interval / 1000)
            break  # shutdown received
        except asyncio.TimeoutError:
            pass  # interval elapsed, next cycle

    bg.cancel()
    if not no_socket:
        socket_client.disconnect()
    print("[BOT] shutdown complete ✓")
    return 0


def cli():
    p = argparse.ArgumentParser(description="FarmTown Python bot")
    p.add_argument("--once", action="store_true", help="Run one cycle then exit")
    p.add_argument("--check", action="store_true", help="Sanity-check imports + wallet then exit")
    p.add_argument("--no-socket", action="store_true", help="REST-only mode (skip realtime socket)")
    p.add_argument("--dry-run", action="store_true", help="Force DRY_RUN=true for this run")
    p.add_argument("--socket-mode", choices=["poll", "persistent"], default=None,
                   help="Socket strategy: 'poll' (default, disconnect idle) or 'persistent' (legacy)")
    args = p.parse_args()
    if args.dry_run:
        os.environ["DRY_RUN"] = "true"
    socket_mode = args.socket_mode or os.environ.get("SOCKET_MODE", "poll")
    return asyncio.run(main(once=args.once, check_only=args.check, no_socket=args.no_socket, socket_mode=socket_mode))


if __name__ == "__main__":
    sys.exit(cli())
