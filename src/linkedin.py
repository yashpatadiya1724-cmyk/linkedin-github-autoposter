"""
linkedin.py — LinkedIn API publishing.

Flow:
  1. GET /v2/userinfo            → member URN (urn:li:person:{sub})
  2. POST /rest/images?action=initializeUpload  → uploadUrl + image URN
  3. PUT binary to uploadUrl     → image stored on LinkedIn CDN
  4. POST /rest/posts            → create the post with text + image URN

Respects DRY_RUN=true env variable — prints the post instead of publishing.

Error handling:
  - 401 / 403 raise LinkedInTokenError with a clear remediation message.
  - All other HTTP errors propagate as requests.HTTPError.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

LINKEDIN_API_BASE = "https://api.linkedin.com/v2"
LINKEDIN_API_REST = "https://api.linkedin.com/rest"
LINKEDIN_VERSION = "202404"


# ---------------------------------------------------------------------------
# Custom exceptions
# ---------------------------------------------------------------------------

class LinkedInTokenError(Exception):
    """Raised when the LinkedIn access token is missing, expired, or lacks scopes."""


# ---------------------------------------------------------------------------
# Publisher
# ---------------------------------------------------------------------------

class LinkedInPublisher:
    """
    Wraps the LinkedIn Posts API v2.

    Args:
        access_token: OAuth 2.0 access token with w_member_social + openid scopes.
                      Falls back to the LINKEDIN_ACCESS_TOKEN environment variable.
    """

    def __init__(self, access_token: str | None = None):
        self.access_token = (access_token or os.environ.get("LINKEDIN_ACCESS_TOKEN", "")).strip()
        if not self.access_token:
            raise LinkedInTokenError(
                "LINKEDIN_ACCESS_TOKEN is not set. "
                "Add it as a GitHub Actions secret. "
                "See README.md > Step-by-step Setup > LinkedIn App Setup."
            )
        self.dry_run: bool = os.environ.get("DRY_RUN", "false").lower() == "true"

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _base_headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
            "X-Restli-Protocol-Version": "2.0.0",
        }

    def _rest_headers(self) -> dict:
        return {**self._base_headers(), "LinkedIn-Version": LINKEDIN_VERSION}

    def _check_response(self, response: requests.Response) -> None:
        """Raise descriptive errors for auth failures; propagate others via raise_for_status."""
        if response.status_code == 401:
            raise LinkedInTokenError(
                "LinkedIn token is expired or invalid (HTTP 401). "
                "Please refresh LINKEDIN_ACCESS_TOKEN and update the GitHub secret. "
                "See README.md > Troubleshooting > Token expiry."
            )
        if response.status_code == 403:
            raise LinkedInTokenError(
                "LinkedIn token lacks required permissions (HTTP 403). "
                "Ensure your LinkedIn app has the 'w_member_social' and 'openid' scopes. "
                "See README.md > LinkedIn App Setup."
            )
        response.raise_for_status()

    # ------------------------------------------------------------------
    # Public API methods
    # ------------------------------------------------------------------

    def get_member_urn(self) -> str:
        """Return the authenticated member's URN, e.g. urn:li:person:abc123."""
        r = requests.get(
            f"{LINKEDIN_API_BASE}/userinfo",
            headers=self._base_headers(),
            timeout=15,
        )
        self._check_response(r)
        sub = r.json().get("sub")
        if not sub:
            raise ValueError(
                "Could not retrieve 'sub' from LinkedIn /v2/userinfo. "
                "Ensure the 'openid' and 'profile' scopes are granted."
            )
        return f"urn:li:person:{sub}"

    def upload_image(self, image_path: Path, member_urn: str) -> str:
        """
        Upload a PNG to LinkedIn and return its image URN.

        Steps:
          1. POST /rest/images?action=initializeUpload  → uploadUrl + imageUrn
          2. PUT binary to uploadUrl
        """
        # 1. Initialize upload
        init_payload = {"initializeUploadRequest": {"owner": member_urn}}
        r = requests.post(
            f"{LINKEDIN_API_REST}/images?action=initializeUpload",
            headers=self._rest_headers(),
            json=init_payload,
            timeout=15,
        )
        self._check_response(r)

        value = r.json().get("value", {})
        upload_url: str | None = value.get("uploadUrl")
        image_urn: str | None = value.get("image")

        if not upload_url or not image_urn:
            raise ValueError(
                f"LinkedIn initializeUpload returned unexpected payload: {r.json()}"
            )

        # 2. Upload binary
        image_bytes = image_path.read_bytes()
        upload_resp = requests.put(
            upload_url,
            headers={
                "Authorization": f"Bearer {self.access_token}",
                "Content-Type": "application/octet-stream",
            },
            data=image_bytes,
            timeout=60,
        )
        upload_resp.raise_for_status()
        logger.info("Image uploaded — URN: %s", image_urn)
        return image_urn

    def create_post(
        self,
        text: str,
        member_urn: str,
        image_urn: str | None = None,
    ) -> str:
        """
        Create a LinkedIn post and return its URL.

        Uses the /rest/posts endpoint (LinkedIn Posts API, 2024-04 version).
        """
        payload: dict = {
            "author": member_urn,
            "commentary": text,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }

        if image_urn:
            payload["content"] = {"media": {"id": image_urn}}

        if self.dry_run:
            separator = "=" * 60
            print(f"\n{separator}")
            print("DRY RUN — LinkedIn post that WOULD be published:")
            print(separator)
            print(text)
            if image_urn:
                print(f"\n[Image URN: {image_urn}]")
            print(f"{separator}\n")
            logger.info("DRY_RUN=true — post not sent to LinkedIn.")
            return "https://www.linkedin.com/feed/ (DRY RUN — not published)"

        r = requests.post(
            f"{LINKEDIN_API_REST}/posts",
            headers=self._rest_headers(),
            json=payload,
            timeout=30,
        )
        self._check_response(r)

        # LinkedIn returns the post ID in the x-restli-id or Location header.
        post_id = r.headers.get("x-restli-id") or r.headers.get("Location", "")
        post_url = (
            f"https://www.linkedin.com/feed/update/{post_id}"
            if post_id
            else "https://www.linkedin.com/feed/"
        )
        logger.info("Published to LinkedIn: %s", post_url)
        return post_url

    def publish(self, text: str, image_path: Path | None = None) -> str:
        """
        Full publish flow: get URN → (optionally) upload image → create post.
        Returns the LinkedIn post URL.
        """
        member_urn = self.get_member_urn()
        image_urn: str | None = None
        if image_path and image_path.exists():
            image_urn = self.upload_image(image_path, member_urn)
        return self.create_post(text, member_urn, image_urn)
