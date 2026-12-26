"""GitHub commits on your chosen repos (public REST API, no account needed).

shortcut: unauthenticated = public repos only and 60 requests/hour; add a GITHUB_TOKEN header if you need private repos.
"""

from __future__ import annotations

from datetime import datetime

import requests

API = "https://api.github.com/repos/{repo}/commits"


def commit_times(repo: str, since: datetime, until: datetime, timeout: float = 15.0) -> list[datetime]:
    """Commit times (aware UTC) on `repo` ("owner/name") between since and until."""
    r = requests.get(API.format(repo=repo), params={"since": since.isoformat(), "until": until.isoformat(), "per_page": 100},
                     headers={"Accept": "application/vnd.github+json"}, timeout=timeout)
    r.raise_for_status()
    return [datetime.fromisoformat(c["commit"]["committer"]["date"].replace("Z", "+00:00")) for c in r.json()]
