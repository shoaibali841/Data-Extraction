"""Playwright browser lifecycle and screenshot utilities."""

from pathlib import Path
from typing import Optional

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from config.settings import BASE_DIR, HEADLESS, TIMEOUT

SCREENSHOTS_DIR = BASE_DIR / "screenshots"


class BrowserManager:
    """Context manager wrapping a Playwright Chromium browser session."""

    def __init__(
        self,
        headless: bool = HEADLESS,
        timeout: int = TIMEOUT,
        user_agent: Optional[str] = None,
    ) -> None:
        self.headless = headless
        self.timeout = timeout
        self.user_agent = user_agent
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None

    def __enter__(self) -> "BrowserManager":
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def start(self) -> Page:
        """Launch Chromium, open a context and page, and configure timeouts."""
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=self.headless)
        context_kwargs = {"viewport": {"width": 1366, "height": 768}}
        if self.user_agent:
            context_kwargs["user_agent"] = self.user_agent
        self._context = self._browser.new_context(**context_kwargs)
        self.page = self._context.new_page()
        self.page.set_default_timeout(self.timeout)
        return self.page

    def take_screenshot(self, filename: str, full_page: bool = True) -> Path:
        """Save a screenshot of the active page to the screenshots directory."""
        if self.page is None:
            raise RuntimeError("Browser session has not been started.")
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        output_path = SCREENSHOTS_DIR / filename
        self.page.screenshot(path=str(output_path), full_page=full_page)
        return output_path

    def close(self) -> None:
        """Cleanly shut down page, context, browser, and Playwright."""
        for resource in (self._context, self._browser):
            if resource is not None:
                resource.close()
        if self._playwright is not None:
            self._playwright.stop()
        self.page = None
        self._context = None
        self._browser = None
        self._playwright = None
