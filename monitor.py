#!/usr/bin/env python3
"""
monitor.py — live view of multi-wallet bot logs + stats table.

Companion to runner.py. While `python3 runner.py --no-socket` spawns N bots
in another terminal/screen, `python3 monitor.py` lets you watch all of them
in one place.

Usage:
  python3 monitor.py            # live tail + stats table every 5s (default)
  python3 monitor.py --tail      # live tail only (no stats)
  python3 monitor.py --stats     # stats table only (refreshes every 5s, clear screen)
  python3 monitor.py --once      # print stats once and exit

Reads state/<label>/bot.log for each wallet (label = dirname).
Reads state/<label>/state.json for stats (label, gold, level, tiles, etc.).

No external deps. ANSI colors (auto-disabled if stdout is piped).

Examples:
  # Terminal 1: spawn wallets
  python3 runner.py --no-socket

  # Terminal 2: watch all wallets
  python3 monitor.py

  # Watch only stats table (no log noise)
  python3 monitor.py --stats
"""

import json
import os
import select
import sys
import time
from pathlib import Path

STATE_DIR = Path(__file__).resolve().parent / "state"
STATS_REFRESH_S = 5

# ANSI colors (6 wallets visible distinct; auto-disabled below)
_COLORS = [
    "\033[91m",  # red
    "\033[92m",  # green
    "\033[93m",  # yellow
    "\033[94m",  # blue
    "\033[95m",  # magenta
    "\033[96m",  # cyan
]
_RESET = "\033[0m"
_DIM = "\033[2m"
_BOLD = "\033[1m"


def _color_for(label: str, color_map: dict) -> str:
    if color_map is None:
        return ""
    return color_map.get(label, "\033[97m")  # default white


def _build_color_map(wallets: list) -> dict:
    """Stable color per label (hash → color index). Same label always gets same color."""
    out = {}
    for i, w in enumerate(wallets):
        out[w.name] = _COLORS[i % len(_COLORS)]
    return out


def _is_tty() -> bool:
    return sys.stdout.isatty()


def _read_state(label: str) -> dict | None:
    f = STATE_DIR / label / "state.json"
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text())
    except Exception:
        return None


def _stats_row(label: str, color: str, state: dict | None) -> str:
    if state is None:
        return f"{color}[{label}]{_RESET} (no state.json yet)"
    gold = state.get("gold", "?")
    lvl = state.get("level", "?")
    tiles = len(state.get("tiles", []) or [])
    last = state.get("last_cycle_at", state.get("last_action_at", ""))
    if last and isinstance(last, (int, float)):
        last = time.strftime("%H:%M:%S", time.localtime(last / 1000))
    elif not last:
        last = "—"
    return f"{color}[{label}]{_RESET} gold={gold} lvl={lvl} tiles={tiles} last={last}"


def print_stats(color_map) -> None:
    wallets = sorted([p for p in STATE_DIR.iterdir() if p.is_dir()])
    if not wallets:
        print(f"{_DIM}(no wallets found in {STATE_DIR}){_RESET}")
        return
    ts = time.strftime("%H:%M:%S")
    print(f"{_BOLD}─── stats @ {ts} ───{_RESET}")
    for w in wallets:
        st = _read_state(w.name)
        print(_stats_row(w.name, _color_for(w.name, color_map), st))
    print()


def tail_all(color_map) -> None:
    """Tail every state/*/bot.log with [label] prefix + periodic stats."""
    wallets = sorted([p for p in STATE_DIR.iterdir() if p.is_dir()])
    log_files = {open(w / "bot.log", "r"): w for w in wallets if (w / "bot.log").exists()}

    if not log_files:
        print(f"{_DIM}(no logs yet in {STATE_DIR}/*/bot.log — start runner.py first){_RESET}", file=sys.stderr)
        return

    print(f"{_BOLD}Tailing {len(log_files)} wallet log(s): {', '.join(w.name for w in log_files.values())}{_RESET}", file=sys.stderr)
    print(f"{_DIM}(Ctrl+C to stop){_RESET}\n", file=sys.stderr)

    last_stats = 0.0
    try:
        while True:
            now = time.time()
            if now - last_stats >= STATS_REFRESH_S:
                sys.stderr.write("\n")
                print_stats(color_map)
                sys.stderr.write("\n")
                last_stats = now
            readable, _, _ = select.select(list(log_files.keys()), [], [], 1.0)
            for f in readable:
                line = f.readline()
                if not line:
                    continue
                label = log_files[f].name
                color = _color_for(label, color_map)
                ts = time.strftime("%H:%M:%S")
                print(f"{_DIM}{ts}{_RESET} {color}[{label}]{_RESET} {line.rstrip()}")
                sys.stdout.flush()
    except KeyboardInterrupt:
        print(f"\n{_DIM}stopped.{_RESET}")
    finally:
        for f in log_files:
            try:
                f.close()
            except Exception:
                pass


def main() -> int:
    mode = "tail+stats"
    if "--stats" in sys.argv:
        mode = "stats"
    elif "--tail" in sys.argv:
        mode = "tail"
    elif "--once" in sys.argv:
        mode = "once"

    if not STATE_DIR.exists():
        print(f"error: state dir not found at {STATE_DIR}", file=sys.stderr)
        print(f"  hint: run runner.py first, or check --cwd", file=sys.stderr)
        return 1

    # Auto-disable color if piped (so log files don't get ANSI noise)
    use_color = _is_tty()
    color_map = _build_color_map([p for p in STATE_DIR.iterdir() if p.is_dir()]) if use_color else None

    if mode == "once":
        print_stats(color_map)
        return 0

    if mode == "stats":
        try:
            while True:
                if _is_tty():
                    sys.stdout.write("\033[2J\033[H")  # clear screen + cursor home
                    sys.stdout.flush()
                print_stats(color_map)
                time.sleep(STATS_REFRESH_S)
        except KeyboardInterrupt:
            return 0

    # mode == "tail" or default (tail+stats)
    tail_all(color_map)
    return 0


if __name__ == "__main__":
    sys.exit(main())