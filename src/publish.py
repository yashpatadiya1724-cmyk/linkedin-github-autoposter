"""
publish.py — Called by Workflow 2 (publish.yml) when an issue receives the "approved" label.

Reads the draft post text and screenshot URL from the issue body,
then publishes to LinkedIn and closes the issue.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests

sys.path.insert(0, str(Path(__file__).parent))

from linkedin import LinkedInPublisher, LinkedInTokenError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"

# Regex to extract the post text from the triple-backtick block in the issue body.
POST_TEXT_RE = re.compile(r"```\r?\n(.*?)\r?\n```", re.DOTALL)
# Regex to extract the raw screenshot URL from the issue body.
SCREENSHOT_RE = re.compile(
    r"!\[Screenshot\]\((https://raw\.githubusercontent\.com/[^\)]+\.png)\)"
)

# LinkedIn Posts API "commentary" treats these characters as markup; unescaped,
# the text gets truncated at the first one (e.g. "(").
LINKEDIN_RESERVED_RE = re.compile(r"([\\|{}@\[\]()<>#*_~])")
# Real hashtags (#Word at start of text or after whitespace) must stay unescaped.
HASHTAG_TOKEN_RE = re.compile(r"((?:^|(?<=\s))#[A-Za-z][A-Za-z0-9_]*)")


def escape_linkedin_commentary(text: str) -> str:
    """Escape LinkedIn reserved characters, keeping real hashtags intact."""
    parts = HASHTAG_TOKEN_RE.split(text)
    # re.split with one capture group: odd indexes are hashtags.
    return "".join(
        part if i % 2 else LINKEDIN_RESERVED_RE.sub(r"\\\1", part)
        for i, part in enumerate(parts)
    )


def _gh_headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def comment_on_issue(token: str, owner: str, repo: str, number: str, body: str) -> None:
    r = requests.post(
        f"{GITHUB_API}/repos/{owner}/{repo}/issues/{number}/comments",
        headers=_gh_headers(token),
        json={"body": body},
        timeout=15,
    )
    r.raise_for_status()


def close_issue(token: str, owner: str, repo: str, number: str, reason: str = "completed") -> None:
    r = requests.patch(
        f"{GITHUB_API}/repos/{owner}/{repo}/issues/{number}",
        headers=_gh_headers(token),
        json={"state": "closed", "state_reason": reason},
        timeout=15,
    )
    r.raise_for_status()


def download_image(url: str, token: str) -> Path | None:
    """Download a raw GitHub image file and return a temp path."""
    try:
        r = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        if r.status_code != 200:
            logger.warning("Could not download screenshot (%d): %s", r.status_code, url)
            return None
        tmp = NamedTemporaryFile(suffix=".png", delete=False)
        tmp.write(r.content)
        tmp.close()
        return Path(tmp.name)
    except Exception as exc:
        logger.warning("Screenshot download failed: %s", exc)
        return None


def handle_approved(
    token: str,
    repo: str,
    issue_number: str,
    issue_body: str,
) -> None:
    owner, repo_name = repo.split("/", 1)

    # 1. Extract post text
    match = POST_TEXT_RE.search(issue_body)
    if not match:
        msg = "❌ Could not parse post text from issue body — please check the issue format."
        comment_on_issue(token, owner, repo_name, issue_number, msg)
        close_issue(token, owner, repo_name, issue_number, "not_planned")
        logger.error("Could not extract post text; closing issue.")
        sys.exit(1)

    post_text = match.group(1).strip()

    if "[Auto-draft failed" in post_text or "Groq API key is invalid" in post_text:
        msg = "❌ Refusing to publish an auto-draft error message. Please edit the post text in the issue and re-add `approved`."
        comment_on_issue(token, owner, repo_name, issue_number, msg)
        logger.error("Blocked publishing error placeholder text.")
        sys.exit(1)

    # 2. Download screenshot (optional)
    img_match = SCREENSHOT_RE.search(issue_body)
    image_path: Path | None = None
    if img_match:
        image_path = download_image(img_match.group(1), token)

    # 3. Publish to LinkedIn
    try:
        publisher = LinkedInPublisher()
        post_url = publisher.publish(escape_linkedin_commentary(post_text), image_path)
        logger.info("Published: %s", post_url)
    except LinkedInTokenError as exc:
        error_msg = (
            f"❌ **LinkedIn token error — post NOT published.**\n\n"
            f"```\n{exc}\n```\n\n"
            f"Fix the token and re-add the `approved` label to retry."
        )
        comment_on_issue(token, owner, repo_name, issue_number, error_msg)
        logger.error("Token error: %s", exc)
        sys.exit(1)
    except Exception as exc:
        error_msg = (
            f"❌ **LinkedIn publishing failed.**\n\n"
            f"```\n{type(exc).__name__}: {exc}\n```"
        )
        comment_on_issue(token, owner, repo_name, issue_number, error_msg)
        logger.error("Publishing error: %s", exc)
        sys.exit(1)

    # 4. Comment success + close issue
    success_msg = f"✅ **Published to LinkedIn!**\n\n{post_url}"
    comment_on_issue(token, owner, repo_name, issue_number, success_msg)
    close_issue(token, owner, repo_name, issue_number, "completed")
    logger.info("Issue #%s closed as completed.", issue_number)


def handle_rejected(token: str, repo: str, issue_number: str) -> None:
    owner, repo_name = repo.split("/", 1)
    comment_on_issue(
        token, owner, repo_name, issue_number,
        "❌ Draft rejected. Closing issue without publishing to LinkedIn.",
    )
    close_issue(token, owner, repo_name, issue_number, "not_planned")
    logger.info("Issue #%s closed as rejected.", issue_number)


def main() -> None:
    token = os.environ["GITHUB_TOKEN"]
    repo = os.environ["GITHUB_REPOSITORY"]
    issue_number = os.environ["ISSUE_NUMBER"]
    issue_body = os.environ["ISSUE_BODY"]
    label = os.environ["LABEL_NAME"]

    if label == "approved":
        handle_approved(token, repo, issue_number, issue_body)
    elif label == "rejected":
        handle_rejected(token, repo, issue_number)
    else:
        logger.info("Label '%s' is not 'approved' or 'rejected' — nothing to do.", label)


if __name__ == "__main__":
    main()
