# 🌾 FarmTown Bot v1.0.0

> Autonomous Solana wallet that plays [FarmTown.online](https://farmtown.online/) for you. Safe-mode (no exploits, no race conditions, no concurrent harvest). Pacing tuned to look human. Auto-onboards new accounts, auto-farms whale-tier crops, auto-claims the daily Farmer's Pool.

**Maintained by [Dimzy](https://github.com/dimzy) · single-wallet default · 1 cycle ≈ 9-20s + 45s pacing**

> **Versioning:** Public releases use `1.x.y` (semver). Internal dev iterations (v2.6 → v2.9.4) are documented in the [Changelog](#changelog) — they were pre-release iterations, not external versions.

---

## Features

- 🧠 **Smart cycle** — claims starter tasks → harvests ready → plants whale-first → buys plots → claims Farmer's Pool. All in one loop.
- 🌱 **New-account onboarding** — auto-detects lvl < 5 / plots < 16 / gold < 200, runs a simplified cycle (potato/carrot/corn only) until bootstrap.
- 💰 **Whale-first PREFERRED_CROPS** — bots the most expensive crop affordable per cycle, ROI ~3× from wheat upward.
- 🐟 **Farmer's Pool auto-contribute** — v2.9.4: pre-claim phase that converts gold (reversible) + burnable levels + farm points (both irreversible) into claim power. Per-axis caps via `.env`.
- 🔁 **Auto-recover** (v2.9.2) — if the server drops the session mid-cycle, the next cycle detects `player_id=None` and reloads snapshot before doing anything. No more silent disconnects.
- ⏱️ **Human-like pacing** — `CYCLE_INTERVAL_MS=45s` baseline, burst/AFK branches (22s burst, 90-270s AFK), per-action jitter 200-800ms.
- 🔐 **Direct signing auth** — no headless browser, no Cloudflare Turnstile dependency at runtime. Supabase anon signup → wallet challenge → SIWS ed25519 sign → walletSessionToken.
- 💾 **Token persistence** — Supabase access + wallet session + turnstile cache persisted in `~/.farmtown-bot/.wst-token.json`, survives restarts for ~24h.

## Tech stack

- **Python 3.11+** (single runtime, no Node)
- `requests` for REST, `python-socketio[client]` for live WebSocket (optional)
- `PyNaCl` + `base58` for Solana ed25519 signing
- `python-dotenv` for `.env`
- `solver_factory` (optional) — pluggable Turnstile solver dispatcher (anticaptcha, 2captcha, or none)

## Architecture

```
bot.py                   ← main loop (auth → snapshot → cycle phases)
runner.py                ← multi-wallet orchestrator (1 bot.py subprocess per wallet, isolated env + state)
anticaptcha_solver.py    ← AntiCaptcha Turnstile solver (provider 1)
twocaptcha_solver.py     ← 2Captcha Turnstile solver (provider 2)
solver_factory.py        ← Pluggable dispatcher (reads SOLVER_PROVIDER from .env)
src/
  wallet.py              ← Solana ed25519 wallet (loads from .env)
  auth.py                ← Supabase anon + SIWS verify + token persistence
  net.py                 ← HTTP client w/ proper headers + proxy support
  game.py                ← Farm state, tile model, crop catalog, snapshot loader
  crops.py               ← Crop selection logic (whale-first)
  humanize.py            ← Delay/jitter utilities
  socket_client.py       ← Optional live WebSocket listener
```

## Quickstart

### Option A — Local development

```bash
git clone https://github.com/<you>/farmtown-bot.git
cd farmtown-bot
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env   # fill in WALLET_ADDRESS + WALLET_PRIVATE_KEY
python3 bot.py --no-socket
```

### Option B — VPS (Ubuntu/Debian) ⭐ recommended for 24/7

> **⚠️ ALWAYS use a virtualenv on a VPS.** Modern Debian/Ubuntu ships Python with **PEP 668** (externally-managed-environment), which blocks `pip install` to the system Python. Trying `pip install -r requirements.txt` directly will fail with `error: externally-managed-environment`. venv is the official workaround.

#### One-time setup

```bash
# 1. System deps (if not already installed)
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git screen

# 2. Clone the repo
git clone https://github.com/<you>/farmtown-bot.git
cd farmtown-bot

# 3. Create venv (REQUIRED on VPS — system python blocks pip)
python3 -m venv venv
source venv/bin/activate

# 4. Install deps INSIDE the venv
pip install --upgrade pip
pip install -r requirements.txt

# 5. Configure wallet
cp .env.example .env
nano .env   # fill WALLET_ADDRESS + WALLET_PRIVATE_KEY

# 6. Smoke test (dry run, no game actions)
DRY_RUN=true python3 bot.py --no-socket
# Ctrl+C to exit. If you see "[BOT] auth OK" and snapshot loading, you're good.

# 7. Launch as long-running daemon
screen -dmS farmtown bash -c "source venv/bin/activate && set -a && source .env && set +a && exec python3 -u bot.py --no-socket"
```

> **Why `set -a; source .env; set +a`?** It auto-exports every `VAR=value` line in `.env` as an environment variable for the Python process. This is the cleanest way to pipe `.env` into a long-running bot without `--env-file` (which Python 3.11+ supports but adds friction with venv activation order).

#### Daily operations

```bash
# Watch live log
tail -f /tmp/farmtown.log

# Attach to bot console (read-only, see live state)
screen -r farmtown
# Detach: Ctrl+A then D

# Stop the bot
screen -X -S farmtown quit

# Restart after config change
screen -X -S farmtown quit
screen -dmS farmtown bash -c "cd /root/farmtown-bot && source venv/bin/activate && set -a && source .env && set +a && exec python3 -u bot.py --no-socket 2>&1 | tee /tmp/farmtown.log"

# Check if bot is alive
ps -ef | grep "python3 -u bot.py" | grep -v grep
# OR
screen -ls | grep farmtown

# Update to latest version
cd /root/farmtown-bot
source venv/bin/activate
git pull
pip install -r requirements.txt --upgrade
screen -X -S farmtown quit
screen -dmS farmtown bash -c "source venv/bin/activate && set -a && source .env && set +a && exec python3 -u bot.py --no-socket"
```

#### VPS-specific gotchas

| Symptom | Cause | Fix |
|---------|-------|-----|
| `error: externally-managed-environment` | Tried `pip install` on system Python | Use venv: `python3 -m venv venv && source venv/bin/activate` |
| Bot works in foreground, dies when detached | Session lost SSH logout | Always run via `screen` or `tmux`, never `python3 bot.py &` |
| `ModuleNotFoundError: No module named 'requests'` | venv not activated in screen session | Use the full command: `source venv/bin/activate && python3 -u bot.py ...` |
| `[AUTH] captcha_failed` on every restart | VPS IP flagged by Cloudflare | Set `RESIDENTIAL_PROXY_URL` or `ANTICAPTCHA_API_KEY` in `.env` |
| `[AUTH] challenge verify 0` | Clock skew on VPS | `sudo timedatectl set-ntp true` |
| Bot runs but no game actions | Snapshot stuck at 0 tiles | Check `/tmp/farmtown.log` for `[SNAP] REST snapshot failed: 503`. If 503 persists >1h, server maintenance. |
| `permission denied: venv/` | Created as different user | `sudo chown -R $USER:$USER /root/farmtown-bot/` |

#### systemd alternative (more robust than screen)

If you prefer a proper init service (auto-restart on crash, boot persistence):

```bash
# /etc/systemd/system/farmtown.service
cat <<'EOF' | sudo tee /etc/systemd/system/farmtown.service
[Unit]
Description=FarmTown Bot (Dimzy)
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/root/farmtown-bot
EnvironmentFile=/root/farmtown-bot/.env
ExecStart=/root/farmtown-bot/venv/bin/python3 -u /root/farmtown-bot/bot.py --no-socket
Restart=always
RestartSec=10
StandardOutput=append:/var/log/farmtown.log
StandardError=append:/var/log/farmtown.log

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now farmtown.service
sudo journalctl -u farmtown -f        # live log
sudo systemctl restart farmtown       # restart
sudo systemctl stop farmtown          # stop
```

> **Heads up:** `EnvironmentFile=` reads `.env` directly, so you don't need `set -a`. systemd also handles log rotation via `journalctl`. To view logs: `journalctl -u farmtown --since "1 hour ago"`.

### Dry-run (auth + snapshot, no game actions)

Works the same on local and VPS:

```bash
DRY_RUN=true python3 bot.py --no-socket
```

## Captcha solver (optional)

When you run on a VPS, Cloudflare Turnstile blocks Supabase's anonymous signup. Three options, in order of preference:

1. **`RESIDENTIAL_PROXY_URL`** — best option, no per-solve cost. Buy a residential proxy (IPRoyal, SmartProxy, Bright Data) and the signup goes through directly.
2. **Captcha solver service** — fall back if you don't want a proxy. The bot supports two providers interchangeably:
   - **AntiCaptcha** — `SOLVER_PROVIDER=anticaptcha` + `ANTICAPTCHA_API_KEY=...` ([dashboard](https://anti-captcha.com))
   - **2Captcha** — `SOLVER_PROVIDER=2captcha` + `TWOCAPTCHA_API_KEY=...` ([dashboard](https://2captcha.com))

   Both charge ~$0.002 per solve. Min top-up is usually $3-5. Get a key, paste it in `.env`, and the bot handles the rest.

3. **`SOLVER_PROVIDER=none`** — explicitly disable. The bot will fall back to cached tokens (`.auth-tokens.json` is valid ~24h). After expiry, re-auth fails until you set up a proxy or solver.

> **Note:** If your VPS IP isn't flagged by Cloudflare, you don't need any of this. The bot uses cached Supabase access tokens (40min TTL) and wallet session tokens (24h TTL), so captcha is only needed on first signup or after 24h of offline.

## Multi-wallet setup

For running multiple Solana wallets in parallel, the bot ships with a `runner.py` orchestrator. Each wallet runs in its own subprocess with **isolated** auth tokens, proxy, display name, and state directory — no cross-account leaks.

### Files needed

| File | Status | Purpose |
|------|--------|---------|
| `wallets.json` | **required**, gitignored | List of wallets to run |
| `wallets.json.example` | shipped | Template (copy → rename → edit) |
| `proxies.txt` | **strongly recommended** | One residential proxy per line |
| `proxies.txt.example` | shipped | Template |

### Step-by-step

```bash
cd farmtown-bot

# 1. Copy the templates
cp wallets.json.example wallets.json
cp proxies.txt.example proxies.txt

# 2. Edit wallets.json — fill real keys + addresses
nano wallets.json
# Format: [{label, name, address, key, is_new}, ...]
#   label  — short ID, used for state dir (e.g. "main", "new-01")
#   name   — in-game display name (e.g. "ridwan.farm")
#   address — Solana public key (base58)
#   key    — Solana private key (base58 / hex / JSON — auto-detected)
#   is_new — true if fresh account needing onboarding (skip for existing)

# 3. Edit proxies.txt — one residential proxy URL per line
nano proxies.txt
# Format: http://user:pass@host:port  (one per line)
# Line 1 pairs with wallets[0], line 2 with wallets[1], etc.

# 4. Sanity check (no live socket, no game actions)
python3 runner.py --check

# 5. List all configured wallets + proxy assignment
python3 runner.py --list

# 6. Run all wallets (one bot.py subprocess per wallet)
python3 runner.py --no-socket

# 7. Run a subset
python3 runner.py --labels main,new-01 --no-socket

# 8. Dry-run (one cycle per wallet, no real actions)
python3 runner.py --once --dry-run
```

### How isolation works

`runner.py` spawns one `bot.py` subprocess per wallet with these per-process env vars:

| Env var | Source | Purpose |
|---------|--------|---------|
| `WALLET_PRIVATE_KEY` | `wallets.json[i].key` | Per-wallet signing key |
| `RESIDENTIAL_PROXY_URL` | `proxies.txt[i]` | Per-wallet exit IP (no correlation) |
| `DISPLAY_NAME` | `wallets.json[i].name` | In-game name |
| `FARMTOWN_CWD` | `state/<label>/` | Per-wallet auth token persistence |
| `REFER_FARM` | hardcoded `farm-7c38a31208b6` | Referral attribution for new accounts |

State per wallet lives in `state/<label>/`:
```
state/
├── main/
│   ├── .auth-tokens.json
│   ├── .wst-token.json
│   └── bot.log
├── secondary/
│   ├── .auth-tokens.json
│   ├── .wst-token.json
│   └── bot.log
└── new-acct-01/
    ├── .auth-tokens.json
    ├── .wst-token.json
    └── bot.log
```

### Existing-account seed-on-first-run

If you have an `EXISTING` account (already in the game), `runner.py` will **automatically copy** your root `.auth-tokens.json` + `.wst-token.json` into that wallet's state dir on first run. This saves the new wallet from a fresh Supabase signup (which would hit Cloudflare captcha and burn solver quota). Only seeds if state dir is empty — won't clobber a working state.

### Multi-wallet gotchas

| Symptom | Cause | Fix |
|---------|-------|-----|
| `[runner] ✗ no wallets` | `wallets.json` missing or empty | `cp wallets.json.example wallets.json && nano wallets.json` |
| `[runner] ✗ no proxies` | `proxies.txt` missing or empty | `cp proxies.txt.example proxies.txt && nano proxies.txt` |
| All wallets share one IP | No `proxies.txt` entries | Buy residential proxies (IPRoyal ~$0.80/GB) |
| `[runner] pool exhausted` | More wallets than proxies | Add proxies or accept no-proxy for some wallets |
| Bot for "new-acct-01" fails on Turnstile | Fresh wallet = fresh signup = captcha | Set `SOLVER_PROVIDER=anticaptcha` + `ANTICAPTCHA_API_KEY` in root `.env` |
| `state/<label>/bot.log` empty | subprocess crashed silently | `cat state/<label>/bot.log` for stderr |

### Monitoring all wallets

```bash
# Live tail of all wallet logs (one per file)
ls -la state/*/bot.log
tail -f state/main/bot.log state/secondary/bot.log state/new-acct-01/bot.log

# Quick health check (one line per wallet, last log entry)
for d in state/*/; do
  label=$(basename "$d")
  last=$(tail -1 "$d/bot.log" 2>/dev/null | head -c 100)
  echo "[$label] $last"
done

# Stop all bots (kills whole process group)
pkill -f "python3 runner.py"
# OR
pkill -f "python3 -u bot.py"
```

## How it works

A **cycle** is one pass through the loop:

1. **Auth & snapshot** — load `state.player_id` from persistent tokens, or full re-auth (Supabase → SIWS challenge → ed25519 sign → verify). Fetch game snapshot via REST.
2. **Auto-recover** — if `player_id` is None or tiles are 0, reload snapshot and skip this cycle. Prevents silent no-op actions.
3. **Onboarding check** — if `level < 5` OR `owned plots < 16` OR `gold < 200`, run simplified cycle (potato only, buy first plots, complete starter tasks). Exit automatically once bootstrap is done.
4. **Claim all phase** — claim starter tasks, complete orders ("First Harvest", "Corn Crate", etc.), claim completed jobs/quests. Order rewards are big (+18-30k gold).
5. **Harvest phase** — find all ready tiles, call `/api/farm/harvest`. Skip dead tiles (manual flag from server).
6. **Plant phase** — whale-first selection from `PREFERRED_CROPS`. If seed inventory is 0 and gold ≥ seed cost, buy first (`MAX_SEED_QTY=8`). Hoe empty tile → plant. Capped at `MAX_PLANT_PER_CYCLE=6`.
7. **Buy plot phase** — if `gold >= 200` and unowned plots remain, buy 1 adjacent to owned cluster (15% chance per cycle, daily = ~14 plots).
8. **Pool contribute phase** — every `CLAIM_POOL_EVERY=5` cycles, hit `/api/rewards/farmer-pool/status`, compute contributions per `.env` strategy, POST to `/api/rewards/farmer-pool/contribute`. Skips if `status='paused'` or `hasContributionToday=true`.
9. **Pool claim phase** — if `payoutReady=true` AND `contributedClaimPowerToday > 0`, claim today's pool rewards.
10. **Sleep** — human-like pacing (`CYCLE_INTERVAL_MS` + jitter), with adaptive burst/AFK modes based on action count.

## Farmer's Pool strategy (v2.9.4)

The pool lets you burn gold + levels + farm points into **claim power**, then claim the daily pool of FARM tokens.

**Server constants (probed live):**

| Source | Conversion |
|--------|------------|
| Gold | 250,000g = 1 power |
| Farm points | 100pt = 1 power |
| Burnable levels | 1 lvl = 3 power |

**Tuning knobs (`.env`):**

| Variable | Default | Effect |
|----------|---------|--------|
| `POOL_CONTRIBUTE_GOLD` | `true` | Spend gold as power (reversible) |
| `POOL_GOLD_RESERVE` | `250000` | Keep this much gold untouched (farming capital) |
| `POOL_MAX_GOLD_POWER` | `0` | Cap gold→power, `0`=unlimited (spend all above reserve) |
| `POOL_CONTRIBUTE_LEVEL` | `true` | Burn accumulated levels (irreversible!) |
| `POOL_MAX_LEVEL_BURN` | `0` | Cap levels to burn, `0`=all burnable |
| `POOL_CONTRIBUTE_FP` | `true` | Spend farm points (irreversible!) |
| `POOL_MAX_FP_POWER` | `0` | Cap fp→power, `0`=unlimited (spend all) |
| `CLAIM_POOL_EVERY` | `5` | Poll pool status every N cycles |
| `POOL_DEBUG` | `1` | Verbose per-cycle `[POOL]` logs |

**Recommended preset (Dimzy's default):**

```env
POOL_CONTRIBUTE_GOLD=true
POOL_GOLD_RESERVE=250000          # keep farming capital
POOL_MAX_GOLD_POWER=0             # spend all above reserve
POOL_CONTRIBUTE_LEVEL=true        # all-in
POOL_MAX_LEVEL_BURN=0
POOL_CONTRIBUTE_FP=true           # all-in
POOL_MAX_FP_POWER=0
```

**Conservative preset (beginners / single high-value account):**

```env
POOL_GOLD_RESERVE=500000          # bigger buffer
POOL_MAX_GOLD_POWER=10            # cap gold power at 10 (= 2.5M gold)
POOL_MAX_LEVEL_BURN=0
POOL_CONTRIBUTE_FP=false          # don't burn farm points
```

## Crop catalog

19 crops, 4 tiers, sorted by ROI:

| Tier | Crops | Cost | Reward | Grow |
|------|-------|------|--------|------|
| **Fast** (5-140g) | potato, carrot, corn, tomato, onion | 5-50g | 15-140g | 45s-5m |
| **Medium** (220-650g) | wheat, pumpkin, melon, cucumber | 100-220g | 220-650g | 8-15m |
| **Premium** (850-2600g) | strawberry, blueberry, pepper, eggplant | 350-900g | 850-2600g | 30-90m |
| **Whale** (4k-50k) | grape, watermelon, dragonfruit, pineapple, crystal_berry, starfruit | 1500-18000g | 4k-50k | 2-18h |

Default `PREFERRED_CROPS` is whale-first with full fallback. To play it safe (Fast tier only):

```env
PREFERRED_CROPS=potato,carrot,corn,tomato,onion
```

## Configuration reference

See [`.env.example`](.env.example) for the full annotated list. Key variables:

| Var | Default | Range | Effect |
|-----|---------|-------|--------|
| `CYCLE_INTERVAL_MS` | `45000` | 30000-120000 | Base pacing between cycles |
| `LONG_CROP_GROW_M` | `15` | 5-60 | Long-crop threshold (min) |
| `ACTION_HUMAN_DELAY_MS` | `1500` | 500-5000 | Per-action delay |
| `MAX_PLANT_PER_CYCLE` | `6` | 1-16 | Plant cap |
| `MAX_SEED_QTY` | `8` | 1-32 | Buy cap per `buySeed` call |
| `MAX_CONSECUTIVE_ERRORS` | `8` | 3-20 | Bail threshold |
| `DRY_RUN` | `false` | bool | Auth only, no game actions |

## Troubleshooting

### `503 FarmTown is briefly down for maintenance`

The server is in maintenance mode. The bot logs the 503, sleeps 30s, retries. No action needed.

### `captcha_failed` on Supabase anon signup

VPS IP got captcha'd. Fixes (try in order):
1. Set `SUPABASE_COOKIE` in `.env` (paste from browser DevTools).
2. Set `RESIDENTIAL_PROXY_URL` to a residential proxy.
3. Set up a Turnstile solver in `.env`:
   - **AntiCaptcha** (~$0.002/solve): `SOLVER_PROVIDER=anticaptcha` + `ANTICAPTCHA_API_KEY=...`
   - **2Captcha** (~$0.002/solve): `SOLVER_PROVIDER=2captcha` + `TWOCAPTCHA_API_KEY=...`
   - Set `SOLVER_PROVIDER=none` to disable solving entirely (signup will fail).

### `state.player_id` is None / "no tiles" / "disconnected" spam

Server dropped the session. v2.9.2 auto-recover handles this on the next cycle. If it persists, manually restart:

```bash
screen -X -S farmtown quit
screen -dmS farmtown bash -c "source venv/bin/activate && python3 -u bot.py --no-socket"
```

### Wallet has no gold and can't plant

Either gold<5 (cheapest seed cost) or server paused the seed store. Check `state.gold` in logs. If the seed store is paused, no amount of bot action will help.

### `pool.payoutReady=true` but no claim fires

You haven't contributed today. Run at least one contribute cycle first (defaults to `POOL_CONTRIBUTE_GOLD=true`, so just need gold > 250k).

### Pool status returns `"Farmer's Pool is paused today."`

Server-side toggle. The pool admin paused it. Nothing to do — wait for the server to unpause. The `[POOL]` log line will show `date=YYYY-MM-DD status=paused`.

## Development

```bash
# Live one-cycle dry run
DRY_RUN=true python3 bot.py --no-socket

# Trace a single REST call
DEBUG_NET=1 python3 bot.py --no-socket

# Probe pool status manually
python3 -c "from src import auth, net; import json; ..."
```

## License

MIT — see [LICENSE](LICENSE).

## Disclaimer

This is an automation tool for a browser game. Use it at your own risk — the developers may change their auth or game endpoints, ban automation accounts, or rate-limit your IP. The bot is designed for **safe-mode** (no exploits, no race conditions, no concurrent harvest), but no automation is risk-free.

🌾 Happy farming.

---

## Changelog

### v1.0.0 (2026-06-22) — Initial public release

First GitHub release. All v2.x version strings inside `bot.py` comments refer to internal pre-release dev iterations (before this repo existed). Feature parity with internal v2.9.4:

- 🧠 Smart cycle (claim → harvest → plant whale-first → buy plots → pool contribute → pool claim)
- 🌱 New-account onboarding (auto-detect lvl<5 / plots<16 / gold<200)
- 💰 Whale-first `PREFERRED_CROPS` (Dragonfruit → Potato fallback)
- 🐟 Farmer's Pool auto-contribute (gold-reserve / level-burn / fp-spend per-axis via `.env`)
- 🔁 Auto-recover on session drop (snapshot reload before action)
- ⏱️ Human-like pacing (45s cycle, burst/AFK branches, 200-800ms jitter)

### Internal pre-release history (not on GitHub)

| Tag | Date | What changed |
|-----|------|--------------|
| v2.6 | 2026-06-19 | Initial Python port (replaced abandoned Node.js port) |
| v2.7 | 2026-06-19 | Auth loop fix (token refresh, KeyError on walletSessionToken) |
| v2.8 | 2026-06-20 | Pacing overhaul (90s → 45s cycle, jitter per crop tier) |
| v2.9 | 2026-06-21 | "Otak" — claim starter tasks + jobs + quest boss phase |
| v2.9.1 | 2026-06-22 | BUGFIX — snapshot loading + `pick_for_timing` race |
| v2.9.2 | 2026-06-22 | Auto-recover — detect `player_id=None`, reload snapshot |
| v2.9.3 | 2026-06-22 | New-account onboarding + whale-first PREFERRED_CROPS |
| v2.9.4 | 2026-06-22 | Pool auto-contribute + maintenance-tolerant polling |

These were rapid internal iterations on the VPS, never committed. The first external version is **v1.0.0**.
