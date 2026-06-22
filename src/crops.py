#!/usr/bin/env python3
"""
crops.py — Crop database + smart seed selection.

Note: data/crops.json is bundle-scrape noise (key=>value pairs with React internals
leaked in). The canonical 19-entry crop catalog lives in `game.CROPS`. This module
provides higher-level selector strategies on top of it.
"""

from .game import CROPS


def list_crops(max_level=None):
    if max_level is None:
        return list(CROPS.values())
    return [c for c in CROPS.values() if c["unlock"] <= max_level]


def get_crop(crop_id):
    return CROPS.get(crop_id)


def get_best_crop(level=1, gold=0, strategy="roi"):
    eligible = [c for c in list_crops(level) if c["cost"] <= gold]
    if not eligible:
        at_level = list_crops(level)
        return min(at_level, key=lambda c: c["cost"]) if at_level else None

    if strategy == "absolute":
        return max(eligible, key=lambda c: c["rewardGold"] / max(c["growM"], 0.01))
    if strategy == "xp":
        return max(eligible, key=lambda c: c["rewardXp"] / max(c["growM"], 0.01))
    if strategy == "safe":
        return max(eligible, key=lambda c: 1 / max(c["cost"], 1))
    # roi: best gold-per-gold-invested
    return max(eligible, key=lambda c: c["rewardGold"] / max(c["cost"], 1))


def get_top_crops(level=1, gold=0, n=5, strategy="roi"):
    eligible = [c for c in list_crops(level) if c["cost"] <= gold]
    if not eligible:
        return []
    if strategy == "absolute":
        key = lambda c: c["rewardGold"] / max(c["growM"], 0.01)
    elif strategy == "xp":
        key = lambda c: c["rewardXp"] / max(c["growM"], 0.01)
    else:
        key = lambda c: c["rewardGold"] / max(c["cost"], 1)
    return sorted(eligible, key=key, reverse=True)[:n]


def describe_crop(crop):
    if not crop:
        return "none"
    return f'{crop["name"]}(lvl{crop["unlock"]}, {crop["cost"]}g/{crop["growM"]}min→{crop["rewardGold"]}g+{crop["rewardXp"]}xp)'


def explain_crop_choice(level, gold, crop, strategy="roi"):
    if not crop:
        return f"[CROPS] no crop affordable (level={level}, gold={gold})"
    reason = {
        "roi": f"best ROI {crop['rewardGold']/max(crop['cost'],1):.2f}g/g",
        "absolute": f"best {crop['rewardGold']/max(crop['growM'],0.01):.0f}g/h absolute",
        "xp": f"best {crop['rewardXp']/max(crop['growM'],0.01):.1f}xp/h",
    }.get(strategy, "default")
    return (f"[CROPS] {crop['name']} ({crop['id']}) lvl={crop['unlock']} "
            f"cost={crop['cost']}g → {crop['rewardGold']}g+{crop['rewardXp']}xp "
            f"in {crop['growM']}min — {reason}")
