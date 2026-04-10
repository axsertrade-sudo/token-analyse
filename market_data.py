"""
market_data.py — DexScreener Market Data
Shared by both Solana and Base chains.
"""
import time
import logging
from utils import retry_request

logger = logging.getLogger(__name__)

DEXSCREENER_URL = "https://api.dexscreener.com/latest/dex/tokens/{address}"


def get_market_data(address: str, chain: str) -> dict | None:
    """
    Fetch price, volume, liquidity, market cap from DexScreener.
    Returns None if token not found on any DEX.
    """
    url = DEXSCREENER_URL.format(address=address)
    try:
        resp = retry_request(url, timeout=10)
        data = resp.json()
    except Exception as e:
        logger.error(f"DexScreener request failed for {address}: {e}")
        return _empty_market_result("error", f"DexScreener request failed: {e}", confidence=0.0)

    pairs = data.get("pairs")
    if not pairs:
        return _empty_market_result("not_found", "Token not found on DexScreener", confidence=0.2)

    # Filter by chain
    chain_id_map = {"base": "base", "solana": "solana"}
    target_chain = chain_id_map.get(chain.lower(), chain.lower())
    chain_pairs = [p for p in pairs if p.get("chainId", "").lower() == target_chain]
    if not chain_pairs:
        return _empty_market_result(
            "not_found",
            f"No DexScreener pair found for chain {target_chain}",
            confidence=0.2,
        )

    # Pick pair with highest liquidity
    def liq_usd(pair):
        return (pair.get("liquidity") or {}).get("usd") or 0

    best = max(chain_pairs, key=liq_usd)

    liq = best.get("liquidity") or {}
    volume = best.get("volume") or {}
    price_change = best.get("priceChange") or {}
    txns = best.get("txns") or {}
    txns_24h = txns.get("h24") or {}
    base_token = best.get("baseToken") or {}
    info = best.get("info") or {}

    price_usd = _safe_float(best.get("priceUsd"))
    price_native = _safe_float(best.get("priceNative"))
    liquidity_usd = _safe_float(liq.get("usd"))
    volume_24h = _safe_float(volume.get("h24"))
    market_cap = _safe_float(best.get("marketCap"))
    fdv = _safe_float(best.get("fdv"))
    dex_name = best.get("dexId", "")

    buys_24h = int(txns_24h.get("buys") or 0)
    sells_24h = int(txns_24h.get("sells") or 0)
    buy_sell_ratio = round(buys_24h / sells_24h, 2) if sells_24h > 0 else 0
    vol_to_liq = round(volume_24h / liquidity_usd, 4) if liquidity_usd > 0 else 0
    vol_to_mcap = round(volume_24h / market_cap, 4) if market_cap > 0 else 0

    # Pair age
    pair_created_at = best.get("pairCreatedAt")
    pair_age_days = None
    if pair_created_at:
        try:
            pair_age_days = round((time.time() * 1000 - pair_created_at) / 86400000, 2)
        except Exception:
            pass

    # Social links
    socials = info.get("socials") or []
    websites = info.get("websites") or []
    social_urls = [
        item.get("url")
        for item in socials
        if isinstance(item, dict) and item.get("url")
    ]
    website_urls = [
        item.get("url")
        for item in websites
        if isinstance(item, dict) and item.get("url")
    ]
    has_website = len(websites) > 0
    has_socials = len(socials) > 0

    return {
        "_pair_found": True,
        "_source_status": {
            "dexscreener": {
                "status": "ok",
                "detail": f"Pair found on {target_chain}",
                "confidence": 1.0,
            }
        },
        "price_usd": price_usd,
        "price_native": price_native,
        "price_change_24h_pct": _safe_float(price_change.get("h24")),
        "volume_24h_usd": volume_24h,
        "liquidity_usd": liquidity_usd,
        "market_cap": market_cap,
        "fdv": fdv,
        "pair_created_at": pair_created_at,
        "pair_age_days": pair_age_days,
        "pair_address": best.get("pairAddress"),
        "dex_name": dex_name,
        "is_pumpfun": dex_name == "pumpfun",
        "base_token_name": base_token.get("name"),
        "base_token_symbol": base_token.get("symbol"),
        "buys_24h": buys_24h,
        "sells_24h": sells_24h,
        "buy_sell_ratio": buy_sell_ratio,
        "volume_to_liquidity": vol_to_liq,
        "volume_to_mcap": vol_to_mcap,
        "has_website": has_website,
        "has_socials": has_socials,
        "website_urls": website_urls,
        "social_urls": social_urls,
    }


def _safe_float(val) -> float:
    try:
        return float(val) if val is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _empty_market_result(status: str, detail: str, *, confidence: float) -> dict:
    return {
        "_pair_found": False,
        "_source_status": {
            "dexscreener": {
                "status": status,
                "detail": detail,
                "confidence": confidence,
            }
        },
        "website_urls": [],
        "social_urls": [],
        "has_website": False,
        "has_socials": False,
    }
