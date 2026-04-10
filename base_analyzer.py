"""
base_analyzer.py — Base Chain Token Analysis
Primary: GoPlus Security API
Enrichment: Web3 RPC + Basescan
"""
import logging
import re
import time
from utils import retry_request

logger = logging.getLogger(__name__)

GOPLUS_URL = "https://api.gopluslabs.com/api/v1/token_security/8453"
BASE_RPC = "https://mainnet.base.org"
BASESCAN_URL = "https://api.basescan.org/api"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"

ERC20_ABI = [
    {"inputs": [], "name": "name", "outputs": [{"type": "string"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "symbol", "outputs": [{"type": "string"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "totalSupply", "outputs": [{"type": "uint256"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "decimals", "outputs": [{"type": "uint8"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "owner", "outputs": [{"type": "address"}], "stateMutability": "view", "type": "function"},
]


def analyze_base(contract_address: str, basescan_key: str = None) -> dict:
    result = _empty_result()
    addr_lower = contract_address.lower()

    goplus, goplus_status = _fetch_goplus(addr_lower)
    _set_source_status(result, "goplus", **goplus_status)
    if goplus:
        result["is_honeypot"] = _goplus_bool(goplus.get("is_honeypot"))
        result["buy_tax_pct"] = _goplus_float(goplus.get("buy_tax"), as_percent=True)
        result["sell_tax_pct"] = _goplus_float(goplus.get("sell_tax"), as_percent=True)
        result["is_mintable"] = _goplus_bool(goplus.get("is_mintable"))
        result["is_proxy"] = _goplus_bool(goplus.get("is_proxy"))
        result["is_open_source"] = _goplus_bool(goplus.get("is_open_source"))
        result["can_take_back_ownership"] = _goplus_bool(goplus.get("can_take_back_ownership"))
        result["transfer_pausable"] = _goplus_bool(goplus.get("transfer_pausable"))

        owner = goplus.get("owner_address") or ""
        if owner:
            result["owner_address"] = owner if owner.lower() != ZERO_ADDRESS else None
            result["contract_renounced"] = owner.lower() == ZERO_ADDRESS

        creator = goplus.get("creator_address") or ""
        if creator:
            result["deployer_address"] = creator
            result["deployer_confidence"] = 0.9

        holder_count = goplus.get("holder_count")
        if holder_count not in ("", None):
            result["holder_count"] = int(holder_count)

        gp_holders = goplus.get("holders") or []
        holders_list = []
        for holder in gp_holders[:10]:
            pct = _goplus_float(holder.get("percent"), as_percent=True)
            if pct is None:
                continue
            holders_list.append({
                "address": holder.get("address", ""),
                "pct": round(pct, 4),
                "is_locked": _goplus_bool(holder.get("is_locked")),
                "is_contract": _goplus_bool(holder.get("is_contract")),
            })
        if holders_list:
            result["top_holders"] = holders_list
            pcts = [holder["pct"] for holder in holders_list]
            result["top1_pct"] = round(sum(pcts[:1]), 2)
            result["top5_pct"] = round(sum(pcts[:5]), 2)
            result["top10_pct"] = round(sum(pcts[:10]), 2)

    try:
        from web3 import Web3

        w3 = Web3(Web3.HTTPProvider(BASE_RPC, request_kwargs={"timeout": 15}))
        checksum_addr = Web3.to_checksum_address(contract_address)
        _set_source_status(result, "base_rpc", status="partial", detail="RPC reachable", confidence=0.6)

        try:
            contract = w3.eth.contract(address=checksum_addr, abi=ERC20_ABI)
            decimals = contract.functions.decimals().call()
            result["_decimals"] = decimals
            raw_supply = contract.functions.totalSupply().call()
            result["_total_supply"] = raw_supply / (10 ** decimals)
            _set_source_status(result, "base_rpc", status="partial", detail="ERC-20 metadata loaded", confidence=0.75)
        except Exception as exc:
            logger.error(f"ERC20 metadata failed: {exc}")

        if result.get("contract_renounced") is None:
            try:
                contract = w3.eth.contract(address=checksum_addr, abi=ERC20_ABI)
                owner = contract.functions.owner().call()
                if owner and owner.lower() != ZERO_ADDRESS:
                    result["owner_address"] = owner
                    result["contract_renounced"] = False
                elif owner:
                    result["owner_address"] = None
                    result["contract_renounced"] = True
            except Exception:
                pass

        _analyze_transfers(result, w3, checksum_addr)

    except ImportError:
        logger.error("web3 not installed — skipping Web3 analysis")
        _set_source_status(result, "base_rpc", status="missing", detail="web3 not installed", confidence=0.0)
    except Exception as exc:
        logger.error(f"Web3 analysis failed: {exc}")
        _set_source_status(result, "base_rpc", status="error", detail=f"Web3 analysis failed: {exc}", confidence=0.0)

    if basescan_key:
        _analyze_contract_source(result, addr_lower, basescan_key)
        _analyze_deployer(result, addr_lower, basescan_key)
    else:
        _set_source_status(
            result,
            "basescan_source",
            status="not_configured",
            detail="BASESCAN_API_KEY not configured",
            confidence=0.2,
        )
        _set_source_status(
            result,
            "basescan_deployer",
            status="not_configured",
            detail="BASESCAN_API_KEY not configured",
            confidence=0.2,
        )

    return result


def _fetch_goplus(address: str) -> tuple[dict | None, dict]:
    """Fetch GoPlus security data for a Base token."""
    try:
        resp = retry_request(GOPLUS_URL, params={"contract_addresses": address}, timeout=15)
        data = resp.json()
        result_data = data.get("result") or {}
        token_data = result_data.get(address.lower())
        if not token_data and result_data:
            token_data = next(iter(result_data.values()))
        if not token_data:
            return None, {
                "status": "not_found",
                "detail": "GoPlus returned no security record",
                "confidence": 0.3,
            }
        return token_data, {
            "status": "ok",
            "detail": "GoPlus security record loaded",
            "confidence": 1.0,
        }
    except Exception as exc:
        logger.error(f"GoPlus request failed: {exc}")
        return None, {
            "status": "error",
            "detail": f"GoPlus request failed: {exc}",
            "confidence": 0.0,
        }


def _analyze_transfers(result: dict, w3, checksum_addr):
    """Analyze recent Transfer events for trading patterns."""
    try:
        from web3 import Web3

        latest = w3.eth.block_number
        from_block = max(0, latest - 5000)
        transfer_topic = "0x" + Web3.keccak(text="Transfer(address,address,uint256)").hex()

        logs = w3.eth.get_logs({
            "address": checksum_addr,
            "fromBlock": from_block,
            "toBlock": "latest",
            "topics": [transfer_topic],
        })
        logs = logs[-300:]

        decimals = result.get("_decimals") or 18
        buyers, sellers = set(), set()
        sell_counts, wallet_holdings = {}, {}
        buy_events = []
        total_events = len(logs)

        for idx, log in enumerate(logs):
            if len(log["topics"]) < 3:
                continue

            from_addr = "0x" + log["topics"][1].hex()[-40:]
            to_addr = "0x" + log["topics"][2].hex()[-40:]
            value = int(log["data"].hex(), 16) / (10 ** decimals) if log["data"] else 0

            if to_addr.lower() != ZERO_ADDRESS:
                buyers.add(to_addr)
                wallet = wallet_holdings.setdefault(to_addr, {"bought": 0, "sold": 0, "tx": 0, "first_idx": idx})
                wallet["bought"] += value
                wallet["tx"] += 1
                buy_events.append((log["blockNumber"], to_addr))

            if from_addr.lower() != ZERO_ADDRESS:
                sellers.add(from_addr)
                wallet = wallet_holdings.setdefault(from_addr, {"bought": 0, "sold": 0, "tx": 0, "first_idx": idx})
                wallet["sold"] += value
                wallet["tx"] += 1
                sell_counts[from_addr] = sell_counts.get(from_addr, 0) + 1

        result["unique_buyers"] = len(buyers)
        result["unique_sellers"] = len(sellers)
        result["buyer_seller_ratio"] = round(len(buyers) / len(sellers), 2) if sellers else 0.0

        early_cutoff = total_events * 0.2
        dump_count = 0
        for wallet in wallet_holdings.values():
            if (
                wallet["first_idx"] < early_cutoff
                and wallet["bought"] > 0
                and wallet["sold"] / wallet["bought"] > 0.7
                and wallet["tx"] <= 3
            ):
                dump_count += 1
        result["suspicious_dump_wallets"] = dump_count

        buy_events.sort(key=lambda item: item[0])
        cluster_count = 0
        idx = 0
        while idx < len(buy_events):
            end_idx = idx + 1
            while end_idx < len(buy_events) and buy_events[end_idx][0] - buy_events[idx][0] <= 30:
                end_idx += 1
            if len(set(wallet for _, wallet in buy_events[idx:end_idx])) >= 3:
                cluster_count += 1
                idx = end_idx
            else:
                idx += 1
        result["coordinated_buy_clusters"] = cluster_count

        if sell_counts:
            total_sells = sum(sell_counts.values())
            max_sells = max(sell_counts.values())
            if total_sells > 0:
                result["whale_sell_dominance_pct"] = round((max_sells / total_sells) * 100, 1)
        elif total_events >= 0:
            result["whale_sell_dominance_pct"] = 0.0

        if logs:
            try:
                oldest_block = w3.eth.get_block(logs[0]["blockNumber"])
                result["token_age_days"] = round((time.time() - oldest_block["timestamp"]) / 86400, 1)
                result["token_age_confidence"] = 0.35
            except Exception:
                pass

        detail = "Transfer patterns loaded" if logs else "No recent transfer events"
        _set_source_status(result, "base_rpc", status="ok", detail=detail, confidence=0.8)

    except Exception as exc:
        logger.error(f"Transfer pattern analysis failed: {exc}")
        _set_source_status(result, "base_rpc", status="partial", detail=f"Transfer analysis failed: {exc}", confidence=0.45)


def _analyze_contract_source(result: dict, address: str, api_key: str):
    """Check contract source code via Basescan."""
    try:
        resp = retry_request(
            BASESCAN_URL,
            params={"module": "contract", "action": "getsourcecode", "address": address, "apikey": api_key},
            timeout=15,
        )
        data = resp.json()
        if data.get("status") == "1":
            info = (data.get("result") or [{}])[0]
            source = info.get("SourceCode") or ""
            result["contract_verified"] = bool(source)
            if source:
                result["has_mint_function"] = bool(re.search(r"function\s+mint\b", source, re.IGNORECASE))
                result["is_proxy"] = result.get("is_proxy") or bool(re.search(r"delegatecall|upgradeTo", source, re.IGNORECASE))
                _set_source_status(result, "basescan_source", status="ok", detail="Contract source code loaded", confidence=0.95)
            else:
                _set_source_status(result, "basescan_source", status="not_found", detail="No verified contract source on Basescan", confidence=0.4)
            return
        _set_source_status(result, "basescan_source", status="not_found", detail="Basescan returned no source data", confidence=0.3)
    except Exception as exc:
        logger.error(f"Basescan getsourcecode failed: {exc}")
        _set_source_status(result, "basescan_source", status="error", detail=f"Basescan source lookup failed: {exc}", confidence=0.0)


def _analyze_deployer(result: dict, address: str, api_key: str):
    """Get deployer address and history from Basescan."""
    try:
        resp = retry_request(
            BASESCAN_URL,
            params={
                "module": "contract",
                "action": "getcontractcreation",
                "contractaddresses": address,
                "apikey": api_key,
            },
            timeout=15,
        )
        data = resp.json()
        if data.get("status") != "1":
            _set_source_status(result, "basescan_deployer", status="not_found", detail="Basescan returned no deployer record", confidence=0.3)
            return

        creation = (data.get("result") or [{}])[0]
        deployer = creation.get("contractCreator")
        if deployer:
            result["deployer_address"] = deployer
            result["deployer_confidence"] = 1.0
        else:
            _set_source_status(result, "basescan_deployer", status="not_found", detail="Basescan returned no deployer address", confidence=0.3)
            return

        resp2 = retry_request(
            BASESCAN_URL,
            params={
                "module": "account",
                "action": "txlist",
                "address": deployer,
                "apikey": api_key,
                "page": 1,
                "offset": 100,
                "sort": "asc",
            },
            timeout=15,
        )
        data2 = resp2.json()
        if data2.get("status") == "1":
            txs = data2.get("result") or []
            creations = [tx for tx in txs if not tx.get("to")]
            count = max(0, len(creations) - 1)
            result["deployer_contract_count"] = count
            result["deployer_is_serial"] = count > 3
            _set_source_status(result, "basescan_deployer", status="ok", detail="Deployer history loaded", confidence=0.95)
            return

        _set_source_status(result, "basescan_deployer", status="partial", detail="Deployer found but history unavailable", confidence=0.55)
    except Exception as exc:
        logger.error(f"Basescan deployer analysis failed: {exc}")
        _set_source_status(result, "basescan_deployer", status="error", detail=f"Basescan deployer analysis failed: {exc}", confidence=0.0)


def _goplus_bool(val):
    if val in ("1", 1, True):
        return True
    if val in ("0", 0, False):
        return False
    return None


def _goplus_float(val, *, as_percent: bool = False):
    try:
        if val in ("", None):
            return None
        value = float(val)
        return value * 100 if as_percent else value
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
        "is_honeypot": None,
        "buy_tax_pct": None,
        "sell_tax_pct": None,
        "is_mintable": None,
        "is_proxy": None,
        "is_open_source": None,
        "can_take_back_ownership": None,
        "transfer_pausable": None,
        "owner_address": None,
        "contract_renounced": None,
        "contract_verified": None,
        "has_mint_function": None,
        "top1_pct": None,
        "top5_pct": None,
        "top10_pct": None,
        "holder_count": None,
        "top_holders": [],
        "unique_buyers": None,
        "unique_sellers": None,
        "buyer_seller_ratio": None,
        "suspicious_dump_wallets": None,
        "coordinated_buy_clusters": None,
        "whale_sell_dominance_pct": None,
        "deployer_address": None,
        "deployer_contract_count": None,
        "deployer_is_serial": None,
        "deployer_confidence": 0.0,
        "token_age_days": None,
        "token_age_confidence": 0.0,
        "_decimals": None,
        "_total_supply": None,
        "_source_status": {
            "goplus": {"status": "unknown", "detail": "Not checked yet", "confidence": 0.0},
            "base_rpc": {"status": "unknown", "detail": "Not checked yet", "confidence": 0.0},
            "basescan_source": {"status": "unknown", "detail": "Not checked yet", "confidence": 0.0},
            "basescan_deployer": {"status": "unknown", "detail": "Not checked yet", "confidence": 0.0},
        },
    }
