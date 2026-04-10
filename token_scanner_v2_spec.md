# Token Risk Scanner v2 — Technical Specification
# Target: AI coding agent (Claude Code, Cursor, Windsurf)
# Server: 204.168.146.44 via SSH

---

## WHAT WE'RE BUILDING

A web tool that takes a token contract address (Solana or Base), queries 4–5 free APIs in parallel,
and returns a single risk score 0–100 with a detailed breakdown across 6 categories.

The key architectural insight: we DON'T reimplement what existing services already do well.
For Solana, RugCheck.xyz already has the best token safety analysis in the ecosystem —
we call their API and enrich it with data they don't have (deployer wallet history via Helius,
market data via DexScreener). For Base, there's no RugCheck equivalent, so we build our own
checks using GoPlus + on-chain reads.

This replaces a v1 prototype. Delete /var/www/onchain-scanner/ and build from scratch.

---

## STACK

```
Server:       204.168.146.44 (SSH — ask user for password)
Runtime:      Python 3.11+, venv
Framework:    Flask (single process, threaded)
Frontend:     Single HTML file, no build step, no npm
Web server:   Nginx → reverse proxy port 80 to Flask :5000
Process:      systemd unit
Database:     None. Stateless. Each analysis is a fresh set of API calls.
```

Install path: `/var/www/token-scanner/`

### .env file
```
HELIUS_API_KEY=           # required — get free at dashboard.helius.dev
BASESCAN_API_KEY=         # optional — basescan.org, speeds up Base analysis
RUGCHECK_API_KEY=         # optional — rugcheck.xyz, works without it for basic reports
```

### Python deps (install in venv)
```
flask flask-cors requests python-dotenv web3 rugcheck
```

The `rugcheck` package is the official Python wrapper: `pip install rugcheck`.
It returns the same data as rugcheck.xyz website — risk score, holders, LP status,
mint/freeze authority, risks list — in one call.

---

## DATA SOURCES — WHAT CALLS WHAT

The core principle: **never compute what an API already returns**.

### For SOLANA tokens — 4 API calls total:

| # | Source | What we get | Cost |
|---|--------|-------------|------|
| 1 | **RugCheck API** (`rugcheck` pip package) | Risk score, risk reasons, mint/freeze authority status, top holders with %, LP status, rugged/not-rugged verdict, detected-at timestamp, social links | Free (pip wrapper, no key for basic) |
| 2 | **DexScreener** `GET /latest/dex/tokens/{mint}` | Price, volume 24h, liquidity USD, mcap, fdv, pair age, buy/sell counts, DEX name | Free, no key |
| 3 | **Helius Wallet API** `GET /v1/wallet/{deployer}/funded-by` | Who funded the deployer wallet (exchange? unknown wallet? mixer?) | Free tier, needs key |
| 4 | **Helius Enhanced Tx** `GET /v0/addresses/{deployer}/transactions?limit=50` | Deployer's transaction history — how many other tokens this wallet created | Free tier, needs key |

Optional 5th call: **Helius RPC** `getTokenLargestAccounts` — if RugCheck data is unavailable or incomplete, fall back to direct RPC for holder distribution.

### For BASE tokens — 5 API calls total:

| # | Source | What we get | Cost |
|---|--------|-------------|------|
| 1 | **GoPlus** `GET /api/v1/token_security/8453?contract_addresses={addr}` | Honeypot check, buy/sell tax, is_mintable, is_proxy, owner_address, transfer_pausable, holder list, LP holders | Free, no key |
| 2 | **DexScreener** `GET /latest/dex/tokens/{addr}` | Same as Solana — price, volume, liquidity, mcap | Free, no key |
| 3 | **Base RPC** `https://mainnet.base.org` — Web3 calls | name(), symbol(), totalSupply(), owner(), Transfer events (last 300 logs) | Free, ~5 req/s |
| 4 | **Basescan API** `module=contract&action=getsourcecode` | Contract verified?, source code → scan for mint function, proxy pattern, upgradeability | Free with key, 5 req/s |
| 5 | **Basescan API** `module=account&action=txlist&address={deployer}` | Deployer history — other contracts deployed, serial scammer detection | Same key |

If no Basescan key: skip steps 4–5, give neutral scores for those checks.

### GitHub (both chains, lowest priority)
`GET https://api.github.com/search/repositories?q={symbol}+{name}+crypto`
60 req/hour without key. Take top result only if >10 stars. This is a weak signal —
most memecoins have no GitHub and that's normal.

---

## FILE STRUCTURE

```
/var/www/token-scanner/
├── app.py              # Flask routes, job orchestration
├── solana_analyzer.py  # Solana: RugCheck + Helius enrichment
├── base_analyzer.py    # Base: GoPlus + RPC + Basescan
├── market_data.py      # DexScreener wrapper (shared by both chains)
├── social.py           # GitHub check (shared by both chains)
├── scorer.py           # Unified scoring engine
├── utils.py            # Address validation, retry logic, logging
├── templates/
│   └── index.html      # Frontend — single file, inline CSS/JS
├── .env
└── requirements.txt
```

---

## MODULE SPECS

### market_data.py

```python
def get_market_data(address: str, chain: str) -> dict | None
```

Call DexScreener. If multiple pairs exist, pick the one with highest liquidity.

Return:
```python
{
    "price_usd": float,
    "price_change_24h_pct": float,
    "volume_24h_usd": float,
    "liquidity_usd": float,
    "market_cap": float,
    "fdv": float,
    "pair_created_at": int,          # unix timestamp
    "pair_age_days": float,          # calculated
    "dex_name": str,
    "base_token_name": str,
    "base_token_symbol": str,
    "buys_24h": int,
    "sells_24h": int,
    "buy_sell_ratio": float,         # buys / sells
    "volume_to_liquidity": float,    # vol24h / liquidity — wash trading signal
    "volume_to_mcap": float,         # vol24h / mcap
    "has_website": bool,             # from DexScreener info.websites
    "has_socials": bool,             # from DexScreener info.socials
}
```

If DexScreener returns empty → return None. Token not traded on any DEX.

### solana_analyzer.py

```python
def analyze_solana(mint_address: str, helius_key: str, rugcheck_key: str = None) -> dict
```

**Step 1: RugCheck report** (primary source)

```python
from rugcheck import rugcheck
rc = rugcheck(mint_address)
```

Extract from RugCheck result:
- `rugged`: bool — has this token been marked as rugged
- `risk_score`: int — RugCheck's own risk score
- `risk_level`: str — their verdict
- `risks`: list — each risk with level (danger/warn/info) and description
- `mint_authority_enabled`: bool
- `freeze_authority_enabled`: bool
- `top_holders`: list — address, percent, is_locked
- `total_market_liquidity`: float
- `detected_at`: datetime

**Step 2: Deployer enrichment** (via Helius — data RugCheck doesn't provide)

Find deployer address: it's either in RugCheck data (creator) or from the earliest
transaction signature via Helius.

Then two Helius calls:

a) `GET https://api.helius.xyz/v1/wallet/{deployer}/funded-by?api-key=KEY`
   → Returns the original funding source. If it's a known exchange (Binance, Coinbase etc.),
   that's a positive signal. If unknown wallet → neutral. If mixer/tornado → red flag.

b) `GET https://api-mainnet.helius-rpc.com/v0/addresses/{deployer}/transactions?api-key=KEY&limit=50`
   → Parse deployer's transaction history. Count distinct token mints that appear
   in tokenTransfers where deployer is the sender of the first transfer (= token creator).
   If deployer created >3 tokens → serial deployer flag.
   If deployer created >10 tokens → almost certainly a serial scammer.

**Step 3: Holder enrichment** (if RugCheck holder data is thin)

`getTokenLargestAccounts` via Helius RPC — top 20 holders with exact balances.
`getTokenSupply` — total supply.
Calculate top1_pct, top5_pct, top10_pct.

Use Helius `POST /v1/wallet/batch-identity` on top 5 addresses to label them
(exchange, protocol, DEX pool, etc.). Exclude labeled exchange/pool addresses
from concentration calculations — tokens sitting on Binance aren't a risk signal.

Return:
```python
{
    # From RugCheck
    "rugcheck_score": int,
    "rugcheck_rugged": bool,
    "rugcheck_risks": [{"level": str, "description": str, "score": int}],
    "mint_authority": bool,
    "freeze_authority": bool,
    "lp_locked": bool,
    "lp_total_usd": float,

    # From Helius enrichment
    "deployer_address": str,
    "deployer_funded_by": str | None,        # "Binance" / "unknown wallet" / etc.
    "deployer_funded_by_type": str,          # "exchange" / "unknown" / "protocol"
    "deployer_token_count": int,
    "deployer_is_serial": bool,

    # Holder distribution
    "top1_pct": float,
    "top5_pct": float,
    "top10_pct": float,
    "top_holders": [{"address": str, "pct": float, "label": str | None}],
    "holder_count": int,                     # from RugCheck or DexScreener
}
```

### base_analyzer.py

```python
def analyze_base(contract_address: str, basescan_key: str = None) -> dict
```

**Step 1: GoPlus security scan** (primary source for Base)

```
GET https://api.gopluslabs.com/api/v1/token_security/8453?contract_addresses={addr}
```

GoPlus returns strings "0"/"1" for booleans — normalize everything to actual bool/float.

Extract:
- is_honeypot, buy_tax (float %), sell_tax (float %)
- is_mintable, is_proxy, is_open_source
- can_take_back_ownership, transfer_pausable, slippage_modifiable, trading_cooldown
- owner_address, creator_address
- holder_count, lp_holder_count
- holders array (top 10 with address, percent, is_locked, is_contract)

**Step 2: Contract analysis** (via Web3 + Basescan)

Web3 calls to contract:
- name(), symbol(), totalSupply(), decimals()
- Try owner() — if returns non-zero address → not renounced
- If owner() reverts → likely renounced or no owner function

If Basescan key available:
- `getsourcecode` → check contract_is_verified, scan source for:
  - "function mint" or "function _mint" (outside of constructor) → has_mint_function
  - "delegatecall" or "upgradeTo" → is_proxy
  - Count lines of code as complexity signal

**Step 3: Transfer pattern analysis** (via Web3 eth_getLogs)

Get last 300 Transfer events for the token contract.

From these calculate:
- unique_buyers (addresses that received tokens from non-zero)
- unique_sellers (addresses that sent tokens to non-zero)
- buyer_seller_ratio
- Suspicious dump: wallets that received tokens in the first 20% of events
  and then sent >70% of received amount in ≤3 outgoing transfers
- Coordinated buys: 3+ distinct wallets received tokens within same 60-second block range
- Whale dominance: single address responsible for >30% of all sell-side transfers

**Step 4: Deployer history** (via Basescan if key available)

Get deployer address from GoPlus creator_address or from first transaction.
```
GET https://api.basescan.org/api?module=account&action=txlist&address={deployer}&sort=asc
```
Filter for contract creation transactions. Count distinct contracts deployed.
Same serial deployer logic: >3 → flag, >10 → red flag.

Return:
```python
{
    # GoPlus security
    "is_honeypot": bool,
    "buy_tax_pct": float,
    "sell_tax_pct": float,
    "is_mintable": bool,
    "is_proxy": bool,
    "is_open_source": bool,
    "can_take_back_ownership": bool,
    "transfer_pausable": bool,
    "owner_address": str | None,
    "contract_renounced": bool,

    # Contract analysis
    "contract_verified": bool,
    "has_mint_function": bool,          # from source code scan

    # Holder distribution
    "top1_pct": float,
    "top5_pct": float,
    "top10_pct": float,
    "holder_count": int,
    "top_holders": [{"address": str, "pct": float, "is_locked": bool}],

    # Trading patterns
    "unique_buyers": int,
    "unique_sellers": int,
    "buyer_seller_ratio": float,
    "suspicious_dump_wallets": int,
    "coordinated_buy_clusters": int,
    "whale_sell_dominance_pct": float,

    # Deployer
    "deployer_address": str,
    "deployer_contract_count": int,
    "deployer_is_serial": bool,
}
```

### social.py

```python
def check_social(token_name: str, token_symbol: str) -> dict
```

GitHub search only. Don't scrape Twitter/Nitter — it breaks constantly.
Social links (website, twitter) are already in DexScreener response.

Search: `GET https://api.github.com/search/repositories?q={symbol}+{name}+crypto&sort=stars`
Accept top result only if stars > 10 (filter false matches for common words).

Return:
```python
{
    "github_found": bool,
    "github_url": str | None,
    "github_stars": int,
    "github_last_commit_days": int | None,
    "github_contributors": int,
    "github_active": bool,                 # last commit < 30 days
}
```

### scorer.py — Unified Scoring Engine

```python
def calculate_score(chain: str, market: dict|None, onchain: dict, social: dict) -> dict
```

The scorer doesn't know which APIs provided the data — it works with normalized fields.
Different chains produce slightly different data shapes, so the scorer handles missing fields
gracefully: if a field is None, that check gets a neutral score (not zero, not max).

#### Category 1: Liquidity & Market (25 points)

| Check | Max pts | Logic |
|-------|---------|-------|
| Token trades on a DEX | 5 | market data exists → 5, else 0 |
| Liquidity pool size | 7 | >$50K → 7, >$10K → 5, >$1K → 2, <$1K → 0 |
| Liquidity/mcap ratio | 5 | >15% → 5, >5% → 3, >1% → 1, else 0 |
| Volume authenticity | 5 | vol/liq ratio <5 → 5, <20 → 3, <50 → 1, >50 → 0 (wash signal) |
| Pair age | 3 | >30d → 3, >7d → 2, >1d → 1, <1d → 0 |

#### Category 2: Holder Distribution (20 points)

| Check | Max pts | Logic |
|-------|---------|-------|
| Top 1 holder concentration | 7 | <5% → 7, <15% → 5, <30% → 2, >30% → 0. Exclude exchanges/pools from calc. |
| Top 10 concentration | 7 | <30% → 7, <50% → 5, <70% → 2, >70% → 0 |
| Number of holders | 6 | >1000 → 6, >200 → 4, >50 → 2, <50 → 0 |

#### Category 3: Contract Security (20 points)

| Check | Max pts | Logic |
|-------|---------|-------|
| Not a honeypot | 7 | confirmed not honeypot → 7, unknown → 3, honeypot → 0 |
| No dangerous mint function | 4 | mint authority revoked / no mint → 4, active mint → 0 |
| Low tax | 4 | both <3% → 4, <10% → 2, ≥10% → 0 |
| Ownership safe | 3 | renounced → 3, active owner → 1 |
| No freeze authority (Solana) / No pause (Base) | 2 | disabled → 2, active → 0 |

For Solana: use RugCheck risks to fill these. If a RugCheck risk has level "danger" and
mentions "mint authority" → mint_authority = True, etc.

If security data unavailable → give 10/20 (neutral).

#### Category 4: Trading Patterns (15 points)

| Check | Max pts | Logic |
|-------|---------|-------|
| No suspicious dump wallets | 5 | 0 found → 5, 1 → 2, 2+ → 0 |
| No coordinated buy clusters | 4 | 0 → 4, 1 → 2, 2+ → 0 |
| Buyer/seller balance | 3 | ratio 0.3–3.0 → 3, else → 0 |
| No whale sell dominance | 3 | <25% → 3, <50% → 1, >50% → 0 |

For Solana: RugCheck doesn't provide this granularity. If we only have RugCheck data
(no parsed transactions), give 8/15 (neutral) for this category.

#### Category 5: Deployer Reputation (15 points)

| Check | Max pts | Logic |
|-------|---------|-------|
| Token age | 3 | >60d → 3, >14d → 2, >3d → 1, <3d → 0 |
| Deployer not serial | 5 | ≤2 tokens → 5, 3–5 → 2, >5 → 0 |
| Deployer funding traceable | 4 | funded from known exchange → 4, known protocol → 3, unknown → 1 |
| RugCheck verdict (Solana) / GoPlus flags (Base) | 3 | clean → 3, warnings → 1, rugged/honeypot → 0 |

#### Category 6: Social & Dev (5 points — bonus only)

| Check | Max pts | Logic |
|-------|---------|-------|
| GitHub repo exists and active | 3 | active + >50 stars → 3, exists → 1, none → 0 |
| Website/socials present | 2 | both → 2, one → 1, none → 0 |

#### Total: 100 points

Risk levels:
- **75–100**: `LOW` (green) — Passed standard checks. Not a guarantee of safety.
- **50–74**: `MEDIUM` (yellow) — Some concerns. Research further before entering.
- **25–49**: `HIGH` (orange) — Multiple red flags. High probability of loss.
- **0–24**: `CRITICAL` (red) — Extreme danger signals. Almost certainly a scam.

#### Output structure:
```python
{
    "total_score": int,
    "risk_level": str,
    "categories": {
        "liquidity": {"score": int, "max": 25, "checks": [{"name": str, "score": int, "max": int, "detail": str}]},
        "holders":   {"score": int, "max": 20, "checks": [...]},
        "security":  {"score": int, "max": 20, "checks": [...]},
        "trading":   {"score": int, "max": 15, "checks": [...]},
        "deployer":  {"score": int, "max": 15, "checks": [...]},
        "social":    {"score": int, "max": 5,  "checks": [...]},
    },
    "red_flags": [str],              # human-readable critical issues
    "green_flags": [str],            # human-readable positive signals
}
```

Red flags = any check that scored 0 where max ≥ 4.
Green flags = any check that scored max.

---

## APP.PY — Orchestration

### Routes

```
GET  /                  → serve index.html
POST /analyze           → start analysis job, return {"job_id": uuid}
GET  /status/<job_id>   → return progress and result
```

### POST /analyze

Body: `{"address": "...", "chain": "solana" | "base"}`

Validation:
- Solana address: base58, 32–44 chars, no 0x prefix
- Base address: hex, starts with 0x, 42 chars total
- If ambiguous: check if starts with 0x → Base, else → Solana

Response: `{"job_id": "uuid4"}`

### Job execution (background thread)

Jobs stored in-memory dict: `jobs[job_id] = {"status", "progress", "step", "result", "error"}`

Execution steps with progress %:

```
 0%  Validate address
 5%  [parallel start] DexScreener + RugCheck/GoPlus
35%  Market data received
50%  Security/holder data received
55%  Deployer analysis (Helius or Basescan)
75%  Deployer data received
80%  Social check (GitHub)
85%  Social data received
90%  Calculate risk score
95%  Compile final result
100% Done
```

**CRITICAL: run DexScreener and the primary security API (RugCheck or GoPlus) in parallel**
using `concurrent.futures.ThreadPoolExecutor`. These are the two slowest calls and they're
independent. This cuts total analysis time from ~15s to ~8s.

If any single module fails → catch exception, log it, set that module's data to None,
continue with remaining modules. The scorer handles None gracefully.
NEVER crash the whole analysis because one API timed out.

### GET /status/<job_id>

```python
{
    "status": "running" | "completed" | "error",
    "progress": 0–100,
    "current_step": "Analyzing holder distribution...",
    "result": null | { ... full result ... },
    "error": null | "Error message"
}
```

### Final result object

```python
{
    "token": {
        "name": str,
        "symbol": str,
        "chain": str,
        "address": str,
    },
    "market": { ... } | null,        # from market_data.py
    "onchain": { ... },              # from solana_analyzer or base_analyzer
    "social": { ... },               # from social.py
    "risk": { ... },                 # from scorer.py
    "data_sources": [str],           # ["RugCheck", "DexScreener", "Helius", ...]
    "analysis_time_sec": float,
    "timestamp": int,
}
```

---

## FRONTEND — templates/index.html

Single HTML file. Everything inline — CSS, JS, no external deps except Google Fonts.

### Visual design

Font: `JetBrains Mono` from Google Fonts (sharper than IBM Plex for data-heavy UI).
Dark theme, high contrast for readability.

```
Background:       #06090f
Card background:  #0c1018
Card border:      #1a1f2e
Primary text:     #e2e8f0
Secondary text:   #64748b
Accent green:     #10b981
Warning amber:    #f59e0b
Danger red:       #ef4444
Critical red:     #dc2626
Info blue:        #3b82f6
```

### Page structure

**Header bar**: "TOKEN RISK SCANNER" + "v2" badge + "Solana & Base" subtitle

**Input section**:
- Full-width input: placeholder "Paste token address (Solana mint or Base 0x...)"
- Auto-detect chain from address format. Show detected chain as small badge next to input.
- Also allow manual chain override: two small toggle buttons "SOL" / "BASE"
- Big green "SCAN" button
- Below input: 3 example addresses as clickable chips (one Solana, one Base, one known rug)

**Loading state**:
- Circular progress indicator with % in center
- Current step text: "Querying RugCheck...", "Fetching market data...", etc.
- Elapsed time counter
- Pulsing dot animation

**Results — Summary header**:
- Left: Large circular score gauge (color-coded), risk level text below
- Center: Token name, symbol, chain badge, contract address (truncated, click to copy)
- Right: Price, 24h change (green/red), market cap, volume, liquidity — from DexScreener

**Results — 6 category cards** (3x2 grid on desktop, 1 column on mobile):

Each card:
- Category name + score as "17/20" with thin progress bar underneath
- Color of progress bar matches score: green >75%, yellow >50%, orange >25%, red ≤25%
- Inside: list of individual checks, each with ✅ (scored max) or ⚠️ (partial) or 🔴 (scored 0)
- Each check: name + short detail text + score

**Results — Flags section**:
- Two columns: 🔴 Red Flags (left) | 🟢 Green Flags (right)
- Each flag is one sentence explaining the issue/positive signal

**Results — Detailed data panels** (collapsible, closed by default):

Panel 1: "Top Holders" — table: rank, address (short + copy), %, label (Exchange/Pool/Unknown)
Panel 2: "Security Checks" — GoPlus or RugCheck details as checklist
Panel 3: "Deployer" — address, funded by, # tokens deployed, serial flag
Panel 4: "Market" — full DexScreener data as key-value table
Panel 5: "Raw JSON" — prettified full result for debugging

**Footer**: "Data from RugCheck, DexScreener, GoPlus, Helius" with links. Disclaimer text.

### Frontend behavior

- Poll `/status/<job_id>` every 1.5 seconds during analysis
- Smooth progress bar transitions (CSS transition on width)
- On error: show toast notification with error message, don't clear the page
- Results stay on page until new analysis starts
- All addresses: click to copy to clipboard, show brief "Copied!" tooltip
- Numbers: prices < $0.01 show up to 8 decimals, else 2. Percentages always 1 decimal.
- Responsive: works on mobile (single column layout below 768px)

---

## UTILS.PY — Shared Utilities

```python
def validate_address(address: str) -> tuple[str, str]:
    """Returns (normalized_address, chain) or raises ValueError"""

def retry_request(url, max_retries=3, backoff=2, timeout=10) -> requests.Response:
    """GET with exponential backoff. Raises after all retries fail."""

def retry_post(url, json_data, max_retries=3, backoff=2, timeout=10) -> requests.Response:
    """POST with retry."""

def shorten_address(address: str, chars=6) -> str:
    """0x1234...abcd"""

def setup_logging() -> logging.Logger:
    """Log to /var/log/token-scanner.log + stdout"""
```

All API calls MUST use retry_request/retry_post instead of raw requests.get/post.
Default timeout: 10 seconds per request. Helius can be slow — use 15s for Helius calls.

---

## ERROR HANDLING — NON-NEGOTIABLE RULES

1. **No module failure crashes the analysis.** If RugCheck is down → skip, use Helius RPC
   as fallback for holder data, give neutral security scores.

2. **GoPlus returns weird types.** Their API returns `"1"` and `"0"` as strings, not bools.
   Also returns `""` for missing data. Normalize everything in the parser:
   ```python
   def goplus_bool(val) -> bool | None:
       if val in ("1", 1, True): return True
       if val in ("0", 0, False): return False
       return None
   ```

3. **RugCheck might not have data for new tokens.** The `rugcheck` pip package may throw
   or return empty data. Wrap in try/except, fall back to Helius RPC.

4. **Rate limits.** Helius free tier: 10 req/s. DexScreener: ~30 req/min. GoPlus: ~10 req/s.
   Our analysis makes ≤6 total calls per token — well within all limits.

5. **Log everything.** Every API call: log URL (mask API key), status code, response time.
   Every error: log full traceback. File: `/var/log/token-scanner.log`

---

## DEPLOYMENT — EXACT STEPS FOR THE AGENT

```bash
# 1. Connect
ssh root@204.168.146.44
# (agent asks user for password)

# 2. System deps
apt update && apt install -y python3 python3-pip python3-venv nginx

# 3. Clean old version
rm -rf /var/www/onchain-scanner/
systemctl stop onchain-scanner 2>/dev/null || true
systemctl disable onchain-scanner 2>/dev/null || true

# 4. Create project
mkdir -p /var/www/token-scanner/templates
cd /var/www/token-scanner
python3 -m venv venv
source venv/bin/activate
pip install flask flask-cors requests python-dotenv web3 rugcheck

# 5. Write all files (app.py, solana_analyzer.py, base_analyzer.py,
#    market_data.py, social.py, scorer.py, utils.py, templates/index.html)

# 6. Create .env — ASK USER for Helius API key
cat > .env << 'EOF'
HELIUS_API_KEY=<ask_user>
BASESCAN_API_KEY=<ask_user_optional>
EOF

# 7. Systemd service
cat > /etc/systemd/system/token-scanner.service << 'EOF'
[Unit]
Description=Token Risk Scanner v2
After=network.target

[Service]
User=root
WorkingDirectory=/var/www/token-scanner
EnvironmentFile=/var/www/token-scanner/.env
ExecStart=/var/www/token-scanner/venv/bin/python app.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# 8. Nginx config
cat > /etc/nginx/sites-available/token-scanner << 'EOF'
server {
    listen 80;
    server_name _;

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 120s;
        proxy_connect_timeout 10s;
    }
}
EOF

ln -sf /etc/nginx/sites-available/token-scanner /etc/nginx/sites-enabled/
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx

# 9. Start
systemctl daemon-reload
systemctl enable token-scanner
systemctl start token-scanner

# 10. Verify
sleep 3
curl -s http://localhost/ | head -5
# Should return HTML

# 11. Test Solana token (PUMP)
curl -s -X POST http://localhost/analyze \
  -H "Content-Type: application/json" \
  -d '{"address": "FjFKqUCnPyiqVgf7gKPTDYKBw5CjCvEi2kXFoo1pump", "chain": "solana"}'

# 12. Test Base token (AIXBT)
curl -s -X POST http://localhost/analyze \
  -H "Content-Type: application/json" \
  -d '{"address": "0x4f9fd6be4a90f2620860d680c0d4d5fb53d1a825", "chain": "base"}'

# 13. Print result
echo "✅ Token Risk Scanner v2 live at http://204.168.146.44"
```

---

## POST-DEPLOYMENT VERIFICATION

Test these scenarios manually:

1. **Solana token with known rug** — should score 0–24 CRITICAL
2. **AIXBT on Base** — should score 50+ (established token)
3. **Invalid address** — should return error 400, not crash
4. **Made-up address with no DexScreener data** — should still return partial result
5. **Check /var/log/token-scanner.log** — should have entries for all API calls

---

## THINGS THAT WILL SAVE DEBUGGING TIME

1. The `rugcheck` Python package returns a rich object. Print it once to understand the structure
   before writing extraction code. Don't guess field names.

2. GoPlus API returns nested JSON: `result -> {address_lowercase} -> fields`.
   The address key is always lowercase. Normalize your input address to lowercase before lookup.

3. DexScreener returns an array of pairs. There can be 0 (not listed), 1, or 20+ pairs
   for a single token. ALWAYS pick the pair with max liquidity. Don't use the first one blindly.

4. Helius `funded-by` endpoint might return a chain of wallets. Take the final one in the chain
   (the original source, not intermediaries). Use `identity` endpoint on that wallet to check
   if it's a known exchange.

5. `web3.py` calls to Base RPC (`mainnet.base.org`) are slow (~2-3s per call). Batch them
   or use multicall where possible. At minimum, run them in parallel with other API calls.

6. The frontend polls /status every 1.5s. Make sure the Flask app runs threaded=True
   so polling requests don't block the analysis thread:
   ```python
   app.run(host="0.0.0.0", port=5000, threaded=True)
   ```

7. Address format detection: if it starts with "0x" and is 42 chars → Base.
   If it's 32-44 chars of base58 (alphanumeric, no 0/O/I/l) → Solana.
   If it matches neither → error.
