#!/usr/bin/env python3
"""
net.py — HTTP client with browser-mimicking headers (FarmTown + Supabase).

Mimics Chrome 125 on Windows to bypass Cloudflare/Vercel anti-bot heuristics.
Optional per-request SOCKS/HTTP proxy + custom Referer (for referral tracking).

Two session flavors:
  - api (FarmTown REST) — X-FarmTown-Wallet-Session for WST, Bearer for AT
  - supa (Supabase anon) — apikey + Bearer anon key

Caller passes `proxy` and `referer` per request via farm_fetch(..., proxy=..., referer=...).

Auto-refresh on 401 with rate-limit + circuit breaker (added 2026-06-20).
"""

import json
import os
import random
import re
import time
from urllib.parse import urlencode

import requests


BASE = os.environ.get("FARMTOWN_BASE_URL", "https://farmtown-three.vercel.app")
PLAY = os.environ.get("FARMTOWN_PLAY_URL", "https://play.farmtown.online")
SUPA = os.environ.get("SUPABASE_URL", "")
ANON = os.environ.get("SUPABASE_ANON_KEY", "")
PROXY_URL = os.environ.get("RESIDENTIAL_PROXY_URL", "").strip() or None
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)
REFERRAL_FARM = os.environ.get("REFER_FARM", "").strip() or None  # e.g. "farm-7c38a31208b6"

# 401 retry throttling (circuit breaker — prevents IP-block cascade)
FORCE_REFRESH_COOLDOWN_MS = 20_000
MAX_CONSECUTIVE_401_REFRESH = 3
_last_force_refresh_at = 0.0
_consecutive_force_refresh_fails = 0


def _build_session(base_url, extra_headers=None):
    s = requests.Session()
    s.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": PLAY,
        "Referer": PLAY + "/",
    })
    if extra_headers:
        s.headers.update(extra_headers)
    if PROXY_URL:
        s.proxies = {"http": PROXY_URL, "https": PROXY_URL}
        masked = re.sub(r":[^:@]+@", ":***@", PROXY_URL)
        print(f"[NET] PROXY: ON  → {masked}")
    else:
        print("[NET] PROXY: OFF")
    s._base_url = base_url.rstrip("/")
    return s


api = _build_session(BASE)
supa = _build_session(SUPA, {
    "apikey": ANON,
    "Authorization": f"Bearer {ANON}",
    "Content-Type": "application/json",
    "x-client-info": "supabase-js-web/2.45.0",
})


def _do_request(session, method, path, token=None, wallet_session_token=None,
                body=None, query=None, extra_headers=None, timeout=30,
                proxy=None, referer=None):
    headers = dict(extra_headers or {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if wallet_session_token:
        headers["X-FarmTown-Wallet-Session"] = wallet_session_token

    # Referer override — used for referral tracking on signup
    if referer:
        headers["Referer"] = referer
    elif REFERRAL_FARM and session is api:
        # Default: attach referral farm to all FarmTown API calls (passive — server
        # may use for "referred by" attribution on first signup)
        ref_url = f"{PLAY}/?farm={REFERRAL_FARM}"
        headers["Referer"] = ref_url

    base = getattr(session, "_base_url", "") or ""
    if path.startswith(("http://", "https://")):
        url = path
    elif base:
        url = base + ("/" + path if not path.startswith("/") else path)
    else:
        url = path
    if query:
        sep = "&" if "?" in url else "?"
        url += sep + urlencode(query)

    proxies = None
    if proxy:
        proxies = {"http": proxy, "https": proxy}

    try:
        resp = session.request(method, url, headers=headers, json=body, timeout=timeout, proxies=proxies)
        try:
            data = resp.json()
        except Exception:
            data = resp.text[:500]
        return {
            "ok": resp.ok,
            "status": resp.status_code,
            "data": data,
            "message": None if resp.ok else f"HTTP {resp.status_code}",
        }
    except requests.RequestException as e:
        return {"ok": False, "status": 0, "data": None, "message": str(e)}


def farm_fetch(path, method="GET", token=None, wallet_session_token=None,
               body=None, query=None, extra_headers=None, timeout=60,
               proxy=None, referer=None):
    """REST call to FarmTown (api session). Returns {ok, status, data, message}.
    Default timeout 60s — FarmTown's game/snapshot can take 10-15s under load."""
    return _do_request(api, method, path, token=token, wallet_session_token=wallet_session_token,
                       body=body, query=query, extra_headers=extra_headers, timeout=timeout,
                       proxy=proxy, referer=referer)


def supa_fetch(path, method="GET", body=None, query=None, extra_headers=None,
               token=None, timeout=30, proxy=None, referer=None):
    """REST call to Supabase (supa session). Returns {ok, status, data, message}."""
    return _do_request(supa, method, path, token=token,
                       body=body, query=query, extra_headers=extra_headers, timeout=timeout,
                       proxy=proxy, referer=referer)


def farm_fetch_auth(path, method="GET", token=None, wallet_session_token=None,
                    body=None, query=None, extra_headers=None, timeout=30,
                    proxy=None, referer=None, _retry_count=0):
    """Auto-refresh on 401 with rate-limit + circuit breaker.

    Raises RuntimeError("CIRCUIT_BREAKER: IP-blocked pattern detected") after
    MAX_CONSECUTIVE_401_REFRESH fails in a row.
    """
    global _last_force_refresh_at, _consecutive_force_refresh_fails

    # Lazy import to avoid circular dep
    from . import auth as _auth  # noqa: PLC0415

    final_token = token or _auth.get_valid_access_token_sync()
    final_wst = wallet_session_token or _auth.get_valid_wallet_session()

    result = farm_fetch(path, method=method, token=final_token,
                        wallet_session_token=final_wst,
                        body=body, query=query, extra_headers=extra_headers,
                        timeout=timeout, proxy=proxy, referer=referer)

    if not result["ok"] and result["status"] == 401 and _retry_count < 1:
        now = time.time() * 1000
        since_last = now - _last_force_refresh_at
        rate_limited = since_last < FORCE_REFRESH_COOLDOWN_MS

        if rate_limited:
            print(f"[NET] 401 on {method} {path} — skipped refresh (cooled down {since_last/1000:.0f}s/{FORCE_REFRESH_COOLDOWN_MS/1000:.0f}s)")
            _consecutive_force_refresh_fails += 1
            if _consecutive_force_refresh_fails >= MAX_CONSECUTIVE_401_REFRESH:
                print(f"[NET] ✗ {_consecutive_force_refresh_fails} consecutive 401s after refresh — IP likely blocked")
                raise RuntimeError("CIRCUIT_BREAKER: IP-blocked pattern detected")
            return result

        print(f"[NET] 401 on {method} {path} — forcing token refresh + retry")
        state = _auth.get_auth_state()
        if not state or not state.get("refreshToken"):
            print("[NET] ✗ no refreshToken — auth needs full restart")
            return result

        r = _auth.refresh_access_token(state["refreshToken"])
        if not r["ok"]:
            print(f"[NET] ✗ force refresh failed: {r['status']} — auth needs full restart")
            _consecutive_force_refresh_fails += 1
            return result

        new_expiry = time.time() * 1000 + (r.get("expiresIn") or 3600) * 1000
        _auth.set_auth_state({
            **state,
            "accessToken": r["accessToken"],
            "refreshToken": r.get("refreshToken") or state["refreshToken"],
            "accessTokenExpiresAt": new_expiry,
            "lastRefreshedAt": time.time() * 1000,
        })
        try:
            _auth.save_tokens({
                "accessToken": r["accessToken"],
                "refreshToken": r.get("refreshToken") or state["refreshToken"],
            })
        except Exception as e:
            print(f"[NET] saveTokens after refresh failed: {e}")
        _last_force_refresh_at = time.time() * 1000
        _consecutive_force_refresh_fails = 0
        print(f"[NET] ✓ token force-refreshed (TTL {r.get('expiresIn')}s), retrying {method} {path}")
        return farm_fetch_auth(path, method=method, body=body, query=query,
                               extra_headers=extra_headers, _retry_count=_retry_count + 1,
                               proxy=proxy, referer=referer)

    if result["ok"]:
        _consecutive_force_refresh_fails = 0
    return result
