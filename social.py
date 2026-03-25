import re
from datetime import datetime, timedelta, timezone

import requests


GITHUB_API = "https://api.github.com"
NITTER_INSTANCES = [
    "https://nitter.net",
    "https://nitter.privacydev.net",
    "https://nitter.poast.org",
]
HEADERS = {"User-Agent": "token-risk-analyzer/1.0"}


def fetch_github(token_name: str, token_symbol: str) -> dict:
    result = {"found": False}
    queries = []
    for candidate in [token_name, token_symbol]:
        cleaned = (candidate or "").strip()
        if cleaned and cleaned not in {"Unknown", "???"}:
            queries.append(cleaned)

    repo = None
    for query in queries:
        try:
            response = requests.get(
                f"{GITHUB_API}/search/repositories",
                params={"q": query, "sort": "stars", "order": "desc", "per_page": 5},
                headers=HEADERS,
                timeout=15,
            )
            if response.ok:
                items = response.json().get("items") or []
                if items:
                    repo = items[0]
                    break
        except Exception:
            continue

    if not repo:
        result["note"] = "No GitHub repository found"
        return result

    result.update(
        {
            "found": True,
            "repo_name": repo.get("full_name"),
            "stars": repo.get("stargazers_count", 0),
            "description": repo.get("description"),
            "language": repo.get("language"),
        }
    )

    pushed_at = repo.get("pushed_at") or repo.get("updated_at")
    if pushed_at:
        try:
            pushed_dt = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
            result["days_since_commit"] = (datetime.now(timezone.utc) - pushed_dt).days
        except Exception:
            result["days_since_commit"] = None
    else:
        result["days_since_commit"] = None

    try:
        contributors = requests.get(
            f"{GITHUB_API}/repos/{repo['full_name']}/contributors",
            params={"per_page": 100, "anon": "true"},
            headers=HEADERS,
            timeout=15,
        )
        if contributors.ok:
            result["contributors"] = len(contributors.json())
    except Exception:
        result["contributors"] = None

    try:
        since = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()
        commits = requests.get(
            f"{GITHUB_API}/repos/{repo['full_name']}/commits",
            params={"since": since, "per_page": 100},
            headers=HEADERS,
            timeout=15,
        )
        if commits.ok:
            result["commits_last_year"] = len(commits.json())
    except Exception:
        result["commits_last_year"] = None

    return result


def fetch_twitter(token_name: str, token_symbol: str) -> dict:
    query = (token_symbol or "").strip() or (token_name or "").strip()
    result = {"found": False, "query": query, "tweet_count": 0, "unique_accounts": 0, "tweets": []}
    if not query:
        return result

    for instance in NITTER_INSTANCES:
        try:
            response = requests.get(
                f"{instance}/search",
                params={"q": query, "f": "tweets"},
                headers={**HEADERS, "Accept": "text/html"},
                timeout=15,
            )
            if not response.ok:
                continue

            html = response.text
            tweet_blocks = re.findall(r'<div class="tweet-content[^"]*"[^>]*>(.*?)</div>', html, re.DOTALL)
            username_matches = re.findall(r'class="username"[^>]*>@([A-Za-z0-9_]+)', html)

            tweets = []
            for block in tweet_blocks:
                cleaned = re.sub(r"<[^>]+>", " ", block)
                cleaned = re.sub(r"\s+", " ", cleaned).strip()
                if cleaned:
                    tweets.append(cleaned[:220])

            if tweets or username_matches:
                result.update(
                    {
                        "found": True,
                        "instance": instance,
                        "tweet_count": len(tweet_blocks),
                        "unique_accounts": len(set(username_matches)),
                        "tweets": tweets[:5],
                    }
                )
                return result
        except Exception:
            continue

    return result
