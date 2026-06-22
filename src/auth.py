#!/usr/bin/env python3
"""
auth.py — Supabase + FarmTown auth flow.

Flow:
  1. POST /auth/v1/signup (anon) → accessToken + refreshToken
  2. POST /api/auth/wallet/challenge → challengeId + signedMessage
  3. Sign signedMessage with ed25519 wallet → base58 signature
  4. POST /api/auth/wallet/verify → walletSessionToken

Saves tokens to .auth-tokens.json + walletSessionToken to .wst-token.json.

Two API surfaces:
  - async functions for the bot loop (full_auth, refresh_*_async, get_valid_access_token)
  - sync helpers for net.farm_fetch_auth (refresh_access_token, get_valid_access_token_sync,
    get_valid_wallet_session, set_auth_state, get_auth_state, save_tokens)

Auto-refresh mid-cycle if accessToken expires (Supabase JWT ~1h, server actually
kills closer to 25min — we refresh proactively at <30min remaining).
"""

import asyncio
import base64
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from . import net as _net
from .wallet import load_wallet, sign_message, get_public_key


WORKDIR = Path(os.environ.get("FARMTOWN_CWD") or os.getcwd())
TOKENS_PATH = WORKDIR / ".auth-tokens.json"
ROOT = Path(__file__).resolve().parent.parent  # /root/farmtown-bot (sibling of src/)
WST_CACHE_FILE = WORKDIR / ".wst-token.json"
SUPABASE_SESSION_FILE = WORKDIR / ".supabase-session.json"
TOKEN_TTL_MS = 6 * 24 * 60 * 60 * 1000  # 6 days (Supabase anon 7d, leave 1d buffer)

_auth_state = None


def _load_dotenv():
    load_dotenv(dotenv_path=WORKDIR / ".env", override=False)


# ----- token file I/O -----

def parse_supabase_cookie(raw):
    if not raw:
        return None
    s = raw.strip()
    if s.startswith('"') and s.endswith('"'):
        s = s[1:-1]
    if s.startswith("base64-"):
        s = s[7:]
    try:
        decoded = base64.b64decode(s).decode("utf-8")
        obj = json.loads(decoded)
        if obj.get("access_token"):
            return obj
    except Exception:
        pass
    try:
        obj = json.loads(s)
        if obj.get("access_token"):
            return obj
    except Exception:
        pass
    return None


def load_from_env_cookie():
    if SUPABASE_SESSION_FILE.exists():
        try:
            obj = json.loads(SUPABASE_SESSION_FILE.read_text())
            if obj.get("access_token"):
                ttl = (obj.get("expires_at", 0) * 1000 - time.time() * 1000) if obj.get("expires_at") else 24 * 3600 * 1000
                print(f"[AUTH] loaded from .supabase-session.json ({int(ttl/3600000)}h remaining)")
                return {
                    "accessToken": obj["access_token"],
                    "refreshToken": obj.get("refresh_token"),
                    "expiresAt": time.time() * 1000 + ttl,
                }
        except Exception as e:
            print(f"[AUTH] .supabase-session.json present but unparseable: {e}")
    raw = os.environ.get("SUPABASE_COOKIE")
    if not raw:
        return None
    s = parse_supabase_cookie(raw)
    if not s:
        print("[AUTH] SUPABASE_COOKIE present but unparseable")
        return None
    ttl = (s.get("expires_at", 0) * 1000 - time.time() * 1000) if s.get("expires_at") else 24 * 3600 * 1000
    print(f"[AUTH] loaded accessToken from SUPABASE_COOKIE env ({int(ttl/3600000)}h remaining)")
    return {
        "accessToken": s["access_token"],
        "refreshToken": s.get("refresh_token"),
        "expiresAt": time.time() * 1000 + ttl,
    }


def load_saved_tokens():
    if not TOKENS_PATH.exists():
        return None
    try:
        data = json.loads(TOKENS_PATH.read_text())
        saved_addr = data.get("walletAddress")
        if saved_addr and saved_addr != get_public_key() and saved_addr != "unknown":
            print("[AUTH] saved tokens are for a different wallet, ignoring")
            return None
        return data
    except Exception as e:
        print(f"[AUTH] failed to read saved tokens: {e}")
        return None


def save_tokens(tokens):
    jwt_exp_ms = None
    at = tokens.get("accessToken")
    if at:
        try:
            parts = at.split(".")
            if len(parts) == 3:
                padded = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
                padded = padded.replace("-", "+").replace("_", "/")
                payload = json.loads(base64.b64decode(padded).decode("utf-8"))
                if payload.get("exp"):
                    jwt_exp_ms = payload["exp"] * 1000
        except Exception:
            pass
    data = {
        "walletAddress": get_public_key(),
        "accessToken": tokens["accessToken"],
        "refreshToken": tokens.get("refreshToken"),
        "walletSessionToken": tokens.get("walletSessionToken"),  # BUGFIX (v2.9.1): persist wst
        "expiresAt": jwt_exp_ms if jwt_exp_ms else time.time() * 1000 + TOKEN_TTL_MS,
        "savedAt": int(time.time() * 1000),
    }
    TOKENS_PATH.write_text(json.dumps(data, indent=2))
    rem = f"{(jwt_exp_ms - time.time()*1000)/3600000:.1f}h" if jwt_exp_ms else "6d (default)"
    print(f"[AUTH] tokens saved to {TOKENS_PATH} (JWT exp: {rem})")


def set_auth_state(state):
    global _auth_state
    _auth_state = state


def get_auth_state():
    return _auth_state


# ----- supabase + wallet API calls -----

async def _solve_turnstile_if_needed():
    """Solve Cloudflare Turnstile via active solver (anticaptcha or 2captcha).

    Provider is selected by SOLVER_PROVIDER env (anticaptcha | 2captcha | none).
    Returns captcha_token string, or None if solver disabled / not configured.

    Cache token in WORKDIR/.turnstile-cache.json (valid ~100s, re-use within window).
    """
    if os.environ.get("SKIP_CAPTCHA", "").lower() in ("1", "true", "yes"):
        print("[AUTH] SKIP_CAPTCHA=1 — skipping solver (signup may fail)")
        return None

    try:
        sys.path.insert(0, str(ROOT))
        from solver_factory import get_solver, get_api_key
    except ImportError as e:
        print(f"[AUTH] cannot import solver_factory: {e}")
        return None

    solver = get_solver()
    if solver is None:
        print("[AUTH] SOLVER_PROVIDER=none or unset — signup will hit captcha_failed")
        return None

    api_key = get_api_key()
    if not api_key:
        print(f"[AUTH] {solver.name} selected but its API key is unset in .env")
        return None

    cache_path = WORKDIR / ".turnstile-cache.json"
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text())
            if time.time() * 1000 - cache.get("ts", 0) < 100 * 1000:  # 100s TTL
                print(f"[AUTH] reusing cached turnstile token ({int((time.time()*1000-cache['ts'])/1000)}s old)")
                return cache["token"]
        except Exception:
            pass

    try:
        bal = solver.get_balance(api_key)
        print(f"[AUTH] {solver.name} balance: ${bal:.4f}")
        if bal < 0.001:
            print(f"[AUTH] ⚠ balance too low — signup will fail")
            return None
    except Exception as e:
        print(f"[AUTH] balance check failed: {e}")
        return None

    try:
        token = await asyncio.to_thread(
            solver.solve,
            api_key=api_key,
            website_url=os.environ.get("FARMTOWN_BASE_URL", "https://farmtown-three.vercel.app"),
            website_key=os.environ.get("TURNSTILE_SITEKEY", "0x4AAAAAADn068lY1uOdr9LV"),
            poll_interval=5.0,
            max_wait=120.0,
        )
        try:
            cache_path.write_text(json.dumps({"token": token, "ts": int(time.time() * 1000)}))
        except Exception:
            pass
        return token
    except Exception as e:
        print(f"[AUTH] solve_turnstile failed: {e}")
        return None


async def _supabase_anon_signin():
    load_wallet()
    body = {"data": {}}
    captcha_token = await _solve_turnstile_if_needed()
    if captcha_token:
        body["gotrue_meta_security"] = {"captcha_token": captcha_token}
    r = await asyncio.to_thread(_net.supa_fetch, "/auth/v1/signup", method="POST", body=body)
    if not r["ok"]:
        print(f"[AUTH] anon signup failed: {r['status']} {r['message']}")
        if r.get("data"):
            print(f"  body: {json.dumps(r['data'])[:200]}")
        return {"ok": False, **r}
    session = (r["data"] or {}).get("session") or r["data"]
    if not session or not session.get("access_token"):
        return {"ok": False, "status": 0, "message": "no access_token in signup response", "data": r["data"]}
    at = session["access_token"]
    print(f"[AUTH] supabaseAnonSignIn OK: token {at[:20]}... ({len(at)} chars)")
    return {
        "ok": True,
        "accessToken": at,
        "refreshToken": session.get("refresh_token"),
        "user": session.get("user"),
        "expiresAt": session.get("expires_at") or session.get("expires_in"),
    }


async def refresh_access_token_async(refresh_token):
    r = await asyncio.to_thread(_net.supa_fetch, "/auth/v1/token?grant_type=refresh_token", method="POST", body={"refresh_token": refresh_token})
    if not r["ok"]:
        return {"ok": False, **r}
    session = (r["data"] or {}).get("session") or r["data"]
    if not session or not session.get("access_token"):
        return {"ok": False, "message": "no access_token in refresh response"}
    return {
        "ok": True,
        "accessToken": session["access_token"],
        "refreshToken": session.get("refresh_token") or refresh_token,
        "expiresIn": session.get("expires_in") or 3600,
        "expiresAt": session.get("expires_at"),
    }


def refresh_access_token(refresh_token):
    """Sync refresh used by net.farm_fetch_auth on 401.

    BUGFIX: previously just returned raw supa_fetch response (which has
    `data.session.access_token`), so net.farm_fetch_auth would KeyError on
    `r["accessToken"]`. Now normalizes to the same shape as the async version
    (refresh_access_token_async) so callers can use r["accessToken"], r["expiresIn"], etc.
    """
    r = _net.supa_fetch("/auth/v1/token?grant_type=refresh_token", method="POST", body={"refresh_token": refresh_token})
    if not r.get("ok"):
        return r
    session = (r.get("data") or {}).get("session") or r.get("data") or {}
    if not session.get("access_token"):
        return {"ok": False, "status": r.get("status"), "message": "no access_token in refresh response", "data": r.get("data")}
    return {
        "ok": True,
        "accessToken": session["access_token"],
        "refreshToken": session.get("refresh_token") or refresh_token,
        "expiresIn": session.get("expires_in") or 3600,
        "expiresAt": session.get("expires_at"),
    }


async def _get_wallet_challenge(access_token, attempt=1):
    started = time.time() * 1000
    r = await asyncio.to_thread(_net.farm_fetch, "/api/auth/wallet/challenge", method="POST",
                                 token=access_token, body={"walletAddress": get_public_key()})
    elapsed = int(time.time() * 1000 - started)
    if not r["ok"]:
        print(f"[AUTH] challenge failed (attempt {attempt}/3, {elapsed}ms): {r['status']} {r['message']}")
        if r.get("data"):
            print(f"  body: {json.dumps(r['data'])[:300]}")
        transient = r["status"] == 0 or 500 <= r["status"] < 600
        if transient and attempt < 3:
            backoff = 1500 * (2 ** (attempt - 1))
            print(f"[AUTH] challenge transient error — retrying in {backoff}ms...")
            await asyncio.sleep(backoff / 1000)
            return await _get_wallet_challenge(access_token, attempt + 1)
        return {"ok": False, **r}
    data = r["data"] or {}
    if not data.get("ok") or not data.get("challengeId"):
        return {"ok": False, "status": r["status"], "message": "invalid challenge response", "data": data}
    print(f"[AUTH] challenge OK (attempt {attempt}, {elapsed}ms): {data['challengeId'][:16]}... nonce={data.get('nonce', '')[:8]}...")
    return {
        "ok": True,
        "challengeId": data["challengeId"],
        "nonce": data["nonce"],
        "walletAddress": data.get("walletAddress"),
        "signedMessage": data.get("message"),
        "domain": data.get("domain"),
        "origin": data.get("origin"),
        "issuedAt": data.get("issuedAt"),
        "expiresAt": data.get("expiresAt"),
    }


async def _verify_wallet(access_token, challenge, attempt=1):
    display_name = os.environ.get("DISPLAY_NAME", "KusumaBot")
    await asyncio.sleep(0.6)
    signature = sign_message(challenge["signedMessage"])
    # NOTE: do NOT add extra fields — server is strict ("body contains unsupported fields")
    # Referral attribution is handled passively via Referer header (set in net._do_request)
    r = await asyncio.to_thread(_net.farm_fetch, "/api/auth/wallet/verify", method="POST",
                                 token=access_token, body={
                                    "challengeId": challenge["challengeId"],
                                    "nonce": challenge["nonce"],
                                    "walletAddress": challenge["walletAddress"],
                                    "message": challenge["signedMessage"],
                                    "signature": signature,
                                    "displayName": display_name,
                                 }, timeout=90)  # v2.8: bump from 60→90s — Supabase verify slow under load
    if not r["ok"]:
        print(f"[AUTH] verify failed: {r['status']} {r['message']}")
        if r.get("data"):
            print(f"  body: {json.dumps(r['data'])[:200]}")
        # retry on transient (status 0, 5xx, 408) up to 3x with backoff
        transient = r.get("status") in (0, 408) or (r.get("status") and 500 <= r["status"] < 600)
        if transient and attempt < 3:
            backoff = 3 * attempt
            print(f"[AUTH] verify transient (status={r.get('status')}) — retry {attempt+1}/3 in {backoff}s")
            await asyncio.sleep(backoff)
            return await _verify_wallet(access_token, challenge, attempt + 1)
        return {"ok": False, **r}
    data = r["data"] or {}
    if not data.get("ok") or not data.get("walletSessionToken"):
        return {"ok": False, "status": r["status"], "message": "no walletSessionToken in verify response", "data": data}
    print(f"[AUTH] verify OK: walletSessionToken {data['walletSessionToken'][:20]}...")
    return {
        "ok": True,
        "walletSessionToken": data["walletSessionToken"],
        "profile": data.get("profile"),
        "expiresAt": data.get("expiresAt"),
    }


async def _confirm_session(wallet_session_token):
    return await asyncio.to_thread(_net.farm_fetch, "/api/auth/session", method="GET", token=wallet_session_token)


# ----- lazy refresh -----

def _ts_to_ms(ts):
    if not ts:
        return None
    if ts > 1e12:
        return ts
    if ts > 1e9:
        return ts * 1000
    return ts


async def get_valid_access_token():
    if _auth_state is None:
        raise RuntimeError("auth not initialized — call set_auth_state() first")
    now = time.time() * 1000
    expires_at = _auth_state.get("accessTokenExpiresAt") or 0
    remaining = expires_at - now
    if remaining > 30 * 60 * 1000:
        return _auth_state["accessToken"]
    if not _auth_state.get("refreshToken"):
        print(f"[AUTH] accessToken expires in {int(remaining/1000)}s but no refresh_token — using as-is")
        return _auth_state["accessToken"]
    print(f"[AUTH] accessToken expires in {int(remaining/1000)}s — refreshing...")
    r = await refresh_access_token_async(_auth_state["refreshToken"])
    if not r["ok"]:
        print(f"[AUTH] refresh failed: {r['status']} {r.get('message') or ''} — using as-is (will likely 401)")
        return _auth_state["accessToken"]
    new_ttl = (r.get("expiresIn") or 3600) * 1000
    _auth_state["accessToken"] = r["accessToken"]
    _auth_state["refreshToken"] = r.get("refreshToken") or _auth_state["refreshToken"]
    _auth_state["accessTokenExpiresAt"] = now + new_ttl
    _auth_state["lastRefreshedAt"] = int(now)
    save_tokens({"accessToken": r["accessToken"], "refreshToken": _auth_state["refreshToken"]})
    print(f"[AUTH] accessToken refreshed ✓ (TTL {int(new_ttl/60000)}min)")
    return r["accessToken"]


def get_valid_access_token_sync():
    """Sync version used by farm_fetch_auth."""
    if _auth_state is None:
        raise RuntimeError("auth not initialized")
    now = time.time() * 1000
    expires_at = _auth_state.get("accessTokenExpiresAt") or 0
    remaining = expires_at - now
    if remaining > 30 * 60 * 1000:
        return _auth_state["accessToken"]
    if not _auth_state.get("refreshToken"):
        return _auth_state["accessToken"]
    r = refresh_access_token(_auth_state["refreshToken"])
    if not r["ok"]:
        return _auth_state["accessToken"]
    new_ttl = (r.get("expiresIn") or 3600) * 1000
    _auth_state["accessToken"] = r["accessToken"]
    _auth_state["refreshToken"] = r.get("refreshToken") or _auth_state["refreshToken"]
    _auth_state["accessTokenExpiresAt"] = now + new_ttl
    _auth_state["lastRefreshedAt"] = int(now)
    try:
        save_tokens({"accessToken": r["accessToken"], "refreshToken": _auth_state["refreshToken"]})
    except Exception as e:
        print(f"[AUTH] saveTokens failed: {e}")
    return r["accessToken"]


def get_valid_wallet_session():
    """Sync version. Wallet session refresh is async (needs challenge+sign+verify)."""
    if _auth_state is None:
        raise RuntimeError("auth not initialized")
    now = time.time() * 1000
    expires_at = _auth_state.get("walletSessionExpiresAt") or 0
    remaining = expires_at - now
    if remaining > 5 * 60 * 1000:
        return _auth_state["walletSessionToken"]
    print(f"[AUTH] walletSessionToken expires in {int(remaining/1000)}s — async re-verify needed")
    return _auth_state["walletSessionToken"]


async def refresh_wallet_session_async():
    if _auth_state is None:
        raise RuntimeError("auth not initialized")
    access_token = await get_valid_access_token()
    c = await _get_wallet_challenge(access_token)
    if not c["ok"]:
        print(f"[AUTH] challenge failed during WST refresh: {c['status']} {c.get('message') or ''}")
        return _auth_state.get("walletSessionToken")
    v = await _verify_wallet(access_token, c)
    if not v["ok"]:
        print(f"[AUTH] verify failed during WST refresh: {v['status']} {v.get('message') or ''}")
        return _auth_state.get("walletSessionToken")
    new_expiry = _ts_to_ms(v.get("expiresAt")) or (time.time() * 1000 + 24 * 3600 * 1000)
    _auth_state["walletSessionToken"] = v["walletSessionToken"]
    _auth_state["walletSessionExpiresAt"] = new_expiry
    try:
        WST_CACHE_FILE.write_text(json.dumps({
            "walletSessionToken": v["walletSessionToken"],
            "expiresAt": new_expiry,
            "walletAddress": get_public_key(),
            "acquiredAt": int(time.time() * 1000),
        }, indent=2))
    except Exception as e:
        print(f"[AUTH] WARN: persist WST failed: {e}")
    print(f"[AUTH] walletSessionToken refreshed ✓ (TTL {int((new_expiry - time.time()*1000)/60000)}min)")
    return v["walletSessionToken"]


async def refresh_both_tokens():
    a = await get_valid_access_token()
    w = await refresh_wallet_session_async()
    return {"accessToken": a, "walletSessionToken": w}


# ----- full auth flow -----

async def full_auth():
    print("[AUTH] starting full auth flow...")

    s = await _try_reuse_saved_tokens()
    if s:
        set_auth_state({
            "accessToken": s["accessToken"],
            "refreshToken": s.get("refreshToken"),
            "accessTokenExpiresAt": s.get("expiresAt") or 0,
            "walletSessionToken": None,
            "walletSessionExpiresAt": 0,
            "lastRefreshedAt": 0,
        })
        s["accessToken"] = await get_valid_access_token()
        s["refreshToken"] = get_auth_state().get("refreshToken")
    else:
        s = await _supabase_anon_signin()
        if not s["ok"]:
            return {"ok": False, "stage": "supabase", "error": s}
        save_tokens({"accessToken": s["accessToken"], "refreshToken": s.get("refreshToken")})
    await asyncio.sleep(1.2)

    c = await _get_wallet_challenge(s["accessToken"])
    if not c["ok"]:
        return {"ok": False, "stage": "challenge", "error": c}
    await asyncio.sleep(0.8)

    v = await _verify_wallet(s["accessToken"], c)
    if not v["ok"]:
        return {"ok": False, "stage": "verify", "error": v}
    await asyncio.sleep(0.5)

    conf = await _confirm_session(s["accessToken"])
    if not conf["ok"]:
        print(f"[AUTH] session confirm failed (non-fatal): {conf['status']}")

    s_expires = s.get("expiresAt")
    access_expires_ms = s_expires * 1000 if s_expires and s_expires < 1e12 else (s_expires or (time.time() * 1000 + 3600 * 1000))
    w_expires = v.get("expiresAt")
    wallet_expires_ms = (w_expires * 1000 if w_expires and w_expires < 1e12 else w_expires) or (time.time() * 1000 + 24 * 3600 * 1000)

    set_auth_state({
        "accessToken": s["accessToken"],
        "refreshToken": s.get("refreshToken"),
        "accessTokenExpiresAt": access_expires_ms,
        "walletSessionToken": v["walletSessionToken"],
        "walletSessionExpiresAt": wallet_expires_ms,
        "lastRefreshedAt": int(time.time() * 1000),
    })
    print(f"[AUTH] state stored — accessToken TTL {int((access_expires_ms - time.time()*1000)/60000)}min, "
          f"walletSession TTL {int((wallet_expires_ms - time.time()*1000)/60000)}min")
    print("[AUTH] full flow OK ✓")

    player_id = farm_id = farm_slug = None
    try:
        # BUGFIX (v2.9.1): profile needs walletSessionToken too, else status 0 / no-auth
        prof = await asyncio.to_thread(_net.farm_fetch, "/api/auth/profile", token=s["accessToken"],
                                       wallet_session_token=v.get("walletSessionToken"))
        if prof["ok"] and (prof.get("data") or {}).get("profile", {}).get("id"):
            player_id = prof["data"]["profile"]["id"]
            print(f"[AUTH] playerId: {player_id}")
        else:
            print(f"[AUTH] profile fetch failed: {prof['status']} {((prof.get('data') or {}).get('message') or '')}")
    except Exception as e:
        print(f"[AUTH] profile fetch error: {e}")
    await asyncio.sleep(0.5)

    # BUGFIX (v2.9.6): auto-create farm via /api/join.
    # The web client uses this same endpoint to enter the game — POST with
    # {persistentPlayerId, name} returns a snapshot that contains the farm
    # (creating it if the player has none yet). This replaces the old flow
    # that required manual farm creation in the browser UI.
    try:
        profile_obj = v.get("profile") or {}
        persistent_id = profile_obj.get("id") or player_id
        display_name = profile_obj.get("displayName") or "Farmer"
        if persistent_id:
            j = await asyncio.to_thread(_net.farm_fetch, "/api/join", method="POST",
                                          token=s["accessToken"],
                                          wallet_session_token=v.get("walletSessionToken"),
                                          body={"persistentPlayerId": persistent_id, "name": display_name})
            if j.get("ok"):
                snap = (j.get("data") or {}).get("snapshot") or {}
                # Try multiple field paths — exact location not yet confirmed
                # (will be verified on first no-farm wallet)
                farm_slug = (snap.get("roomId")
                             or (snap.get("farm") or {}).get("slug")
                             or snap.get("farmSlug")
                             or (snap.get("farm") or {}).get("id"))
                if farm_slug:
                    print(f"[AUTH] /api/join OK — farm slug/room: {farm_slug}")
                else:
                    print(f"[AUTH] /api/join OK but no farm slug in snapshot — keys: {list(snap.keys())}")
            else:
                print(f"[AUTH] /api/join failed: {j.get('status')} {((j.get('data') or {}).get('message') or '')}")
    except Exception as e:
        print(f"[AUTH] /api/join exception: {e}")
    await asyncio.sleep(0.5)

    try:
        farms = await asyncio.to_thread(_net.farm_fetch, "/api/farms/my", token=s["accessToken"],
                                       wallet_session_token=v.get("walletSessionToken"))
        if farms["ok"] and (farms.get("data") or {}).get("farm"):
            farm_id = farms["data"]["farm"]["id"]
            # /api/farms/my is the canonical source — use it to confirm/correct slug
            canonical_slug = farms["data"]["farm"].get("slug") or farms["data"]["farm"].get("id")
            if canonical_slug and not farm_slug:
                farm_slug = canonical_slug
            print(f"[AUTH] farm: id={farm_id} slug={farm_slug}")
        else:
            print(f"[AUTH] farms fetch failed: {farms['status']} {((farms.get('data') or {}).get('message') or '')}")
    except Exception as e:
        print(f"[AUTH] farms fetch error: {e}")
    await asyncio.sleep(0.5)

    return {
        "ok": True,
        "accessToken": s["accessToken"],
        "refreshToken": s.get("refreshToken"),
        "walletSessionToken": v["walletSessionToken"],
        "profile": v.get("profile"),
        "playerId": player_id,
        "farmId": farm_id,
        "farmSlug": farm_slug,
    }


async def _try_reuse_saved_tokens():
    from_env = load_from_env_cookie()
    if from_env:
        remaining = from_env["expiresAt"] - time.time() * 1000
        if remaining > 30 * 60 * 1000:
            print(f"[AUTH] reusing cookie accessToken ({int(remaining/3600000)}h remaining)")
            return from_env
        if from_env.get("refreshToken"):
            print(f"[AUTH] cookie accessToken has {int(remaining/60000)}min remaining — refreshing proactively...")
            r = await refresh_access_token_async(from_env["refreshToken"])
            if r["ok"]:
                save_tokens({"accessToken": r["accessToken"], "refreshToken": r["refreshToken"]})
                print("[AUTH] cookie refresh OK ✓")
                return {"accessToken": r["accessToken"], "refreshToken": r["refreshToken"], "expiresAt": time.time() * 1000 + (r.get("expiresIn") or 3600) * 1000}
            print(f"[AUTH] cookie refresh failed: {r['status']} {r.get('message') or ''}")
            return None
        print(f"[AUTH] cookie has {int(remaining/60000)}min remaining but no refresh_token")
        return from_env
    saved = load_saved_tokens()
    if not saved:
        return None
    remaining = saved.get("expiresAt", 0) - time.time() * 1000
    if remaining > 30 * 60 * 1000:
        print(f"[AUTH] reusing saved access token ({int(remaining/3600000)}h remaining)")
        return {"accessToken": saved["accessToken"], "refreshToken": saved.get("refreshToken"), "expiresAt": saved["expiresAt"]}
    if saved.get("refreshToken"):
        print(f"[AUTH] saved token has {int(remaining/60000)}min remaining, refreshing...")
        r = await refresh_access_token_async(saved["refreshToken"])
        if r["ok"]:
            save_tokens({"accessToken": r["accessToken"], "refreshToken": r["refreshToken"]})
            print("[AUTH] refresh OK")
            return {"accessToken": r["accessToken"], "refreshToken": r["refreshToken"], "expiresAt": time.time() * 1000 + (r.get("expiresIn") or 3600) * 1000}
        print(f"[AUTH] refresh failed: {r['status']} {r.get('message') or ''}")
    return None
