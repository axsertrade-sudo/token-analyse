"""
base_analyzer.py — Base Chain Token Analysis
Primary: GoPlus Security API
Enrichment: Web3 RPC + Basescan
"""
import logging
import re
import time
import requests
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

    # ── Step 1: GoPlus security scan (primary) ───────────────────────────
    goplus = _fetch_goplus(addr_lower)
    if goplus:
        result["is_honeypot"] = _goplus_bool(goplus.get("is_honeypot"))
        result["buy_tax_pct"] = _goplus_float(goplus.get("buy_tax")) * 100
        result["sell_tax_pct"] = _goplus_float(goplus.get("sell_tax")) * 100
        result["is_mintable"] = _goplus_bool(goplus.get("is_mintable"))
        result["is_proxy"] = _goplus_bool(goplus.get("is_proxy"))
        result["is_open_source"] = _goplus_bool(goplus.get("is_open_source"))
        result["can_take_back_ownership"] = _goplus_bool(goplus.get("can_take_back_ownership"))
        result["transfer_pausable"] = _goplus_bool(goplus.get("transfer_pausable"))

        owner = goplus.get("owner_address") or ""
        result["owner_address"] = owner if owner and owner.lower() != ZERO_ADDRESS else None
        result["contract_renounced"] = (not owner or owner.lower() == ZERO_ADDRESS)

        creator = goplus.get("creator_address") or ""
        if creator:
            result["deployer_address"] = creator

        result["holder_count"] = int(goplus.get("holder_count") or 0)

        # Holders from GoPlus
        gp_holders = goplus.get("holders") or []
        holders_list = []
        for h in gp_holders[:10]:
            pct = _goplus_float(h.get("percent")) * 100
            holders_list.append({
                "address": h.get("address", ""),
                "pct": round(pct, 4),
                "is_locked": _goplus_bool(h.get("is_locked")),
                "is_contract": _goplus_bool(h.get("is_contract")),
            })
        if holders_list:
            result["top_holders"] = holders_list
            pcts = [h["pct"] for h in holders_list]
            result["top1_pct"] = round(sum(pcts[:1]), 2)
            result["top5_pct"] = round(sum(pcts[:5]), 2)
            result["top10_pct"] = round(sum(pcts[:10]), 2)

    # ── Step 2: Contract analysis (Web3 + Basescan) ──────────────────────
    try:
        from web3 import Web3
        w3 = Web3(Web3.HTTPProvider(BASE_RPC, request_kwargs={"timeout": 15}))
        checksum_addr = Web3.to_checksum_address(contract_address)

        # Basic metadata
        try:
            contract = w3.eth.contract(address=checksum_addr, abi=ERC20_ABI)
            decimals = contract.functions.decimals().call()
            result["_decimals"] = decimals
            raw_supply = contract.functions.totalSupply().call()
            result["_total_supply"] = raw_supply / (10 ** decimals)
        except Exception as e:
            logger.error(f"ERC20 metadata failed: {e}")

        # Owner check (independent of GoPlus)
        if not goplus:
            try:
                contract = w3.eth.contract(address=checksum_addr, abi=ERC20_ABI)
                owner = contract.functions.owner().call()
                if owner and owner.lower() != ZERO_ADDRESS:
                    result["owner_address"] = owner
                    result["contract_renounced"] = False
                else:
                    result["contract_renounced"] = True
            except Exception:
                result["contract_renounced"] = True

        # Step 3: Transfer pattern analysis
        _analyze_transfers(result, w3, checksum_addr)

    except ImportError:
        logger.error("web3 not installed — skipping Web3 analysis")
    except Exception as e:
        logger.error(f"Web3 analysis failed: {e}")

    # ── Step 4: Contract source (Basescan) ───────────────────────────────
    if basescan_key:
        _analyze_contract_source(result, addr_lower, basescan_key)
        _analyze_deployer(result, addr_lower, basescan_key)

    return result


def _fetch_goplus(address: str) -> dict | None:
    """Fetch GoPlus security data for a Base token."""
    try:
        # GoPlus has SNI issues on some servers — try with verify=True first, fallback to False
        import requests as req
        try:
            resp = req.get(GOPLUS_URL, params={"contract_addresses": address}, timeout=15)
            resp.raise_for_status()
        except req.exceptions.SSLError:
            logger.warning("GoPlus SSL error, retrying without verification")
            resp = req.get(GOPLUS_URL, params={"contract_addresses": address}, timeout=15, verify=False)
            resp.raise_for_status()

        data = resp.json()
        result_data = data.get("result") or {}
        token_data = result_data.get(address.lower())
        if not token_data and result_data:
            token_data = next(iter(result_data.values()))
        return token_data
    except Exception as e:
        logger.error(f"GoPlus request failed: {e}")
        return None


def _analyze_transfers(result: dict, w3, checksum_addr):
    """Analyze last 300 Transfer events for trading patterns."""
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
                wh = wallet_holdings.setdefault(to_addr, {"bought": 0, "sold": 0, "tx": 0, "first_idx": idx})
                wh["bought"] += value
                wh["tx"] += 1
                buy_events.append((log["blockNumber"], to_addr))

            if from_addr.lower() != ZERO_ADDRESS:
                sellers.add(from_addr)
                wh = wallet_holdings.setdefault(from_addr, {"bought": 0, "sold": 0, "tx": 0, "first_idx": idx})
                wh["sold"] += value
                wh["tx"] += 1
                sell_counts[from_addr] = sell_counts.get(from_addr, 0) + 1

        result["unique_buyers"] = len(buyers)
        result["unique_sellers"] = len(sellers)
        result["buyer_seller_ratio"] = round(len(buyers) / len(sellers), 2) if sellers else 0

        # Suspicious dump: received in first 20% of events, sold >70% in ≤3 txns
        early_cutoff = total_events * 0.2
        dump_count = 0
        for addr, wh in wallet_holdings.items():
            total = wh["bought"] + wh["sold"]
            if (total > 0
                    and wh["first_idx"] < early_cutoff
                    and wh["bought"] > 0
                    and wh["sold"] / wh["bought"] > 0.7
                    and wh["tx"] <= 3):
                dump_count += 1
        result["suspicious_dump_wallets"] = dump_count

        # Coordinated buys: 3+ distinct wallets within 30 blocks (~60s on Base)
        buy_events.sort(key=lambda x: x[0])
        cluster_count = 0
        i = 0
        while i < len(buy_events):
            j = i + 1
            while j < len(buy_events) and buy_events[j][0] - buy_events[i][0] <= 30:
                j += 1
            if len(set(w for _, w in buy_events[i:j])) >= 3:
                cluster_count += 1
                i = j
            else:
                i += 1
        result["coordinated_buy_clusters"] = cluster_count

        # Whale sell dominance
        if sell_counts:
            total_sells = sum(sell_counts.values())
            max_sells = max(sell_counts.values())
            if total_sells > 0:
                result["whale_sell_dominance_pct"] = round((max_sells / total_sells) * 100, 1)

        # Token age from earliest log
        if logs:
            try:
                oldest_block = w3.eth.get_block(logs[0]["blockNumber"])
                result["token_age_days"] = round((time.time() - oldest_block["timestamp"]) / 86400, 1)
            except Exception:
                pass

    except Exception as e:
        logger.error(f"Transfer pattern analysis failed: {e}")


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
                result["is_proxy"] = result.get("is_proxy") or bool(
                    re.search(r"delegatecall|upgradeTo", source, re.IGNORECASE)
                )
    except Exception as e:
        logger.error(f"Basescan getsourcecode failed: {e}")


def _analyze_deployer(result: dict, address: str, api_key: str):
    """Get deployer address and history from Basescan."""
    try:
        # Get contract creator
        resp = retry_request(
            BASESCAN_URL,
            params={"module": "contract", "action": "getcontractcreation",
                    "contractaddresses": address, "apikey": api_key},
            timeout=15,
        )
        data = resp.json()
        if data.get("status") == "1":
            creation = (data.get("result") or [{}])[0]
            deployer = creation.get("contractCreator")
            if deployer:
                result["deployer_address"] = deployer

                # Get deployer's transaction history
                resp2 = retry_request(
                    BASESCAN_URL,
                    params={"module": "account", "action": "txlist", "address": deployer,
                            "apikey": api_key, "page": 1, "offset": 100, "sort": "asc"},
                    timeout=15,
                )
                data2 = resp2.json()
                if data2.get("status") == "1":
                    txs = data2.get("result") or []
                    creations = [t for t in txs if not t.get("to")]
                    count = max(0, len(creations) - 1)  # exclude current contract
                    result["deployer_contract_count"] = count
                    result["deployer_is_serial"] = count > 3
    except Exception as e:
        logger.error(f"Basescan deployer analysis failed: {e}")


def _goplus_bool(val) -> bool:
    if val in ("1", 1, True):
        return True
    if val in ("0", 0, False):
        return False
    return False


def _goplus_float(val) -> float:
    try:
        if val in ("", None):
            return 0.0
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def _empty_result() -> dict:
    return {
        # GoPlus security
        "is_honeypot": False,
        "buy_tax_pct": 0.0,
        "sell_tax_pct": 0.0,
        "is_mintable": False,
        "is_proxy": False,
        "is_open_source": False,
        "can_take_back_ownership": False,
        "transfer_pausable": False,
        "owner_address": None,
        "contract_renounced": True,
        # Contract analysis
        "contract_verified": False,
        "has_mint_function": False,
        # Holders
        "top1_pct": 0,
        "top5_pct": 0,
        "top10_pct": 0,
        "holder_count": 0,
        "top_holders": [],
        # Trading patterns
        "unique_buyers": 0,
        "unique_sellers": 0,
        "buyer_seller_ratio": 0,
        "suspicious_dump_wallets": 0,
        "coordinated_buy_clusters": 0,
        "whale_sell_dominance_pct": 0,
        # Deployer
        "deployer_address": None,
        "deployer_contract_count": 0,
        "deployer_is_serial": False,
        # Age
        "token_age_days": None,
        # Internal
        "_decimals": 18,
        "_total_supply": 0,
    }
