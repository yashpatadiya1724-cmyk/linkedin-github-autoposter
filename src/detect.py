"""
detect.py — GitHub event detection and dedup logic.

Fetches recent GitHub events via REST API and returns only those
not yet processed, based on the state file at state/processed.json.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

STARS_MILESTONES = [10, 50, 100, 500, 1000]
STATE_PATH = Path("state/processed.json")
GITHUB_API = "https://api.github.com"


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class GitHubEvent:
    """A single detected GitHub event ready for drafting."""
    event_id: str        # unique key used for dedup
    event_type: str      # merged_pr | closed_issue | commented_issue | star_milestone | starred_digest
    title: str
    description: str
    repo_name: str
    repo_owner: str
    html_url: str
    item_url: str        # direct URL for the PR / issue / repo
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------

def load_state() -> dict:
    """Load the processed-events state from disk. Returns a fresh dict if missing."""
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except json.JSONDecodeError:
            logger.warning("state/processed.json is corrupt — starting fresh.")
    return {"processed_ids": [], "star_milestones": {}}


def save_state(state: dict) -> None:
    """Persist the state dict to disk."""
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2))


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _search(token: str, query: str, per_page: int = 30) -> list[dict]:
    """Call the GitHub search/issues endpoint and return items."""
    url = f"{GITHUB_API}/search/issues"
    params = {"q": query, "per_page": per_page, "sort": "updated", "order": "desc"}
    r = requests.get(url, headers=_headers(token), params=params, timeout=30)
    r.raise_for_status()
    return r.json().get("items", [])


def _repo_parts(item: dict) -> tuple[str, str]:
    """Return (owner, repo_name) from a search result item."""
    parts = item["repository_url"].split("/")
    return parts[-2], parts[-1]


# ---------------------------------------------------------------------------
# Event detectors
# ---------------------------------------------------------------------------

def detect_merged_prs(token: str, username: str, since_days: int = 7) -> list[dict]:
    """Fetch PRs authored by *username* that have been merged recently."""
    since = (datetime.now(timezone.utc) - timedelta(days=since_days)).strftime("%Y-%m-%d")
    query = f"author:{username} type:pr is:merged updated:>{since}"
    return _search(token, query)


def detect_closed_issues(token: str, username: str, since_days: int = 7) -> list[dict]:
    """Fetch issues opened by *username* that have been closed recently."""
    since = (datetime.now(timezone.utc) - timedelta(days=since_days)).strftime("%Y-%m-%d")
    query = f"author:{username} type:issue is:closed updated:>{since}"
    return _search(token, query)


def detect_commented_closed_issues(token: str, username: str, since_days: int = 7) -> list[dict]:
    """
    Fetch issues in *other people's* repos where *username* commented and
    the issue is now closed.  Excludes issues authored by *username* and
    repos owned by *username*.
    """
    since = (datetime.now(timezone.utc) - timedelta(days=since_days)).strftime("%Y-%m-%d")
    query = (
        f"commenter:{username} type:issue is:closed "
        f"-author:{username} -user:{username} updated:>{since}"
    )
    return _search(token, query)


def detect_star_milestones(token: str, username: str, state: dict) -> list[dict]:
    """
    Check all public repos owned by *username* for newly crossed star
    milestones.  Updates state['star_milestones'] in-place.

    Returns a list of dicts: {repo, milestone, stars}.
    """
    url = f"{GITHUB_API}/users/{username}/repos"
    r = requests.get(
        url,
        headers=_headers(token),
        params={"per_page": 100, "type": "owner", "sort": "updated"},
        timeout=30,
    )
    r.raise_for_status()
    repos = r.json()

    star_state: dict = state.setdefault("star_milestones", {})
    milestones_hit: list[dict] = []

    for repo in repos:
        if repo.get("private"):
            continue
        name: str = repo["name"]
        stars: int = repo.get("stargazers_count", 0)
        last_milestone: int = star_state.get(name, 0)

        for milestone in STARS_MILESTONES:
            if stars >= milestone > last_milestone:
                milestones_hit.append({"repo": repo, "milestone": milestone, "stars": stars})
                star_state[name] = milestone  # record highest milestone crossed this run

    return milestones_hit


def detect_starred_repos(token: str, username: str, since_days: int = 7) -> list[dict]:
    """
    Return public repos that *username* starred within the last *since_days* days.
    Uses the star+json media type to get the starred_at timestamp.
    """
    url = f"{GITHUB_API}/users/{username}/starred"
    headers = {**_headers(token), "Accept": "application/vnd.github.star+json"}
    r = requests.get(url, headers=headers, params={"per_page": 30}, timeout=30)
    r.raise_for_status()

    cutoff = datetime.now(timezone.utc) - timedelta(days=since_days)
    items: list[dict] = []
    for item in r.json():
        starred_at_str = item.get("starred_at", "")
        if starred_at_str:
            starred_at = datetime.fromisoformat(starred_at_str.replace("Z", "+00:00"))
            if starred_at >= cutoff:
                items.append(item["repo"])
    return items


# ---------------------------------------------------------------------------
# Main builder
# ---------------------------------------------------------------------------

def build_events(
    token: str,
    username: str,
    state: dict,
    weekly_digest: bool = False,
) -> list[GitHubEvent]:
    """
    Detect all new GitHub events for *username* and return those not yet in
    *state['processed_ids']*.  Updates *state* in-place with new IDs.
    """
    processed: set[str] = set(state.get("processed_ids", []))
    new_events: list[GitHubEvent] = []

    # 1. Merged PRs -------------------------------------------------------
    for item in detect_merged_prs(token, username):
        owner, repo = _repo_parts(item)
        event_id = f"pr_merged_{item['number']}_{owner}_{repo}"
        if event_id in processed:
            continue
        new_events.append(GitHubEvent(
            event_id=event_id,
            event_type="merged_pr",
            title=f"PR merged: {item['title']}",
            description=(item.get("body") or "")[:1000],
            repo_name=repo,
            repo_owner=owner,
            html_url=item["html_url"],
            item_url=item["html_url"],
        ))

    # 2. Issues I opened that were closed ---------------------------------
    for item in detect_closed_issues(token, username):
        owner, repo = _repo_parts(item)
        event_id = f"issue_closed_{item['number']}_{owner}_{repo}"
        if event_id in processed:
            continue
        new_events.append(GitHubEvent(
            event_id=event_id,
            event_type="closed_issue",
            title=f"Issue closed: {item['title']}",
            description=(item.get("body") or "")[:1000],
            repo_name=repo,
            repo_owner=owner,
            html_url=item["html_url"],
            item_url=item["html_url"],
        ))

    # 3. Issues I commented on (not mine) that got closed -----------------
    for item in detect_commented_closed_issues(token, username):
        owner, repo = _repo_parts(item)
        event_id = f"commented_closed_{item['number']}_{owner}_{repo}"
        if event_id in processed:
            continue
        new_events.append(GitHubEvent(
            event_id=event_id,
            event_type="commented_issue",
            title=f"Issue resolved (I contributed): {item['title']}",
            description=(item.get("body") or "")[:1000],
            repo_name=repo,
            repo_owner=owner,
            html_url=item["html_url"],
            item_url=item["html_url"],
            extra={"project_maintainer": owner},
        ))

    # 4. Star milestones --------------------------------------------------
    for milestone_data in detect_star_milestones(token, username, state):
        repo_obj = milestone_data["repo"]
        event_id = f"star_milestone_{repo_obj['name']}_{milestone_data['milestone']}"
        if event_id in processed:
            continue
        new_events.append(GitHubEvent(
            event_id=event_id,
            event_type="star_milestone",
            title=f"{repo_obj['name']} reached {milestone_data['milestone']} stars",
            description=repo_obj.get("description") or "",
            repo_name=repo_obj["name"],
            repo_owner=repo_obj["owner"]["login"],
            html_url=repo_obj["html_url"],
            item_url=repo_obj["html_url"],
            extra={
                "stars": milestone_data["stars"],
                "milestone": milestone_data["milestone"],
            },
        ))

    # 5. Weekly starred repos digest (optional) ---------------------------
    if weekly_digest:
        starred = detect_starred_repos(token, username)
        if starred:
            week_tag = datetime.now(timezone.utc).strftime("%Y_W%W")
            event_id = f"starred_digest_{week_tag}"
            if event_id not in processed:
                repos_text = "\n".join(
                    f"- [{r['full_name']}]({r['html_url']}): {r.get('description') or 'No description'}"
                    for r in starred[:10]
                )
                new_events.append(GitHubEvent(
                    event_id=event_id,
                    event_type="starred_digest",
                    title=f"Weekly starred repos digest ({len(starred)} repos)",
                    description=repos_text,
                    repo_name="",
                    repo_owner="",
                    html_url=f"https://github.com/{username}?tab=stars",
                    item_url=f"https://github.com/{username}?tab=stars",
                    extra={
                        "repos": [
                            {
                                "name": r["full_name"],
                                "url": r["html_url"],
                                "desc": r.get("description", ""),
                            }
                            for r in starred[:10]
                        ]
                    },
                ))

    # Mark all newly detected events as processed -------------------------
    for event in new_events:
        processed.add(event.event_id)
    state["processed_ids"] = list(processed)

    return new_events
