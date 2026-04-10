"""
scorer.py — Unified Scoring Engine
Missing or degraded upstream data stays conservative and never earns "safe" points.
"""


def calculate_score(chain: str, market: dict | None, onchain: dict, social: dict) -> dict:
    market = market or {}
    onchain = onchain or {}
    social = social or {}
    source_status = _merge_source_status(market, onchain, social)

    categories = {}
    red_flags = []
    green_flags = []

    # ── Category 1: Liquidity & Market (25 points) ───────────────────────
    checks = []
    market_status = _source(source_status, "dexscreener")
    pair_found = bool(market.get("_pair_found"))

    if pair_found:
        checks.append(_check("DEX listing", 5, 5, "Token is listed on a DEX"))
        green_flags.append("Token is actively traded on a DEX")

        liq = market.get("liquidity_usd")
        if liq is None:
            checks.append(_check("Liquidity pool", 2, 7, "Unavailable"))
        elif liq > 50000:
            checks.append(_check("Liquidity pool", 7, 7, f"${_fmt(liq)} liquidity"))
            green_flags.append(f"Strong liquidity: ${_fmt(liq)}")
        elif liq > 10000:
            checks.append(_check("Liquidity pool", 5, 7, f"${_fmt(liq)} liquidity"))
        elif liq > 1000:
            checks.append(_check("Liquidity pool", 2, 7, f"${_fmt(liq)} liquidity (low)"))
        else:
            checks.append(_check("Liquidity pool", 0, 7, f"${_fmt(liq or 0)} liquidity (very low)"))
            red_flags.append(f"Dangerously low liquidity: ${_fmt(liq or 0)}")

        mcap = market.get("market_cap")
        if mcap and liq:
            ratio = (liq / mcap) * 100
            if ratio > 15:
                checks.append(_check("Liq/MCap ratio", 5, 5, f"{ratio:.1f}%"))
                green_flags.append(f"Healthy liquidity/MCap ratio: {ratio:.1f}%")
            elif ratio > 5:
                checks.append(_check("Liq/MCap ratio", 3, 5, f"{ratio:.1f}%"))
            elif ratio > 1:
                checks.append(_check("Liq/MCap ratio", 1, 5, f"{ratio:.1f}%"))
            else:
                checks.append(_check("Liq/MCap ratio", 0, 5, f"{ratio:.1f}% (dangerous)"))
                red_flags.append(f"Low liquidity vs market cap: {ratio:.1f}%")
        else:
            checks.append(_check("Liq/MCap ratio", 1, 5, "Unavailable"))

        vol_liq = market.get("volume_to_liquidity")
        if vol_liq is None:
            checks.append(_check("Volume authenticity", 2, 5, "Unavailable"))
        elif vol_liq < 5:
            checks.append(_check("Volume authenticity", 5, 5, f"Vol/Liq ratio: {vol_liq:.1f}x"))
            green_flags.append("No wash trading signals")
        elif vol_liq < 20:
            checks.append(_check("Volume authenticity", 3, 5, f"Vol/Liq ratio: {vol_liq:.1f}x"))
        elif vol_liq < 50:
            checks.append(_check("Volume authenticity", 1, 5, f"Vol/Liq ratio: {vol_liq:.1f}x (elevated)"))
        else:
            checks.append(_check("Volume authenticity", 0, 5, f"Vol/Liq ratio: {vol_liq:.1f}x (wash signal)"))
            red_flags.append(f"Possible wash trading: Vol/Liq ratio {vol_liq:.1f}x")

        age = market.get("pair_age_days")
        if age is None:
            checks.append(_check("Pair age", 1, 3, "Unknown"))
        elif age > 30:
            checks.append(_check("Pair age", 3, 3, f"{age:.0f} days"))
        elif age > 7:
            checks.append(_check("Pair age", 2, 3, f"{age:.0f} days"))
        elif age > 1:
            checks.append(_check("Pair age", 1, 3, f"{age:.1f} days"))
        else:
            checks.append(_check("Pair age", 0, 3, f"{age:.1f} days (very new)"))
    else:
        market_error = market_status.get("status") in {"error", "missing", "unknown"}
        if market_error:
            checks.extend([
                _check("DEX listing", 2, 5, "Market data unavailable"),
                _check("Liquidity pool", 2, 7, "Unavailable"),
                _check("Liq/MCap ratio", 1, 5, "Unavailable"),
                _check("Volume authenticity", 2, 5, "Unavailable"),
                _check("Pair age", 1, 3, "Unavailable"),
            ])
        else:
            checks.extend([
                _check("DEX listing", 0, 5, "No pair found on selected chain"),
                _check("Liquidity pool", 0, 7, "No active pool found"),
                _check("Liq/MCap ratio", 0, 5, "No DEX market data"),
                _check("Volume authenticity", 0, 5, "No DEX market data"),
                _check("Pair age", 0, 3, "No pair found"),
            ])
            red_flags.append("Token has no DEX listing on the selected chain")

    categories["liquidity"] = {"score": sum(c["score"] for c in checks), "max": 25, "checks": checks}

    # ── Category 2: Holder Distribution (20 points) ──────────────────────
    checks = []
    top1 = onchain.get("top1_pct")
    top10 = onchain.get("top10_pct")
    holder_count = onchain.get("holder_count")

    if top1 is None:
        checks.append(_check("Top holder", 2, 7, "Unknown"))
    elif top1 < 5:
        checks.append(_check("Top holder", 7, 7, f"{top1:.1f}%"))
        green_flags.append(f"No single whale dominates: top holder {top1:.1f}%")
    elif top1 < 15:
        checks.append(_check("Top holder", 5, 7, f"{top1:.1f}%"))
    elif top1 < 30:
        checks.append(_check("Top holder", 2, 7, f"{top1:.1f}% (high)"))
        red_flags.append(f"Single holder controls {top1:.1f}% of supply")
    else:
        checks.append(_check("Top holder", 0, 7, f"{top1:.1f}% (critical)"))
        red_flags.append(f"CRITICAL: single holder controls {top1:.1f}%")

    if top10 is None:
        checks.append(_check("Top 10 holders", 2, 7, "Unknown"))
    elif top10 < 30:
        checks.append(_check("Top 10 holders", 7, 7, f"{top10:.1f}%"))
        green_flags.append(f"Well distributed: top 10 hold {top10:.1f}%")
    elif top10 < 50:
        checks.append(_check("Top 10 holders", 5, 7, f"{top10:.1f}%"))
    elif top10 < 70:
        checks.append(_check("Top 10 holders", 2, 7, f"{top10:.1f}% (concentrated)"))
        red_flags.append(f"Top 10 holders control {top10:.1f}%")
    else:
        checks.append(_check("Top 10 holders", 0, 7, f"{top10:.1f}% (critical)"))
        red_flags.append(f"CRITICAL: top 10 control {top10:.1f}%")

    if holder_count is None:
        checks.append(_check("Holder count", 2, 6, "Unknown"))
    elif holder_count > 1000:
        checks.append(_check("Holder count", 6, 6, f"{holder_count:,}"))
        green_flags.append(f"Good distribution: {holder_count:,} holders")
    elif holder_count > 200:
        checks.append(_check("Holder count", 4, 6, f"{holder_count:,}"))
    elif holder_count > 50:
        checks.append(_check("Holder count", 2, 6, f"{holder_count:,} (low)"))
    else:
        checks.append(_check("Holder count", 0, 6, f"{holder_count or 0} (very few)"))
        if holder_count is not None:
            red_flags.append(f"Very few holders: {holder_count}")

    categories["holders"] = {"score": sum(c["score"] for c in checks), "max": 20, "checks": checks}

    # ── Category 3: Contract Security (20 points) ────────────────────────
    checks = []

    if chain == "solana":
        rugged = onchain.get("rugcheck_rugged")
        mint = onchain.get("mint_authority")
        freeze = onchain.get("freeze_authority")
        rugcheck_status = _source(source_status, "rugcheck")

        if rugged is None:
            detail = "RugCheck unavailable" if rugcheck_status.get("status") != "ok" else "Unknown"
            checks.append(_check("Not a honeypot/rug", 2, 7, detail))
        elif not rugged:
            checks.append(_check("Not a honeypot/rug", 7, 7, "RugCheck: not rugged"))
            green_flags.append("Token is not flagged as rugged")
        else:
            checks.append(_check("Not a honeypot/rug", 0, 7, "RUGGED by RugCheck"))
            red_flags.append("RUGGED: RugCheck flagged this token")

        if mint is None:
            checks.append(_check("No mint authority", 1, 4, "Unknown"))
        elif not mint:
            checks.append(_check("No mint authority", 4, 4, "Revoked"))
            green_flags.append("Mint authority revoked")
        else:
            checks.append(_check("No mint authority", 0, 4, "ACTIVE"))
            red_flags.append("Mint authority active — supply can be inflated")

        checks.append(_check("Low tax", 2, 4, "N/A (Solana)"))

        if rugged is None:
            checks.append(_check("Ownership safe", 1, 3, "Unknown"))
        else:
            checks.append(_check("Ownership safe", 3, 3, "Checked via RugCheck"))

        if freeze is None:
            checks.append(_check("No freeze authority", 1, 2, "Unknown"))
        elif not freeze:
            checks.append(_check("No freeze authority", 2, 2, "Revoked"))
        else:
            checks.append(_check("No freeze authority", 0, 2, "ACTIVE"))
            red_flags.append("Freeze authority active — tokens can be frozen")
    else:
        honeypot = onchain.get("is_honeypot")
        mintable = _resolve_mintable(onchain)
        buy_tax = onchain.get("buy_tax_pct")
        sell_tax = onchain.get("sell_tax_pct")
        renounced = onchain.get("contract_renounced")
        pausable = onchain.get("transfer_pausable")

        if honeypot is None:
            checks.append(_check("Not a honeypot", 2, 7, "Unknown"))
        elif not honeypot:
            checks.append(_check("Not a honeypot", 7, 7, "Confirmed safe"))
            green_flags.append("Contract is not a honeypot")
        else:
            checks.append(_check("Not a honeypot", 0, 7, "HONEYPOT DETECTED"))
            red_flags.append("HONEYPOT: you can buy but cannot sell")

        if mintable is None:
            checks.append(_check("No mint function", 1, 4, "Unknown"))
        elif not mintable:
            checks.append(_check("No mint function", 4, 4, "Not mintable"))
            green_flags.append("No mint function — supply cannot be inflated")
        else:
            checks.append(_check("No mint function", 0, 4, "MINTABLE"))
            red_flags.append("Mintable token — owner can create unlimited supply")

        if buy_tax is None and sell_tax is None:
            checks.append(_check("Low tax", 2, 4, "Unknown"))
        else:
            buy_tax = buy_tax or 0
            sell_tax = sell_tax or 0
            max_tax = max(buy_tax, sell_tax)
            if max_tax < 3:
                checks.append(_check("Low tax", 4, 4, f"Buy {buy_tax:.1f}% / Sell {sell_tax:.1f}%"))
            elif max_tax < 10:
                checks.append(_check("Low tax", 2, 4, f"Buy {buy_tax:.1f}% / Sell {sell_tax:.1f}%"))
            else:
                checks.append(_check("Low tax", 0, 4, f"Buy {buy_tax:.1f}% / Sell {sell_tax:.1f}%"))
                red_flags.append(f"High taxes: buy {buy_tax:.1f}% / sell {sell_tax:.1f}%")

        if renounced is None:
            checks.append(_check("Ownership safe", 1, 3, "Unknown"))
        elif renounced:
            checks.append(_check("Ownership safe", 3, 3, "Renounced"))
            green_flags.append("Contract ownership renounced")
        else:
            checks.append(_check("Ownership safe", 1, 3, "Active owner"))

        if pausable is None:
            checks.append(_check("No transfer pause", 1, 2, "Unknown"))
        elif not pausable:
            checks.append(_check("No transfer pause", 2, 2, "Not pausable"))
        else:
            checks.append(_check("No transfer pause", 0, 2, "PAUSABLE"))
            red_flags.append("Transfers can be paused by owner")

    categories["security"] = {"score": sum(c["score"] for c in checks), "max": 20, "checks": checks}

    # ── Category 4: Trading Patterns (15 points) ─────────────────────────
    checks = []
    buyers = onchain.get("unique_buyers")
    sellers = onchain.get("unique_sellers")
    dumps = onchain.get("suspicious_dump_wallets")
    clusters = onchain.get("coordinated_buy_clusters")
    bs_ratio = onchain.get("buyer_seller_ratio")
    whale = onchain.get("whale_sell_dominance_pct")

    if buyers is None and sellers is None and dumps is None and clusters is None and bs_ratio is None and whale is None:
        checks.extend([
            _check("No dump wallets", 2, 5, "Trading data unavailable"),
            _check("No coord. buys", 1, 4, "Trading data unavailable"),
            _check("Buyer/seller balance", 1, 3, "Trading data unavailable"),
            _check("No whale dominance", 1, 3, "Trading data unavailable"),
        ])
    elif (buyers or 0) + (sellers or 0) == 0:
        checks.extend([
            _check("No dump wallets", 3, 5, "No recent activity"),
            _check("No coord. buys", 2, 4, "No recent activity"),
            _check("Buyer/seller balance", 1, 3, "No recent activity"),
            _check("No whale dominance", 1, 3, "No recent activity"),
        ])
    else:
        if dumps is None:
            checks.append(_check("No dump wallets", 2, 5, "Unknown"))
        elif dumps == 0:
            checks.append(_check("No dump wallets", 5, 5, "None detected"))
        elif dumps == 1:
            checks.append(_check("No dump wallets", 2, 5, "1 found"))
            red_flags.append("Suspicious dump wallet detected")
        else:
            checks.append(_check("No dump wallets", 0, 5, f"{dumps} found"))
            red_flags.append(f"{dumps} dump wallets — possible coordinated exit")

        if clusters is None:
            checks.append(_check("No coord. buys", 1, 4, "Unknown"))
        elif clusters == 0:
            checks.append(_check("No coord. buys", 4, 4, "None detected"))
        elif clusters == 1:
            checks.append(_check("No coord. buys", 2, 4, "1 cluster"))
            red_flags.append("Coordinated buying detected")
        else:
            checks.append(_check("No coord. buys", 0, 4, f"{clusters} clusters"))
            red_flags.append(f"Multiple coordinated buy clusters ({clusters})")

        if bs_ratio is None:
            checks.append(_check("Buyer/seller balance", 1, 3, "Unknown"))
        elif 0.3 <= bs_ratio <= 3.0:
            checks.append(_check("Buyer/seller balance", 3, 3, f"Ratio: {bs_ratio:.2f}"))
        else:
            checks.append(_check("Buyer/seller balance", 0, 3, f"Ratio: {bs_ratio:.2f} (imbalanced)"))

        if whale is None:
            checks.append(_check("No whale dominance", 1, 3, "Unknown"))
        elif whale < 25:
            checks.append(_check("No whale dominance", 3, 3, f"{whale:.1f}%"))
        elif whale < 50:
            checks.append(_check("No whale dominance", 1, 3, f"{whale:.1f}%"))
            red_flags.append(f"Single whale: {whale:.1f}% of sells")
        else:
            checks.append(_check("No whale dominance", 0, 3, f"{whale:.1f}% (critical)"))
            red_flags.append(f"CRITICAL: whale controls {whale:.1f}% of sells")

    categories["trading"] = {"score": sum(c["score"] for c in checks), "max": 15, "checks": checks}

    # ── Category 5: Deployer Reputation (15 points) ──────────────────────
    checks = []

    age = onchain.get("token_age_days")
    age_conf = onchain.get("token_age_confidence") or 0.0
    if age is None and pair_found:
        age = market.get("pair_age_days")
        age_conf = 0.7 if age is not None else 0.0

    if age is None:
        checks.append(_check("Token age", 1, 3, "Unknown"))
    elif age_conf < 0.6:
        checks.append(_check("Token age", 1, 3, f"{age:.1f} days (heuristic)"))
    elif age > 60:
        checks.append(_check("Token age", 3, 3, f"{age:.0f} days"))
        green_flags.append(f"Established token: {age:.0f} days")
    elif age > 14:
        checks.append(_check("Token age", 2, 3, f"{age:.0f} days"))
    elif age > 3:
        checks.append(_check("Token age", 1, 3, f"{age:.1f} days"))
    else:
        checks.append(_check("Token age", 0, 3, f"{age:.1f} days (very new)"))
        red_flags.append(f"Very new token: {age:.1f} days old")

    token_count = onchain.get("deployer_token_count")
    if token_count is None:
        token_count = onchain.get("deployer_contract_count")
    deployer_conf = onchain.get("deployer_confidence") or 0.0
    if token_count is None:
        checks.append(_check("Deployer not serial", 2, 5, "Unknown"))
    elif deployer_conf < 0.6:
        checks.append(_check("Deployer not serial", 2, 5, f"{token_count} other tokens (heuristic deployer)"))
    elif token_count <= 2:
        checks.append(_check("Deployer not serial", 5, 5, f"{token_count} other tokens"))
        green_flags.append("Deployer is not a serial token creator")
    elif token_count <= 5:
        checks.append(_check("Deployer not serial", 2, 5, f"{token_count} other tokens"))
        red_flags.append(f"Deployer created {token_count} other tokens")
    else:
        checks.append(_check("Deployer not serial", 0, 5, f"{token_count} tokens (serial)"))
        red_flags.append(f"SERIAL DEPLOYER: {token_count} tokens — high scam risk")

    funded_type = onchain.get("deployer_funded_by_type", "unknown")
    funded_by = onchain.get("deployer_funded_by")
    if funded_type == "exchange":
        checks.append(_check("Funding traceable", 4, 4, f"From {funded_by}"))
        green_flags.append(f"Deployer funded from {funded_by}")
    elif funded_type == "protocol":
        checks.append(_check("Funding traceable", 3, 4, f"From {funded_by}"))
    elif funded_by:
        checks.append(_check("Funding traceable", 1, 4, "Unknown source"))
    else:
        checks.append(_check("Funding traceable", 1, 4, "No data"))

    if chain == "solana":
        rugcheck_status = _source(source_status, "rugcheck")
        rugged = onchain.get("rugcheck_rugged")
        rc_score = onchain.get("rugcheck_score")
        if rugcheck_status.get("status") != "ok" or rugged is None or rc_score is None:
            checks.append(_check("Safety verdict", 1, 3, "RugCheck unavailable"))
        elif not rugged and rc_score < 500:
            checks.append(_check("Safety verdict", 3, 3, "RugCheck: clean"))
        elif not rugged:
            checks.append(_check("Safety verdict", 1, 3, "RugCheck: warnings"))
        else:
            checks.append(_check("Safety verdict", 0, 3, "RugCheck: RUGGED"))
    else:
        goplus_status = _source(source_status, "goplus")
        honeypot = onchain.get("is_honeypot")
        take_back = onchain.get("can_take_back_ownership")
        if goplus_status.get("status") != "ok" or honeypot is None:
            checks.append(_check("Safety verdict", 1, 3, "GoPlus unavailable"))
        elif not honeypot and not take_back:
            checks.append(_check("Safety verdict", 3, 3, "GoPlus: clean"))
        elif not honeypot:
            checks.append(_check("Safety verdict", 1, 3, "GoPlus: warnings"))
        else:
            checks.append(_check("Safety verdict", 0, 3, "GoPlus: DANGER"))

    categories["deployer"] = {"score": sum(c["score"] for c in checks), "max": 15, "checks": checks}

    # ── Category 6: Social & Dev (5 points) ──────────────────────────────
    checks = []
    github_status = _source((social or {}).get("_source_status") or {}, "github")
    gh_found = social.get("github_found", False)
    gh_stars = social.get("github_stars") or 0
    gh_active = social.get("github_active", False)
    gh_confidence = social.get("github_confidence") or 0.0

    if gh_found and gh_confidence >= 0.85 and gh_active and gh_stars > 50:
        checks.append(_check("GitHub repo", 3, 3, f"{gh_stars} stars, active"))
        green_flags.append(f"Active open-source development: {gh_stars} stars")
    elif gh_found and gh_confidence >= 0.65:
        checks.append(_check("GitHub repo", 1, 3, f"{gh_stars} stars, confidence {int(gh_confidence * 100)}%"))
    elif github_status.get("status") == "ambiguous":
        checks.append(_check("GitHub repo", 0, 3, "Ambiguous match"))
    elif github_status.get("status") == "error":
        checks.append(_check("GitHub repo", 0, 3, "GitHub check unavailable"))
    elif github_status.get("status") == "not_checked":
        checks.append(_check("GitHub repo", 0, 3, "Not checked"))
    else:
        checks.append(_check("GitHub repo", 0, 3, "Not found"))

    if pair_found:
        has_web = market.get("has_website", False)
        has_soc = market.get("has_socials", False)
        if has_web and has_soc:
            checks.append(_check("Website/socials", 2, 2, "Both present"))
            green_flags.append("Token has website and social presence")
        elif has_web or has_soc:
            checks.append(_check("Website/socials", 1, 2, "Partial"))
        else:
            checks.append(_check("Website/socials", 0, 2, "None found"))
    else:
        checks.append(_check("Website/socials", 0, 2, "No market data"))

    categories["social"] = {"score": sum(c["score"] for c in checks), "max": 5, "checks": checks}

    total = min(100, sum(cat["score"] for cat in categories.values()))
    if total >= 75:
        risk_level = "LOW"
    elif total >= 50:
        risk_level = "MEDIUM"
    elif total >= 25:
        risk_level = "HIGH"
    else:
        risk_level = "CRITICAL"

    for cat in categories.values():
        for check in cat["checks"]:
            if check["score"] == 0 and check["max"] >= 4 and check["detail"]:
                flag = f"{check['name']}: {check['detail']}"
                if flag not in red_flags:
                    red_flags.append(flag)

    red_flags = list(dict.fromkeys(red_flags))
    green_flags = list(dict.fromkeys(green_flags))

    return {
        "total_score": total,
        "risk_level": risk_level,
        "categories": categories,
        "red_flags": red_flags,
        "green_flags": green_flags,
    }


def _merge_source_status(*payloads: dict) -> dict:
    merged = {}
    for payload in payloads:
        for key, meta in ((payload or {}).get("_source_status") or {}).items():
            merged[key] = meta or {}
    return merged


def _source(source_status: dict, key: str) -> dict:
    return (source_status or {}).get(key) or {}


def _resolve_mintable(onchain: dict):
    values = [onchain.get("is_mintable"), onchain.get("has_mint_function")]
    known = [value for value in values if value is not None]
    if not known:
        return None
    return any(known)


def _check(name: str, score: int, max_pts: int, detail: str) -> dict:
    return {"name": name, "score": score, "max": max_pts, "detail": detail}


def _fmt(val: float) -> str:
    if val >= 1_000_000:
        return f"{val/1_000_000:.2f}M"
    if val >= 1_000:
        return f"{val/1_000:.1f}K"
    return f"{val:.2f}"
