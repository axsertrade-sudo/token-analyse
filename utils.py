"""
utils.py — Shared Utilities
Address validation, retry logic, logging setup.
"""
import logging
import re
import time
import requests

logger = logging.getLogger(__name__)

# Known exchange funding wallets (Solana)
KNOWN_EXCHANGES = {
    "5tzFkiKscjHK4t8MBkEgQ3AHRsm3VG3dZS4yMFDzbyP": "Binance",
    "2ojv9BAiHUrvsm9gxDe7fJSzbNZSJcxZvf8dqmWGHG8S": "Binance",
    "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM": "FTX",
    "ASTyfSima4LLAdDgoFGkgqoKowG1LZFDr9fAQrg7iaJZ": "Coinbase",
    "H8sMJSCQxfKiFTCfDR3DUMLPwcRbM61LGFJ8N4dK3WjS": "Coinbase",
    "4jpwTqt1qZoR7E6jNv7PkBEWwXsBpoMFMDi7LpvRzWBE": "Kraken",
}


def validate_address(address: str) -> tuple:
    """Returns (normalized_address, chain) or raises ValueError."""
    address = address.strip()
    if not address:
        raise ValueError("Address is empty")

    # Base: starts with 0x, 42 chars hex
    if address.startswith("0x"):
        if re.match(r"^0x[0-9a-fA-F]{40}$", address):
            return address.lower(), "base"
        raise ValueError(f"Invalid Base address format: expected 0x + 40 hex chars")

    # Solana: base58, 32-44 chars, no 0/O/I/l
    if re.match(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$", address):
        return address, "solana"

    raise ValueError(f"Unrecognized address format: {address[:20]}...")


def retry_request(url, params=None, headers=None, max_retries=3, backoff=2, timeout=10):
    """GET with exponential backoff. Returns Response or raises after all retries fail."""
    masked_url = _mask_api_key(url)
    for attempt in range(max_retries):
        try:
            t0 = time.time()
            resp = requests.get(url, params=params, headers=headers, timeout=timeout)
            elapsed = round(time.time() - t0, 2)
            logger.info(f"GET {masked_url} → {resp.status_code} ({elapsed}s)")

            if resp.status_code == 429:
                wait = backoff * (attempt + 1)
                logger.warning(f"Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue

            resp.raise_for_status()
            return resp
        except requests.exceptions.Timeout:
            logger.warning(f"Timeout on attempt {attempt+1}/{max_retries}: {masked_url}")
            if attempt < max_retries - 1:
                time.sleep(backoff * (attempt + 1))
            continue
        except requests.exceptions.HTTPError:
            raise
        except Exception as e:
            logger.error(f"Request failed: {masked_url} — {e}")
            if attempt < max_retries - 1:
                time.sleep(backoff)
                continue
            raise
    raise requests.exceptions.ConnectionError(f"All {max_retries} retries failed for {masked_url}")


def retry_post(url, json_data=None, headers=None, max_retries=3, backoff=2, timeout=10):
    """POST with exponential backoff."""
    masked_url = _mask_api_key(url)
    for attempt in range(max_retries):
        try:
            t0 = time.time()
            resp = requests.post(url, json=json_data, headers=headers, timeout=timeout)
            elapsed = round(time.time() - t0, 2)
            logger.info(f"POST {masked_url} → {resp.status_code} ({elapsed}s)")

            if resp.status_code == 429:
                wait = backoff * (attempt + 1)
                logger.warning(f"Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue

            resp.raise_for_status()
            return resp
        except requests.exceptions.Timeout:
            logger.warning(f"Timeout on attempt {attempt+1}/{max_retries}: {masked_url}")
            if attempt < max_retries - 1:
                time.sleep(backoff * (attempt + 1))
            continue
        except requests.exceptions.HTTPError:
            raise
        except Exception as e:
            logger.error(f"POST failed: {masked_url} — {e}")
            if attempt < max_retries - 1:
                time.sleep(backoff)
                continue
            raise
    raise requests.exceptions.ConnectionError(f"All {max_retries} retries failed for {masked_url}")


def shorten_address(address: str, chars=6) -> str:
    if not address:
        return "unknown"
    if len(address) > chars * 2 + 3:
        return f"{address[:chars]}...{address[-4:]}"
    return address


def classify_funding_source(address: str) -> tuple:
    """Returns (label, type) for a funding wallet address."""
    if not address:
        return "unknown", "unknown"
    label = KNOWN_EXCHANGES.get(address)
    if label:
        return label, "exchange"
    return shorten_address(address), "unknown"


def setup_logging():
    handlers = [logging.StreamHandler()]
    try:
        handlers.append(logging.FileHandler("/var/log/token-scanner.log"))
    except OSError:
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    return logging.getLogger("token-scanner")


def _mask_api_key(url: str) -> str:
    """Mask API keys in URLs for logging."""
    import re
    return re.sub(r'(api[_-]?key=)[^&]+', r'\1***', url, flags=re.IGNORECASE)
