"""
tests/test_linkedin.py — Unit tests for the LinkedIn publisher.

All HTTP calls are mocked — no actual LinkedIn API calls are made.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch, mock_open
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from linkedin import LinkedInPublisher, LinkedInTokenError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mock_response(status_code: int, json_data: dict, headers: dict | None = None) -> MagicMock:
    m = MagicMock()
    m.status_code = status_code
    m.json.return_value = json_data
    m.headers = headers or {}
    if status_code >= 400:
        def _raise():
            from requests import HTTPError
            raise HTTPError(response=m)
        m.raise_for_status.side_effect = _raise
    else:
        m.raise_for_status = MagicMock()
    return m


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------

class TestInit:
    def test_raises_on_missing_token(self, monkeypatch):
        monkeypatch.delenv("LINKEDIN_ACCESS_TOKEN", raising=False)
        with pytest.raises(LinkedInTokenError, match="LINKEDIN_ACCESS_TOKEN is not set"):
            LinkedInPublisher(access_token="")

    def test_accepts_explicit_token(self):
        pub = LinkedInPublisher(access_token="tok123")
        assert pub.access_token == "tok123"

    def test_reads_token_from_env(self, monkeypatch):
        monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "env_tok")
        pub = LinkedInPublisher()
        assert pub.access_token == "env_tok"

    def test_dry_run_true_from_env(self, monkeypatch):
        monkeypatch.setenv("DRY_RUN", "true")
        pub = LinkedInPublisher(access_token="tok")
        assert pub.dry_run is True

    def test_dry_run_false_by_default(self, monkeypatch):
        monkeypatch.delenv("DRY_RUN", raising=False)
        pub = LinkedInPublisher(access_token="tok")
        assert pub.dry_run is False

    def test_dry_run_case_insensitive(self, monkeypatch):
        monkeypatch.setenv("DRY_RUN", "TRUE")
        pub = LinkedInPublisher(access_token="tok")
        assert pub.dry_run is True


# ---------------------------------------------------------------------------
# Token error handling
# ---------------------------------------------------------------------------

class TestCheckResponse:
    def setup_method(self):
        self.pub = LinkedInPublisher(access_token="tok")

    def test_401_raises_expired_error(self):
        resp = MagicMock(status_code=401)
        with pytest.raises(LinkedInTokenError, match="expired or invalid"):
            self.pub._check_response(resp)

    def test_403_raises_permission_error(self):
        resp = MagicMock(status_code=403)
        with pytest.raises(LinkedInTokenError, match="lacks required permissions"):
            self.pub._check_response(resp)

    def test_200_no_exception(self):
        resp = MagicMock(status_code=200)
        resp.raise_for_status = MagicMock()
        self.pub._check_response(resp)   # must not raise

    def test_500_raises_http_error(self):
        from requests import HTTPError
        resp = MagicMock(status_code=500)
        resp.raise_for_status.side_effect = HTTPError("server error")
        with pytest.raises(HTTPError):
            self.pub._check_response(resp)


# ---------------------------------------------------------------------------
# get_member_urn
# ---------------------------------------------------------------------------

class TestGetMemberUrn:
    @patch("linkedin.requests.get")
    def test_returns_correct_urn(self, mock_get):
        mock_get.return_value = _mock_response(200, {"sub": "abc123"})
        pub = LinkedInPublisher(access_token="tok")
        urn = pub.get_member_urn()
        assert urn == "urn:li:person:abc123"

    @patch("linkedin.requests.get")
    def test_raises_on_missing_sub(self, mock_get):
        mock_get.return_value = _mock_response(200, {})
        pub = LinkedInPublisher(access_token="tok")
        with pytest.raises(ValueError, match="sub"):
            pub.get_member_urn()

    @patch("linkedin.requests.get")
    def test_401_propagates_as_token_error(self, mock_get):
        mock_get.return_value = _mock_response(401, {})
        pub = LinkedInPublisher(access_token="expired")
        with pytest.raises(LinkedInTokenError):
            pub.get_member_urn()


# ---------------------------------------------------------------------------
# upload_image
# ---------------------------------------------------------------------------

class TestUploadImage:
    @patch("linkedin.requests.put")
    @patch("linkedin.requests.post")
    def test_returns_image_urn(self, mock_post, mock_put, tmp_path):
        mock_post.return_value = _mock_response(200, {
            "value": {
                "uploadUrl": "https://upload.linkedin.com/fake",
                "image": "urn:li:image:xyz789",
            }
        })
        mock_put.return_value = _mock_response(201, {})

        img_file = tmp_path / "test.png"
        img_file.write_bytes(b"\x89PNG\r\n")

        pub = LinkedInPublisher(access_token="tok")
        urn = pub.upload_image(img_file, "urn:li:person:abc123")
        assert urn == "urn:li:image:xyz789"

    @patch("linkedin.requests.post")
    def test_raises_on_missing_upload_url(self, mock_post, tmp_path):
        mock_post.return_value = _mock_response(200, {"value": {}})
        img_file = tmp_path / "test.png"
        img_file.write_bytes(b"data")
        pub = LinkedInPublisher(access_token="tok")
        with pytest.raises(ValueError, match="initializeUpload"):
            pub.upload_image(img_file, "urn:li:person:abc123")


# ---------------------------------------------------------------------------
# create_post / dry run
# ---------------------------------------------------------------------------

class TestCreatePost:
    @patch("linkedin.requests.post")
    def test_dry_run_does_not_call_api(self, mock_post, monkeypatch, capsys):
        monkeypatch.setenv("DRY_RUN", "true")
        pub = LinkedInPublisher(access_token="tok")
        url = pub.create_post("Hello LinkedIn", "urn:li:person:abc123")
        mock_post.assert_not_called()
        captured = capsys.readouterr()
        assert "DRY RUN" in captured.out
        assert "Hello LinkedIn" in captured.out
        assert "DRY RUN" in url

    @patch("linkedin.requests.post")
    def test_live_post_uses_x_restli_header(self, mock_post, monkeypatch):
        monkeypatch.delenv("DRY_RUN", raising=False)
        mock_post.return_value = _mock_response(
            201, {}, headers={"x-restli-id": "urn:li:share:999"}
        )
        pub = LinkedInPublisher(access_token="tok")
        url = pub.create_post("Hello LinkedIn", "urn:li:person:abc123")
        assert "urn:li:share:999" in url

    @patch("linkedin.requests.post")
    def test_post_includes_image_urn(self, mock_post, monkeypatch):
        monkeypatch.delenv("DRY_RUN", raising=False)
        mock_post.return_value = _mock_response(201, {}, headers={})
        pub = LinkedInPublisher(access_token="tok")
        pub.create_post("Hello", "urn:li:person:abc123", image_urn="urn:li:image:img1")
        payload = mock_post.call_args[1]["json"]
        assert payload["content"]["media"]["id"] == "urn:li:image:img1"
