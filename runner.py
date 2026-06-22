#!/usr/bin/env python3
"""
runner.py — Multi-wallet orchestrator for FarmTown Python bot v2.0.

Spawns one bot.py subprocess per wallet with isolated env (proxy, key, name, state dir).
Run from /root/farmtown-bot/.

Usage:
  python3 runner.py                      # run all wallets in wallets.json
  python3 runner.py --check              # sanity-check all (no live socket)
  python3 runner.py --once               # each bot runs 1 cycle then exits
  python3 runner.py --dry-run            # each bot does plan-only
  python3 runner.py --labels kusuma-existing,new-01  # subset
  python3 runner.py --list               # print config, no spawn

Layout:
  wallets.json   — [{address, key, name, label, is_new}, ...] (full keys, do NOT share)
  proxies.txt    — 1 proxy URL per line (http://user:pass@host:port)
  state/<label>/ — per-bot auth tokens, WST cache, bot.log

Multi-process isolation rationale:
  - Each subprocess gets its own .auth-tokens.json + .wst-token.json (via FARMTOWN_CWD)
  - Each subprocess has its own RESIDENTIAL_PROXY_URL (no cross-account IP correlation)
  - Each subprocess has its own DISPLAY_NAME (5 unique names + Kusuma = 6 accounts)
  - REFER_FARM is set for new-account signup referral attribution
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent
WALLETS_FILE = ROOT / "wallets.json"
PROXIES_FILE = ROOT / "proxies.txt"
STATE_DIR = ROOT / "state"
REFER_FARM_DEFAULT = "farm-7c38a31208b6"
REFERRAL_URL = f"https://farmtown-three.vercel.app/?farm={REFER_FARM_DEFAULT}"


def _load_proxies():
    if not PROXIES_FILE.exists():
        return []
    proxies = []
    for raw in PROXIES_FILE.read_text().splitlines():
        line = raw.strip()
        # Skip blank lines and comments (# or //)
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        proxies.append(line)
    return proxies


def _load_wallets():
    if not WALLETS_FILE.exists():
        return []
    return json.loads(WALLETS_FILE.read_text())


def _list_wallets(wallets, proxies):
    print(f"=== Wallets: {len(wallets)}  |  Proxies available: {len(proxies)}  |  Refer: {REFER_FARM_DEFAULT} ===")
    print(f"{'idx':<4} {'label':<20} {'name':<14} {'address (short)':<22} {'proxy port':<10} {'mode':<8}")
    print("─" * 80)
    for i, w in enumerate(wallets):
        proxy = proxies[i] if i < len(proxies) else "(none — pool exhausted)"
        port = proxy.split(":")[-1] if proxy and proxy != "(none — pool exhausted)" else "—"
        addr_short = f"{w['address'][:8]}…{w['address'][-4:]}"
        mode = "EXISTING" if not w.get("is_new") else "NEW"
        print(f"{i:<4} {w['label']:<20} {w['name']:<14} {addr_short:<22} {port:<10} {mode:<8}")


def _seed_existing_tokens(state_dir, wallet):
    """For EXISTING wallets: copy root .auth-tokens.json + .wst-token.json into
    per-bot state dir so the bot can reuse cached tokens instead of fresh signup
    (which would hit Turnstile captcha and consume AntiCaptcha quota).

    Only seeds if state dir has no tokens yet (don't clobber a working state).
    """
    if wallet.get("is_new", True):
        return False
    targets = [".auth-tokens.json", ".wst-token.json", ".supabase-session.json"]
    copied = []
    for name in targets:
        src = ROOT / name
        dst = state_dir / name
        if dst.exists():
            continue
        if not src.exists():
            continue
        try:
            dst.write_text(src.read_text())
            copied.append(name)
        except Exception as e:
            print(f"[runner] WARN: seed {name} failed: {e}")
    if copied:
        print(f"[runner] [{wallet['label']}] seeded existing tokens: {copied}")
    return bool(copied)


def _spawn_one(idx, wallet, proxy, args, log_handle=None):
    """Spawn one bot.py subprocess with isolated env. Returns Popen."""
    state_dir = STATE_DIR / wallet["label"]
    state_dir.mkdir(parents=True, exist_ok=True)
    _seed_existing_tokens(state_dir, wallet)

    log_path = state_dir / "bot.log"
    log_fp = open(log_path, "a", buffering=1)  # line-buffered
    log_fp.write(f"\n{'='*70}\n[runner] START idx={idx} pid={os.getpid()} t={time.strftime('%Y-%m-%d %H:%M:%S')}\n{'='*70}\n")
    log_fp.flush()

    # Subprocess env: inherit parent (so .env-loaded vars persist) + per-bot overrides
    env = {
        **os.environ,
        "WALLET_PRIVATE_KEY": wallet["key"],
        "RESIDENTIAL_PROXY_URL": proxy,
        "DISPLAY_NAME": wallet["name"],
        "FARMTOWN_CWD": str(state_dir),
        "REFER_FARM": REFER_FARM_DEFAULT,
    }

    cmd = [sys.executable, str(ROOT / "bot.py")]
    if args.check:
        cmd.append("--check")
    elif args.once:
        cmd.append("--once")
    elif args.dry_run:
        cmd.append("--dry-run")
    if args.no_socket:
        cmd.append("--no-socket")

    label = wallet["label"]
    proxy_port = proxy.split(":")[-1] if proxy and ":" in proxy else "no-proxy"
    print(f"[runner] [{idx}] spawn {label} → port {proxy_port} log={log_path.name}")
    p = subprocess.Popen(
        cmd,
        env=env,
        cwd=str(ROOT),
        stdout=log_fp,
        stderr=subprocess.STDOUT,
        preexec_fn=os.setsid,  # own process group → can kill children cleanly
    )
    return p, log_fp


def main():
    ap = argparse.ArgumentParser(description="Multi-wallet FarmTown bot runner")
    ap.add_argument("--check", action="store_true", help="sanity-check each bot (no live socket)")
    ap.add_argument("--once", action="store_true", help="each bot runs 1 cycle then exits")
    ap.add_argument("--dry-run", action="store_true", help="each bot does plan-only")
    ap.add_argument("--no-socket", action="store_true", help="REST-only (skip realtime socket)")
    ap.add_argument("--list", action="store_true", help="print config and exit")
    ap.add_argument("--labels", type=str, default="", help="comma-separated labels to run (default: all)")
    args = ap.parse_args()

    all_wallets = _load_wallets()
    proxies = _load_proxies()
    if not all_wallets:
        print(f"[runner] ✗ no wallets — populate {WALLETS_FILE}", file=sys.stderr)
        return 1
    # Proxies are OPTIONAL — if you have 0 proxies OR fewer proxies than wallets,
    # remaining wallets run WITHOUT proxy (share the VPS exit IP). Just warn.
    if not proxies:
        print(f"[runner] WARN: no proxies found — all wallets will share VPS exit IP", file=sys.stderr)

    if args.labels:
        wanted = {l.strip() for l in args.labels.split(",") if l.strip()}
        # Keep ORIGINAL index so proxy assignment matches wallets.json ordering
        wallets_with_idx = [(i, w) for i, w in enumerate(all_wallets) if w["label"] in wanted]
        if not wallets_with_idx:
            print(f"[runner] ✗ no wallets match --labels={args.labels}", file=sys.stderr)
            return 1
    else:
        wallets_with_idx = list(enumerate(all_wallets))

    # Display: use the (possibly filtered) list but show assigned proxy port
    display_wallets = [w for _, w in wallets_with_idx]
    _list_wallets(display_wallets, proxies)

    if args.list:
        return 0

    STATE_DIR.mkdir(parents=True, exist_ok=True)

    procs = []
    log_fps = []
    for i, w in wallets_with_idx:
        proxy = proxies[i] if i < len(proxies) else ""
        p, lfp = _spawn_one(i, w, proxy, args)
        procs.append((i, w, p))
        log_fps.append(lfp)
        # Stagger spawns by 8s so signup flows don't hit Supabase rate-limit
        if len(wallets_with_idx) > 1 and not args.check:
            time.sleep(8)

    if not procs:
        print("[runner] ✗ no bots spawned", file=sys.stderr)
        return 1

    print(f"\n[runner] {len(procs)} bot(s) running. Press Ctrl+C to stop all.\n")

    # Graceful shutdown on SIGINT/SIGTERM
    stop_flag = [False]
    def _stop(*_):
        stop_flag[0] = True
        print("\n[runner] shutting down…")
        for _, _, p in procs:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    # Wait for all to exit
    rc_total = 0
    while procs and not stop_flag[0]:
        for entry in list(procs):
            i, w, p = entry
            ret = p.poll()
            if ret is not None:
                rc_total |= ret
                procs.remove(entry)
                print(f"[runner] [{i}] {w['label']} exited rc={ret}")
        time.sleep(2)

    for lfp in log_fps:
        try:
            lfp.close()
        except Exception:
            pass

    return rc_total


if __name__ == "__main__":
    sys.exit(main())
