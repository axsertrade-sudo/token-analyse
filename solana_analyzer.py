"""
solana_analyzer.py — Solana Token Analysis
Primary: RugCheck API
Enrichment: Helius (holders, deployer history, funded-by)
"""
import logging
import time
from utils import retry_post, retry_request, classify_funding_source

logger = logging.getLogger(__name__)


def analyze_solana(mint_address: str, helius_key: str, rugcheck_key: str = None) -> dict:
    del rugcheck_key

    result = _empty_result()
    rc_data, rc_status = _fetch_rugcheck(mint_address)
    _set_source_status(result, "rugcheck", **rc_status)

    if rc_data:
        result["rugcheck_score"] = rc_data.get("score") if rc_data.get("score") is not None else 0
        result["rugcheck_rugged"] = bool(rc_data.get("rugged"))
        result["rugcheck_risks"] = _parse_risks(rc_data.get("risks") or [])

        result["mint_authority"] = _has_authority(rc_data, "mint")
        result["freeze_authority"] = _has_authority(rc_data, "freeze")
        result["lp_total_usd"] = _safe_float(rc_data.get("totalMarketLiquidity"))
        result["lp_locked"] = _check_lp_locked(rc_data)

        rc_holders = rc_data.get("topHolders") or []
        holders_list = []
        for holder in rc_holders[:20]:
            pct = _safe_float(holder.get("pct") or holder.get("percentage") or holder.get("percent"))
            if pct is None:
                continue
            holders_list.append({
                "address": holder.get("address") or holder.get("owner") or "",
                "pct": round(pct, 4),
                "label": holder.get("tag") or holder.get("label") or None,
                "is_locked": bool(holder.get("isLocked") or holder.get("is_locked")),
            })

        if holders_list:
            result["top_holders"] = holders_list[:10]
            pcts = [holder["pct"] for holder in holders_list]
            result["top1_pct"] = round(sum(pcts[:1]), 2)
            result["top5_pct"] = round(sum(pcts[:5]), 2)
            result["top10_pct"] = round(sum(pcts[:10]), 2)

        holder_count = rc_data.get("holderCount") or rc_data.get("holder_count")
        if holder_count is not None:
            result["holder_count"] = int(holder_count)

        creator = rc_data.get("creator") or rc_data.get("creatorAddress")
        if creator:
            result["deployer_address"] = creator
            result["deployer_confidence"] = 1.0

        detected = rc_data.get("detectedAt")
        if detected:
            parsed = _parse_timestamp(detected)
            if parsed is not None:
                result["token_age_days"] = round((time.time() - parsed) / 86400, 1)
                result["token_age_confidence"] = 1.0

        result["_rugcheck_available"] = True
    else:
        result["_rugcheck_available"] = False
        if helius_key:
            _fallback_helius_holders(result, mint_address, helius_key)
        else:
            _set_source_status(
                result,
                "helius_holders",
                status="not_configured",
                detail="HELIUS_API_KEY not configured",
                confidence=0.2,
            )

    if not helius_key:
        _set_source_status(
            result,
            "helius_deployer",
            status="not_configured",
            detail="HELIUS_API_KEY not configured",
            confidence=0.2,
        )
        return result

    deployer = result.get("deployer_address")
    if not deployer:
        deployer, deployer_status = _find_deployer_helius(mint_address, helius_key)
        if deployer:
            result["deployer_address"] = deployer
            result["deployer_confidence"] = 0.35
        _set_source_status(result, "helius_deployer", **deployer_status)
    else:
        _set_source_status(result, "helius_deployer", status="partial", detail="Deployer found, enriching via Helius", confidence=0.55)

    if not result.get("deployer_address"):
        return result

    funded_ok = False
    history_ok = False

    try:
        fb_url = f"https://api.helius.xyz/v1/wallet/{result['deployer_address']}/funded-by"
        resp = retry_request(fb_url, params={"api-key": helius_key}, timeout=15)
        fb_data = resp.json()

        source_addr = None
        if isinstance(fb_data, list) and fb_data:
            source_addr = fb_data[-1].get("account") or fb_data[-1].get("address")
        elif isinstance(fb_data, dict):
            source_addr = fb_data.get("account") or fb_data.get("address")

        if source_addr:
            label, funded_type = classify_funding_source(source_addr)
            result["deployer_funded_by"] = label
            result["deployer_funded_by_type"] = funded_type
            funded_ok = True
    except Exception as exc:
        logger.error(f"Deployer funded-by failed: {exc}")

    try:
        tx_url = f"https://api-mainnet.helius-rpc.com/v0/addresses/{result['deployer_address']}/transactions"
        resp = retry_request(tx_url, params={"api-key": helius_key, "limit": 50}, timeout=15)
        dep_txs = resp.json() or []
        mints_seen = set()
        for tx in dep_txs:
            for transfer in (tx.get("tokenTransfers") or []):
                mint = transfer.get("mint")
                from_addr = transfer.get("fromUserAccount") or ""
                if mint and mint != mint_address and from_addr == result["deployer_address"]:
                    mints_seen.add(mint)
        result["deployer_token_count"] = len(mints_seen)
        result["deployer_is_serial"] = len(mints_seen) > 3
        history_ok = True
    except Exception as exc:
        logger.error(f"Deployer history failed: {exc}")

    if funded_ok and history_ok:
        _set_source_status(result, "helius_deployer", status="ok", detail="Funded-by and deployer history loaded", confidence=0.9)
    elif funded_ok or history_ok:
        _set_source_status(result, "helius_deployer", status="partial", detail="Partial Helius deployer enrichment", confidence=0.55)
    elif result["deployer_confidence"] > 0:
        _set_source_status(result, "helius_deployer", status="partial", detail="Deployer known but Helius enrichment failed", confidence=0.35)

    return result


def _fetch_rugcheck(mint_address: str) -> tuple[dict | None, dict]:
    """Fetch RugCheck report via REST API."""
    api_url = f"https://api.rugcheck.xyz/v1/tokens/{mint_address}/report"
    try:
        resp = retry_request(api_url, timeout=15)
        data = resp.json()
        if not data or data.get("error"):
            logger.warning(f"RugCheck returned empty/error for {mint_address}")
            return None, {
                "status": "not_found",
                "detail": "RugCheck returned no report",
                "confidence": 0.3,
            }
        return data, {
            "status": "ok",
            "detail": "RugCheck report loaded",
            "confidence": 1.0,
        }
    except Exception as exc:
        logger.error(f"RugCheck API failed for {mint_address}: {exc}")
        return None, {
            "status": "error",
            "detail": f"RugCheck API failed: {exc}",
            "confidence": 0.0,
        }


def _parse_risks(risks) -> list:
    parsed = []
    if not isinstance(risks, list):
        return parsed
    for risk in risks:
        if isinstance(risk, dict):
            parsed.append({
                "level": risk.get("level") or risk.get("severity") or "info",
                "description": risk.get("description") or risk.get("name") or str(risk),
                "score": int(risk.get("score") or risk.get("value") or 0),
            })
        elif isinstance(risk, str):
            parsed.append({"level": "warn", "description": risk, "score": 0})
    return parsed


def _has_authority(rc_data: dict, auth_type: str):
    key = f"{auth_type}Authority"
    val = rc_data.get(key)
    if val is not None:
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val != "" and val.lower() not in ("null", "none", "disabled")
        return bool(val)

    for risk in (rc_data.get("risks") or []):
        desc = ""
        if isinstance(risk, dict):
            desc = (risk.get("description") or risk.get("name") or "").lower()
        elif isinstance(risk, str):
            desc = risk.lower()
        if auth_type in desc and ("enabled" in desc or "active" in desc or "danger" in desc):
            return True

    return None


def _check_lp_locked(rc_data: dict):
    for holder in (rc_data.get("topHolders") or []):
        if isinstance(holder, dict) and (holder.get("isLocked") or holder.get("is_locked")):
            return True
    for risk in (rc_data.get("risks") or []):
        desc = ""
        if isinstance(risk, dict):
            desc = (risk.get("description") or "").lower()
        if "lp" in desc and "lock" in desc:
            return True
    return None


def _fallback_helius_holders(result: dict, mint_address: str, helius_key: str):
    """Fallback: get holder distribution from Helius RPC."""
    rpc_url = f"https://mainnet.helius-rpc.com/?api-key={helius_key}"

    try:
        supply_resp = _rpc_call(rpc_url, "getTokenSupply", [mint_address])
        value = supply_resp.get("result", {}).get("value", {})
        total_supply = _safe_float(value.get("uiAmount"))
    except Exception as exc:
        logger.error(f"getTokenSupply failed: {exc}")
        _set_source_status(result, "helius_holders", status="error", detail=f"getTokenSupply failed: {exc}", confidence=0.0)
        return

    if not total_supply or total_supply <= 0:
        _set_source_status(result, "helius_holders", status="not_found", detail="Helius returned zero token supply", confidence=0.3)
        return

    try:
        holders_resp = _rpc_call(rpc_url, "getTokenLargestAccounts", [mint_address])
        accounts = holders_resp.get("result", {}).get("value", [])

        holders_list = []
        for account in accounts:
            ui_amount = _safe_float(account.get("uiAmount")) or 0.0
            pct = round((ui_amount / total_supply) * 100, 4)
            holders_list.append({
                "address": account.get("address", ""),
                "pct": pct,
                "label": None,
                "is_locked": False,
            })

        result["top_holders"] = holders_list[:10]
        pcts = [holder["pct"] for holder in holders_list]
        result["top1_pct"] = round(sum(pcts[:1]), 2) if pcts else 0
        result["top5_pct"] = round(sum(pcts[:5]), 2) if pcts else 0
        result["top10_pct"] = round(sum(pcts[:10]), 2) if pcts else 0
        result["holder_count"] = len(accounts)
        _set_source_status(result, "helius_holders", status="ok", detail="Helius holder distribution loaded", confidence=0.8)
    except Exception as exc:
        logger.error(f"getTokenLargestAccounts failed: {exc}")
        _set_source_status(result, "helius_holders", status="error", detail=f"getTokenLargestAccounts failed: {exc}", confidence=0.0)


def _find_deployer_helius(mint_address: str, helius_key: str) -> tuple[str | None, dict]:
    """Find deployer heuristically by looking at earliest token transaction."""
    try:
        tx_url = f"https://api-mainnet.helius-rpc.com/v0/addresses/{mint_address}/transactions"
        resp = retry_request(tx_url, params={"api-key": helius_key, "limit": 10}, timeout=15)
        txns = resp.json() or []
        if not txns:
            return None, {
                "status": "not_found",
                "detail": "No Helius transactions found for deployer inference",
                "confidence": 0.3,
            }

        oldest = min(txns, key=lambda tx: tx.get("timestamp") or float("inf"))
        for transfer in (oldest.get("tokenTransfers") or []):
            address = transfer.get("fromUserAccount") or transfer.get("toUserAccount")
            if address:
                return address, {
                    "status": "heuristic",
                    "detail": "Deployer inferred from earliest token transfer",
                    "confidence": 0.35,
                }
    except Exception as exc:
        logger.error(f"Find deployer via Helius failed: {exc}")
        return None, {
            "status": "error",
            "detail": f"Helius deployer inference failed: {exc}",
            "confidence": 0.0,
        }

    return None, {
        "status": "not_found",
        "detail": "Unable to infer deployer from Helius",
        "confidence": 0.3,
    }


def _rpc_call(rpc_url: str, method: str, params: list) -> dict:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    resp = retry_post(rpc_url, json_data=payload, timeout=15)
    return resp.json()


def _parse_timestamp(value):
    try:
        if isinstance(value, str):
            from datetime import datetime
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        if isinstance(value, (int, float)):
            return float(value)
    except Exception as exc:
        logger.warning(f"Failed to parse timestamp {value}: {exc}")
    return None


def _safe_float(value):
    try:
        if value in ("", None):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _set_source_status(result: dict, key: str, *, status: str, detail: str, confidence: float):
    result["_source_status"][key] = {
        "status": status,
        "detail": detail,
        "confidence": round(float(confidence), 2),
    }


def _empty_result() -> dict:
    return {
        "rugcheck_score": None,
        "rugcheck_rugged": None,
        "rugcheck_risks": [],
        "mint_authority": None,
        "freeze_authority": None,
        "lp_locked": None,
        "lp_total_usd": None,
        "top1_pct": None,
        "top5_pct": None,
        "top10_pct": None,
        "top_holders": [],
        "holder_count": None,
        "unique_buyers": None,
        "unique_sellers": None,
        "buyer_seller_ratio": None,
        "suspicious_dump_wallets": None,
        "coordinated_buy_clusters": None,
        "whale_sell_dominance_pct": None,
        "deployer_address": None,
        "deployer_funded_by": None,
        "deployer_funded_by_type": "unknown",
        "deployer_token_count": None,
        "deployer_is_serial": None,
        "deployer_confidence": 0.0,
        "token_age_days": None,
        "token_age_confidence": 0.0,
        "_rugcheck_available": False,
        "_source_status": {
            "rugcheck": {"status": "unknown", "detail": "Not checked yet", "confidence": 0.0},
            "helius_holders": {"status": "unknown", "detail": "Not checked yet", "confidence": 0.0},
            "helius_deployer": {"status": "unknown", "detail": "Not checked yet", "confidence": 0.0},
        },
    }
