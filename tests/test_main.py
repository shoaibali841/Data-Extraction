"""Integration and CLI tests for main.py and Disney reference CSV export."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main
from processors.analyzer import DataAnalyzer
from utils.csv_handler import load_csv, save_csv


def _sample_disney_raw_rows():
    return [
        {
            "product_id": "3_bahamian_fort_lauderdale",
            "cruise_title": "3-Night Bahamian Cruise from Fort Lauderdale",
            "cruise_duration": "3-Night",
            "destination_itinerary": "Bahamian",
            "departure_port": "Fort Lauderdale",
            "sailing_locations": "Disney Lookout Cay at Lighthouse Point; Nassau, Bahamas",
            "starting_price": "₹1,26,540",
            "currency": "INR",
            "starting_price_usd": "$1,361 USD",
            "guest_info": "2 Guests",
            "special_offers": "Guaranteed with Restrictions",
            "booking_dates_count": 2,
            "cruise_details_url": "https://disneycruise.disney.go.com/en-in/cruises-destinations/list/DD1541/3-Night-Bahamian-Cruise-from-Fort-Lauderdale/2027-01-08-Disney-Dream/",
            "ships": "Disney Dream",
            "sailing_dates": (
                "8 - 11 January 2027 (Friday - Monday) [Disney Dream] | "
                "26 February - 1 March 2027 (Friday - Monday) [Disney Dream]"
            ),
            "stateroom_prices": (
                "8 - 11 January 2027: Inside: $1,373 USD / ₹1,27,655 INR; "
                "Oceanview: $1,451 USD / ₹1,34,908 INR; "
                "Verandah: $1,595 USD / ₹1,48,298 INR; "
                "Concierge: $3,827 USD / ₹3,55,840 INR | "
                "26 February - 1 March 2027: Inside: $1,361 USD / ₹1,26,540 INR; "
                "Oceanview: $1,427 USD / ₹1,32,677 INR; "
                "Verandah: $1,661 USD / ₹1,54,435 INR; "
                "Concierge"
            ),
        },
        {
            "product_id": "4_pacific_san_diego",
            "cruise_title": "4-Night Pacific Coast Cruise from San Diego",
            "cruise_duration": "4-Night",
            "destination_itinerary": "Pacific Coast",
            "departure_port": "San Diego",
            "sailing_locations": "Vancouver, Canada",
            "starting_price": "₹95,000",
            "currency": "INR",
            "starting_price_usd": "$1,100 USD",
            "guest_info": "2 Guests",
            "special_offers": "",
            "booking_dates_count": 3,
            "cruise_details_url": "https://disneycruise.disney.go.com/en-in/cruises-destinations/list/DD9999/4-Night-Pacific-Coast/",
            "ships": "Disney Wonder",
            "sailing_dates": (
                "1 - 5 May 2027 (Saturday - Wednesday) [Disney Wonder] | "
                "5 - 9 May 2027 (Wednesday - Sunday) [Disney Wonder] | "
                "9 - 13 May 2027 (Sunday - Thursday) [Disney Wonder]"
            ),
            "stateroom_prices": (
                "1 - 5 May 2027: Inside: $1,100 USD | "
                "5 - 9 May 2027: Inside: $1,150 USD | "
                "9 - 13 May 2027: Inside: $1,200 USD"
            ),
        },
    ]


def _sample_ingredients_raw_rows():
    return [
        {
            "company_url": "https://www.ingredientsnetwork.com/alpha-comp1.html",
            "company_name": "Alpha Ingredients",
            "company_description": "Herbs & Spices supplier",
            "sales_markets": "Europe",
            "primary_business_activity": "Manufacturer",
            "categories": "Ingredients > Botanicals & Plant Extracts > Herbs, Spices | Delivery Formats > Physical Formats > Granules",
            "events": "Fi Europe 2026",
            "address": "10 Main St, Paris, France",
            "email": "info@alpha.example",
            "telephone": "+33 1 23 45 67 89",
            "website": "https://alpha.example",
            "extraction_status": "ok",
        },
        {
            "company_url": "https://www.ingredientsnetwork.com/beta-comp2.html",
            "company_name": "Beta Health",
            "company_description": "Cognitive health supplier",
            "sales_markets": "North America",
            "primary_business_activity": "Distributor",
            "categories": "Health & Wellness > Cognitive & Mental Health",
            "events": "Vitafoods Europe 2026",
            "address": "20 Oak Ave, Zurich, Switzerland",
            "email": "hello@beta.example",
            "telephone": "",
            "website": "https://beta.example",
            "extraction_status": "ok",
        },
    ]


def _sample_ingredients_metadata():
    return {
        "source_url": "https://www.ingredientsnetwork.com/live/search/search46json.jsp?site=47",
        "homepage_summary_text": "Over 62,000 products from more than 5,000 suppliers",
        "facet_groups": [
            {
                "title": "Ingredients",
                "values": [{"label": "Botanicals", "filter_value": "10", "count": 2}],
            },
            {
                "title": "Finished Products",
                "values": [{"label": "Supplements", "filter_value": "20", "count": 1}],
            },
        ],
        "records": [
            {"id": "p1", "type": "product", "filters": ["10"]},
            {"id": "p2", "type": "product", "filters": ["10", "20"]},
            {"id": "c1", "type": "company", "filters": ["10"]},
        ],
    }


class TestMainCLI(unittest.TestCase):
    """Verify CLI orchestration, exit status handling, and companion exports."""

    def test_build_parser_supports_expected_flags(self):
        parser = main.build_parser()
        args = parser.parse_args(
            ["--target", "all", "--skip-scrape", "--headless", "--timeout", "15000", "--max-pages", "5", "--limit", "10"]
        )
        self.assertEqual(args.target, "all")
        self.assertTrue(args.process_only)
        self.assertTrue(args.headless)
        self.assertEqual(args.timeout, 15000)
        self.assertEqual(args.max_pages, 5)
        self.assertEqual(args.limit, 10)

    def test_process_only_all_succeeds_and_exports_reference_csv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            disney_raw = tmp / "disney_raw.csv"
            disney_results = tmp / "disney_results.csv"
            disney_ref = tmp / "disney_reference_results.csv"
            disney_report = tmp / "disney_analysis_report.txt"

            ing_raw = tmp / "ingredients_raw.csv"
            ing_meta = tmp / "ingredients_search_metadata.json"
            ing_results = tmp / "ingredients_results.csv"
            ing_quality = tmp / "ingredients_quality_report.txt"
            ing_report = tmp / "ingredients_analysis_report.txt"
            ing_csv = tmp / "ingredients_analysis_results.csv"

            save_csv(_sample_disney_raw_rows(), disney_raw)
            save_csv(_sample_ingredients_raw_rows(), ing_raw)
            ing_meta.write_text(json.dumps(_sample_ingredients_metadata()), encoding="utf-8")

            stdout_buf = io.StringIO()
            with patch.multiple(
                main,
                DISNEY_RAW_PATH=disney_raw,
                DISNEY_RESULTS_PATH=disney_results,
                DISNEY_REFERENCE_RESULTS_PATH=disney_ref,
                DISNEY_REPORT_PATH=disney_report,
                INGREDIENTS_RAW_PATH=ing_raw,
                INGREDIENTS_METADATA_PATH=ing_meta,
                INGREDIENTS_RESULTS_PATH=ing_results,
                INGREDIENTS_QUALITY_REPORT_PATH=ing_quality,
                INGREDIENTS_REPORT_PATH=ing_report,
                INGREDIENTS_ANALYSIS_CSV_PATH=ing_csv,
            ), redirect_stdout(stdout_buf):
                exit_code = main.main(["--target", "all", "--process-only"])

            self.assertEqual(exit_code, 0)
            output = stdout_buf.getvalue()
            self.assertIn("Disney Cruise Line - Analytical Questions Report", output)
            self.assertIn("Ingredients Network - Analytical Questions Report", output)
            self.assertIn("Overall Status: PASSED", output)

            self.assertTrue(disney_results.exists())
            self.assertTrue(disney_ref.exists())
            self.assertTrue(disney_report.exists())
            self.assertTrue(ing_results.exists())
            self.assertTrue(ing_quality.exists())
            self.assertTrue(ing_report.exists())
            self.assertTrue(ing_csv.exists())

            ref_df = pd.read_csv(disney_ref, keep_default_na=False)
            self.assertEqual(len(ref_df), 5)
            self.assertEqual(
                list(ref_df.columns),
                [
                    "Product ID",
                    "Title",
                    "Ship",
                    "Departing From",
                    "Duration",
                    "Destination",
                    "Itinerary",
                    "Date Range",
                    "Weekday Range",
                    "Interior Price",
                    "Oceanview Price",
                    "Balcony Price",
                    "Suite Price",
                    "Booking URL",
                    "Bonuses",
                ],
            )
            self.assertEqual(ref_df.iloc[0]["Ship"], "Disney Dream")
            self.assertEqual(ref_df.iloc[0]["Date Range"], "8 - 11 January 2027")
            self.assertEqual(ref_df.iloc[0]["Weekday Range"], "Friday - Monday")
            self.assertEqual(ref_df.iloc[1]["Suite Price"], "")
            self.assertEqual(ref_df.iloc[2]["Bonuses"], "")

    def test_missing_ingredients_metadata_returns_exit_code_1_even_in_target_all(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            disney_raw = tmp / "disney_raw.csv"
            disney_results = tmp / "disney_results.csv"
            disney_ref = tmp / "disney_reference_results.csv"
            disney_report = tmp / "disney_analysis_report.txt"
            ing_raw = tmp / "ingredients_raw.csv"
            missing_meta = tmp / "missing_metadata.json"

            save_csv(_sample_disney_raw_rows(), disney_raw)
            save_csv(_sample_ingredients_raw_rows(), ing_raw)

            stdout_buf = io.StringIO()
            with patch.multiple(
                main,
                DISNEY_RAW_PATH=disney_raw,
                DISNEY_RESULTS_PATH=disney_results,
                DISNEY_REFERENCE_RESULTS_PATH=disney_ref,
                DISNEY_REPORT_PATH=disney_report,
                INGREDIENTS_RAW_PATH=ing_raw,
                INGREDIENTS_METADATA_PATH=missing_meta,
            ), redirect_stdout(stdout_buf):
                exit_code = main.main(["--target", "all", "--process-only"])

            self.assertEqual(exit_code, 1)
            output = stdout_buf.getvalue()
            self.assertIn("disney: PASSED", output)
            self.assertIn("ingredients: FAILED", output)
            self.assertIn("Overall Status: FAILED", output)

    def test_missing_disney_raw_returns_exit_code_1(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            with patch.multiple(
                main,
                DISNEY_RAW_PATH=tmp / "missing_disney.csv",
            ), redirect_stdout(io.StringIO()):
                exit_code = main.main(["--target", "disney", "--process-only"])

            self.assertEqual(exit_code, 1)

    def test_scrape_mode_orchestrates_both_scrapers_without_network(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            disney_raw = tmp / "disney_raw.csv"
            disney_results = tmp / "disney_results.csv"
            disney_ref = tmp / "disney_reference_results.csv"
            disney_report = tmp / "disney_analysis_report.txt"

            ing_raw = tmp / "ingredients_raw.csv"
            ing_meta = tmp / "ingredients_search_metadata.json"
            ing_results = tmp / "ingredients_results.csv"
            ing_quality = tmp / "ingredients_quality_report.txt"
            ing_report = tmp / "ingredients_analysis_report.txt"
            ing_csv = tmp / "ingredients_analysis_results.csv"

            def _fake_disney_scrape(limit=None):
                rows = _sample_disney_raw_rows()
                save_csv(rows, disney_raw)
                return rows

            def _fake_fetch_metadata():
                meta = _sample_ingredients_metadata()
                ing_meta.write_text(json.dumps(meta), encoding="utf-8")
                return meta

            def _fake_ing_details(limit=None):
                rows = _sample_ingredients_raw_rows()
                save_csv(rows, ing_raw)
                return rows

            disney_mock = MagicMock()
            disney_mock.scrape.side_effect = _fake_disney_scrape
            ing_mock = MagicMock()
            ing_mock.scrape.return_value = [{"company_url": "u1"}, {"company_url": "u2"}]
            ing_mock.fetch_search_metadata.side_effect = _fake_fetch_metadata
            ing_mock.scrape_details.side_effect = _fake_ing_details

            with patch.multiple(
                main,
                DISNEY_RAW_PATH=disney_raw,
                DISNEY_RESULTS_PATH=disney_results,
                DISNEY_REFERENCE_RESULTS_PATH=disney_ref,
                DISNEY_REPORT_PATH=disney_report,
                INGREDIENTS_RAW_PATH=ing_raw,
                INGREDIENTS_METADATA_PATH=ing_meta,
                INGREDIENTS_RESULTS_PATH=ing_results,
                INGREDIENTS_QUALITY_REPORT_PATH=ing_quality,
                INGREDIENTS_REPORT_PATH=ing_report,
                INGREDIENTS_ANALYSIS_CSV_PATH=ing_csv,
            ), patch("main.DisneyScraper", return_value=disney_mock), patch(
                "main.IngredientsScraper", return_value=ing_mock
            ), redirect_stdout(io.StringIO()):
                exit_code = main.main(["--target", "all", "--headless", "--limit", "5"])

            self.assertEqual(exit_code, 0)
            disney_mock.scrape.assert_called_once_with(limit=5)
            ing_mock.scrape.assert_called_once_with()
            ing_mock.fetch_search_metadata.assert_called_once_with()
            ing_mock.scrape_details.assert_called_once_with(limit=5)

    def test_export_disney_reference_csv_on_empty_sailing_dates_uses_row_fallback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            src = tmp / "disney_results.csv"
            dst = tmp / "disney_ref.csv"
            save_csv(
                [
                    {
                        "product_id": "minimal",
                        "cruise_title": "Minimal Cruise",
                        "cruise_duration": "2-Night",
                        "destination_itinerary": "Weekend",
                        "departure_port": "Miami",
                        "sailing_locations": "",
                        "starting_price_usd": "$500 USD",
                        "special_offers": "",
                        "cruise_details_url": "https://example.com/cruise",
                        "ships": "Disney Wish",
                        "sailing_dates": "",
                        "stateroom_prices": "",
                    }
                ],
                src,
            )
            DataAnalyzer().export_disney_reference_csv(results_path=src, output_path=dst)
            out = load_csv(dst)
            self.assertEqual(len(out), 1)
            self.assertEqual(out.iloc[0]["Ship"], "Disney Wish")
            self.assertEqual(out.iloc[0]["Departing From"], "Miami")


if __name__ == "__main__":
    unittest.main()
