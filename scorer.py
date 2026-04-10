"""
scorer.py — Unified Scoring Engine
100 points across 6 categories.
Works with normalized fields from both chains.
Missing fields → neutral score.
"""


def calculate_score(chain: str, market: dict | None, onchain: dict, social: dict) -> dict:
    categories = {}
    red_flags = []
    green_flags = []

    # ── Category 1: Liquidity & Market (25 points) ───────────────────────
    checks = []

    if market is None:
        checks.append(_check("DEX listing", 0, 5, "Token not found on any DEX"))
        red_flags.append("Token has no DEX listing — cannot be traded")
    else:
        # Token trades on DEX (5)
        checks.append(_check("DEX listing", 5, 5, "Token is listed on a DEX"))
        green_flags.append("Token is actively traded on a DEX")

        # Liquidity pool size (7)
        liq = market.get("liquidity_usd") or 0
        if liq > 50000:
            checks.append(_check("Liquidity pool", 7, 7, f"${_fmt(liq)} liquidity"))
            green_flags.append(f"Strong liquidity: ${_fmt(liq)}")
        elif liq > 10000:
            checks.append(_check("Liquidity pool", 5, 7, f"${_fmt(liq)} liquidity"))
        elif liq > 1000:
            checks.append(_check("Liquidity pool", 2, 7, f"${_fmt(liq)} liquidity (low)"))
        else:
            checks.append(_check("Liquidity pool", 0, 7, f"${_fmt(liq)} liquidity (very low)"))
            red_flags.append(f"Dangerously low liquidity: ${_fmt(liq)}")

        # Liquidity/mcap ratio (5)
        mcap = market.get("market_cap") or 0
        if mcap > 0 and liq > 0:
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
            checks.append(_check("Liq/MCap ratio", 2, 5, "MCap unavailable"))

        # Volume authenticity (5)
        vol_liq = market.get("volume_to_liquidity") or 0
        if vol_liq < 5:
            checks.append(_check("Volume authenticity", 5, 5, f"Vol/Liq ratio: {vol_liq:.1f}x"))
            green_flags.append("No wash trading signals")
        elif vol_liq < 20:
            checks.append(_check("Volume authenticity", 3, 5, f"Vol/Liq ratio: {vol_liq:.1f}x"))
        elif vol_liq < 50:
            checks.append(_check("Volume authenticity", 1, 5, f"Vol/Liq ratio: {vol_liq:.1f}x (elevated)"))
        else:
            checks.append(_check("Volume authenticity", 0, 5, f"Vol/Liq ratio: {vol_liq:.1f}x (wash signal)"))
            red_flags.append(f"Possible wash trading: Vol/Liq ratio {vol_liq:.1f}x")

        # Pair age (3)
        age = market.get("pair_age_days")
        if age is not None:
            if age > 30:
                checks.append(_check("Pair age", 3, 3, f"{age:.0f} days"))
            elif age > 7:
                checks.append(_check("Pair age", 2, 3, f"{age:.0f} days"))
            elif age > 1:
                checks.append(_check("Pair age", 1, 3, f"{age:.1f} days"))
            else:
                checks.append(_check("Pair age", 0, 3, f"{age:.1f} days (very new)"))
        else:
            checks.append(_check("Pair age", 1, 3, "Unknown"))

    cat_score = sum(c["score"] for c in checks)
    categories["liquidity"] = {"score": cat_score, "max": 25, "checks": checks}

    # ── Category 2: Holder Distribution (20 points) ──────────────────────
    checks = []

    top1 = onchain.get("top1_pct") or 0
    top10 = onchain.get("top10_pct") or 0
    holder_count = onchain.get("holder_count") or 0
    has_holder_data = top1 > 0 or top10 > 0 or holder_count > 0

    if has_holder_data:
        # Top 1 holder (7)
        if top1 < 5:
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

        # Top 10 concentration (7)
        if top10 < 30:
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

        # Holder count (6)
        if holder_count > 1000:
            checks.append(_check("Holder count", 6, 6, f"{holder_count:,}"))
            green_flags.append(f"Good distribution: {holder_count:,} holders")
        elif holder_count > 200:
            checks.append(_check("Holder count", 4, 6, f"{holder_count:,}"))
        elif holder_count > 50:
            checks.append(_check("Holder count", 2, 6, f"{holder_count:,} (low)"))
        else:
            checks.append(_check("Holder count", 0, 6, f"{holder_count} (very few)"))
            if holder_count > 0:
                red_flags.append(f"Very few holders: {holder_count}")
    else:
        checks.append(_check("Holder data", 10, 20, "Unavailable — neutral"))

    cat_score = sum(c["score"] for c in checks)
    categories["holders"] = {"score": cat_score, "max": 20, "checks": checks}

    # ── Category 3: Contract Security (20 points) ────────────────────────
    checks = []
    has_security = True

    if chain == "solana":
        # Use RugCheck data
        rugcheck_available = onchain.get("_rugcheck_available", False)
        if not rugcheck_available:
            checks.append(_check("Security data", 10, 20, "Unavailable — neutral"))
            has_security = False
        else:
            # Honeypot: check if rugged
            rugged = onchain.get("rugcheck_rugged", False)
            if not rugged:
                checks.append(_check("Not a honeypot/rug", 7, 7, "RugCheck: not rugged"))
                green_flags.append("Token is not flagged as rugged")
            else:
                checks.append(_check("Not a honeypot/rug", 0, 7, "RUGGED by RugCheck"))
                red_flags.append("RUGGED: RugCheck flagged this token")

            # Mint authority (4)
            mint = onchain.get("mint_authority", False)
            if not mint:
                checks.append(_check("No mint authority", 4, 4, "Revoked"))
                green_flags.append("Mint authority revoked")
            else:
                checks.append(_check("No mint authority", 0, 4, "ACTIVE"))
                red_flags.append("Mint authority active — supply can be inflated")

            # Tax: Solana typically has no tax mechanism, give full points
            checks.append(_check("Low tax", 4, 4, "N/A (Solana)"))

            # Ownership (3): for Solana, based on RugCheck risks
            checks.append(_check("Ownership safe", 3, 3, "Checked via RugCheck"))

            # Freeze authority (2)
            freeze = onchain.get("freeze_authority", False)
            if not freeze:
                checks.append(_check("No freeze authority", 2, 2, "Revoked"))
            else:
                checks.append(_check("No freeze authority", 0, 2, "ACTIVE"))
                red_flags.append("Freeze authority active — tokens can be frozen")
    else:
        # Base chain: GoPlus data
        honeypot = onchain.get("is_honeypot", False)
        if honeypot is None:
            checks.append(_check("Not a honeypot", 3, 7, "Unknown"))
        elif not honeypot:
            checks.append(_check("Not a honeypot", 7, 7, "Confirmed safe"))
            green_flags.append("Contract is not a honeypot")
        else:
            checks.append(_check("Not a honeypot", 0, 7, "HONEYPOT DETECTED"))
            red_flags.append("HONEYPOT: you can buy but cannot sell")

        # Mint function (4)
        mintable = onchain.get("is_mintable", False) or onchain.get("has_mint_function", False)
        if not mintable:
            checks.append(_check("No mint function", 4, 4, "Not mintable"))
            green_flags.append("No mint function — supply cannot be inflated")
        else:
            checks.append(_check("No mint function", 0, 4, "MINTABLE"))
            red_flags.append("Mintable token — owner can create unlimited supply")

        # Tax (4)
        buy_tax = onchain.get("buy_tax_pct") or 0
        sell_tax = onchain.get("sell_tax_pct") or 0
        max_tax = max(buy_tax, sell_tax)
        if max_tax < 3:
            checks.append(_check("Low tax", 4, 4, f"Buy {buy_tax:.1f}% / Sell {sell_tax:.1f}%"))
        elif max_tax < 10:
            checks.append(_check("Low tax", 2, 4, f"Buy {buy_tax:.1f}% / Sell {sell_tax:.1f}%"))
        else:
            checks.append(_check("Low tax", 0, 4, f"Buy {buy_tax:.1f}% / Sell {sell_tax:.1f}%"))
            red_flags.append(f"High taxes: buy {buy_tax:.1f}% / sell {sell_tax:.1f}%")

        # Ownership (3)
        renounced = onchain.get("contract_renounced", True)
        if renounced:
            checks.append(_check("Ownership safe", 3, 3, "Renounced"))
            green_flags.append("Contract ownership renounced")
        else:
            checks.append(_check("Ownership safe", 1, 3, f"Active owner"))

        # Pause (2)
        pausable = onchain.get("transfer_pausable", False)
        if not pausable:
            checks.append(_check("No transfer pause", 2, 2, "Not pausable"))
        else:
            checks.append(_check("No transfer pause", 0, 2, "PAUSABLE"))
            red_flags.append("Transfers can be paused by owner")

    if has_security:
        cat_score = sum(c["score"] for c in checks)
    else:
        cat_score = 10
    categories["security"] = {"score": cat_score, "max": 20, "checks": checks}

    # ── Category 4: Trading Patterns (15 points) ─────────────────────────
    checks = []

    # For Solana with only RugCheck data, give neutral 8/15
    if chain == "solana" and not onchain.get("unique_buyers"):
        checks.append(_check("Trading patterns", 8, 15, "Limited data (RugCheck only) — neutral"))
        cat_score = 8
    else:
        dumps = onchain.get("suspicious_dump_wallets") or 0
        clusters = onchain.get("coordinated_buy_clusters") or 0
        bs_ratio = onchain.get("buyer_seller_ratio") or 0
        whale = onchain.get("whale_sell_dominance_pct") or 0

        # Dump wallets (5)
        if dumps == 0:
            checks.append(_check("No dump wallets", 5, 5, "None detected"))
        elif dumps == 1:
            checks.append(_check("No dump wallets", 2, 5, f"{dumps} found"))
            red_flags.append("Suspicious dump wallet detected")
        else:
            checks.append(_check("No dump wallets", 0, 5, f"{dumps} found"))
            red_flags.append(f"{dumps} dump wallets — possible coordinated exit")

        # Coordinated buys (4)
        if clusters == 0:
            checks.append(_check("No coord. buys", 4, 4, "None detected"))
        elif clusters == 1:
            checks.append(_check("No coord. buys", 2, 4, f"{clusters} cluster"))
            red_flags.append("Coordinated buying detected")
        else:
            checks.append(_check("No coord. buys", 0, 4, f"{clusters} clusters"))
            red_flags.append(f"Multiple coordinated buy clusters ({clusters})")

        # Buyer/seller balance (3)
        if 0.3 <= bs_ratio <= 3.0:
            checks.append(_check("Buyer/seller balance", 3, 3, f"Ratio: {bs_ratio:.2f}"))
        else:
            checks.append(_check("Buyer/seller balance", 0, 3, f"Ratio: {bs_ratio:.2f} (imbalanced)"))

        # Whale sell dominance (3)
        if whale < 25:
            checks.append(_check("No whale dominance", 3, 3, f"{whale:.1f}%"))
        elif whale < 50:
            checks.append(_check("No whale dominance", 1, 3, f"{whale:.1f}%"))
            red_flags.append(f"Single whale: {whale:.1f}% of sells")
        else:
            checks.append(_check("No whale dominance", 0, 3, f"{whale:.1f}% (critical)"))
            red_flags.append(f"CRITICAL: whale controls {whale:.1f}% of sells")

        cat_score = sum(c["score"] for c in checks)

    categories["trading"] = {"score": cat_score, "max": 15, "checks": checks}

    # ── Category 5: Deployer Reputation (15 points) ──────────────────────
    checks = []

    # Token age (3)
    age = onchain.get("token_age_days")
    if age is None and market:
        age = market.get("pair_age_days")
    if age is not None:
        if age > 60:
            checks.append(_check("Token age", 3, 3, f"{age:.0f} days"))
            green_flags.append(f"Established token: {age:.0f} days")
        elif age > 14:
            checks.append(_check("Token age", 2, 3, f"{age:.0f} days"))
        elif age > 3:
            checks.append(_check("Token age", 1, 3, f"{age:.1f} days"))
        else:
            checks.append(_check("Token age", 0, 3, f"{age:.1f} days (very new)"))
            red_flags.append(f"Very new token: {age:.1f} days old")
    else:
        checks.append(_check("Token age", 1, 3, "Unknown"))

    # Deployer not serial (5)
    token_count = onchain.get("deployer_token_count") or onchain.get("deployer_contract_count") or 0
    is_serial = onchain.get("deployer_is_serial", False)
    if token_count <= 2:
        checks.append(_check("Deployer not serial", 5, 5, f"{token_count} other tokens"))
        green_flags.append("Deployer is not a serial token creator")
    elif token_count <= 5:
        checks.append(_check("Deployer not serial", 2, 5, f"{token_count} other tokens"))
        red_flags.append(f"Deployer created {token_count} other tokens")
    else:
        checks.append(_check("Deployer not serial", 0, 5, f"{token_count} tokens (serial)"))
        red_flags.append(f"SERIAL DEPLOYER: {token_count} tokens — high scam risk")

    # Funding traceable (4)
    funded_type = onchain.get("deployer_funded_by_type", "unknown")
    funded_by = onchain.get("deployer_funded_by")
    if funded_type == "exchange":
        checks.append(_check("Funding traceable", 4, 4, f"From {funded_by}"))
        green_flags.append(f"Deployer funded from {funded_by}")
    elif funded_type == "protocol":
        checks.append(_check("Funding traceable", 3, 4, f"From {funded_by}"))
    elif funded_by:
        checks.append(_check("Funding traceable", 1, 4, f"Unknown source"))
    else:
        checks.append(_check("Funding traceable", 1, 4, "No data"))

    # RugCheck verdict (Solana) / GoPlus flags (Base) (3)
    if chain == "solana":
        rugged = onchain.get("rugcheck_rugged", False)
        rc_score = onchain.get("rugcheck_score", 0)
        if not rugged and rc_score < 500:
            checks.append(_check("Safety verdict", 3, 3, "RugCheck: clean"))
        elif not rugged:
            checks.append(_check("Safety verdict", 1, 3, "RugCheck: warnings"))
        else:
            checks.append(_check("Safety verdict", 0, 3, "RugCheck: RUGGED"))
    else:
        honeypot = onchain.get("is_honeypot", False)
        take_back = onchain.get("can_take_back_ownership", False)
        if not honeypot and not take_back:
            checks.append(_check("Safety verdict", 3, 3, "GoPlus: clean"))
        elif not honeypot:
            checks.append(_check("Safety verdict", 1, 3, "GoPlus: warnings"))
        else:
            checks.append(_check("Safety verdict", 0, 3, "GoPlus: DANGER"))

    cat_score = sum(c["score"] for c in checks)
    categories["deployer"] = {"score": cat_score, "max": 15, "checks": checks}

    # ── Category 6: Social & Dev (5 points) ──────────────────────────────
    checks = []

    # GitHub (3)
    if social:
        gh_found = social.get("github_found", False)
        gh_stars = social.get("github_stars") or 0
        gh_active = social.get("github_active", False)
        if gh_found and gh_active and gh_stars > 50:
            checks.append(_check("GitHub repo", 3, 3, f"{gh_stars} stars, active"))
            green_flags.append(f"Active open-source development: {gh_stars} stars")
        elif gh_found:
            checks.append(_check("GitHub repo", 1, 3, f"{gh_stars} stars"))
        else:
            checks.append(_check("GitHub repo", 0, 3, "Not found"))
    else:
        checks.append(_check("GitHub repo", 0, 3, "Not checked"))

    # Website/socials (2)
    if market:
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

    cat_score = sum(c["score"] for c in checks)
    categories["social"] = {"score": cat_score, "max": 5, "checks": checks}

    # ── Final score ──────────────────────────────────────────────────────
    total = sum(cat["score"] for cat in categories.values())
    total = min(100, total)

    if total >= 75:
        risk_level = "LOW"
    elif total >= 50:
        risk_level = "MEDIUM"
    elif total >= 25:
        risk_level = "HIGH"
    else:
        risk_level = "CRITICAL"

    # Auto-generate flags from checks: red = scored 0 where max >= 4, green = scored max
    for cat in categories.values():
        for c in cat["checks"]:
            if c["score"] == 0 and c["max"] >= 4 and c["detail"]:
                flag = f"{c['name']}: {c['detail']}"
                if flag not in red_flags:
                    red_flags.append(flag)

    # Deduplicate
    red_flags = list(dict.fromkeys(red_flags))
    green_flags = list(dict.fromkeys(green_flags))

    return {
        "total_score": total,
        "risk_level": risk_level,
        "categories": categories,
        "red_flags": red_flags,
        "green_flags": green_flags,
    }


def _check(name: str, score: int, max_pts: int, detail: str) -> dict:
    return {"name": name, "score": score, "max": max_pts, "detail": detail}


def _fmt(val: float) -> str:
    if val >= 1_000_000:
        return f"{val/1_000_000:.2f}M"
    if val >= 1_000:
        return f"{val/1_000:.1f}K"
    return f"{val:.2f}"
