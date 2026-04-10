"""
solana_analyzer.py — Solana Token Analysis
Primary: RugCheck API (pip package)
Enrichment: Helius (deployer history, funded-by)
Fallback: Helius RPC for holders if RugCheck unavailable
"""
import logging
import time
from utils import retry_request, retry_post, classify_funding_source

logger = logging.getLogger(__name__)


def analyze_solana(mint_address: str, helius_key: str, rugcheck_key: str = None) -> dict:
    result = _empty_result()
    result["deployer_address"] = None

    # ── Step 1: RugCheck report (primary source) ─────────────────────────
    rc_data = _fetch_rugcheck(mint_address)

    if rc_data:
        result["rugcheck_score"] = rc_data.get("score") or 0
        result["rugcheck_rugged"] = bool(rc_data.get("rugged"))
        result["rugcheck_risks"] = _parse_risks(rc_data.get("risks") or [])

        # Mint / freeze authority
        result["mint_authority"] = _has_authority(rc_data, "mint")
        result["freeze_authority"] = _has_authority(rc_data, "freeze")

        # LP info
        result["lp_total_usd"] = float(rc_data.get("totalMarketLiquidity") or 0)
        result["lp_locked"] = _check_lp_locked(rc_data)

        # Top holders from RugCheck
        rc_holders = rc_data.get("topHolders") or []
        holders_list = []
        for h in rc_holders[:20]:
            pct = float(h.get("pct") or h.get("percentage") or h.get("percent") or 0)
            holders_list.append({
                "address": h.get("address") or h.get("owner") or "",
                "pct": round(pct, 4),
                "label": h.get("tag") or h.get("label") or None,
                "is_locked": bool(h.get("isLocked") or h.get("is_locked")),
            })

        if holders_list:
            result["top_holders"] = holders_list[:10]
            pcts = [h["pct"] for h in holders_list]
            result["top1_pct"] = round(sum(pcts[:1]), 2)
            result["top5_pct"] = round(sum(pcts[:5]), 2)
            result["top10_pct"] = round(sum(pcts[:10]), 2)

        # Holder count — RugCheck may provide it
        result["holder_count"] = int(rc_data.get("holderCount") or rc_data.get("holder_count") or 0)

        # Creator / deployer
        creator = rc_data.get("creator") or rc_data.get("creatorAddress")
        if creator:
            result["deployer_address"] = creator

        # Token age from detectedAt
        detected = rc_data.get("detectedAt")
        if detected:
            try:
                from datetime import datetime
                if isinstance(detected, str):
                    dt = datetime.fromisoformat(detected.replace("Z", "+00:00"))
                    result["token_age_days"] = round((time.time() - dt.timestamp()) / 86400, 1)
                elif isinstance(detected, (int, float)):
                    result["token_age_days"] = round((time.time() - detected) / 86400, 1)
            except Exception as e:
                logger.warning(f"Failed to parse detectedAt: {e}")

        result["_rugcheck_available"] = True
    else:
        # Fallback: use Helius RPC for holder data
        logger.warning("RugCheck unavailable, falling back to Helius RPC for holders")
        result["_rugcheck_available"] = False
        _fallback_helius_holders(result, mint_address, helius_key)

    # ── Step 2: Deployer enrichment via Helius ───────────────────────────
    deployer = result.get("deployer_address")

    # If no deployer from RugCheck, try to find from Helius transactions
    if not deployer and helius_key:
        deployer = _find_deployer_helius(mint_address, helius_key)
        result["deployer_address"] = deployer

    if deployer and helius_key:
        # 2a: Funded-by
        try:
            fb_url = f"https://api.helius.xyz/v1/wallet/{deployer}/funded-by"
            resp = retry_request(fb_url, params={"api-key": helius_key}, timeout=15)
            fb_data = resp.json()

            # Take the last entry in the chain (original source)
            source_addr = None
            if isinstance(fb_data, list) and fb_data:
                source_addr = fb_data[-1].get("account") or fb_data[-1].get("address")
            elif isinstance(fb_data, dict):
                source_addr = fb_data.get("account") or fb_data.get("address")

            if source_addr:
                label, ftype = classify_funding_source(source_addr)
                result["deployer_funded_by"] = label
                result["deployer_funded_by_type"] = ftype
        except Exception as e:
            logger.error(f"Deployer funded-by failed: {e}")

        # 2b: Deployer transaction history — count other tokens created
        try:
            tx_url = f"https://api-mainnet.helius-rpc.com/v0/addresses/{deployer}/transactions"
            resp = retry_request(
                tx_url,
                params={"api-key": helius_key, "limit": 50},
                timeout=15,
            )
            dep_txs = resp.json() or []
            mints_seen = set()
            for tx in dep_txs:
                for tr in (tx.get("tokenTransfers") or []):
                    m = tr.get("mint")
                    from_addr = tr.get("fromUserAccount") or ""
                    # Count tokens where deployer was the first sender
                    if m and m != mint_address and from_addr == deployer:
                        mints_seen.add(m)
            result["deployer_token_count"] = len(mints_seen)
            result["deployer_is_serial"] = len(mints_seen) > 3
        except Exception as e:
            logger.error(f"Deployer history failed: {e}")

    return result


def _fetch_rugcheck(mint_address: str) -> dict | None:
    """Fetch RugCheck report via their REST API (faster and more reliable than pip package)."""
    RUGCHECK_API = f"https://api.rugcheck.xyz/v1/tokens/{mint_address}/report"
    try:
        resp = retry_request(RUGCHECK_API, timeout=15)
        data = resp.json()
        if not data or data.get("error"):
            logger.warning(f"RugCheck returned empty/error for {mint_address}")
            return None
        return data
    except Exception as e:
        logger.error(f"RugCheck API failed for {mint_address}: {e}")
        return None


def _parse_risks(risks) -> list:
    """Normalize RugCheck risks list."""
    parsed = []
    if not isinstance(risks, list):
        return parsed
    for r in risks:
        if isinstance(r, dict):
            parsed.append({
                "level": r.get("level") or r.get("severity") or "info",
                "description": r.get("description") or r.get("name") or str(r),
                "score": int(r.get("score") or r.get("value") or 0),
            })
        elif isinstance(r, str):
            parsed.append({"level": "warn", "description": r, "score": 0})
    return parsed


def _has_authority(rc_data: dict, auth_type: str) -> bool:
    """Check if mint or freeze authority is enabled from RugCheck data."""
    # Direct fields
    key = f"{auth_type}Authority"
    val = rc_data.get(key)
    if val is not None:
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val != "" and val.lower() not in ("null", "none", "disabled")
        return bool(val)

    # Check in risks
    for r in (rc_data.get("risks") or []):
        desc = ""
        if isinstance(r, dict):
            desc = (r.get("description") or r.get("name") or "").lower()
        elif isinstance(r, str):
            desc = r.lower()
        if auth_type in desc and ("enabled" in desc or "active" in desc or "danger" in desc):
            return True

    return False


def _check_lp_locked(rc_data: dict) -> bool:
    """Check if LP is locked based on RugCheck data."""
    # Check top holders for locked LP
    for h in (rc_data.get("topHolders") or []):
        if isinstance(h, dict):
            if h.get("isLocked") or h.get("is_locked"):
                return True
    # Check risks for LP-related info
    for r in (rc_data.get("risks") or []):
        desc = ""
        if isinstance(r, dict):
            desc = (r.get("description") or "").lower()
        if "lp" in desc and "lock" in desc:
            return True
    return False


def _fallback_helius_holders(result: dict, mint_address: str, helius_key: str):
    """Fallback: get holder distribution from Helius RPC."""
    if not helius_key:
        return

    rpc_url = f"https://mainnet.helius-rpc.com/?api-key={helius_key}"

    # Token supply
    try:
        supply_resp = _rpc_call(rpc_url, "getTokenSupply", [mint_address])
        value = supply_resp.get("result", {}).get("value", {})
        total_supply = float(value.get("uiAmount") or 0)
    except Exception as e:
        logger.error(f"getTokenSupply failed: {e}")
        return

    if total_supply <= 0:
        return

    # Top 20 holders
    try:
        holders_resp = _rpc_call(rpc_url, "getTokenLargestAccounts", [mint_address])
        accounts = holders_resp.get("result", {}).get("value", [])

        holders_list = []
        for acc in accounts:
            ui_amount = float(acc.get("uiAmount") or 0)
            pct = round((ui_amount / total_supply) * 100, 4)
            holders_list.append({
                "address": acc.get("address", ""),
                "pct": pct,
                "label": None,
                "is_locked": False,
            })

        result["top_holders"] = holders_list[:10]
        pcts = [h["pct"] for h in holders_list]
        result["top1_pct"] = round(sum(pcts[:1]), 2) if pcts else 0
        result["top5_pct"] = round(sum(pcts[:5]), 2) if pcts else 0
        result["top10_pct"] = round(sum(pcts[:10]), 2) if pcts else 0
    except Exception as e:
        logger.error(f"getTokenLargestAccounts failed: {e}")


def _find_deployer_helius(mint_address: str, helius_key: str) -> str | None:
    """Find deployer by looking at earliest transaction for the token."""
    try:
        tx_url = f"https://api-mainnet.helius-rpc.com/v0/addresses/{mint_address}/transactions"
        resp = retry_request(
            tx_url,
            params={"api-key": helius_key, "limit": 10},
            timeout=15,
        )
        txns = resp.json() or []
        if txns:
            oldest = min(txns, key=lambda t: t.get("timestamp") or float("inf"))
            for tr in (oldest.get("tokenTransfers") or []):
                addr = tr.get("fromUserAccount") or tr.get("toUserAccount")
                if addr:
                    return addr
    except Exception as e:
        logger.error(f"Find deployer via Helius failed: {e}")
    return None


def _rpc_call(rpc_url: str, method: str, params: list) -> dict:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    resp = retry_post(rpc_url, json_data=payload, timeout=15)
    return resp.json()


def _empty_result() -> dict:
    return {
        # RugCheck
        "rugcheck_score": 0,
        "rugcheck_rugged": False,
        "rugcheck_risks": [],
        "mint_authority": False,
        "freeze_authority": False,
        "lp_locked": False,
        "lp_total_usd": 0,
        # Holders
        "top1_pct": 0,
        "top5_pct": 0,
        "top10_pct": 0,
        "top_holders": [],
        "holder_count": 0,
        # Deployer
        "deployer_address": None,
        "deployer_funded_by": None,
        "deployer_funded_by_type": "unknown",
        "deployer_token_count": 0,
        "deployer_is_serial": False,
        # Age
        "token_age_days": None,
        # Internal flag
        "_rugcheck_available": False,
    }
