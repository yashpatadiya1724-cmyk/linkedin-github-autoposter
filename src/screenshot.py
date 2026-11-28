"""
screenshot.py — Headless Playwright screenshot capture.

Takes 1280x720 PNG screenshots of public GitHub pages
and saves them to the drafts/ directory.
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

DRAFTS_DIR = Path("drafts")
VIEWPORT = {"width": 1280, "height": 720}
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def take_screenshot(url: str, filename: str) -> Path:
    """
    Capture a headless screenshot of *url* and save it to drafts/<filename>.
    Returns the path to the saved PNG.
    Raises on network or timeout errors — let callers decide whether to retry.
    """
    from playwright.sync_api import sync_playwright  # lazy import keeps module light

    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    output_path = DRAFTS_DIR / filename

    logger.info("Taking screenshot of %s → %s", url, output_path)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context(
                viewport=VIEWPORT,
                user_agent=USER_AGENT,
            )
            page = context.new_page()

            # GitHub pages render well with domcontentloaded; networkidle can
            # stall on ad/tracking scripts that are blocked in CI.
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)

            # Give JS-rendered content a moment to settle.
            page.wait_for_timeout(2000)

            page.screenshot(path=str(output_path), type="png", full_page=False)
            logger.info("Screenshot saved: %s (%d bytes)", output_path, output_path.stat().st_size)
        finally:
            browser.close()

    return output_path


def screenshot_for_event(event_id: str, url: str) -> Path | None:
    """
    Convenience wrapper: take a screenshot for a GitHub event.
    Returns None if *url* is empty or the screenshot fails.
    Private repos are caught upstream (the event is never created for them),
    but we guard again here just in case.
    """
    if not url or not url.startswith("https://github.com/"):
        logger.debug("Skipping screenshot — URL is empty or non-GitHub: %s", url)
        return None

    # Build a filesystem-safe filename from the event ID.
    safe_id = event_id.replace("/", "_").replace(":", "_").replace(" ", "_")[:120]
    filename = f"{safe_id}.png"

    try:
        return take_screenshot(url, filename)
    except Exception as exc:
        logger.warning("Screenshot failed for %s (%s): %s", event_id, url, exc)
        return None
