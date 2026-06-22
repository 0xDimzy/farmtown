# 🌾 FarmTown Bot v1.0.0

> Wallet Solana otomatis yang main [FarmTown.online](https://farmtown.online/) buat lo. Mode aman (gak ada exploit, gak ada race condition, gak ada concurrent harvest). Pacing dibuat supaya kelihatan natural kayak player manusia. Auto-onboard akun baru, auto-farm tanaman tier-whale, auto-claim Farmer's Pool harian.

**Maintainer: [Dimzy](https://github.com/dimzy) · default single-wallet · 1 cycle ≈ 9-20 detik + 45 detik pacing**

> **Versioning:** Rilis publik pakai `1.x.y` (semver). Iterasi dev internal (v2.6 → v2.9.4) didokumentasi di [Changelog](#changelog) — itu iterasi pra-rilis, bukan versi external.

---

## Fitur

- 🧠 **Smart cycle** — claim starter task → harvest yang siap → plant whale-first → beli plot → claim Farmer's Pool. Semua dalam satu loop.
- 🌱 **Onboarding akun baru** — auto-detect level < 5 / plot < 16 / gold < 200, jalanin cycle sederhana (cuma potato/carrot/corn) sampai bootstrap selesai.
- 💰 **`PREFERRED_CROPS` whale-first** — bot pilih tanaman termahal yang mampu dibeli per cycle, ROI ~3× ke atas dari wheat.
- 🐟 **Farmer's Pool auto-contribute** — v2.9.4: phase sebelum claim yang ngubah gold (reversible) + burnable level + farm point (dua-duanya irreversible) jadi claim power. Cap per-axis via `.env`.
- 🔁 **Auto-recover** (v2.9.2) — kalau server drop session di tengah cycle, cycle berikutnya deteksi `player_id=None` dan reload snapshot sebelum ngapa-ngapain. Gak ada lagi silent disconnect.
- ⏱️ **Pacing kayak manusia** — `CYCLE_INTERVAL_MS=45s` baseline, branch burst/AFK (22s burst, 90-270s AFK), jitter per-action 200-800ms.
- 🔐 **Direct signing auth** — gak butuh headless browser, gak ada dependency Cloudflare Turnstile saat runtime. Supabase anon signup → wallet challenge → SIWS ed25519 sign → walletSessionToken.
- 💾 **Token persistence** — Supabase access + wallet session + cache turnstile disimpan di `~/.farmtown-bot/.wst-token.json`, tahan restart sampai ~24 jam.


## Tech stack

- **Python 3.11+** (single runtime, gak butuh Node)
- `requests` buat REST, `python-socketio[client]` buat live WebSocket (opsional)
- `PyNaCl` + `base58` buat signing Solana ed25519
- `python-dotenv` buat `.env`
- `solver_factory` (opsional) — dispatcher Turnstile solver yang pluggable (anticaptcha, 2captcha, atau none)

## Arsitektur

```
bot.py                   ← main loop (auth → snapshot → cycle phases)
runner.py                ← orchestrator multi-wallet (1 bot.py subprocess per wallet, env + state terisolasi)
monitor.py               ← companion tool: live tail semua log wallet + stats table (jalan di terminal lain)
anticaptcha_solver.py    ← AntiCaptcha Turnstile solver (provider 1)
twocaptcha_solver.py     ← 2Captcha Turnstile solver (provider 2)
solver_factory.py        ← Pluggable dispatcher (baca SOLVER_PROVIDER dari .env)
src/
  wallet.py              ← wallet Solana ed25519 (load dari .env)
  auth.py                ← Supabase anon + SIWS verify + token persistence
  net.py                 ← HTTP client dengan header bener + dukungan proxy
  game.py                ← state farm, model tile, katalog tanaman, snapshot loader
  crops.py               ← logika pemilihan tanaman (whale-first)
  humanize.py            ← utilitas delay/jitter
  socket_client.py       ← listener WebSocket live (opsional)
```


## Quickstart

### Opsi A — Development lokal

```bash
git clone https://github.com/<kamu>/farmtown-bot.git
cd farmtown-bot
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env   # isi WALLET_ADDRESS + WALLET_PRIVATE_KEY
python3 bot.py --no-socket
```

### Opsi B — VPS (Ubuntu/Debian) ⭐ recommended buat 24/7

> **⚠️ SELALU pake virtualenv di VPS.** Debian/Ubuntu modern distribusi Python dengan **PEP 668** (externally-managed-environment), yang ngeblok `pip install` ke system Python. Coba `pip install -r requirements.txt` langsung di system python pasti gagal dengan error `error: externally-managed-environment`. venv adalah workaround resminya.

#### Setup satu kali

```bash
# 1. System deps (kalau belum ada)
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git screen

# 2. Clone repo-nya
git clone https://github.com/<kamu>/farmtown-bot.git
cd farmtown-bot

# 3. Bikin venv (WAJIB di VPS — system python ngeblok pip)
python3 -m venv venv
source venv/bin/activate

# 4. Install deps DI DALAM venv
pip install --upgrade pip
pip install -r requirements.txt

# 5. Konfigurasi wallet
cp .env.example .env
nano .env   # isi WALLET_ADDRESS + WALLET_PRIVATE_KEY

# 6. Smoke test (dry run, gak ada game action)
DRY_RUN=true python3 bot.py --no-socket
# Ctrl+C buat exit. Kalau muncul "[BOT] auth OK" dan snapshot loading, berarti udah aman.

# 7. Launch sebagai daemon long-running
screen -dmS farmtown bash -c "source venv/bin/activate && set -a && source .env && set +a && exec python3 -u bot.py --no-socket"
```

> **Kenapa `set -a; source .env; set +a`?** Itu auto-export semua baris `VAR=value` di `.env` jadi environment variable buat proses Python. Ini cara paling clean buat nge-pipe `.env` ke bot long-running tanpa `--env-file` (yang Python 3.11+ udah support tapi nambah friction sama urutan aktivasi venv).

#### Operasi harian

```bash
# Watch log live
tail -f /tmp/farmtown.log

# Attach ke console bot (read-only, liat state live)
screen -r farmtown
# Detach: Ctrl+A terus D

# Stop bot-nya
screen -X -S farmtown quit

# Restart abis ganti config
screen -X -S farmtown quit
screen -dmS farmtown bash -c "cd /root/farmtown-bot && source venv/bin/activate && set -a && source .env && set +a && exec python3 -u bot.py --no-socket 2>&1 | tee /tmp/farmtown.log"

# Cek bot masih idup
ps -ef | grep "python3 -u bot.py" | grep -v grep
# ATAU
screen -ls | grep farmtown

# Update ke versi terbaru
cd /root/farmtown-bot
source venv/bin/activate
git pull
pip install -r requirements.txt --upgrade
screen -X -S farmtown quit
screen -dmS farmtown bash -c "source venv/bin/activate && set -a && source .env && set +a && exec python3 -u bot.py --no-socket"
```

#### Gotcha spesifik VPS

| Gejala | Penyebab | Fix |
|--------|----------|-----|
| `error: externally-managed-environment` | Coba `pip install` di system Python | Pake venv: `python3 -m venv venv && source venv/bin/activate` |
| Bot jalan di foreground, mati pas di-detach | Session ilang waktu logout SSH | Selalu pake `screen` atau `tmux`, jangan `python3 bot.py &` |
| `ModuleNotFoundError: No module named 'requests'` | venv belum di-activate di session screen | Pake full command: `source venv/bin/activate && python3 -u bot.py ...` |
| `[AUTH] captcha_failed` tiap restart | VPS IP kena flag Cloudflare | Set `RESIDENTIAL_PROXY_URL` atau `ANTICAPTCHA_API_KEY` di `.env` |
| `[AUTH] challenge verify 0` | Clock skew di VPS | `sudo timedatectl set-ntp true` |
| Bot jalan tapi gak ada game action | Snapshot stuck di 0 tile | Cek `/tmp/farmtown.log` buat `[SNAP] REST snapshot failed: 503`. Kalau 503 bertahan >1 jam, berarti server maintenance. |
| `permission denied: venv/` | Dibikin sama user lain | `sudo chown -R $USER:$USER /root/farmtown-bot/` |

#### Alternatif systemd (lebih robust dari screen)

Kalau lo prefer init service beneran (auto-restart kalo crash, persist pas boot):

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

> **Catatan:** `EnvironmentFile=` baca `.env` langsung, jadi gak perlu `set -a`. systemd juga handle log rotation via `journalctl`. Buat liat log: `journalctl -u farmtown --since "1 hour ago"`.

### Dry-run (auth + snapshot, gak ada game action)

Bisa jalan di local maupun VPS:

```bash
DRY_RUN=true python3 bot.py --no-socket
```


## Captcha solver (opsional)

Waktu lo jalanin di VPS, Cloudflare Turnstile ngeblok signup anon Supabase. Tiga opsi, urut dari yang paling direkomendasiin:

1. **`RESIDENTIAL_PROXY_URL`** — opsi terbaik, gak ada cost per-solve. Beli residential proxy (IPRoyal, SmartProxy, Bright Data) dan signup langsung lewat.
2. **Captcha solver service** — fallback kalo gak mau pake proxy. Bot support dua provider yang bisa ditukar:
   - **AntiCaptcha** — `SOLVER_PROVIDER=anticaptcha` + `ANTICAPTCHA_API_KEY=...` ([dashboard](https://anti-captcha.com))
   - **2Captcha** — `SOLVER_PROVIDER=2captcha` + `TWOCAPTCHA_API_KEY=...` ([dashboard](https://2captcha.com))

   Dua-duanya charge ~$0.002 per solve. Minimum top-up biasanya $3-5. Ambil key, paste di `.env`, bot handle sisanya.

3. **`SOLVER_PROVIDER=none`** — disable secara eksplisit. Bot bakal fallback ke cached token (`.auth-tokens.json` valid ~24 jam). Setelah expiry, re-auth gagal sampe lo set up proxy atau solver.

> **Catatan:** Kalau VPS IP lo gak kena flag Cloudflare, lo gak butuh semua ini. Bot pake cached Supabase access token (40 menit TTL) + wallet session token (24 jam TTL), jadi captcha cuma dibutuhin pas signup pertama atau setelah 24 jam offline.


## Captcha solver (opsional)

Waktu lo jalanin di VPS, Cloudflare Turnstile ngeblok signup anon Supabase. Tiga opsi, urut dari yang paling direkomendasiin:

1. **`RESIDENTIAL_PROXY_URL`** — opsi terbaik, gak ada cost per-solve. Beli residential proxy (IPRoyal, SmartProxy, Bright Data) dan signup langsung lewat.
2. **Captcha solver service** — fallback kalo gak mau pake proxy. Bot support dua provider yang bisa ditukar:
   - **AntiCaptcha** — `SOLVER_PROVIDER=anticaptcha` + `ANTICAPTCHA_API_KEY=...` ([dashboard](https://anti-captcha.com))
   - **2Captcha** — `SOLVER_PROVIDER=2captcha` + `TWOCAPTCHA_API_KEY=...` ([dashboard](https://2captcha.com))

   Dua-duanya charge ~$0.002 per solve. Minimum top-up biasanya $3-5. Ambil key, paste di `.env`, bot handle sisanya.

3. **`SOLVER_PROVIDER=none`** — disable secara eksplisit. Bot bakal fallback ke cached token (`.auth-tokens.json` valid ~24 jam). Setelah expiry, re-auth gagal sampe lo set up proxy atau solver.

> **Catatan:** Kalau VPS IP lo gak kena flag Cloudflare, lo gak butuh semua ini. Bot pake cached Supabase access token (40 menit TTL) + wallet session token (24 jam TTL), jadi captcha cuma dibutuhin pas signup pertama atau setelah 24 jam offline.


## Setup multi-wallet

Buat jalanin banyak wallet Solana paralel, bot punya `runner.py` orchestrator. Tiap wallet jalan di subprocess sendiri dengan auth token, proxy, display name, dan state directory yang **terisolasi** — gak ada cross-account leak.

### File yang dibutuhin

| File | Status | Fungsi |
|------|--------|--------|
| `wallets.json` | **wajib**, gitignored | List wallet yang mau dijalanin |
| `wallets.json.example` | shipped | Template (copy → rename → edit) |
| `proxies.txt` | **sangat direkomendasiin** | Satu residential proxy per baris |
| `proxies.txt.example` | shipped | Template |

### Step-by-step

```bash
cd farmtown-bot

# 1. Copy template-nya
cp wallets.json.example wallets.json
cp proxies.txt.example proxies.txt

# 2. Edit wallets.json — isi key + address beneran
nano wallets.json
# Format: [{label, name, address, key, is_new}, ...]
#   label  — ID singkat, dipake buat state dir (misal "main", "new-01")
#   name   — display name in-game (misal "ridwan.farm")
#   address — Solana public key (base58)
#   key    — Solana private key (base58 / hex / JSON — auto-detect)
#   is_new — true kalo akun baru yang butuh onboarding (skip kalo udah ada)

# 3. Edit proxies.txt — satu URL residential proxy per baris
nano proxies.txt
# Format: http://user:pass@host:port  (satu per baris)
# Baris 1 berpasangan dengan wallets[0], baris 2 dengan wallets[1], dst.

# 4. Sanity check (gak ada live socket, gak ada game action)
python3 runner.py --check

# 5. List semua wallet + alokasi proxy-nya
python3 runner.py --list

# 6. Jalanin semua wallet (satu bot.py subprocess per wallet)
python3 runner.py --no-socket

# 7. Jalanin subset doang
python3 runner.py --labels main,new-01 --no-socket

# 8. Dry-run (satu cycle per wallet, gak ada action beneran)
python3 runner.py --once --dry-run
```

### Cara isolasi-nya kerja

`runner.py` spawn satu subprocess `bot.py` per wallet dengan env var per-process kayak gini:

| Env var | Source | Fungsi |
|---------|--------|--------|
| `WALLET_PRIVATE_KEY` | `wallets.json[i].key` | Signing key per wallet |
| `RESIDENTIAL_PROXY_URL` | `proxies.txt[i]` | Exit IP per wallet (gak ada korelasi) |
| `DISPLAY_NAME` | `wallets.json[i].name` | Nama in-game |
| `FARMTOWN_CWD` | `state/<label>/` | Persistensi auth token per wallet |
| `REFER_FARM` | hardcoded `farm-7c38a31208b6` | Atribusi referral buat akun baru |

State per wallet disimpen di `state/<label>/`:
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

### Seed-on-first-run buat akun existing

Kalau lo punya akun `EXISTING` (udah main di game), `runner.py` bakal **otomatis copy** `.auth-tokens.json` + `.wst-token.json` dari root ke state dir wallet itu di run pertama. Ini ngirit wallet baru dari signup Supabase fresh (yang bakal kena Cloudflare captcha + bakar quota solver). Cuma seed kalo state dir-nya kosong — gak akan nimpa state yang udah jalan.

### Gotcha multi-wallet

| Gejala | Penyebab | Fix |
|--------|----------|-----|
| `[runner] ✗ no wallets` | `wallets.json` gak ada atau kosong | `cp wallets.json.example wallets.json && nano wallets.json` |
| `[runner] ✗ no proxies` | `proxies.txt` gak ada atau kosong | `cp proxies.txt.example proxies.txt && nano proxies.txt` |
| Semua wallet share satu IP | `proxies.txt` gak ada entry-nya | Beli residential proxy (IPRoyal ~$0.80/GB) |
| `[runner] pool exhausted` | Wallet lebih banyak dari proxy | Tambah proxy atau terima no-proxy buat sebagian wallet |
| Bot "new-acct-01" gagal di Turnstile | Wallet baru = signup fresh = captcha | Set `SOLVER_PROVIDER=anticaptcha` + `ANTICAPTCHA_API_KEY` di root `.env` |
| `state/<label>/bot.log` kosong | subprocess crash silently | `cat state/<label>/bot.log` buat liat stderr |

### Monitoring semua wallet

**Quick &amp; dirty (gak perlu install apa-apa):**

```bash
# Live tail semua log wallet (satu per file)
ls -la state/*/bot.log
tail -f state/main/bot.log state/secondary/bot.log state/new-acct-01/bot.log

# Health check cepet (satu baris per wallet, entry log terakhir)
for d in state/*/; do
  label=$(basename "$d")
  last=$(tail -1 "$d/bot.log" 2>/dev/null | head -c 100)
  echo "[$label] $last"
done

# Stop semua bot (bunuh seluruh process group)
pkill -f "python3 runner.py"
# ATAU
pkill -f "python3 -u bot.py"
```

**Recommended — pakai `monitor.py` (live tail + stats table):**

Companion tool yang baca `state/*/bot.log` + `state/*/state.json` terus print ke satu terminal dengan label prefix + color coding per wallet.

```bash
# Terminal 1: spawn wallets (background, screen, atau tmux)
python3 runner.py --no-socket

# Terminal 2: watch semua wallet
python3 monitor.py             # live tail + stats table setiap 5s
python3 monitor.py --tail      # live tail aja (no stats)
python3 monitor.py --stats     # stats table aja, refresh 5s (clear screen)
python3 monitor.py --once      # print stats sekali, exit (buat cron / debug)
```

Output contoh (`--once` mode):
```
─── stats @ 14:32:01 ───
[duwa] gold=8530 lvl=15 tiles=1802 last=14:31:42
[satu] gold=4134 lvl=20 tiles=2304 last=14:31:55
[tiga] gold=1200 lvl=8  tiles=512  last=14:30:18
```

Output `--tail` mode (live, interleaved dari semua wallet):
```
14:32:01 [satu] [CYCLE #142] starting (2304 tiles, gold=4134)
14:32:01 [satu] [CYCLE #142] harvest 18 ready tiles
14:32:02 [duwa] [CYCLE #98]  starting (1802 tiles, gold=8530)
14:32:03 [tiga] [CYCLE #5]   starting (512 tiles, gold=1200)
```

Fitur:
- **Color-coded** label (auto-disabled kalo output di-pipe ke file)
- **Stable color** per label (hash → color index, gak berubah tiap restart)
- **No external deps** (pure stdlib, ANSI codes doang)
- **Graceful shutdown** (Ctrl+C tutup semua fd dengan bersih)

## Cara kerja
Satu **cycle** itu satu loop pass:

1. **Auth \& snapshot** — load `state.player_id` dari persistent token, atau full re-auth (Supabase → SIWS challenge → ed25519 sign → verify). Ambil snapshot game via REST.
2. **Auto-recover** — kalo `player_id` None atau tile 0, reload snapshot dan skip cycle ini. Cegah silent no-op action.
3. **Onboarding check** — kalo `level < 5` ATAU `owned plots < 16` ATAU `gold < 200`, jalanin cycle sederhana (cuma potato, beli plot pertama, complete starter task). Auto-exit pas bootstrap kelar.
4. **Claim all phase** — claim starter task, complete order ("First Harvest", "Corn Crate", dll), claim completed job/quest. Order reward gede (+18-30k gold).

5. **Harvest phase** — cari semua tile yang siap, hit `/api/farm/harvest`. Skip tile mati (flag manual dari server).
6. **Plant phase** — whale-first selection dari `PREFERRED_CROPS`. Kalo seed inventory 0 dan gold cukup buat seed cost, beli dulu (`MAX_SEED_QTY=8`). Hoe tile kosong terus plant. Cap di `MAX_PLANT_PER_CYCLE=6`.
7. **Buy plot phase** — kalo `gold >= 200` dan masih ada unowned plot, beli 1 yang adjacent ke cluster owned (15% chance per cycle, harian kira-kira 14 plot).
8. **Pool contribute phase** — setiap `CLAIM_POOL_EVERY=5` cycle, hit `/api/rewards/farmer-pool/status`, hitung kontribusi per strategy `.env`, POST ke `/api/rewards/farmer-pool/contribute`. Skip kalo `status='paused'` atau `hasContributionToday=true`.
9. **Pool claim phase** — kalo `payoutReady=true` DAN `contributedClaimPowerToday > 0`, claim pool reward hari ini.
10. **Sleep** — pacing kayak manusia (`CYCLE_INTERVAL_MS` + jitter), dengan mode burst/AFK adaptif berdasarkan action count.

## Strategi Farmer's Pool (v2.9.4)

Pool ini bikin lo bisa burn gold + level + farm point jadi **claim power**, terus claim pool harian token FARM.

**Konstanta server (probed live):**

| Source | Konversi |
|--------|----------|
| Gold | 250.000g = 1 power |
| Farm point | 100pt = 1 power |
| Burnable level | 1 level = 3 power |

**Knob tuning (`.env`):**

| Variable | Default | Efek |
|----------|---------|------|
| `POOL_CONTRIBUTE_GOLD` | `true` | Spend gold jadi power (reversible) |
| `POOL_GOLD_RESERVE` | `250000` | Keep gold sejumlah ini (modal farming) |
| `POOL_MAX_GOLD_POWER` | `0` | Cap gold→power, `0`=unlimited (habis di atas reserve) |
| `POOL_CONTRIBUTE_LEVEL` | `true` | Burn accumulated level (irreversible!) |
| `POOL_MAX_LEVEL_BURN` | `0` | Cap level yang di-burn, `0`=semua burnable |
| `POOL_CONTRIBUTE_FP` | `true` | Spend farm point (irreversible!) |
| `POOL_MAX_FP_POWER` | `0` | Cap fp→power, `0`=unlimited (habis semua) |
| `CLAIM_POOL_EVERY` | `5` | Poll status pool tiap N cycle |
| `POOL_DEBUG` | `1` | Verbose per-cycle `[POOL]` log |

**Preset rekomendasi (default Dimzy):**

```env
POOL_CONTRIBUTE_GOLD=true
POOL_GOLD_RESERVE=250000          # keep modal farming
POOL_MAX_GOLD_POWER=0             # spend semua di atas reserve
POOL_CONTRIBUTE_LEVEL=true        # all-in
POOL_MAX_LEVEL_BURN=0
POOL_CONTRIBUTE_FP=true           # all-in
POOL_MAX_FP_POWER=0
```

**Preset konservatif (pemula / single high-value account):**

```env
POOL_GOLD_RESERVE=500000          # buffer lebih gede
POOL_MAX_GOLD_POWER=10            # cap gold power di 10 (= 2.5M gold)
POOL_MAX_LEVEL_BURN=0
POOL_CONTRIBUTE_FP=false          # jangan burn farm point
```

## Katalog tanaman

19 tanaman, 4 tier, diurutin dari ROI:

| Tier | Tanaman | Modal | Reward | Grow time |
|------|---------|-------|--------|-----------|
| **Fast** (5-140g) | potato, carrot, corn, tomato, onion | 5-50g | 15-140g | 45 detik - 5 menit |
| **Medium** (220-650g) | wheat, pumpkin, melon, cucumber | 100-220g | 220-650g | 8-15 menit |
| **Premium** (850-2600g) | strawberry, blueberry, pepper, eggplant | 350-900g | 850-2600g | 30-90 menit |
| **Whale** (4k-50k) | grape, watermelon, dragonfruit, pineapple, crystal_berry, starfruit | 1500-18000g | 4k-50k | 2-18 jam |

Default `PREFERRED_CROPS` itu whale-first dengan fallback lengkap. Buat main aman (cuma tier Fast):

```env
PREFERRED_CROPS=potato,carrot,corn,tomato,onion
```

## Referensi konfigurasi

Liat [`.env.example`](.env.example) buat list lengkap dengan anotasi. Variable kunci:

| Var | Default | Range | Efek |
|-----|---------|-------|------|
| `CYCLE_INTERVAL_MS` | `45000` | 30000-120000 | Pacing dasar antar cycle |
| `LONG_CROP_GROW_M` | `15` | 5-60 | Threshold long-crop (menit) |
| `ACTION_HUMAN_DELAY_MS` | `1500` | 500-5000 | Delay per action |
| `MAX_PLANT_PER_CYCLE` | `6` | 1-16 | Cap plant |
| `MAX_SEED_QTY` | `8` | 1-32 | Cap beli per call `buySeed` |
| `MAX_CONSECUTIVE_ERRORS` | `8` | 3-20 | Threshold bail |
| `DRY_RUN` | `false` | bool | Auth doang, gak ada game action |

## Troubleshooting

### `503 FarmTown is briefly down for maintenance`

Server lagi maintenance. Bot catat 503-nya, tidur 30 detik, retry. Gak perlu action apa-apa.

### `captcha_failed` di Supabase anon signup

VPS IP kena captcha. Fix (urut prioritas):
1. Set `SUPABASE_COOKIE` di `.env` (paste dari browser DevTools).
2. Set `RESIDENTIAL_PROXY_URL` ke residential proxy.
3. Set up Turnstile solver di `.env`:
   - **AntiCaptcha** (~$0.002/solve): `SOLVER_PROVIDER=anticaptcha` + `ANTICAPTCHA_API_KEY=...`
   - **2Captcha** (~$0.002/solve): `SOLVER_PROVIDER=2captcha` + `TWOCAPTCHA_API_KEY=...`
   - Set `SOLVER_PROVIDER=none` buat disable solving total (signup bakal gagal).

### `state.player_id` None / spam "no tiles" / "disconnected"

Server drop session. Auto-recover v2.9.2 handle ini di cycle berikutnya. Kalo masih terus, restart manual:

```bash
screen -X -S farmtown quit
screen -dmS farmtown bash -c "source venv/bin/activate && python3 -u bot.py --no-socket"
```

### Wallet gak ada gold dan gak bisa plant

Atau gold<5 (modal seed termurah) atau server pause seed store. Cek `state.gold` di log. Kalo seed store di-pause, sehebat apapun bot lo gak bisa bantu.

### `pool.payoutReady=true` tapi claim gak nge-fire

Belum contribute hari ini. Jalanin minimal satu contribute cycle dulu (default `POOL_CONTRIBUTE_GOLD=true`, jadi tinggal butuh gold > 250k).

### Status pool balikin `"Farmer's Pool is paused today."`

Toggle dari server. Admin pool pause. Gak ada yang bisa dilakuin — tunggu server unpause. Log `[POOL]` bakal nampilin `date=YYYY-MM-DD status=paused`.

## Development

```bash
# Live one-cycle dry run
DRY_RUN=true python3 bot.py --no-socket

# Trace satu REST call
DEBUG_NET=1 python3 bot.py --no-socket

# Probe status pool manual
python3 -c "from src import auth, net; import json; ..."
```

## Lisensi

MIT — liat [LICENSE](LICENSE).

## Disclaimer

Ini tool automation buat browser game. Pake dengan risiko lo sendiri — developer bisa aja ganti auth atau endpoint game-nya, banned akun yang pake automation, atau rate-limit IP lo. Bot ini didesain buat **mode aman** (gak ada exploit, gak ada race condition, gak ada concurrent harvest), tapi gak ada automation yang risk-free.

🌾 Happy farming.

---

## Changelog

### v1.0.0 (2026-06-22) — Rilis publik awal

Rilis GitHub pertama. Semua version string v2.x di dalam `bot.py` comment itu iterasi dev pra-rilis internal (sebelum repo ini ada). Feature parity sama internal v2.9.4:

- 🧠 Smart cycle (claim → harvest → plant whale-first → buy plots → pool contribute → pool claim)
- 🌱 Onboarding akun baru (auto-detect level<5 / plot<16 / gold<200)
- 💰 `PREFERRED_CROPS` whale-first (Dragonfruit → fallback Potato)
- 🐟 Farmer's Pool auto-contribute (gold-reserve / level-burn / fp-spend per-axis via `.env`)
- 🔁 Auto-recover waktu session drop (snapshot reload sebelum action)
- ⏱️ Pacing kayak manusia (cycle 45 detik, branch burst/AFK, jitter 200-800ms)

### History pra-rilis internal (gak ada di GitHub)

| Tag | Tanggal | Yang berubah |
|-----|---------|--------------|
| v2.6 | 2026-06-19 | Initial Python port (gantiin Node.js port yang ditinggal) |
| v2.7 | 2026-06-19 | Fix auth loop (token refresh, KeyError di walletSessionToken) |
| v2.8 | 2026-06-20 | Overhaul pacing (cycle 90s → 45s, jitter per crop tier) |
| v2.9 | 2026-06-21 | "Otak" — phase claim starter task + job + quest boss |
| v2.9.1 | 2026-06-22 | BUGFIX — snapshot loading + race `pick_for_timing` |
| v2.9.2 | 2026-06-22 | Auto-recover — deteksi `player_id=None`, reload snapshot |
| v2.9.3 | 2026-06-22 | Onboarding akun baru + `PREFERRED_CROPS` whale-first |
| v2.9.4 | 2026-06-22 | Pool auto-contribute + polling yang maintenance-tolerant |

Itu iterasi internal cepet di VPS, gak pernah di-commit. Versi external pertama itu **v1.0.0**.
