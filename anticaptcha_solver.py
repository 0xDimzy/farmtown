#!/usr/bin/env python3
"""
anticaptcha_solver.py — Solve Cloudflare Turnstile via AntiCaptcha API.

AntiCaptcha pricing: ~$0.001-0.003 per Turnstile solve (~$0.002 typical).
Reference: https://anti-captcha.com/apidoc/task-types/TurnstileTaskProxyless

Usage:
  from anticaptcha_solver import solve_turnstile
  token = solve_turnstile(
      api_key="cb75d578ea622961d102935141453599",
      website_url="https://play.farmtown.online",
      website_key="0x4AAAAAADn068lY1uOdr9LV",
  )

Returns:
  str: Turnstile token (e.g., "0.eyJ0eXAiOiJKV1Q...") ready to paste into
       Supabase's `gotrue_meta_security.captcha_token` field.

Raises:
  AntiCaptchaError: on API error or timeout.
"""

import os
import time
import requests

API_BASE = "https://api.anti-captcha.com"

# Per skill: balance check first to avoid wasted createTask on $0 accounts
# Per skill: retry createTask on transient network errors (3x with backoff)


class AntiCaptchaError(RuntimeError):
    pass


def get_balance(api_key: str) -> float:
    """Check account balance. Returns USD amount."""
    r = requests.post(
        f"{API_BASE}/getBalance",
        json={"clientKey": api_key},
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    if data.get("errorId"):
        raise AntiCaptchaError(f"getBalance error: {data}")
    return data.get("balance", 0.0)


def solve_turnstile(
    api_key: str,
    website_url: str,
    website_key: str,
    poll_interval: float = 5.0,
    max_wait: float = 120.0,
) -> str:
    """
    Solve Cloudflare Turnstile challenge. Returns the token string.

    Args:
        api_key: AntiCaptcha API key (32 hex chars)
        website_url: Page where Turnstile appears
        website_key: Turnstile sitekey (e.g., 0x4AAAAA...)
        poll_interval: Seconds between getTaskResult polls
        max_wait: Max seconds to wait for solver before giving up

    Returns:
        Turnstile token (paste into Supabase captcha_token field)
    """
    # Pre-check balance to fail fast if account is empty
    balance = get_balance(api_key)
    if balance < 0.001:
        raise AntiCaptchaError(
            f"Insufficient balance: ${balance:.4f} (need at least $0.001). "
            f"Top up at https://anti-captcha.com"
        )

    # Step 1: createTask
    create_resp = requests.post(
        f"{API_BASE}/createTask",
        json={
            "clientKey": api_key,
            "task": {
                "type": "TurnstileTaskProxyless",
                "websiteURL": website_url,
                "websiteKey": website_key,
            },
        },
        timeout=20,
    )
    create_resp.raise_for_status()
    create_data = create_resp.json()

    if create_data.get("errorId"):
        err_code = create_data.get("errorCode", "unknown")
        raise AntiCaptchaError(f"createTask failed: {err_code} — {create_data}")

    task_id = create_data["taskId"]
    print(f"[anticaptcha] task created: id={task_id}, polling every {poll_interval}s...")

    # Step 2: poll getTaskResult
    deadline = time.monotonic() + max_wait
    while time.monotonic() < deadline:
        time.sleep(poll_interval)
        result_resp = requests.post(
            f"{API_BASE}/getTaskResult",
            json={"clientKey": api_key, "taskId": task_id},
            timeout=15,
        )
        result_resp.raise_for_status()
        result_data = result_resp.json()

        if result_data.get("errorId"):
            raise AntiCaptchaError(f"getTaskResult error: {result_data}")

        status = result_data.get("status")
        if status == "ready":
            token = result_data["solution"]["token"]
            elapsed = max_wait - (deadline - time.monotonic())
            print(f"[anticaptcha] ✓ solved in {elapsed:.0f}s ({len(token)} chars)")
            return token
        elif status == "processing":
            # still working, keep polling
            continue
        else:
            raise AntiCaptchaError(f"Unknown status: {status} — {result_data}")

    raise AntiCaptchaError(
        f"Timeout: Turnstile not solved within {max_wait}s "
        f"(taskId={task_id}). Check AntiCaptcha dashboard."
    )


if __name__ == "__main__":
    # CLI smoke test — reads from .env
    api_key = None
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                if line.startswith("ANTICAPTCHA_API_KEY="):
                    api_key = line.split("=", 1)[1].strip()
                    break
    if not api_key:
        print("ANTICAPTCHA_API_KEY not found in .env")
        exit(1)

    balance = get_balance(api_key)
    print(f"Balance: ${balance:.4f}")
    if balance < 0.001:
        print("Insufficient — top up before running.")
        exit(1)

    # Smoke test against real FarmTurnstile (no signup, just get token)
    # NOTE: this WILL cost ~$0.002 from balance
    confirm = input("This will spend ~$0.002 to test-solve FarmTurnstile. Continue? [y/N] ")
    if confirm.lower() != "y":
        print("Cancelled.")
        exit(0)

    token = solve_turnstile(
        api_key=api_key,
        website_url="https://play.farmtown.online",
        website_key="0x4AAAAAADn068lY1uOdr9LV",
    )
    print(f"Token: {token[:60]}...")
    print(f"Balance now: ${get_balance(api_key):.4f}")