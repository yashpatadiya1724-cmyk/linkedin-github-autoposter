"""
draft.py — LLM-based LinkedIn post drafting via the Groq API (free tier).

Uses Groq's OpenAI-compatible API with llama-3.1-8b-instant by default.
Reads the system prompt from prompts/post_prompt.md.

Required env vars:
  GROQ_API_KEY   — from https://console.groq.com/keys
  GROQ_MODEL     — optional, defaults to llama-3.1-8b-instant

Free tier limits (as of 2025):
  14,400 tokens/min | 500,000 tokens/day | 14,400 requests/day
  Each post draft ≈ 700 tokens total → effectively unlimited for this use case.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

PROMPT_PATH = Path("prompts/post_prompt.md")
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
DEFAULT_MODEL = "llama-3.3-70b-versatile"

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
    """Serialise event_data for the LLM. Truncates long descriptions."""
    lines: list[str] = []
    for key, value in event_data.items():
        if key == "description":
            continue
        if value or value == 0:
            lines.append(f"**{key}**: {value}")
    description = str(event_data.get("description", "")).strip()
    if description:
        lines.append(f"**description** (truncated to 500 chars):\n{description[:500]}")
    return "\n".join(lines)


def _pick_available_model(api_key: str) -> str | None:
    """Query Groq /models and return a usable chat model ID as fallback."""
    try:
        r = requests.get(
            GROQ_MODELS_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )
        r.raise_for_status()
        models = [m["id"] for m in r.json().get("data", []) if m.get("active", True)]
        excluded = ("whisper", "tts", "guard", "safeguard", "playai", "distil-whisper", "orpheus")
        chat_models = [m for m in models if not any(ex in m.lower() for ex in excluded)]
        logger.info("Available Groq chat models: %s", chat_models)
        for preferred in (
            "llama-3.3-70b-versatile",
            "llama-3.1-8b-instant",
            "openai/gpt-oss-20b",
            "openai/gpt-oss-120b",
            "qwen/qwen3.8-27b",
            "allam-2-7b",
        ):
            if preferred in chat_models:
                return preferred
        return chat_models[0] if chat_models else None
    except Exception as exc:
        logger.warning("Failed to list Groq models: %s", exc)
        return None


def _call_groq(api_key: str, model: str, system_prompt: str, user_message: str) -> requests.Response:
    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ],
        "max_tokens": 2048,
        "temperature": 0.7,
    }
    if "gpt-oss" in model.lower():
        payload["reasoning_effort"] = "low"
    return requests.post(
        GROQ_API_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=30,
    )


def draft_post(event_data: dict) -> str:
    """
    Call the Groq API and return a LinkedIn post draft string.

    Required env vars:
      GROQ_API_KEY  — Groq API key (free at console.groq.com)
      GROQ_MODEL    — optional model override
    """
    api_key = os.environ.get("GROQ_API_KEY", "").strip()  # strip stray whitespace/newlines
    if not api_key:
        raise EnvironmentError(
            "GROQ_API_KEY is not set. "
            "Get a free key at https://console.groq.com/keys and add it as a GitHub secret."
        )

    model = (os.environ.get("GROQ_MODEL") or DEFAULT_MODEL).strip()
    system_prompt = load_system_prompt()
    user_message = _format_user_message(event_data)

    logger.info("Drafting post — model=%s, event_type=%s", model, event_data.get("event_type"))

    response = _call_groq(api_key, model, system_prompt, user_message)

    if response.status_code == 404:
        logger.warning("Model '%s' returned 404; querying available Groq models...", model)
        fallback = _pick_available_model(api_key)
        if fallback and fallback != model:
            logger.info("Retrying with fallback Groq model: %s", fallback)
            response = _call_groq(api_key, fallback, system_prompt, user_message)

    if response.status_code == 401:
        raise PermissionError(
            "Groq API key is invalid or expired (HTTP 401). "
            "Regenerate at https://console.groq.com/keys and update the GROQ_API_KEY secret."
        )
    if response.status_code == 429:
        raise RuntimeError(
            "Groq rate limit hit (HTTP 429). The free tier allows 14,400 req/day. "
            "Wait a minute and retry, or upgrade at console.groq.com."
        )
    if response.status_code >= 400:
        logger.error("Groq API error %d: %s", response.status_code, response.text[:500])
    response.raise_for_status()

    text: str = (response.json()["choices"][0]["message"].get("content") or "").strip()
    if not text:
        raise RuntimeError(f"Groq returned empty content for model '{model}'.")
    logger.info("Draft generated: %d chars", len(text))
    return text
