"""Abstract base class shared by all site-specific scrapers."""

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List

from config.settings import HEADLESS, MAX_PAGES, RAW_DIR, TIMEOUT
from utils.browser import BrowserManager
from utils.csv_handler import save_csv
from utils.logger import get_logger


class BaseScraper(ABC):
    """Common orchestration, logging, and CSV export behavior for scrapers."""

    def __init__(
        self,
        name: str,
        base_url: str,
        output_filename: str,
        headless: bool = HEADLESS,
        timeout: int = TIMEOUT,
        max_pages: int = MAX_PAGES,
    ) -> None:
        self.name = name
        self.base_url = base_url
        self.output_path = RAW_DIR / output_filename
        self.headless = headless
        self.timeout = timeout
        self.max_pages = max_pages
        self.logger = get_logger(name)

    @abstractmethod
    def scrape(self) -> List[Dict[str, Any]]:
        """Extract raw records from the target website."""

    def save_raw(self, records: List[Dict[str, Any]]) -> Path:
        """Write extracted raw records to the configured CSV path."""
        saved_path = save_csv(records, self.output_path)
        self.logger.info("Saved %d records to %s", len(records), saved_path)
        return saved_path

    def create_browser(self) -> BrowserManager:
        """Instantiate a configured BrowserManager context manager."""
        return BrowserManager(headless=self.headless, timeout=self.timeout)

    def run(self) -> Path:
        """Execute scrape and persist the resulting raw dataset."""
        self.logger.info("Starting scraper '%s' for %s", self.name, self.base_url)
        records = self.scrape()
        return self.save_raw(records)
