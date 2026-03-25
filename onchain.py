import time
from collections import defaultdict

import requests


BASE_RPC = "https://mainnet.base.org"
SOLANA_RPC = "https://api.mainnet-beta.solana.com"
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ERC20_CALLS = {
    "name": "0x06fdde03",
    "symbol": "0x95d89b41",
    "decimals": "0x313ce567",
    "totalSupply": "0x18160ddd",
}
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
ZERO_ADDRESS = "0x" + ("0" * 40)


def _rpc(url: str, method: str, params: list, timeout: int = 30):
    response = requests.post(
        url,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("error"):
        raise RuntimeError(payload["error"].get("message", str(payload["error"])))
    return payload.get("result")


def _progress(callback, message: str, percent=None) -> None:
    if callback:
        callback(message, percent)


def _decode_uint(value: str) -> int:
    try:
        return int(value, 16)
    except Exception:
        return 0


def _decode_string(value: str) -> str:
    if not value or value == "0x":
        return "Unknown"
    try:
        raw = bytes.fromhex(value[2:])
        if len(raw) >= 96:
            length = int.from_bytes(raw[64:96], "big")
            return raw[96 : 96 + length].decode("utf-8", errors="ignore").strip("\x00") or "Unknown"
        return raw.decode("utf-8", errors="ignore").strip("\x00") or "Unknown"
    except Exception:
        return "Unknown"


def _eth_call(contract: str, data: str) -> str:
    return _rpc(BASE_RPC, "eth_call", [{"to": contract, "data": data}, "latest"]) or "0x"


def _cluster_events(events: list[tuple[int, str]]) -> list[dict]:
    events = sorted(events)
    clusters = []
    left = 0
    for right in range(len(events)):
        while events[right][0] - events[left][0] > 60:
            left += 1
        wallets = {wallet for _, wallet in events[left : right + 1]}
        if len(wallets) >= 3:
            cluster = {
                "timestamp": events[left][0],
                "wallet_count": len(wallets),
                "sample": sorted(wallets)[:3],
            }
            if not clusters or cluster["timestamp"] - clusters[-1]["timestamp"] > 60:
                clusters.append(cluster)
    return clusters


def analyze_base(contract: str, progress_cb=None) -> dict:
    _progress(progress_cb, "Connecting to Base RPC", 8)
    decimals = _decode_uint(_eth_call(contract, ERC20_CALLS["decimals"]))
    total_supply_raw = _decode_uint(_eth_call(contract, ERC20_CALLS["totalSupply"]))
    total_supply = total_supply_raw / (10**decimals) if decimals and decimals <= 30 else total_supply_raw

    result = {
        "name": _decode_string(_eth_call(contract, ERC20_CALLS["name"])),
        "symbol": _decode_string(_eth_call(contract, ERC20_CALLS["symbol"])),
        "decimals": decimals,
        "total_supply": total_supply,
    }

    latest_block = int(_rpc(BASE_RPC, "eth_blockNumber", []), 16)
    step = 4000
    start_block = max(0, latest_block - step)
    logs = []

    _progress(progress_cb, "Fetching up to 300 recent Transfer logs", 18)
    while start_block >= 0 and len(logs) < 300:
        chunk = _rpc(
            BASE_RPC,
            "eth_getLogs",
            [
                {
                    "fromBlock": hex(start_block),
                    "toBlock": hex(min(start_block + step - 1, latest_block)),
                    "address": contract,
                    "topics": [TRANSFER_TOPIC],
                }
            ],
            timeout=40,
        ) or []
        logs = chunk + logs
        if start_block == 0:
            break
        start_block = max(0, start_block - step)
    logs = logs[-300:]

    _progress(progress_cb, f"Loaded {len(logs)} transfer events", 34)
    transfers = []
    block_numbers = set()
    for entry in logs:
        topics = entry.get("topics") or []
        if len(topics) < 3:
            continue
        amount_raw = _decode_uint(entry.get("data", "0x0"))
        amount = amount_raw / (10**decimals) if decimals and decimals <= 30 else amount_raw
        block_number = int(entry.get("blockNumber", "0x0"), 16)
        transfers.append(
            {
                "from": ("0x" + topics[1][-40:]).lower(),
                "to": ("0x" + topics[2][-40:]).lower(),
                "amount": amount,
                "block": block_number,
                "tx": entry.get("transactionHash", ""),
            }
        )
        block_numbers.add(block_number)

    _progress(progress_cb, "Resolving block timestamps", 46)
    block_times = {}
    for block_number in sorted(block_numbers):
        block = _rpc(BASE_RPC, "eth_getBlockByNumber", [hex(block_number), False], timeout=20)
        if block and block.get("timestamp"):
            block_times[block_number] = int(block["timestamp"], 16)

    if block_times:
        first_seen = min(block_times.values())
        result["token_age_days"] = round((time.time() - first_seen) / 86400, 2)
    else:
        result["token_age_days"] = None

    _progress(progress_cb, "Calculating holder distribution and flow", 58)
    balances = defaultdict(float)
    received = defaultdict(float)
    sent = defaultdict(list)
    buyer_wallets = set()
    seller_wallets = set()
    enriched_transfers = []

    for transfer in transfers:
        timestamp = block_times.get(transfer["block"])
        enriched = {**transfer, "timestamp": timestamp}
        enriched_transfers.append(enriched)

        if transfer["from"] != ZERO_ADDRESS:
            balances[transfer["from"]] -= transfer["amount"]
            seller_wallets.add(transfer["from"])
            sent[transfer["from"]].append((transfer["tx"], transfer["amount"]))
        if transfer["to"] != ZERO_ADDRESS:
            balances[transfer["to"]] += transfer["amount"]
            buyer_wallets.add(transfer["to"])
            received[transfer["to"]] += transfer["amount"]

    positive_balances = {wallet: value for wallet, value in balances.items() if value > 0 and wallet != ZERO_ADDRESS}
    supply_base = result["total_supply"] or sum(positive_balances.values()) or 1
    top_balance = max(positive_balances.values(), default=0)

    _progress(progress_cb, "Detecting suspicious wallets", 64)
    early_cutoff = max(1, len(enriched_transfers) // 5)
    early_wallets = {
        transfer["to"]
        for transfer in sorted(enriched_transfers, key=lambda item: (item["timestamp"] or 0, item["block"]))[:early_cutoff]
        if transfer["to"] != ZERO_ADDRESS
    }
    suspicious_wallets = []
    for wallet in early_wallets:
        total_received = received.get(wallet, 0)
        if total_received <= 0:
            continue
        for tx_hash, amount in sent.get(wallet, []):
            dump_ratio = amount / total_received
            if dump_ratio > 0.7:
                suspicious_wallets.append(
                    {"address": wallet, "dump_pct": round(dump_ratio * 100, 2), "tx": tx_hash}
                )
                break

    _progress(progress_cb, "Detecting coordinated wallets", 70)
    buy_events = [
        (transfer["timestamp"], transfer["to"])
        for transfer in enriched_transfers
        if transfer["timestamp"] and transfer["to"] != ZERO_ADDRESS
    ]
    clusters = _cluster_events(buy_events)

    result.update(
        {
            "unique_buyers": len(buyer_wallets),
            "unique_sellers": len(seller_wallets),
            "unique_holders_window": len(positive_balances),
            "top_holder_pct": round((top_balance / supply_base) * 100, 2) if supply_base else 0,
            "suspicious_wallets": suspicious_wallets[:20],
            "suspicious_wallet_count": len(suspicious_wallets),
            "coordinated_clusters": clusters[:10],
            "cluster_count": len(clusters),
            "recent_transfers": len(enriched_transfers),
        }
    )
    return result


def analyze_solana(mint: str, progress_cb=None) -> dict:
    _progress(progress_cb, "Connecting to Solana RPC", 8)
    supply = _rpc(SOLANA_RPC, "getTokenSupply", [mint], timeout=20)
    supply_info = (supply or {}).get("value") or {}
    total_supply = float(supply_info.get("uiAmount") or 0)
    decimals = int(supply_info.get("decimals") or 0)

    result = {
        "name": "Unknown",
        "symbol": mint[:4].upper(),
        "decimals": decimals,
        "total_supply": total_supply,
    }

    _progress(progress_cb, "Fetching 300 recent signatures", 18)
    signatures_response = _rpc(SOLANA_RPC, "getSignaturesForAddress", [mint, {"limit": 300}], timeout=30) or []
    signatures = [entry["signature"] for entry in signatures_response if entry.get("signature")]
    block_times = [entry.get("blockTime") for entry in signatures_response if entry.get("blockTime")]
    result["token_age_days"] = round((time.time() - min(block_times)) / 86400, 2) if block_times else None

    _progress(progress_cb, "Fetching token accounts and holders", 34)
    accounts = _rpc(
        SOLANA_RPC,
        "getProgramAccounts",
        [
            TOKEN_PROGRAM,
            {
                "encoding": "jsonParsed",
                "filters": [
                    {"dataSize": 165},
                    {"memcmp": {"offset": 0, "bytes": mint}},
                ],
            },
        ],
        timeout=40,
    ) or []

    holders = []
    for account in accounts:
        parsed = (((account.get("account") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
        amount = float((((parsed.get("tokenAmount") or {}).get("uiAmount")) or 0))
        owner = parsed.get("owner")
        if owner and amount > 0:
            holders.append({"owner": owner, "amount": amount})

    _progress(progress_cb, f"Parsing {min(len(signatures), 120)} transactions", 50)
    inbound = defaultdict(float)
    outbound = defaultdict(list)
    buyers = set()
    sellers = set()
    buy_events = []

    for signature in signatures[:120]:
        transaction = _rpc(
            SOLANA_RPC,
            "getTransaction",
            [signature, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}],
            timeout=20,
        )
        if not transaction:
            continue

        timestamp = transaction.get("blockTime")
        meta = transaction.get("meta") or {}
        pre_balances = meta.get("preTokenBalances") or []
        post_balances = meta.get("postTokenBalances") or []

        accounts_list = []
        message = ((transaction.get("transaction") or {}).get("message") or {})
        account_keys = message.get("accountKeys") or []
        for account in account_keys:
            accounts_list.append(account["pubkey"] if isinstance(account, dict) else account)

        pre_map = {
            entry["accountIndex"]: float(((entry.get("uiTokenAmount") or {}).get("uiAmount")) or 0)
            for entry in pre_balances
            if entry.get("mint") == mint
        }
        post_map = {
            entry["accountIndex"]: float(((entry.get("uiTokenAmount") or {}).get("uiAmount")) or 0)
            for entry in post_balances
            if entry.get("mint") == mint
        }

        for index in set(pre_map) | set(post_map):
            delta = post_map.get(index, 0) - pre_map.get(index, 0)
            if abs(delta) < 1e-9:
                continue
            wallet = accounts_list[index] if index < len(accounts_list) else f"acct_{index}"
            if delta > 0:
                inbound[wallet] += delta
                buyers.add(wallet)
                if timestamp:
                    buy_events.append((timestamp, wallet))
            else:
                sellers.add(wallet)
                outbound[wallet].append((signature, abs(delta)))

    _progress(progress_cb, "Evaluating suspicious wallets and clusters", 68)
    holder_total = total_supply or sum(holder["amount"] for holder in holders) or 1
    top_holder_amount = max((holder["amount"] for holder in holders), default=0)

    suspicious_wallets = []
    cutoff = max(1, len(buy_events) // 5)
    early_wallets = {wallet for _, wallet in sorted(buy_events)[:cutoff]}
    for wallet in early_wallets:
        total_received = inbound.get(wallet, 0)
        if total_received <= 0:
            continue
        for signature, amount in outbound.get(wallet, []):
            dump_ratio = amount / total_received
            if dump_ratio > 0.7:
                suspicious_wallets.append(
                    {"address": wallet, "dump_pct": round(dump_ratio * 100, 2), "tx": signature}
                )
                break

    clusters = _cluster_events(buy_events)
    result.update(
        {
            "unique_buyers": len(buyers),
            "unique_sellers": len(sellers),
            "unique_holders_window": len(holders),
            "top_holder_pct": round((top_holder_amount / holder_total) * 100, 2) if holder_total else 0,
            "suspicious_wallets": suspicious_wallets[:20],
            "suspicious_wallet_count": len(suspicious_wallets),
            "coordinated_clusters": clusters[:10],
            "cluster_count": len(clusters),
            "recent_transfers": min(len(signatures), 120),
        }
    )
    return result
