#!/usr/bin/env python3
"""
humanize.py — Human-like timing utilities + burst/AFK pacing.

Layer 1: humanDelay, shortJitter, chance, pickRandom.
Layer 2: burst/AFK pattern, time-of-day pacing, fatigue, micro-think pauses.
"""

import asyncio
import random
import time

JITTER_LOW = 0.6
JITTER_HIGH = 1.4

_session_start_at = None


def _get_session_start():
    global _session_start_at
    if _session_start_at is None:
        _session_start_at = time.time() * 1000
    return _session_start_at


async def human_delay(base_ms=1000):
    """Wait random [base*0.6, base*1.4] ms."""
    mn = base_ms * JITTER_LOW
    mx = base_ms * JITTER_HIGH
    actual = int(mn + random.random() * (mx - mn))
    await asyncio.sleep(actual / 1000)
    return actual


async def exact_delay(ms):
    """Wait exactly ms (no jitter)."""
    await asyncio.sleep(ms / 1000)


async def short_jitter(base_ms=500, spread_ms=400):
    actual = int(base_ms + (random.random() - 0.5) * spread_ms)
    await asyncio.sleep(max(0.05, actual / 1000))
    return actual


def chance(probability):
    return random.random() < probability


def pick_random(arr, weights=None):
    if not arr:
        return None
    if not weights:
        return arr[random.randrange(len(arr))]
    total = sum(weights)
    r = random.random() * total
    for v, w in zip(arr, weights):
        r -= w
        if r <= 0:
            return v
    return arr[-1]


def time_of_day_weight(now=None):
    """Indonesian player activity profile (multiplicative weight on intervals)."""
    h = (now or time.localtime()).tm_hour
    if 0 <= h < 6:   return 0.4 + random.random() * 0.2
    if 6 <= h < 9:   return 0.6 + random.random() * 0.2
    if 9 <= h < 12:  return 0.5 + random.random() * 0.2
    if 12 <= h < 14: return 0.9 + random.random() * 0.2
    if 14 <= h < 18: return 0.6 + random.random() * 0.2
    if 18 <= h < 23: return 1.0 + random.random() * 0.2
    return 0.7 + random.random() * 0.2


def fatigue_multiplier(now=None):
    """Slow down as session progresses."""
    uptime_min = (time.time() * 1000 - _get_session_start()) / 60000
    if uptime_min < 30:  return 1.0 + random.random() * 0.2
    if uptime_min < 90:  return 0.9 + random.random() * 0.2
    if uptime_min < 180: return 0.8 + random.random() * 0.2
    return 0.7 + random.random() * 0.2


def get_pacing_state(prev_state=None, cycles_in_state=0):
    """Re-roll pacing every 3-8 cycles."""
    if prev_state and cycles_in_state < random.randint(3, 8):
        return prev_state
    r = random.random()
    if r < 0.25:
        return "burst"
    if r < 0.80:
        return "normal"
    return "afk"


def paced_cycle_interval(state="normal", base_ms=30000):
    """Cycle interval based on pacing state + time-of-day + fatigue."""
    if state == "burst":
        mult = 0.5 + random.random() * 0.3
    elif state == "afk":
        mult = 2.0 + random.random() * 4.0
    else:
        mult = 1.0 + random.random() * 0.4
    mult *= time_of_day_weight()
    mult *= 1 / fatigue_multiplier()
    return int(base_ms * mult)


def micro_think_pause():
    return random.randint(2000, 8000)


async def think_pause():
    ms = micro_think_pause()
    await asyncio.sleep(ms / 1000)
    return ms


def long_afk_break():
    r = random.random()
    if r < 0.5:
        return 3 * 60 * 1000 + random.random() * 4 * 60 * 1000
    if r < 0.85:
        return 7 * 60 * 1000 + random.random() * 5 * 60 * 1000
    return 12 * 60 * 1000 + random.random() * 3 * 60 * 1000


def mouse_wander(x, y, max_radius=5):
    u1 = max(random.random(), 0.001)
    u2 = random.random()
    r = (-2 * (0 if u1 == 0 else __import__("math").log(u1))) ** 0.5 * __import__("math").cos(2 * __import__("math").pi * u2)
    radius = min(max_radius, abs(r) * 2)
    angle = random.random() * 2 * __import__("math").pi
    return {
        "x": round(x + __import__("math").cos(angle) * radius),
        "y": round(y + __import__("math").sin(angle) * radius),
    }


def pick_action_order():
    actions = ["harvest", "clearDead", "plant", "buySeed", "claimJob"]
    if chance(0.3):
        actions.append("buyPlot")
    if chance(0.6):
        random.shuffle(actions)
    return actions


def get_humanize_status():
    uptime_min = (time.time() * 1000 - _get_session_start()) / 60000
    return {
        "uptimeMin": int(uptime_min),
        "todWeight": f"{time_of_day_weight():.2f}",
        "fatigue": f"{fatigue_multiplier():.2f}",
        "hour": time.localtime().tm_hour,
    }
