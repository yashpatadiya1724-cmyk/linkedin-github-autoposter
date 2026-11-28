"""
draft.py — LLM-based LinkedIn post drafting via the Anthropic SDK.

Reads the system prompt from prompts/post_prompt.md, formats the
event data as a user message, and returns the generated post text.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import anthropic

logger = logging.getLogger(__name__)

PROMPT_PATH = Path("prompts/post_prompt.md")
_DEFAULT_SYSTEM_PROMPT = (
    "Write a professional first-person LinkedIn post (80–150 words) about the "
    "GitHub event described. Include the GitHub link at the end. Add 3–5 hashtags. "
    "Output only the post text."
)


def load_system_prompt() -> str:
    """Load the system prompt from disk, falling back to the built-in default."""
    if PROMPT_PATH.exists():
        content = PROMPT_PATH.read_text().strip()
        if content:
            return content
    logger.warning("prompts/post_prompt.md not found — using built-in default.")
    return _DEFAULT_SYSTEM_PROMPT


def _format_user_message(event_data: dict) -> str:
    """
    Serialise event_data into a readable message for the LLM.
    Long descriptions are truncated so we stay within token budgets.
    """
    lines: list[str] = []
    for key, value in event_data.items():
        if key == "description":
            continue  # handled separately below
        if value or value == 0:
            lines.append(f"**{key}**: {value}")
    description = str(event_data.get("description", "")).strip()
    if description:
        lines.append(f"**description** (truncated to 500 chars):\n{description[:500]}")
    return "\n".join(lines)


def draft_post(event_data: dict) -> str:
    """
    Call the Anthropic API and return a LinkedIn post draft string.

    Required env vars:
      ANTHROPIC_API_KEY  — API key
      ANTHROPIC_MODEL    — model name (e.g. claude-opus-4-5)
    """
    api_key = os.environ["ANTHROPIC_API_KEY"]
    model = os.environ.get("ANTHROPIC_MODEL", "claude-opus-4-5")

    client = anthropic.Anthropic(api_key=api_key)
    system_prompt = load_system_prompt()
    user_message = _format_user_message(event_data)

    logger.info("Drafting post with model=%s for event_type=%s", model, event_data.get("event_type"))

    message = client.messages.create(
        model=model,
        max_tokens=512,
        system=system_prompt,
        messages=[{"role": "user", "content": user_message}],
    )

    text: str = message.content[0].text.strip()
    logger.info("Draft generated: %d chars", len(text))
    return text
