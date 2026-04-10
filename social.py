"""
social.py — GitHub Dev Signals
Prefers official GitHub URLs when available and scores search results conservatively.
"""
import logging
from datetime import datetime, timezone
from urllib.parse import urlparse

from utils import retry_request

logger = logging.getLogger(__name__)

GITHUB_SEARCH_URL = "https://api.github.com/search/repositories"
GITHUB_REPO_URL = "https://api.github.com/repos/{owner_repo}"


def check_social(token_name: str, token_symbol: str, official_urls: list[str] | None = None) -> dict:
    """Resolve likely GitHub repo for the token and estimate match confidence."""
    official_urls = [url for url in (official_urls or []) if url]
    default = _default_result()

    github_repo_ref = _extract_github_repo(official_urls)
    if github_repo_ref:
        repo = _fetch_repo(github_repo_ref)
        if repo:
            return _build_repo_result(repo, confidence=1.0, status="ok", detail="Matched official GitHub URL")
        default["_source_status"]["github"] = {
            "status": "error",
            "detail": "Official GitHub URL could not be fetched",
            "confidence": 0.0,
        }
        return default

    if not token_name and not token_symbol:
        default["_source_status"]["github"] = {
            "status": "not_checked",
            "detail": "No token name/symbol for GitHub lookup",
            "confidence": 0.0,
        }
        return default

    query = " ".join(part for part in [token_symbol, token_name, "crypto"] if part).strip()
    try:
        resp = retry_request(
            GITHUB_SEARCH_URL,
            params={"q": query, "sort": "stars", "per_page": 5},
            headers={"Accept": "application/vnd.github.v3+json"},
            timeout=10,
        )
        data = resp.json()
    except Exception as exc:
        logger.error(f"GitHub search failed: {exc}")
        default["_source_status"]["github"] = {
            "status": "error",
            "detail": f"GitHub search failed: {exc}",
            "confidence": 0.0,
        }
        return default

    items = data.get("items") or []
    if not items:
        default["_source_status"]["github"] = {
            "status": "not_found",
            "detail": "GitHub search returned no repositories",
            "confidence": 0.25,
        }
        return default

    official_hosts = _extract_hosts(official_urls)
    best_repo = None
    best_confidence = 0.0
    for repo in items[:5]:
        confidence = _repo_match_confidence(repo, token_name, token_symbol, official_hosts)
        if confidence > best_confidence:
            best_repo = repo
            best_confidence = confidence

    if not best_repo:
        default["_source_status"]["github"] = {
            "status": "not_found",
            "detail": "No GitHub repository looked relevant",
            "confidence": 0.25,
        }
        return default

    if best_confidence >= 0.65:
        return _build_repo_result(
            best_repo,
            confidence=best_confidence,
            status="ok",
            detail="GitHub search produced a plausible match",
        )

    default.update(_build_repo_result(best_repo, confidence=best_confidence, status="ambiguous", detail="GitHub match is ambiguous"))
    default["github_found"] = False
    default["github_active"] = False
    return default


def _fetch_repo(owner_repo: str) -> dict | None:
    try:
        resp = retry_request(
            GITHUB_REPO_URL.format(owner_repo=owner_repo),
            headers={"Accept": "application/vnd.github.v3+json"},
            timeout=10,
        )
        return resp.json()
    except Exception as exc:
        logger.error(f"GitHub repo fetch failed for {owner_repo}: {exc}")
        return None


def _build_repo_result(repo: dict, *, confidence: float, status: str, detail: str) -> dict:
    stars = repo.get("stargazers_count") or 0
    html_url = repo.get("html_url")
    pushed_at = repo.get("pushed_at")
    last_commit_days = None
    is_active = False
    if pushed_at:
        try:
            pushed_dt = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
            last_commit_days = (datetime.now(timezone.utc) - pushed_dt).days
            is_active = last_commit_days < 45
        except Exception:
            pass

    return {
        "github_found": status == "ok",
        "github_url": html_url,
        "github_stars": stars,
        "github_last_commit_days": last_commit_days,
        "github_contributors": 0,
        "github_active": is_active if status == "ok" else False,
        "github_confidence": round(float(confidence), 2),
        "_source_status": {
            "github": {
                "status": status,
                "detail": detail,
                "confidence": round(float(confidence), 2),
            }
        },
    }


def _repo_match_confidence(repo: dict, token_name: str, token_symbol: str, official_hosts: set[str]) -> float:
    text = " ".join(
        [
            repo.get("name") or "",
            repo.get("full_name") or "",
            repo.get("description") or "",
            repo.get("homepage") or "",
        ]
    ).lower()

    name_norm = _normalize(token_name)
    symbol_norm = _normalize(token_symbol)
    score = 0.0

    if name_norm and name_norm in _normalize(text):
        score += 0.45
    if symbol_norm and symbol_norm in _normalize(repo.get("name") or ""):
        score += 0.25
    elif symbol_norm and symbol_norm in _normalize(text):
        score += 0.15

    homepage = repo.get("homepage") or ""
    if homepage:
        host = _host(homepage)
        if host and host in official_hosts:
            score += 0.35

    stars = repo.get("stargazers_count") or 0
    if stars >= 200:
        score += 0.15
    elif stars >= 20:
        score += 0.05

    archived = bool(repo.get("archived"))
    if archived:
        score -= 0.2

    return max(0.0, min(1.0, round(score, 2)))


def _extract_github_repo(urls: list[str]) -> str | None:
    for url in urls:
        parsed = urlparse(url)
        if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
            continue
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"
    return None


def _extract_hosts(urls: list[str]) -> set[str]:
    hosts = set()
    for url in urls:
        host = _host(url)
        if host:
            hosts.add(host)
    return hosts


def _host(url: str) -> str:
    try:
        return (urlparse(url).netloc or "").lower().removeprefix("www.")
    except Exception:
        return ""


def _normalize(value: str | None) -> str:
    if not value:
        return ""
    return "".join(ch for ch in value.lower() if ch.isalnum())


def _default_result() -> dict:
    return {
        "github_found": False,
        "github_url": None,
        "github_stars": 0,
        "github_last_commit_days": None,
        "github_contributors": 0,
        "github_active": False,
        "github_confidence": 0.0,
        "_source_status": {
            "github": {
                "status": "unknown",
                "detail": "Not checked yet",
                "confidence": 0.0,
            }
        },
    }
