"""
social.py — GitHub Dev Signals
No Twitter scraping — DexScreener already has social links.
"""
import logging
from datetime import datetime, timezone
from utils import retry_request

logger = logging.getLogger(__name__)

GITHUB_SEARCH_URL = "https://api.github.com/search/repositories"


def check_social(token_name: str, token_symbol: str) -> dict:
    """Search GitHub for project repositories."""
    default = {
        "github_found": False,
        "github_url": None,
        "github_stars": 0,
        "github_last_commit_days": None,
        "github_contributors": 0,
        "github_active": False,
    }

    if not token_name and not token_symbol:
        return default

    query = f"{token_symbol} {token_name} crypto"
    try:
        resp = retry_request(
            GITHUB_SEARCH_URL,
            params={"q": query, "sort": "stars", "per_page": 5},
            headers={"Accept": "application/vnd.github.v3+json"},
            timeout=10,
        )
        data = resp.json()
    except Exception as e:
        logger.error(f"GitHub search failed: {e}")
        return default

    items = data.get("items") or []
    # Filter: must have >10 stars per spec
    qualified = [i for i in items if (i.get("stargazers_count") or 0) > 10]
    if not qualified:
        return default

    repo = qualified[0]
    stars = repo.get("stargazers_count") or 0
    html_url = repo.get("html_url")
    pushed_at = repo.get("pushed_at")

    last_commit_days = None
    is_active = False
    if pushed_at:
        try:
            pushed_dt = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            last_commit_days = (now - pushed_dt).days
            is_active = last_commit_days < 30
        except Exception:
            pass

    return {
        "github_found": True,
        "github_url": html_url,
        "github_stars": stars,
        "github_last_commit_days": last_commit_days,
        "github_contributors": 0,
        "github_active": is_active,
    }
