#!/usr/bin/env python3
"""
twocaptcha_solver.py — Solve Cloudflare Turnstile via 2Captcha API.

2Captcha pricing: ~$0.0015-0.003 per Turnstile solve (~$0.002 typical).
Reference: https://2captcha.com/api-docs/get-task-result

Usage:
  from twocaptcha_solver import solve_turnstile
  token = solve_turnstile(
      api_key="<your-2captcha-key>",
      website_url="https://play.farmtown.online",
      website_key="0x4AAAAAADn068lY1uOdr9LV",
  )

Returns:
  str: Turnstile token ready to paste into Supabase's
       gotrue_meta_security.captcha_token field.

Raises:
  TwoCaptchaError: on API error or timeout.
"""

import time
import requests

API_BASE = "https://api.2captcha.com"


class TwoCaptchaError(RuntimeError):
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
        raise TwoCaptchaError(f"getBalance error: {data}")
    return float(data.get("balance", 0.0))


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
        api_key: 2Captcha API key (32 hex chars)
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
        raise TwoCaptchaError(
            f"Insufficient balance: ${balance:.4f} (need at least $0.001). "
            f"Top up at https://2captcha.com"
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
        raise TwoCaptchaError(f"createTask failed: {err_code} — {create_data}")

    task_id = create_data["taskId"]
    print(f"[2captcha] task created: id={task_id}, polling every {poll_interval}s...")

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
            raise TwoCaptchaError(f"getTaskResult error: {result_data}")

        status = result_data.get("status")
        if status == "ready":
            token = result_data["solution"]["token"]
            elapsed = max_wait - (deadline - time.monotonic())
            print(f"[2captcha] ✓ solved in {elapsed:.0f}s ({len(token)} chars)")
            return token
        elif status == "processing":
            # still working, keep polling
            continue
        else:
            raise TwoCaptchaError(f"Unknown status: {status} — {result_data}")

    raise TwoCaptchaError(
        f"Timeout: Turnstile not solved within {max_wait}s "
        f"(taskId={task_id}). Check 2Captcha dashboard."
    )


if __name__ == "__main__":
    import os
    import sys

    api_key = os.environ.get("TWOCAPTCHA_API_KEY", "").strip()
    if not api_key:
        # Try .env
        env_path = os.path.join(os.path.dirname(__file__), ".env")
        if os.path.exists(env_path):
            with open(env_path) as f:
                for line in f:
                    if line.startswith("TWOCAPTCHA_API_KEY="):
                        api_key = line.split("=", 1)[1].strip()
                        break
    if not api_key:
        print("TWOCAPTCHA_API_KEY not found in env or .env")
        sys.exit(1)

    balance = get_balance(api_key)
    print(f"Balance: ${balance:.4f}")
    if balance < 0.001:
        print("Insufficient — top up before running.")
        sys.exit(1)

    confirm = input("This will spend ~$0.002 to test-solve FarmTurnstile. Continue? [y/N] ")
    if confirm.lower() != "y":
        print("Cancelled.")
        sys.exit(0)

    token = solve_turnstile(
        api_key=api_key,
        website_url=os.environ.get("FARMTOWN_BASE_URL", "https://farmtown-three.vercel.app"),
        website_key=os.environ.get("TURNSTILE_SITEKEY", "0x4AAAAAADn068lY1uOdr9LV"),
    )
    print(f"Token: {token[:50]}...")
