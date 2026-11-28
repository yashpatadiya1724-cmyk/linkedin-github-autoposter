"""
tests/test_detect.py — Unit tests for event detection and dedup logic.

All GitHub API calls are mocked so no network access is required.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import sys

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from detect import (
    GitHubEvent,
    build_events,
    detect_closed_issues,
    detect_commented_closed_issues,
    detect_merged_prs,
    detect_star_milestones,
    load_state,
    save_state,
    STARS_MILESTONES,
)

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

MOCK_PR_ITEM = {
    "number": 42,
    "title": "Fix: resolve memory leak in cache layer",
    "body": "This fixes the memory leak reported in #40.",
    "html_url": "https://github.com/octocat/hello-world/pull/42",
    "repository_url": "https://api.github.com/repos/octocat/hello-world",
    "state": "closed",
}

MOCK_ISSUE_ITEM = {
    "number": 10,
    "title": "Bug: incorrect output in edge case",
    "body": "Steps to reproduce...",
    "html_url": "https://github.com/testuser/myrepo/issues/10",
    "repository_url": "https://api.github.com/repos/testuser/myrepo",
    "state": "closed",
}

MOCK_REPO = {
    "name": "awesome-lib",
    "private": False,
    "stargazers_count": 55,
    "html_url": "https://github.com/testuser/awesome-lib",
    "description": "An awesome library",
    "owner": {"login": "testuser"},
}


def _mock_response(json_data) -> MagicMock:
    m = MagicMock()
    m.status_code = 200
    m.json.return_value = json_data
    m.raise_for_status = lambda: None
    return m


# ---------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------

class TestLoadSaveState:
    def test_load_missing_returns_defaults(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        state = load_state()
        assert state == {"processed_ids": [], "star_milestones": {}}

    def test_roundtrip(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        original = {"processed_ids": ["id1", "id2"], "star_milestones": {"myrepo": 50}}
        save_state(original)
        loaded = load_state()
        assert loaded == original

    def test_load_corrupt_file_returns_defaults(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "state").mkdir()
        (tmp_path / "state" / "processed.json").write_text("not valid json{{{")
        state = load_state()
        assert state["processed_ids"] == []


# ---------------------------------------------------------------------------
# detect_merged_prs
# ---------------------------------------------------------------------------

class TestDetectMergedPRs:
    @patch("detect.requests.get")
    def test_returns_items(self, mock_get):
        mock_get.return_value = _mock_response({"items": [MOCK_PR_ITEM]})
        items = detect_merged_prs("token", "testuser")
        assert len(items) == 1
        assert items[0]["number"] == 42

    @patch("detect.requests.get")
    def test_empty_response(self, mock_get):
        mock_get.return_value = _mock_response({"items": []})
        assert detect_merged_prs("token", "testuser") == []

    @patch("detect.requests.get")
    def test_query_includes_username(self, mock_get):
        mock_get.return_value = _mock_response({"items": []})
        detect_merged_prs("token", "myuser")
        call_params = mock_get.call_args[1]["params"]["q"]
        assert "author:myuser" in call_params
        assert "is:merged" in call_params


# ---------------------------------------------------------------------------
# detect_star_milestones
# ---------------------------------------------------------------------------

class TestDetectStarMilestones:
    @patch("detect.requests.get")
    def test_detects_new_milestones(self, mock_get):
        mock_get.return_value = _mock_response([MOCK_REPO])
        state = {"processed_ids": [], "star_milestones": {}}
        milestones = detect_star_milestones("token", "testuser", state)
        # 55 stars → crosses 10 AND 50
        assert len(milestones) == 2
        crossed = {m["milestone"] for m in milestones}
        assert crossed == {10, 50}
        assert state["star_milestones"]["awesome-lib"] == 50

    @patch("detect.requests.get")
    def test_no_duplicate_milestone(self, mock_get):
        mock_get.return_value = _mock_response([MOCK_REPO])
        state = {"processed_ids": [], "star_milestones": {"awesome-lib": 50}}
        milestones = detect_star_milestones("token", "testuser", state)
        assert milestones == []

    @patch("detect.requests.get")
    def test_skips_private_repos(self, mock_get):
        private_repo = {**MOCK_REPO, "private": True, "stargazers_count": 200}
        mock_get.return_value = _mock_response([private_repo])
        state = {"processed_ids": [], "star_milestones": {}}
        milestones = detect_star_milestones("token", "testuser", state)
        assert milestones == []

    @patch("detect.requests.get")
    def test_exact_milestone_boundary(self, mock_get):
        repo_exact = {**MOCK_REPO, "stargazers_count": 100}
        mock_get.return_value = _mock_response([repo_exact])
        state = {"processed_ids": [], "star_milestones": {"awesome-lib": 50}}
        milestones = detect_star_milestones("token", "testuser", state)
        assert len(milestones) == 1
        assert milestones[0]["milestone"] == 100


# ---------------------------------------------------------------------------
# build_events (integration-style with mocked detectors)
# ---------------------------------------------------------------------------

class TestBuildEventsDedup:
    @patch("detect.detect_star_milestones", return_value=[])
    @patch("detect.detect_commented_closed_issues", return_value=[])
    @patch("detect.detect_closed_issues", return_value=[])
    @patch("detect.detect_merged_prs")
    def test_new_event_is_added(self, mock_prs, *_):
        mock_prs.return_value = [MOCK_PR_ITEM]
        state = {"processed_ids": [], "star_milestones": {}}
        events = build_events("token", "testuser", state)
        assert len(events) == 1
        assert events[0].event_type == "merged_pr"

    @patch("detect.detect_star_milestones", return_value=[])
    @patch("detect.detect_commented_closed_issues", return_value=[])
    @patch("detect.detect_closed_issues", return_value=[])
    @patch("detect.detect_merged_prs")
    def test_duplicate_event_skipped(self, mock_prs, *_):
        mock_prs.return_value = [MOCK_PR_ITEM]
        state = {"processed_ids": [], "star_milestones": {}}

        events1 = build_events("token", "testuser", state)
        assert len(events1) == 1

        # Second call with same data — already in processed_ids
        events2 = build_events("token", "testuser", state)
        assert len(events2) == 0

    @patch("detect.detect_star_milestones", return_value=[])
    @patch("detect.detect_commented_closed_issues", return_value=[])
    @patch("detect.detect_closed_issues")
    @patch("detect.detect_merged_prs", return_value=[])
    def test_closed_issue_event_type(self, _mock_prs, mock_issues, *_):
        mock_issues.return_value = [MOCK_ISSUE_ITEM]
        state = {"processed_ids": [], "star_milestones": {}}
        events = build_events("token", "testuser", state)
        assert len(events) == 1
        assert events[0].event_type == "closed_issue"

    @patch("detect.detect_star_milestones", return_value=[])
    @patch("detect.detect_commented_closed_issues", return_value=[])
    @patch("detect.detect_closed_issues", return_value=[])
    @patch("detect.detect_merged_prs")
    def test_event_id_format(self, mock_prs, *_):
        mock_prs.return_value = [MOCK_PR_ITEM]
        state = {"processed_ids": [], "star_milestones": {}}
        events = build_events("token", "testuser", state)
        eid = events[0].event_id
        assert eid.startswith("pr_merged_")
        assert "42" in eid
        assert "octocat" in eid
        assert "hello-world" in eid

    @patch("detect.detect_star_milestones", return_value=[])
    @patch("detect.detect_commented_closed_issues", return_value=[])
    @patch("detect.detect_closed_issues", return_value=[])
    @patch("detect.detect_merged_prs")
    def test_state_updated_with_new_id(self, mock_prs, *_):
        mock_prs.return_value = [MOCK_PR_ITEM]
        state = {"processed_ids": [], "star_milestones": {}}
        build_events("token", "testuser", state)
        assert any("pr_merged_42" in pid for pid in state["processed_ids"])
