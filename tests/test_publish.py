"""tests/test_publish.py — offline tests for LinkedIn commentary escaping."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import pytest

from publish import escape_linkedin_commentary as esc


@pytest.mark.parametrize("ch", list("|{}@[]()<>*_~"))
def test_reserved_chars_escaped(ch):
    assert esc(f"a{ch}b") == f"a\\{ch}b"


def test_backslash_escaped():
    assert esc("a\\b") == "a\\\\b"


def test_hashtags_preserved():
    assert esc("Built it. #Rust #OpenSource") == "Built it. \\(x\\) #Rust #OpenSource".replace("\\(x\\) ", "")


def test_mid_word_hash_escaped():
    assert esc("issue#5") == "issue\\#5"


def test_hashtag_with_underscore_kept():
    assert esc("#Build_In_Public") == "#Build_In_Public"


def test_plain_text_unchanged():
    assert esc("Hello world, this is fine.") == "Hello world, this is fine."


def test_parenthesis_not_truncating():
    assert esc("(synthetic) clips") == "\\(synthetic\\) clips"
