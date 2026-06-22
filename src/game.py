#!/usr/bin/env python3
"""
game.py — Game state + tile management + crop catalog (FarmTown).

Tile ownership: 'locked' | 'unlocked' | 'owned'
Ground state:   'grass' | 'cleared' | 'tilled' | 'planted' | 'ready' | 'dead'

Action names match the FarmTown socket/HTTP actions:
  - crop:hoe/request, crop:plant/request, crop:harvest/request
  - crop:clear/request, crop:clearDead/request
  - plot:buy/request
  - store:buySeed/request
  - order:complete/request
  - farmJob:claim/request
  - starter:complete/request
"""

import secrets


ACTION_TYPES = {
    "HOE": "hoe",
    "PLANT": "plant",
    "HARVEST": "harvest",
    "CLEAR": "clear",
    "CLEAR_DEAD": "clearDead",
    "BUY_SEED": "buySeed",
    "BUY_PLOT": "buyPlot",
    "COMPLETE_ORDER": "completeOrder",
    "CLAIM_FARM_JOB": "claimFarmJob",
    "COMPLETE_STARTER": "completeStarterTask",
}

# Crop catalog (canonical — extracted + verified from live server)
CROPS = {
    "potato":     {"id": "potato",     "name": "Potato",     "cost": 5,      "growM": 0.75,  "rewardGold": 18,    "rewardXp": 5,    "unlock": 1,  "seedId": "potato_seed"},
    "carrot":     {"id": "carrot",     "name": "Carrot",     "cost": 20,     "growM": 2,     "rewardGold": 45,    "rewardXp": 12,   "unlock": 1,  "seedId": "carrot_seed"},
    "corn":       {"id": "corn",       "name": "Corn",       "cost": 45,     "growM": 5,     "rewardGold": 90,    "rewardXp": 25,   "unlock": 1,  "seedId": "corn_seed"},
    "tomato":     {"id": "tomato",     "name": "Tomato",     "cost": 90,     "growM": 8,     "rewardGold": 180,   "rewardXp": 50,   "unlock": 5,  "seedId": "tomato_seed"},
    "onion":      {"id": "onion",      "name": "Onion",      "cost": 140,    "growM": 12,    "rewardGold": 350,   "rewardXp": 90,   "unlock": 5,  "seedId": "onion_seed"},
    "wheat":      {"id": "wheat",      "name": "Wheat",      "cost": 220,    "growM": 18,    "rewardGold": 700,   "rewardXp": 150,  "unlock": 5,  "seedId": "wheat_seed"},
    "pumpkin":    {"id": "pumpkin",    "name": "Pumpkin",    "cost": 400,    "growM": 30,    "rewardGold": 1200,  "rewardXp": 240,  "unlock": 10, "seedId": "pumpkin_seed"},
    "melon":      {"id": "melon",      "name": "Melon",      "cost": 650,    "growM": 45,    "rewardGold": 1900,  "rewardXp": 350,  "unlock": 10, "seedId": "melon_seed"},
    "cucumber":   {"id": "cucumber",   "name": "Cucumber",   "cost": 850,    "growM": 60,    "rewardGold": 2500,  "rewardXp": 460,  "unlock": 10, "seedId": "cucumber_seed"},
    "pepper":     {"id": "pepper",     "name": "Pepper",     "cost": 1300,   "growM": 90,    "rewardGold": 3800,  "rewardXp": 680,  "unlock": 15, "seedId": "pepper_seed"},
    "strawberry": {"id": "strawberry", "name": "Strawberry", "cost": 1900,   "growM": 120,   "rewardGold": 5600,  "rewardXp": 950,  "unlock": 15, "seedId": "strawberry_seed"},
    "blueberry":  {"id": "blueberry",  "name": "Blueberry",  "cost": 2600,   "growM": 180,   "rewardGold": 7600,  "rewardXp": 1300, "unlock": 15, "seedId": "blueberry_seed"},
    "grape":      {"id": "grape",      "name": "Grape",      "cost": 4000,   "growM": 240,   "rewardGold": 11800, "rewardXp": 1950, "unlock": 20, "seedId": "grape_seed"},
    "eggplant":   {"id": "eggplant",   "name": "Eggplant",   "cost": 5500,   "growM": 300,   "rewardGold": 16200, "rewardXp": 2600, "unlock": 20, "seedId": "eggplant_seed"},
    "watermelon": {"id": "watermelon", "name": "Watermelon", "cost": 7500,   "growM": 360,   "rewardGold": 22000, "rewardXp": 3500, "unlock": 20, "seedId": "watermelon_seed"},
    "dragonfruit":{"id": "dragonfruit","name": "Dragonfruit","cost": 12000,  "growM": 480,   "rewardGold": 35000, "rewardXp": 5500, "unlock": 25, "seedId": "dragonfruit_seed"},
    "pineapple":  {"id": "pineapple",  "name": "Pineapple",  "cost": 18000,  "growM": 600,   "rewardGold": 53000, "rewardXp": 8000, "unlock": 25, "seedId": "pineapple_seed"},
    "crystal_berry":{"id":"crystal_berry","name":"Crystal Berry","cost":25000,"growM": 720,"rewardGold": 73000,"rewardXp":11000,"unlock": 25, "seedId": "crystal_berry_seed"},
    "starfruit":  {"id": "starfruit",  "name": "Starfruit",  "cost": 50000,  "growM": 1080,  "rewardGold": 146000,"rewardXp":22000, "unlock": 30, "seedId": "starfruit_seed"},
}

TILE_OWNER = {"LOCKED": "locked", "UNLOCKED": "unlocked", "OWNED": "owned"}
TILE_GROUND = {"GRASS": "grass", "CLEARED": "cleared", "TILLED": "tilled",
               "PLANTED": "planted", "READY": "ready"}

# Starter task IDs (bundle scrape + live server verification, 2026-06-19)
STARTER_TASK_IDS = [
    "select_seed",
    "buy_seed",
    "hoe_tile",
    "plant_crop",
    "harvest_crop",
    "buy_plot",
    "clear_plot",
    "buy_chest",
    "complete_order",
]


def new_action_id():
    return secrets.token_hex(12)


class GameState:
    def __init__(self):
        self.room_id = None
        self.farm_slug = None
        self.tiles = []
        self.gold = 0
        self.stars = 0
        self.xp = 0
        self.level = 1
        self.xp_progress = None
        self.seeds = {}
        self.produce = {}
        self.orders = []
        self.farm_jobs = []
        self.starter_tasks = None
        self.quest_chapters = None
        self.local_player_id = None
        self.last_snapshot_at = 0
        self.farm_value = 0
        self.farm_rank = 0
        self.inventory_capacity = 30
        self.last_snapshot = None
        self.player_id = None
        # BUGFIX (v2.9.5): consecutive empty-snapshot cycles counter — drives
        # progressive recovery (1=snapshot retry, 2=re-auth, 3+=fatal stop).
        # Prevents infinite sleep-30 loop when wallet has no farm / tokens.
        self._empty_streak = 0
        # Idempotency cache — track recently-attempted action IDs to break
        # repeat-loops when server state-sync lags behind (e.g. completeOrder
        # consumed inventory but state.produce didn't decrement, or starter
        # task currentTaskId stays the same after server-side completion).
        # Format: {kind: [id, id, ...]} — max 5 entries per kind (FIFO).
        self._action_history = {}

    def _record_action(self, kind, key, max_recent=5):
        """Mark an action as recently-attempted for idempotency."""
        if not key:
            return
        bucket = self._action_history.setdefault(kind, [])
        if key in bucket:
            bucket.remove(key)  # dedupe, move to end (most recent)
        bucket.append(key)
        if len(bucket) > max_recent:
            del bucket[:-max_recent]

    def _was_recent(self, kind, key):
        """True if action with this key was attempted within the cache window."""
        if not key:
            return False
        return key in (self._action_history.get(kind) or [])

    def mark_starter_complete(self, task_id):
        self._record_action("starter", task_id)

    def mark_order_complete(self, order_id):
        self._record_action("order", order_id)

    # ----- account profile detection -----
    def is_new_account(self):
        """True for fresh/early accounts that need onboarding flow.

        Criteria (any one):
          - level < 5 (only Fast tier crops unlocked)
          - owned plots < 16 (8x8 grid or less)
          - gold < 200 (can't afford any Premium/Whale seeds)
        """
        owned = sum(1 for t in self.tiles
                    if t.get("ownerState") == TILE_OWNER["OWNED"])
        if self.level < 5:
            return True
        if owned < 16:
            return True
        if self.gold < 200:
            return True
        return False

    def owned_plot_count(self):
        return sum(1 for t in self.tiles
                   if t.get("ownerState") == TILE_OWNER["OWNED"])

    def empty_owned_tiles(self):
        """Owned plots that are empty (grass) — ready to plant."""
        return [t for t in self.tiles
                if t.get("ownerState") == TILE_OWNER["OWNED"]
                and t.get("groundState") in (TILE_GROUND["GRASS"],
                                              TILE_GROUND["CLEARED"])]

    # ----- snapshot / state -----
    def apply_snapshot(self, snap, force_farm_sync=False):
        self.last_snapshot = snap
        self.room_id = snap.get("roomId", self.room_id)
        self.local_player_id = snap.get("localPlayerId", self.local_player_id)
        self.player_id = self.local_player_id
        self.tiles = [{
            "x": t["x"], "y": t["y"],
            "ownerState": t.get("ownerState"),
            "groundState": t.get("groundState"),
            "blocker": t.get("blocker", "none"),
            "cropId": t.get("cropId"),
            "plantedAt": _to_ms(t.get("plantedAt")),
            "readyAt": _to_ms(t.get("readyAt")),
            "diesAt": _to_ms(t.get("diesAt")),
            **t,
        } for t in (snap.get("tiles") or [])]
        self._apply_player_farm_state(snap.get("playerFarmState") or {})
        self.last_snapshot_at = _now_ms()

    def apply_from_action_result(self, data):
        if data.get("playerFarmState"):
            self._apply_player_farm_state(data["playerFarmState"])
        # Skip "rewards" — it's the DELTA (e.g. +170 gold) not absolute.
        # _apply_player_farm_state from playerFarmState above already has the
        # post-action absolute value. (Bug: previously we replaced self.gold with
        # the reward delta, which dropped gold from 105364 to 250.)
        if data.get("premiumBalance"):
            self.stars = data["premiumBalance"].get("stars", self.stars)
        if data.get("changedTiles"):
            for t in data["changedTiles"]:
                self._update_tile(t)
        if data.get("tile"):
            self._update_tile(data["tile"])
        if data.get("inventoryDelta"):
            for seed_id, delta in data["inventoryDelta"].items():
                # server may return int delta OR a dict like {quantity, source}
                if isinstance(delta, (int, float)):
                    amount = delta
                elif isinstance(delta, dict):
                    amount = delta.get("quantity", delta.get("delta", 0))
                else:
                    continue
                self.seeds[seed_id] = (self.seeds.get(seed_id, 0) or 0) + amount
        if data.get("orders") is not None:
            self.orders = data["orders"]
        if data.get("jobs") is not None:
            self.farm_jobs = data["jobs"]
        if data.get("resources"):
            # resources is also delta-style — only use as fallback if no playerFarmState
            if not data.get("playerFarmState"):
                if "gold" in data["resources"]:
                    self.gold = data["resources"]["gold"]
                if "stars" in data["resources"]:
                    self.stars = data["resources"]["stars"]
        if data.get("levelUp"):
            # levelUp is a delta event (e.g. {from: 5, to: 6}); only update if
            # the new level is higher than what we know.
            new_level = data["levelUp"].get("to") or data["levelUp"].get("level")
            if new_level and new_level > self.level:
                self.level = new_level

    def _apply_player_farm_state(self, pfs):
        if "gold" in pfs:
            self.gold = pfs["gold"]
        if "xp" in pfs:
            self.xp = pfs["xp"]
        if "level" in pfs:
            self.level = pfs["level"]
        if "premiumBalance" in pfs and "stars" in (pfs["premiumBalance"] or {}):
            self.stars = pfs["premiumBalance"]["stars"]
        if "inventory" in pfs:
            self.seeds = pfs["inventory"]
        if "cropInventory" in pfs:
            self.produce = pfs["cropInventory"]
        if "orders" in pfs:
            self.orders = pfs["orders"]
        if "farmJobs" in pfs:
            self.farm_jobs = pfs["farmJobs"]
        if "starterTasks" in pfs:
            self.starter_tasks = pfs["starterTasks"]
        if "questChapters" in pfs:
            self.quest_chapters = pfs["questChapters"]
        if "farmValue" in pfs:
            self.farm_value = pfs["farmValue"]
        if "farmRank" in pfs:
            self.farm_rank = pfs["farmRank"]
        if "inventoryCapacity" in pfs:
            self.inventory_capacity = pfs["inventoryCapacity"]

    def _update_tile(self, t):
        if not t or "x" not in t or "y" not in t:
            return
        idx = next((i for i, x in enumerate(self.tiles) if x["x"] == t["x"] and x["y"] == t["y"]), -1)
        prev = self.tiles[idx] if idx >= 0 else {}
        new_tile = {
            "x": t["x"], "y": t["y"],
            "ownerState": t.get("ownerState", prev.get("ownerState")),
            "groundState": t.get("groundState", prev.get("groundState")),
            "blocker": t.get("blocker", prev.get("blocker", "none")),
            "cropId": t["cropId"] if "cropId" in t else prev.get("cropId"),
            "plantedAt": _to_ms(t["plantedAt"]) if "plantedAt" in t and t["plantedAt"] else (None if t.get("plantedAt") is None else prev.get("plantedAt")),
            "readyAt": _to_ms(t["readyAt"]) if "readyAt" in t and t["readyAt"] else (None if t.get("readyAt") is None else prev.get("readyAt")),
            "diesAt": _to_ms(t["diesAt"]) if "diesAt" in t and t["diesAt"] else (None if t.get("diesAt") is None else prev.get("diesAt")),
        }
        if idx >= 0:
            self.tiles[idx] = new_tile
        else:
            self.tiles.append(new_tile)

    # ----- tile filters -----
    def _has_blocker(self, tile):
        """True if tile has a blocker that must be cleared before hoe/plant.

        Server returns 409 'Clear blocker first' if you hoe/plant a tile
        whose `blocker` field is anything other than 'none'/null/empty.
        Common blockers: rocks, weeds, dead-crop stubs after harvest.
        """
        b = tile.get("blocker", "none")
        return b not in (None, "", "none")

    def get_empty_tiles(self):
        return [t for t in self.tiles if t.get("ownerState") == TILE_OWNER["OWNED"]
                and t.get("groundState") in (TILE_GROUND["GRASS"], TILE_GROUND["CLEARED"], "dead")
                and not self._has_blocker(t)]

    def get_tilled_tiles(self):
        return [t for t in self.tiles if t.get("ownerState") == TILE_OWNER["OWNED"]
                and t.get("groundState") == TILE_GROUND["TILLED"]
                and not self._has_blocker(t)]

    def tiles_with_blockers(self):
        """Owned tiles that need `crop:clear/request` before hoe/plant can run."""
        return [t for t in self.tiles
                if t.get("ownerState") == TILE_OWNER["OWNED"]
                and self._has_blocker(t)]

    def get_ready_tiles(self):
        now = _now_ms()
        return [t for t in self.tiles if t.get("ownerState") == TILE_OWNER["OWNED"]
                and (t.get("groundState") == TILE_GROUND["READY"]
                     or (t.get("groundState") == TILE_GROUND["PLANTED"]
                         and t.get("readyAt") is not None and t["readyAt"] <= now))]

    def get_dead_tiles(self):
        now = _now_ms()
        return [t for t in self.tiles if t.get("ownerState") == TILE_OWNER["OWNED"]
                and (t.get("groundState") == "dead"
                     or (t.get("groundState") == TILE_GROUND["PLANTED"]
                         and t.get("diesAt") is not None and t["diesAt"] <= now
                         and (t.get("readyAt") is None or t["readyAt"] > now)))]

    def get_buyable_plots(self):
        owned = {(t["x"], t["y"]) for t in self.tiles if t.get("ownerState") == TILE_OWNER["OWNED"]}
        locked = [t for t in self.tiles if t.get("ownerState") == TILE_OWNER["LOCKED"]]
        return [t for t in locked if any(
            (t["x"]-1, t["y"]) in owned or (t["x"]+1, t["y"]) in owned
            or (t["x"], t["y"]-1) in owned or (t["x"], t["y"]+1) in owned
            for _ in [None])]

    # ----- priorities -----
    def get_ordered_crop_priority(self):
        out = []
        for o in self.orders or []:
            completable = all((self.produce.get(cid, 0) or 0) >= n for cid, n in (o.get("requires") or {}).items())
            if completable:
                continue
            rg = (o.get("rewards") or {}).get("gold", 0)
            rx = (o.get("rewards") or {}).get("xp", 0)
            for cid, n in (o.get("requires") or {}).items():
                have = self.produce.get(cid, 0) or 0
                still_need = max(0, n - have)
                if still_need == 0:
                    continue
                out.append({"cropId": cid, "needed": n, "have": have, "stillNeed": still_need,
                            "rewardGold": rg, "rewardXp": rx, "source": "order", "title": o.get("title")})
        out.sort(key=lambda x: -(x["rewardGold"] + x["rewardXp"] * 5))
        return out

    def get_job_crop_priority(self):
        out = []
        for j in self.farm_jobs or []:
            cur = j.get("current", 0) or 0
            tgt = j.get("target", 0) or 0
            if cur >= tgt:
                continue
            crop_id = j.get("cropId") or j.get("crop") or j.get("targetCropId") or self._parse_crop_from_title(j.get("title"))
            if not crop_id:
                continue
            rg = (j.get("rewards") or {}).get("gold", 0)
            rx = (j.get("rewards") or {}).get("xp", 0)
            out.append({"cropId": crop_id, "current": cur, "target": tgt, "remaining": max(0, tgt - cur),
                        "rewardGold": rg, "rewardXp": rx, "source": "job", "title": j.get("title")})
        out.sort(key=lambda x: -(x["rewardGold"] + x["rewardXp"] * 5))
        return out

    @staticmethod
    def _parse_crop_from_title(title):
        if not title or not isinstance(title, str):
            return None
        words = title.strip().split()
        name = (words[-1] if words else "").lower().rstrip(",.;:")
        if name.endswith("ies"):
            name = name[:-3] + "y"
        elif name.endswith("es"):
            name = name[:-2]
        elif name.endswith("s"):
            name = name[:-1]
        for c in CROPS.values():
            if c["name"].lower() == name:
                return c["id"]
        return None

    # ----- starter / orders -----
    def get_starter_progress(self):
        return len((self.starter_tasks or {}).get("completed") or [])

    def get_next_starter_task(self):
        # If starter tasks haven't been loaded from snapshot, don't guess.
        # Returning a default task for level-20 players causes
        # `completeStarterTask 'select_seed'` calls that have no effect.
        if not self.starter_tasks:
            return None
        completed = set((self.starter_tasks or {}).get("completed") or [])
        current_id = (self.starter_tasks or {}).get("currentTaskId")
        # Skip if we just attempted this task and server hasn't moved us forward
        # (currentTaskId stuck on same ID = server-side ack not received yet).
        if current_id and current_id not in completed and not self._was_recent("starter", current_id):
            return current_id
        # Fallback walk through STARTER_TASK_IDS — also filtered by recent-attempt cache.
        return next((tid for tid in STARTER_TASK_IDS
                     if tid not in completed and not self._was_recent("starter", tid)), None)

    def get_completable_order(self):
        for o in self.orders or []:
            oid = o.get("id")
            # Skip orders we just completed — inventory state hasn't caught up
            # yet (server consumed produce but state.produce not decremented).
            if oid and self._was_recent("order", oid):
                continue
            if all((self.produce.get(cid, 0) or 0) >= n for cid, n in (o.get("requires") or {}).items()):
                return o
        return None

    # ----- crop selection -----
    def pick_best_crop(self, preferred_str=None):
        import os
        preferred = (preferred_str or os.environ.get("PREFERRED_CROPS", "potato,carrot,corn"))
        preferred = [s.strip() for s in preferred.split(",") if s.strip()]
        capacity = self.inventory_capacity or 30
        used_storage = sum(v for v in (self.produce or {}).values() if isinstance(v, (int, float)))
        # remaining = capacity - used_storage  (informational)

        # Tier 1: order-matching crops
        for item in self.get_ordered_crop_priority():
            c = CROPS.get(item["cropId"])
            if not c:
                continue
            if self.level < c["unlock"]:
                continue
            if c["cost"] > self.gold:
                continue
            if (self.seeds.get(c["seedId"], 0) or 0) <= 0:
                continue
            return {"id": c["id"], "reason": f'order "{item["title"]}" ({item["have"]}/{item["needed"]} {c["name"]}, +{item["rewardGold"]}g +{item["rewardXp"]}xp)'}

        # Tier 2: job-matching crops
        for item in self.get_job_crop_priority():
            c = CROPS.get(item["cropId"])
            if not c:
                continue
            if self.level < c["unlock"]:
                continue
            if c["cost"] > self.gold:
                continue
            if (self.seeds.get(c["seedId"], 0) or 0) <= 0:
                continue
            return {"id": c["id"], "reason": f'job "{item["title"]}" ({item["current"]}/{item["target"]}, +{item["rewardGold"]}g +{item["rewardXp"]}xp)'}

        # Tier 3: preferred list (gold-max from env)
        for cid in preferred:
            c = CROPS.get(cid)
            if not c:
                continue
            if c["cost"] > self.gold:
                continue
            if (self.seeds.get(c["seedId"], 0) or 0) <= 0:
                continue
            if self.level < c["unlock"]:
                continue
            return {"id": c["id"], "reason": f'preferred ({c["name"]}, {c["rewardGold"]}g/{c["growM"]}min)'}

        # Tier 4: expensive fallback
        fallback = [c for c in CROPS.values()
                    if c["cost"] <= self.gold
                    and (self.seeds.get(c["seedId"], 0) or 0) > 0
                    and self.level >= c["unlock"]]
        fallback.sort(key=lambda c: -c["cost"])
        if fallback:
            pick = fallback[0]
            return {"id": pick["id"], "reason": f'expensive fallback ({pick["name"]}, {pick["rewardGold"]}g)'}
        return None


def _to_ms(v):
    """Coerce ISO string / unix sec / unix ms → ms (or None)."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        if v > 1e12:
            return v
        if v > 1e9:
            return v * 1000
        return None
    if isinstance(v, str):
        try:
            # ISO 8601 with Z or +00:00
            from datetime import datetime
            s = v.replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            return int(dt.timestamp() * 1000)
        except Exception:
            return None
    return None


def _now_ms():
    import time as _t
    return int(_t.time() * 1000)


# Map blocker type → tool required to clear it.
# Server returns 409 "Need Axe" / "Need Pickaxe" etc. if you send the wrong tool.
# Keys are lowercased. Unknown blockers fall back to DEFAULT_CLEAR_TOOL.
BLOCKER_TO_TOOL = {
    # Rocks / stones → pickaxe
    "rock": "pickaxe", "stone": "pickaxe", "rocks": "pickaxe", "boulder": "pickaxe",
    # Trees / wood / stumps → axe
    "tree": "axe", "stump": "axe", "wood": "axe", "log": "axe",
    "branch": "axe", "twig": "axe", "trunk": "axe",
    # Weeds / grass / debris → hoe (default fallback)
    "weed": "hoe", "weeds": "hoe", "grass": "hoe", "debris": "hoe",
}
DEFAULT_CLEAR_TOOL = "hoe"


def tool_for_blocker(blocker):
    """Return the tool id the server expects for this blocker type."""
    if not blocker:
        return DEFAULT_CLEAR_TOOL
    return BLOCKER_TO_TOOL.get(str(blocker).lower().strip(), DEFAULT_CLEAR_TOOL)
