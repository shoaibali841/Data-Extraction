"""Disney Cruise scraper: Phase 2 navigation + Phase 3 card & sailing date extraction."""

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeoutError

from config.settings import DISNEY_URL, HEADLESS, MAX_PAGES, TIMEOUT
from scrapers.base_scraper import BaseScraper
from utils.csv_handler import load_csv, save_csv
from utils.helpers import clean_text

CSV_COLUMNS = [
    "product_id",
    "cruise_title",
    "cruise_duration",
    "destination_itinerary",
    "departure_port",
    "sailing_locations",
    "starting_price",
    "currency",
    "starting_price_usd",
    "guest_info",
    "special_offers",
    "booking_dates_count",
    "cruise_details_url",
    "ships",
    "sailing_dates",
    "stateroom_prices",
]

EXTRACT_SUMMARY_JS = """
(card) => {
  const txt = (el) => (el ? (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim() : '');

  const productId = card.getAttribute('data-product-id') || '';
  const title = txt(card.querySelector('h2.product-card-content__name'));

  const locations = Array.from(
    card.querySelectorAll('.product-card-content__sailing-to dcl-port-list ul.ul-port-list li')
  ).map(li => txt(li)).filter(Boolean);

  // Exclude hidden .sr-only popover descriptions inside promo chips
  const chips = Array.from(card.querySelectorAll('dcl-ui-global-chip .chip-label')).map(chip => {
    const clone = chip.cloneNode(true);
    clone.querySelectorAll('.sr-only, dcl-ui-global-popover').forEach(n => n.remove());
    return txt(clone);
  }).filter(Boolean);

  const primary = card.querySelector('.product-card-primary-wrapper') || card;
  const priceInr = txt(primary.querySelector('dcl-ui-global-format-currency .wrapper-price__pricing'));
  const currencyInr = txt(primary.querySelector('dcl-ui-global-format-currency .wrapper-price__currency'));

  let priceUsd = '';
  const wdprPrice = primary.querySelector('dcl-ui-global-cruise-pricing wdpr-price');
  if (wdprPrice && wdprPrice.shadowRoot) {
    const sr = wdprPrice.shadowRoot.querySelector('.screen-reader-text');
    const sym = wdprPrice.shadowRoot.querySelector('#symbol');
    const num = wdprPrice.shadowRoot.querySelector('#price');
    const cur = wdprPrice.shadowRoot.querySelector('#currency');
    if (sym && num) {
      priceUsd = `${txt(sym)}${txt(num)} ${txt(cur)}`.trim();
    } else if (sr) {
      priceUsd = txt(sr);
    }
  }

  const guestInfo = txt(primary.querySelector('.total-guests-number__guests-label'));

  const visibleBtn = Array.from(card.querySelectorAll('a.product-card-footer-wrapper__btn'))
    .find(el => {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    }) || card.querySelector('a.product-card-footer-wrapper__btn');

  return {
    product_id: productId,
    cruise_title: title,
    sailing_locations: locations.join('; '),
    special_offers: chips.join('; '),
    starting_price: priceInr || priceUsd,
    currency: currencyInr || (priceUsd ? 'USD' : ''),
    starting_price_usd: priceUsd,
    guest_info: guestInfo,
    button_text: txt(visibleBtn),
    button_href: visibleBtn ? (visibleBtn.getAttribute('href') || '') : ''
  };
}
"""

EXTRACT_SAILINGS_JS = """
(card) => {
  const txt = (el) => (el ? (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim() : '');
  const sailings = [];

  for (const sc of card.querySelectorAll('dcl-sailing-card')) {
    const dateRange = txt(sc.querySelector('.sailing-card-date-text__date'));
    const weekdayRange = txt(sc.querySelector('.sailing-card-date-text__days'));
    const shipImg = sc.querySelector('img.sailing-card-date-logo__img');
    let ship = shipImg ? (shipImg.getAttribute('alt') || '').replace(/\\s*logo\\s*$/i, '').trim() : '';
    if (!ship) {
      const sr = txt(sc.querySelector('.sr-only'));
      const m = sr.match(/Sailing on\\s+(.+)$/i);
      if (m) ship = m[1].replace(/^Disney\\s+Disney\\s+/i, 'Disney ').trim();
    }

    const detailsLink = sc.querySelector('a.sailing-card-footer-buttons__cruise-details-btn');
    const detailsUrl = detailsLink ? (detailsLink.getAttribute('href') || '') : '';

    const rooms = [];
    for (const li of sc.querySelectorAll('ul.stateroom-types li.stateroom-type')) {
      const roomName = txt(li.querySelector('.stateroom-type__name'));
      const inr = txt(li.querySelector('dcl-ui-global-format-currency .wrapper-price__pricing'));
      const inrCur = txt(li.querySelector('dcl-ui-global-format-currency .wrapper-price__currency'));
      let usd = '';
      const wp = li.querySelector('wdpr-price');
      if (wp && wp.shadowRoot) {
        const sym = wp.shadowRoot.querySelector('#symbol');
        const num = wp.shadowRoot.querySelector('#price');
        if (sym && num) {
          usd = `${txt(sym)}${txt(num)} USD`;
        } else {
          const sr = wp.shadowRoot.querySelector('.screen-reader-text');
          if (sr) usd = txt(sr);
        }
      }
      const priceParts = [usd, inr ? `${inr} ${inrCur}`.trim() : ''].filter(Boolean);
      if (roomName) {
        rooms.push(priceParts.length ? `${roomName}: ${priceParts.join(' / ')}` : roomName);
      }
    }

    sailings.push({
      date_range: dateRange,
      weekday_range: weekdayRange,
      ship,
      details_url: detailsUrl,
      stateroom_summary: rooms.join('; ')
    });
  }
  return sailings;
}
"""


def parse_title_parts(title: str) -> Tuple[str, str, str]:
    """Extract (duration, destination_itinerary, departure_port) from a cruise title."""
    cleaned = clean_text(title)
    if not cleaned:
        return "", "", ""

    match = re.match(
        r"^(?P<duration>\d+-Night)\s+(?P<itinerary>.+?)\s+Cruise\s+from\s+(?P<port>.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if match:
        return (
            clean_text(match.group("duration")),
            clean_text(match.group("itinerary")),
            clean_text(match.group("port")),
        )

    dur_match = re.search(r"(\d+-Night)", cleaned, flags=re.IGNORECASE)
    port_match = re.search(r"\bfrom\s+(.+)$", cleaned, flags=re.IGNORECASE)
    duration = clean_text(dur_match.group(1)) if dur_match else ""
    port = clean_text(port_match.group(1)) if port_match else ""
    return duration, cleaned, port


def parse_dates_count(button_text: str) -> str:
    """Extract numeric date count from strings like 'Show 26 Dates'."""
    match = re.search(r"(\d+)\s+Dates?", clean_text(button_text), flags=re.IGNORECASE)
    return match.group(1) if match else ""


class DisneyScraper(BaseScraper):
    """Scrapes Disney Cruise cards and expandable sailing dates."""

    COOKIE_ACCEPT_SELECTOR = "#onetrust-accept-btn-handler"
    VIEW_DATES_SELECTOR = "button.view-cruises-button"
    RESULTS_LIST_SELECTOR = "div.product-card-list"
    CRUISE_CARD_SELECTOR = "dcl-product-card.dcl-infinite-scroll-child"
    FOOTER_BUTTON_SELECTOR = "a.product-card-footer-wrapper__btn:visible"
    SAILING_CARD_SELECTOR = "dcl-sailing-card"

    def __init__(
        self,
        headless: bool = HEADLESS,
        timeout: int = TIMEOUT,
        max_pages: int = MAX_PAGES,
    ) -> None:
        super().__init__(
            name="disney_scraper",
            base_url=DISNEY_URL,
            output_filename="disney_raw.csv",
            headless=headless,
            timeout=timeout,
            max_pages=max_pages,
        )

    def _handle_cookie_consent(self, page: Page) -> bool:
        """Click the cookie consent button if a visible consent banner appears."""
        try:
            consent_btn = page.locator(self.COOKIE_ACCEPT_SELECTOR).first
            if consent_btn.is_visible(timeout=2000):
                consent_btn.click()
                self.logger.info("Accepted cookie consent banner.")
                return True
        except PlaywrightTimeoutError:
            pass
        self.logger.info("No visible cookie consent banner detected.")
        return False

    def navigate_to_results(self, page: Page) -> None:
        """Open Disney Cruise home page, click View Dates, and wait for cards."""
        self.logger.info("Opening %s (headless=%s)", self.base_url, self.headless)
        page.goto(self.base_url, wait_until="domcontentloaded")
        self._handle_cookie_consent(page)

        view_dates_btn = page.locator(self.VIEW_DATES_SELECTOR).first
        view_dates_btn.wait_for(state="visible", timeout=self.timeout)
        self.logger.info("Clicking '%s'...", self.VIEW_DATES_SELECTOR)
        view_dates_btn.click()

        page.wait_for_url("**/cruises-destinations/list/**", timeout=self.timeout)
        page.wait_for_selector(self.RESULTS_LIST_SELECTOR, state="visible", timeout=self.timeout)
        page.wait_for_selector(self.CRUISE_CARD_SELECTOR, state="visible", timeout=self.timeout)

    def _expand_and_extract_sailings(
        self, card: Locator, expected_dates: Optional[int] = None
    ) -> List[Dict[str, str]]:
        """Click this card's Show Dates button, load all lazy sailing cards, and parse them."""
        footer_btn = card.locator(self.FOOTER_BUTTON_SELECTOR).first
        if footer_btn.count() == 0:
            return []

        href = clean_text(footer_btn.get_attribute("href") or "")
        btn_text = clean_text(footer_btn.inner_text())
        if href not in ("", "#") or not btn_text.lower().startswith("show"):
            return []

        footer_btn.scroll_into_view_if_needed()
        footer_btn.click()

        try:
            card.locator(f"{self.SAILING_CARD_SELECTOR} .sailing-card-date-text__date").first.wait_for(
                state="visible", timeout=15000
            )
        except PlaywrightTimeoutError:
            self.logger.warning("Timed out waiting for sailing cards after clicking '%s'.", btn_text)
            return []

        # dcl-sailing-card lazy-renders in batches of 6; poll briefly after scrolling last item.
        sailing_cards = card.locator(self.SAILING_CARD_SELECTOR)
        prev_count = 0
        stagnant_rounds = 0
        max_rounds = 45
        for _ in range(max_rounds):
            current_count = sailing_cards.count()
            if expected_dates and current_count >= expected_dates:
                break
            if current_count > prev_count:
                prev_count = current_count
                stagnant_rounds = 0
            else:
                stagnant_rounds += 1
                if stagnant_rounds >= 3:
                    break

            try:
                sailing_cards.last.scroll_into_view_if_needed()
            except Exception:
                break

            for _ in range(12):
                card.page.wait_for_timeout(150)
                if sailing_cards.count() > current_count:
                    break

        card.page.wait_for_timeout(350)
        sailings = card.evaluate(EXTRACT_SAILINGS_JS)

        # Collapse drawer so card order and page height remain manageable across scrolls.
        try:
            collapse_btn = card.locator(self.FOOTER_BUTTON_SELECTOR).first
            if collapse_btn.count() > 0 and "hide" in collapse_btn.inner_text().lower():
                collapse_btn.click()
                card.page.wait_for_timeout(300)
        except Exception:
            pass

        return sailings

    def extract_card(self, card: Locator, page_url: str) -> Dict[str, Any]:
        """Extract all summary and expanded sailing fields from a single cruise card."""
        card.scroll_into_view_if_needed()
        summary = card.evaluate(EXTRACT_SUMMARY_JS)
        duration, itinerary, port = parse_title_parts(summary["cruise_title"])
        dates_count = parse_dates_count(summary["button_text"])
        expected_dates = int(dates_count) if dates_count.isdigit() else None

        sailings = self._expand_and_extract_sailings(card, expected_dates=expected_dates)

        ships: List[str] = []
        sailing_dates: List[str] = []
        stateroom_summaries: List[str] = []
        details_url = ""

        for sailing in sailings:
            ship = clean_text(sailing.get("ship"))
            if ship and ship not in ships:
                ships.append(ship)

            date_str = clean_text(sailing.get("date_range"))
            weekday_str = clean_text(sailing.get("weekday_range"))
            if date_str:
                label = f"{date_str} ({weekday_str})" if weekday_str else date_str
                if ship:
                    label = f"{label} [{ship}]"
                sailing_dates.append(label)

            room_summary = clean_text(sailing.get("stateroom_summary"))
            if room_summary and date_str:
                stateroom_summaries.append(f"{date_str}: {room_summary}")

            if not details_url and sailing.get("details_url"):
                details_url = clean_text(sailing["details_url"])

        if not details_url:
            btn_href = clean_text(summary.get("button_href"))
            details_url = btn_href if btn_href not in ("", "#") else page_url

        return {
            "product_id": clean_text(summary.get("product_id")),
            "cruise_title": clean_text(summary.get("cruise_title")),
            "cruise_duration": duration,
            "destination_itinerary": itinerary,
            "departure_port": port,
            "sailing_locations": clean_text(summary.get("sailing_locations")),
            "starting_price": clean_text(summary.get("starting_price")),
            "currency": clean_text(summary.get("currency")),
            "starting_price_usd": clean_text(summary.get("starting_price_usd")),
            "guest_info": clean_text(summary.get("guest_info")),
            "special_offers": clean_text(summary.get("special_offers")),
            "booking_dates_count": dates_count,
            "cruise_details_url": details_url,
            "ships": "; ".join(ships),
            "sailing_dates": " | ".join(sailing_dates),
            "stateroom_prices": " | ".join(stateroom_summaries),
        }

    def _load_existing_records(self) -> List[Dict[str, Any]]:
        """Read existing raw CSV records if present and non-empty to prevent overwrites."""
        if not self.output_path.exists() or self.output_path.stat().st_size == 0:
            return []
        df = load_csv(self.output_path)
        if df.empty:
            return []
        return df.fillna("").to_dict(orient="records")

    @staticmethod
    def _captured_dates_count(record: Dict[str, Any]) -> int:
        raw = clean_text(str(record.get("sailing_dates", "")))
        if not raw:
            return 0
        return len([part for part in raw.split(" | ") if clean_text(part)])

    @staticmethod
    def _specific_details_url(record: Dict[str, Any]) -> str:
        url = clean_text(str(record.get("cruise_details_url", "")))
        if not url or url.rstrip("/").endswith("/cruises-destinations/list"):
            return ""
        return url

    @staticmethod
    def _card_key(record: Dict[str, Any]) -> Tuple[str, str]:
        return (
            clean_text(str(record.get("product_id", ""))),
            clean_text(str(record.get("sailing_locations", ""))),
        )

    @classmethod
    def _records_match(cls, left: Dict[str, Any], right: Dict[str, Any]) -> bool:
        """Identify duplicates by specific cruise_details_url or (product_id, sailing_locations)."""
        left_url = cls._specific_details_url(left)
        right_url = cls._specific_details_url(right)
        if left_url and right_url:
            return left_url == right_url

        left_pid, left_locs = cls._card_key(left)
        right_pid, right_locs = cls._card_key(right)
        return bool(left_pid and right_pid and left_pid == right_pid and left_locs == right_locs)

    @classmethod
    def _record_completeness(cls, record: Dict[str, Any]) -> Tuple[bool, bool, int, int]:
        """Rank record completeness so partial rows never replace fuller rows."""
        has_sailings = bool(clean_text(str(record.get("sailing_dates", ""))))
        has_prices = bool(clean_text(str(record.get("stateroom_prices", ""))))
        captured_dates = cls._captured_dates_count(record)
        non_empty_fields = sum(
            1 for col in CSV_COLUMNS if clean_text(str(record.get(col, "")))
        )
        return (has_sailings, has_prices, captured_dates, non_empty_fields)

    @classmethod
    def _deduplicate_records(cls, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Collapse matching records, keeping the most complete entry for each."""
        deduped: List[Dict[str, Any]] = []
        for candidate in records:
            matched_idx = next(
                (i for i, existing in enumerate(deduped) if cls._records_match(existing, candidate)),
                None,
            )
            if matched_idx is None:
                deduped.append(candidate)
            elif cls._record_completeness(candidate) > cls._record_completeness(deduped[matched_idx]):
                deduped[matched_idx] = candidate
        return deduped

    @classmethod
    def _is_complete_record(cls, record: Dict[str, Any]) -> bool:
        """Check whether an existing record already captured its expected sailing dates."""
        if not clean_text(str(record.get("sailing_dates", ""))):
            return False
        if not clean_text(str(record.get("stateroom_prices", ""))):
            return False
        raw_expected = clean_text(str(record.get("booking_dates_count", "")))
        try:
            expected = int(float(raw_expected)) if raw_expected else 0
        except ValueError:
            expected = 0
        return expected == 0 or cls._captured_dates_count(record) >= expected

    def _merge_and_save(
        self, existing: List[Dict[str, Any]], record: Dict[str, Any]
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Merge a record into `existing`, flushing to CSV if added or upgraded."""
        matched_idx = next(
            (i for i, row in enumerate(existing) if self._records_match(row, record)),
            None,
        )
        if matched_idx is not None:
            if self._record_completeness(record) <= self._record_completeness(existing[matched_idx]):
                return existing, False
            existing[matched_idx] = record
        else:
            existing.append(record)

        df = pd.DataFrame(existing, columns=CSV_COLUMNS)
        save_csv(df, self.output_path)
        return existing, True

    def save_record_incrementally(self, record: Dict[str, Any]) -> bool:
        """Load existing CSV, merge record without downgrading completeness, and save."""
        existing = self._deduplicate_records(self._load_existing_records())
        _, changed = self._merge_and_save(existing, record)
        return changed

    def _scroll_for_more_cards(self, page: Page, before_count: int, attempt: int) -> int:
        """Scroll to bottom of the product list to trigger infinite scroll and wait for new cards."""
        if attempt > 0:
            page.evaluate("window.scrollBy(0, -500)")
            page.wait_for_timeout(250)

        try:
            cards = page.locator(self.CRUISE_CARD_SELECTOR)
            if before_count > 0:
                cards.nth(before_count - 1).scroll_into_view_if_needed()
                page.wait_for_timeout(200)
        except Exception:
            pass

        page.evaluate("""
        () => {
          const list = document.querySelector('div.product-card-list');
          if (list) {
            const rect = list.getBoundingClientRect();
            window.scrollTo(0, rect.bottom + window.scrollY - window.innerHeight + 250);
          } else {
            window.scrollTo(0, document.body.scrollHeight);
          }
        }
        """)

        for _ in range(36):
            page.wait_for_timeout(250)
            current_count = page.locator(self.CRUISE_CARD_SELECTOR).count()
            if current_count > before_count:
                return current_count

        return page.locator(self.CRUISE_CARD_SELECTOR).count()

    def scrape(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Traverse infinite scroll results and incrementally extract unique cruise cards."""
        existing_records = self._deduplicate_records(self._load_existing_records())
        complete_keys = {
            self._card_key(r)
            for r in existing_records
            if clean_text(str(r.get("product_id", ""))) and self._is_complete_record(r)
        }

        api_stats: Dict[str, Any] = {
            "total_pages": None,
            "total_available_cruises": None,
            "pages_seen": set(),
        }
        processed_in_session = set()
        newly_saved = 0
        scroll_batches = 0

        with self.create_browser() as browser:
            assert browser.page is not None
            page = browser.page

            def on_response(resp) -> None:
                if "available-products" not in resp.url:
                    return
                try:
                    post_data = resp.request.post_data
                    if post_data:
                        req_json = json.loads(post_data)
                        if "page" in req_json:
                            api_stats["pages_seen"].add(int(req_json["page"]))
                    payload = resp.json()
                    if isinstance(payload, dict):
                        if payload.get("totalPages") is not None:
                            api_stats["total_pages"] = int(payload["totalPages"])
                        if payload.get("totalAvailableCruises") is not None:
                            api_stats["total_available_cruises"] = int(payload["totalAvailableCruises"])
                except Exception:
                    pass

            page.on("response", on_response)
            self.navigate_to_results(page)

            cards = page.locator(self.CRUISE_CARD_SELECTOR)
            stagnant_scrolls = 0
            max_scroll_batches = self.max_pages * 3

            while True:
                rendered_cards: List[Dict[str, str]] = page.evaluate(
                    """
                    (sel) => Array.from(document.querySelectorAll(sel)).map(el => {
                      const pid = (el.getAttribute('data-product-id') || '').trim();
                      const locs = Array.from(
                        el.querySelectorAll('.product-card-content__sailing-to dcl-port-list ul.ul-port-list li')
                      ).map(li => (li.innerText || li.textContent || '').replace(/\\s+/g, ' ').trim()).filter(Boolean).join('; ');
                      return { pid, locs };
                    })
                    """,
                    self.CRUISE_CARD_SELECTOR,
                )
                total_rendered = len(rendered_cards)

                for idx, card_meta in enumerate(rendered_cards):
                    if limit is not None and len(processed_in_session) >= limit:
                        break

                    pid = clean_text(card_meta.get("pid"))
                    locs = clean_text(card_meta.get("locs"))
                    session_key: Any = (pid, locs) if pid else f"idx_{idx}"
                    if session_key in processed_in_session:
                        continue
                    processed_in_session.add(session_key)

                    if pid and (pid, locs) in complete_keys:
                        self.logger.info(
                            "Skipping already-complete card [%d/%d]: %s (%s)",
                            len(processed_in_session),
                            total_rendered,
                            pid,
                            locs,
                        )
                        continue

                    try:
                        record = self.extract_card(cards.nth(idx), page.url)
                    except Exception as exc:
                        self.logger.warning("Failed extracting card %s (idx=%d): %s", session_key, idx, exc)
                        continue

                    existing_records, changed = self._merge_and_save(existing_records, record)
                    if changed:
                        newly_saved += 1
                    if pid and self._is_complete_record(record):
                        complete_keys.add((pid, locs))

                    captured = self._captured_dates_count(record)
                    self.logger.info(
                        "Extracted [%d/%d loaded]: %s | product_id=%s | booking_dates=%s | captured=%d",
                        len(processed_in_session),
                        total_rendered,
                        record["cruise_title"],
                        record["product_id"],
                        record["booking_dates_count"] or "0",
                        captured,
                    )

                if limit is not None and len(processed_in_session) >= limit:
                    break
                if scroll_batches >= max_scroll_batches:
                    self.logger.info("Reached scroll safety cap (%d batches).", max_scroll_batches)
                    break

                before_count = page.locator(self.CRUISE_CARD_SELECTOR).count()
                after_count = self._scroll_for_more_cards(page, before_count, stagnant_scrolls)
                scroll_batches += 1

                self.logger.info(
                    "Scroll batch %d: loaded=%d -> %d | processed=%d | csv_total=%d | api_pages=%d/%s",
                    scroll_batches,
                    before_count,
                    after_count,
                    len(processed_in_session),
                    len(existing_records),
                    len(api_stats["pages_seen"]),
                    api_stats["total_pages"] if api_stats["total_pages"] is not None else "?",
                )

                if after_count > before_count:
                    stagnant_scrolls = 0
                else:
                    stagnant_scrolls += 1
                    api_total = api_stats["total_pages"]
                    if api_total and len(api_stats["pages_seen"]) >= api_total and stagnant_scrolls >= 2:
                        self.logger.info("All %d API pages traversed; stopping scroll.", api_total)
                        break
                    if stagnant_scrolls >= 3:
                        self.logger.info("No additional cards loaded after %d stagnant scrolls; stopping.", stagnant_scrolls)
                        break

        self.last_run_stats = {
            "discovered_cards": len(processed_in_session),
            "newly_saved_or_upgraded": newly_saved,
            "total_unique_records": len(existing_records),
            "scroll_batches": scroll_batches,
            "api_total_pages": api_stats["total_pages"],
            "api_total_available_cruises": api_stats["total_available_cruises"],
            "api_pages_seen": sorted(api_stats["pages_seen"]),
        }
        return existing_records


def main() -> None:
    scraper = DisneyScraper()
    records = scraper.scrape(limit=None)
    stats = getattr(scraper, "last_run_stats", {})
    total_sailings = sum(scraper._captured_dates_count(r) for r in records)

    print(f"Discovered cruise cards: {stats.get('discovered_cards', len(records))}")
    print(f"Total unique cruises in CSV: {len(records)}")
    print(f"Total sailing dates captured: {total_sailings}")
    print(f"API reported totalPages: {stats.get('api_total_pages')}")
    print(f"API reported totalAvailableCruises: {stats.get('api_total_available_cruises')}")
    print(f"API pages seen: {len(stats.get('api_pages_seen', []))}")
    print(f"Scroll batches traversed: {stats.get('scroll_batches')}")
    print(f"CSV location: {scraper.output_path}")


if __name__ == "__main__":
    main()


if __name__ == "__main__":
    main()
