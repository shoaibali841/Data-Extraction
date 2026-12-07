"""Unit tests for Phase 2 IngredientsScraper discovery, cleaning, pagination, and retries."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from scrapers.ingredients_scraper import (
    DEFAULT_SOURCE,
    DETAIL_MANDATORY_FIELDS,
    IngredientsScraper,
    deduplicate_company_records,
    deduplicate_detail_records,
    extract_count_from_label,
    is_valid_company_profile_url,
    merge_company_records,
    normalize_company_name,
    normalize_company_url,
    parse_company_detail_html,
    validate_and_clean_record,
    validate_detail_dataset,
    validate_discovery_dataset,
)
from utils.csv_handler import load_csv, save_csv


class TestIngredientsUrlAndRecordCleaning(unittest.TestCase):
    def test_url_normalization(self) -> None:
        self.assertEqual(
            normalize_company_url(" /pharmalinea-ltd-comp307554.html "),
            "https://www.ingredientsnetwork.com/pharmalinea-ltd-comp307554.html",
        )
        self.assertEqual(
            normalize_company_url("HTTP://ingredientsnetwork.com/bunge-comp249080.html?utm_source=x#top"),
            "https://www.ingredientsnetwork.com/bunge-comp249080.html",
        )
        self.assertEqual(normalize_company_url("javascript:void(0)"), "")
        self.assertEqual(normalize_company_url(None), "")

    def test_deduplication_preserves_distinct_profiles_and_drops_canonical_dupes(self) -> None:
        records = [
            {
                "company_name": "  Acme   Bio  ",
                "company_url": "http://ingredientsnetwork.com/acme-bio-comp101.html?ref=1",
                "source": DEFAULT_SOURCE,
                "discovery_timestamp": "2026-12-05T00:00:00+00:00",
            },
            {
                "company_name": "Acme Bio",
                "company_url": "https://www.ingredientsnetwork.com/acme-bio-comp101.html#hero",
                "source": DEFAULT_SOURCE,
                "discovery_timestamp": "2026-12-05T00:01:00+00:00",
            },
            {
                "company_name": "Acme Bio",
                "company_url": "https://www.ingredientsnetwork.com/acme-bio-eu-comp102.html",
                "source": DEFAULT_SOURCE,
                "discovery_timestamp": "2026-12-05T00:02:00+00:00",
            },
        ]

        deduped, dupes_removed = deduplicate_company_records(records)
        self.assertEqual(dupes_removed, 1)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["company_name"], "Acme Bio")
        self.assertEqual(
            [r["company_url"] for r in deduped],
            [
                "https://www.ingredientsnetwork.com/acme-bio-comp101.html",
                "https://www.ingredientsnetwork.com/acme-bio-eu-comp102.html",
            ],
        )

    def test_empty_company_name_handling(self) -> None:
        valid, err = validate_and_clean_record(
            {
                "company_name": "   ",
                "company_url": "https://www.ingredientsnetwork.com/noname-comp200.html",
            }
        )
        self.assertIsNone(valid)
        self.assertIsNotNone(err)
        assert err is not None
        self.assertIn("Missing or empty company_name", err["reason"])
        self.assertEqual(
            err["company_url"],
            "https://www.ingredientsnetwork.com/noname-comp200.html",
        )

    def test_invalid_and_product_url_handling(self) -> None:
        cases = [
            ("", "Missing or empty company URL"),
            ("not-a-valid-url", "does not match company profile pattern"),
            ("https://www.ingredientsnetwork.com/omega-prod12345.html", "product page"),
            ("https://example.com/external-comp123.html", "Unexpected domain"),
            ("https://www.ingredientsnetwork.com/news-item-news999.html", "does not match company profile pattern"),
        ]
        for bad_url, expected_fragment in cases:
            normalized = normalize_company_url(bad_url)
            ok, reason = is_valid_company_profile_url(normalized or bad_url)
            self.assertFalse(ok, f"Expected failure for {bad_url}")
            self.assertIn(expected_fragment, reason)

            valid, err = validate_and_clean_record(
                {"company_name": "Test Corp", "company_url": bad_url}
            )
            self.assertIsNone(valid)
            self.assertIsNotNone(err)

    def test_helpers_and_validation_summary(self) -> None:
        self.assertEqual(normalize_company_name("  Foo \n  Bar  "), "Foo Bar")
        self.assertEqual(extract_count_from_label("Suppliers\u200a(243)"), 243)
        self.assertIsNone(extract_count_from_label("Suppliers"))

        report = validate_discovery_dataset(
            [
                {
                    "company_name": "Valid Co",
                    "company_url": "https://www.ingredientsnetwork.com/valid-co-comp1.html",
                    "source": DEFAULT_SOURCE,
                    "discovery_timestamp": "2026-12-05T00:00:00+00:00",
                },
                {
                    "company_name": "Bad Product",
                    "company_url": "https://www.ingredientsnetwork.com/item-prod2.html",
                    "source": DEFAULT_SOURCE,
                    "discovery_timestamp": "2026-12-05T00:00:00+00:00",
                },
            ]
        )
        self.assertFalse(report["is_valid"])
        self.assertEqual(report["invalid_count"], 1)
        self.assertEqual(report["unique_urls"], 1)


class TestIngredientsPaginationAndPersistence(unittest.TestCase):
    def _make_temp_scraper(self, tmp_dir: str, max_pages: int = 10, max_retries: int = 3) -> IngredientsScraper:
        with patch("scrapers.ingredients_scraper.RAW_DIR", Path(tmp_dir)), patch(
            "scrapers.base_scraper.RAW_DIR", Path(tmp_dir)
        ):
            return IngredientsScraper(headless=True, timeout=5000, max_pages=max_pages, max_retries=max_retries)

    def test_pagination_termination_and_incremental_saving(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scraper = self._make_temp_scraper(tmp)

            pages = [
                (
                    [
                        {"dom_id": "result1", "company_name": "Alpha", "company_url": "/alpha-comp1.html", "card_class": "result result_company", "result_type": "COMPANY"},
                        {"dom_id": "result2", "company_name": "Beta", "company_url": "/beta-comp2.html", "card_class": "result result_company", "result_type": "COMPANY"},
                    ],
                    True,
                ),
                (
                    [
                        {"dom_id": "result3", "company_name": "Gamma", "company_url": "/gamma-comp3.html", "card_class": "result result_company", "result_type": "COMPANY"},
                        {"dom_id": "result4", "company_name": "", "company_url": "/missing-name-comp4.html", "card_class": "result result_company", "result_type": "COMPANY"},
                    ],
                    False,
                ),
            ]

            records, errors, summary = scraper.run_paginated_collection(lambda idx: pages[idx])

            self.assertEqual(summary["pagination_batches_processed"], 2)
            self.assertEqual(summary["total_unique_company_urls"], 3)
            self.assertEqual(summary["invalid_records"], 1)
            self.assertEqual(len(records), 3)
            self.assertEqual(len(errors), 1)

            saved_urls_df = load_csv(scraper.output_path)
            saved_errs_df = load_csv(scraper.errors_path)
            self.assertEqual(len(saved_urls_df), 3)
            self.assertEqual(len(saved_errs_df), 1)

            # Re-running with a partial batch preserves all 3 previously collected records
            merged, added, _ = merge_company_records(
                scraper._load_existing_records(),
                [{"company_name": "Alpha", "company_url": "/alpha-comp1.html"}],
            )
            self.assertEqual(len(merged), 3)
            self.assertEqual(added, 0)
            scraper.save_raw([{"company_name": "Alpha", "company_url": "/alpha-comp1.html"}])
            self.assertEqual(len(load_csv(scraper.output_path)), 3)

    def test_repeated_stagnant_pagination_batches_stop_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scraper = self._make_temp_scraper(tmp, max_pages=20)
            calls = []

            def fake_fetch(batch_idx: int):
                calls.append(batch_idx)
                return (
                    [
                        {"dom_id": f"r_{batch_idx}", "company_name": "Same Co", "company_url": "/same-co-comp99.html"}
                    ],
                    True,
                )

            records, _, summary = scraper.run_paginated_collection(fake_fetch)
            # Initial batch + 2 consecutive stagnant batches => stops after batch 3 instead of looping to 20
            self.assertEqual(calls, [0, 1, 2])
            self.assertEqual(summary["pagination_batches_processed"], 3)
            self.assertEqual(len(records), 1)

    def test_navigation_and_pagination_retry_and_failure_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scraper = self._make_temp_scraper(tmp, max_retries=2)

            # 1. Navigation fails once, succeeds on attempt 2
            mock_page = MagicMock()
            mock_page.goto.side_effect = [RuntimeError("net::ERR_NETWORK_CHANGED"), None]
            scraper._goto_with_retries(mock_page, scraper.base_url)
            self.assertEqual(mock_page.goto.call_count, 2)

            # 2. Navigation fails all attempts -> raises RuntimeError
            mock_page.goto.side_effect = [RuntimeError("down1"), RuntimeError("down2")]
            with self.assertRaises(RuntimeError):
                scraper._goto_with_retries(mock_page, scraper.base_url)

            # 3. Pagination click fails all retries -> increments retries and failures cleanly
            pag_page = MagicMock()
            show_more_loc = MagicMock()
            show_more_loc.count.return_value = 1
            show_more_loc.is_visible.return_value = True
            cards_loc = MagicMock()
            cards_loc.count.return_value = 30
            cookie_loc = MagicMock()
            cookie_loc.count.return_value = 0

            def locator_dispatch(selector: str):
                wrapper = MagicMock()
                if selector == scraper.SELECTORS["show_more_btn"]:
                    wrapper.first = show_more_loc
                    return wrapper
                if selector == scraper.SELECTORS["result_cards"]:
                    return cards_loc
                if selector == scraper.SELECTORS["cookie_buttons"]:
                    return cookie_loc
                return wrapper

            pag_page.locator.side_effect = locator_dispatch
            pag_page.wait_for_function.side_effect = PlaywrightTimeoutError("timeout")

            stats = {"pagination_retries": 0, "pagination_failures": 0}
            has_more, after_count = scraper._click_show_more_with_retries(pag_page, 30, stats)
            self.assertFalse(has_more)
            self.assertEqual(after_count, 30)
            self.assertEqual(stats["pagination_retries"], 1)
            self.assertEqual(stats["pagination_failures"], 1)


FULL_PROFILE_HTML = """
<html>
<body>
<div class="company-profile clearfix">
  <h1>  Example   Nutrition Labs  </h1>
  <div class="content-block">
    <h2>About</h2>
    <h3>Company description</h3>
    <p>Paragraph one.<br><br>Paragraph   two with details.</p>
    <p>Second   paragraph.</p>
    <h3>Quick facts</h3>
    <table class="quickfacts">
      <tbody>
        <tr><th>Sales markets</th><td>Asia; Western Europe; North America</td></tr>
        <tr><th>Primary business activity</th><td>Manufacturer: Ingredients / Additives</td></tr>
        <tr>
          <th>Affiliated categories:</th>
          <td class="category-list">
            <a href="/a.html" class="subcategory">Botanicals</a>
            <a href="#categories" class="button-more-categories">More</a>
          </td>
        </tr>
      </tbody>
    </table>
  </div>

  <div class="content-block">
    <h2>Upcoming events</h2>
    <div class="event">
      <h3>Vitafoods Europe 2027</h3>
      <span class="event-dates">18-20 May 2027</span>
      <span class="event-location">Barcelona, Spain</span>
      <span class="event-stand">Visit us at stand 3B133</span>
    </div>
    <h3>Recently at</h3>
    <div class="event past-event">
      <h3>Fi Europe 2025</h3>
      <span class="event-dates">02-04 Dec 2025</span>
      <span class="event-location">Paris, France</span>
    </div>
  </div>

  <div class="content-block company-categories">
    <h2>Categories affiliated with Example Nutrition Labs</h2>
    <div class="category">
      <a href="/botanicals.html">Algae, Botanicals</a>
      <ul class="subcategories">
        <li><a href="/herbs.html">Botanicals</a></li>
        <li><a href="/extracts.html">Carotenoids</a></li>
      </ul>
    </div>
    <div class="category">
      <a href="/vitamins.html">Vitamins, Minerals</a>
      <ul class="subcategories"></ul>
    </div>
  </div>

  <div class="contact-info">
    <h3>Contact information</h3>
    <img src="/gfx17/phone-blurred.png" class="phone-blurred" data-loggedout="true">
    <a href="#" class="omniture_contactinfo">View all contact information</a>
  </div>
</div>

<div id="company-information">
  <h2>Example Nutrition Labs</h2>
  <div class="company-information">
    <h3>Address</h3>
    <address>
      123 Science Park,<br> 1000 Ljubljana, Slovenia
    </address>
    <h3>Email</h3>
    <a href="mailto:Contact@ExampleLabs.COM?subject=Inquiry">Contact@ExampleLabs.COM</a>
    <h3>Telephone</h3>
    <a href="tel:+386 1 555 0199">  +386 1 555 0199  </a>
    <h3>Website</h3>
    <a href="https://examplelabs.com/" class="docu-stats-event webLink">https://examplelabs.com/</a>
    <ul class="social-icons"><li><a href="https://linkedin.com/company/example" class="social-linkedin"></a></li></ul>
  </div>
</div>
</body>
</html>
"""

MINIMAL_PROFILE_HTML = """
<html>
<body>
<div class="company-profile">
  <h1>Minimal Bio GmbH</h1>
  <div class="content-block">
    <h2>About</h2>
    <p>Only brief intro text.</p>
  </div>
  <div class="contact-info">
    <img src="/gfx17/phone-blurred.png" class="phone-blurred">
  </div>
</div>
<div id="company-information">
  <div class="company-information">
    <h3>Address</h3>
    <address>Main Street 5, Berlin, Germany</address>
    <h3>Website</h3>
    <a href="http://minimalbio.de" class="webLink">minimalbio.de</a>
  </div>
</div>
</body>
</html>
"""


class TestIngredientsDetailExtraction(unittest.TestCase):
    def test_full_profile_html_extracts_all_ten_fields(self) -> None:
        rec = parse_company_detail_html(
            FULL_PROFILE_HTML,
            company_url="HTTP://ingredientsnetwork.com/example-labs-comp100.html?ref=1",
        )
        self.assertEqual(rec["company_url"], "https://www.ingredientsnetwork.com/example-labs-comp100.html")
        self.assertEqual(rec["company_name"], "Example Nutrition Labs")
        self.assertEqual(rec["company_description"], "Paragraph one. Paragraph two with details. Second paragraph.")
        self.assertEqual(rec["sales_markets"], "Asia; Western Europe; North America")
        self.assertEqual(rec["primary_business_activity"], "Manufacturer: Ingredients / Additives")
        self.assertEqual(rec["categories"], "Algae, Botanicals: Botanicals, Carotenoids; Vitamins, Minerals")
        self.assertEqual(
            rec["events"],
            "Vitafoods Europe 2027 (18-20 May 2027 | Barcelona, Spain | Visit us at stand 3B133); "
            "Fi Europe 2025 (02-04 Dec 2025 | Paris, France)",
        )
        self.assertEqual(rec["address"], "123 Science Park, 1000 Ljubljana, Slovenia")
        self.assertEqual(rec["email"], "contact@examplelabs.com")
        self.assertEqual(rec["telephone"], "+386 1 555 0199")
        self.assertEqual(rec["website"], "https://examplelabs.com/")
        self.assertEqual(rec["extraction_status"], "ok")

    def test_missing_optional_fields_do_not_fabricate_values(self) -> None:
        rec = parse_company_detail_html(
            MINIMAL_PROFILE_HTML,
            company_url="https://www.ingredientsnetwork.com/minimal-bio-comp200.html",
        )
        self.assertEqual(rec["company_name"], "Minimal Bio GmbH")
        self.assertEqual(rec["company_description"], "Only brief intro text.")
        self.assertEqual(rec["sales_markets"], "")
        self.assertEqual(rec["primary_business_activity"], "")
        self.assertEqual(rec["categories"], "")
        self.assertEqual(rec["events"], "")
        self.assertEqual(rec["address"], "Main Street 5, Berlin, Germany")
        self.assertEqual(rec["email"], "")
        self.assertEqual(rec["telephone"], "")
        self.assertEqual(rec["website"], "http://minimalbio.de")
        self.assertTrue(rec["extraction_status"].startswith("partial_missing:"))

    def test_detail_url_deduplication_prefers_more_complete_record(self) -> None:
        rows = [
            {
                "company_url": "http://ingredientsnetwork.com/acme-comp10.html?src=a",
                "company_name": "Acme",
                "company_description": "",
                "sales_markets": "",
                "primary_business_activity": "",
                "categories": "",
                "events": "",
                "address": "",
                "email": "",
                "telephone": "",
                "website": "",
                "extraction_status": "partial_missing:email",
                "extraction_timestamp": "2026-12-05T00:00:00+00:00",
            },
            {
                "company_url": "https://www.ingredientsnetwork.com/acme-comp10.html#top",
                "company_name": "Acme",
                "company_description": "Full bio",
                "sales_markets": "Asia",
                "primary_business_activity": "Supplier",
                "categories": "Vitamins",
                "events": "Fi Europe 2027",
                "address": "10 Road",
                "email": "INFO@ACME.COM",
                "telephone": "+1 555",
                "website": "https://acme.com",
                "extraction_status": "ok",
                "extraction_timestamp": "2026-12-05T00:01:00+00:00",
            },
        ]
        deduped, dupes = deduplicate_detail_records(rows)
        self.assertEqual(dupes, 1)
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]["email"], "info@acme.com")
        self.assertEqual(deduped[0]["company_description"], "Full bio")

        report = validate_detail_dataset(deduped)
        self.assertTrue(report["is_valid"])
        self.assertEqual(report["missing_by_field"], {f: 0 for f in DETAIL_MANDATORY_FIELDS})

    def test_extract_company_detail_retry_and_modal_failure_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("scrapers.ingredients_scraper.RAW_DIR", Path(tmp)), patch(
                "scrapers.base_scraper.RAW_DIR", Path(tmp)
            ):
                scraper = IngredientsScraper(headless=True, timeout=5000, max_retries=2)

            mock_page = MagicMock()
            # Attempt 1 throws transient error on goto; Attempt 2 succeeds cleanly
            mock_page.goto.side_effect = [RuntimeError("Transient reset"), None]

            trigger_loc = MagicMock()
            trigger_loc.is_visible.return_value = True
            triggers = MagicMock()
            triggers.count.return_value = 1
            triggers.nth.return_value = trigger_loc

            close_loc = MagicMock()
            close_loc.count.return_value = 1
            close_loc.is_visible.return_value = True

            cookie_loc = MagicMock()
            cookie_loc.count.return_value = 0

            def dispatch(sel: str):
                m = MagicMock()
                if sel == scraper.SELECTORS["contact_modal_trigger"]:
                    return triggers
                if sel == scraper.SELECTORS["contact_modal_close"]:
                    m.first = close_loc
                    return m
                if sel == scraper.SELECTORS["cookie_buttons"]:
                    return cookie_loc
                return m

            mock_page.locator.side_effect = dispatch
            mock_page.content.return_value = FULL_PROFILE_HTML

            rec, err, retries = scraper.extract_company_detail(
                mock_page,
                "https://www.ingredientsnetwork.com/example-labs-comp100.html",
                expected_name="Example Nutrition Labs",
            )
            self.assertIsNone(err)
            self.assertIsNotNone(rec)
            self.assertEqual(retries, 1)
            assert rec is not None
            self.assertEqual(rec["email"], "contact@examplelabs.com")

            # Now test retry exhaustion -> structured error returned
            fail_page = MagicMock()
            fail_page.goto.side_effect = [RuntimeError("err1"), RuntimeError("err2")]
            rec2, err2, retries2 = scraper.extract_company_detail(
                fail_page,
                "https://www.ingredientsnetwork.com/broken-comp999.html",
                expected_name="Broken Co",
            )
            self.assertIsNone(rec2)
            self.assertIsNotNone(err2)
            self.assertEqual(retries2, 1)
            assert err2 is not None
            self.assertEqual(err2["attempt_count"], 2)
            self.assertEqual(err2["failed_field"], "page_load")

    def test_scrape_details_resumes_completed_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with patch("scrapers.ingredients_scraper.RAW_DIR", tmp_path), patch(
                "scrapers.base_scraper.RAW_DIR", tmp_path
            ):
                save_csv(
                    [
                        {
                            "company_name": "First Co",
                            "company_url": "https://www.ingredientsnetwork.com/first-comp1.html",
                            "source": DEFAULT_SOURCE,
                            "discovery_timestamp": "2026-12-05T00:00:00+00:00",
                        },
                        {
                            "company_name": "Second Co",
                            "company_url": "https://www.ingredientsnetwork.com/second-comp2.html",
                            "source": DEFAULT_SOURCE,
                            "discovery_timestamp": "2026-12-05T00:00:00+00:00",
                        },
                    ],
                    tmp_path / "ingredients_company_urls.csv",
                )
                # Pre-populate First Co in ingredients_raw.csv to verify resume skipping
                save_csv(
                    [parse_company_detail_html(FULL_PROFILE_HTML, "https://www.ingredientsnetwork.com/first-comp1.html")],
                    tmp_path / "ingredients_raw.csv",
                )

                scraper = IngredientsScraper(headless=True, timeout=5000, max_retries=2)

                fake_bm = MagicMock()
                fake_page = MagicMock()
                fake_bm.__enter__.return_value = fake_bm
                fake_bm.page = fake_page

                extracted_urls = []

                def fake_extract(page, url, expected_name=""):
                    extracted_urls.append(url)
                    return parse_company_detail_html(MINIMAL_PROFILE_HTML, url), None, 0

                with patch.object(scraper, "create_browser", return_value=fake_bm), patch.object(
                    scraper, "extract_company_detail", side_effect=fake_extract
                ):
                    final_records = scraper.scrape_details()

                # Only Second Co should be fetched; First Co was resumed cleanly
                self.assertEqual(extracted_urls, ["https://www.ingredientsnetwork.com/second-comp2.html"])
                self.assertEqual(len(final_records), 2)
                self.assertEqual(scraper.last_detail_stats["resumed_skipped"], 1)
                self.assertEqual(scraper.last_detail_stats["succeeded"], 2)
                self.assertEqual(len(load_csv(tmp_path / "ingredients_raw.csv")), 2)


if __name__ == "__main__":
    unittest.main()
