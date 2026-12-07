"""Unit tests for Phase 4 Ingredients Network data cleaning and validation."""

from pathlib import Path
import tempfile
import unittest

import pandas as pd

from processors.analyzer import DataAnalyzer
from processors.cleaner import (
    INGREDIENTS_PRESERVED_COLUMNS,
    DataCleaner,
    clean_delimited_items,
    clean_ingredients_address,
    clean_ingredients_email,
    clean_ingredients_telephone,
    clean_ingredients_text,
    clean_ingredients_website,
)
from processors.validator import (
    INGREDIENTS_REQUIRED_COLUMNS,
    DataValidator,
    detect_replacement_characters,
    is_valid_email_syntax,
    is_valid_website_syntax,
)
from utils.csv_handler import load_csv, save_csv


def _make_row(**overrides):
    base = {
        "company_url": "https://www.ingredientsnetwork.com/sample-comp100.html",
        "company_name": "Sample Bio Ltd",
        "company_description": "Full clinical ingredient manufacturer.",
        "sales_markets": "Asia; Western Europe",
        "primary_business_activity": "Contract Manufacturer",
        "categories": "Vitamins, Minerals; Specialised Finished Products: Dietary supplements, Functional food",
        "events": "Vitafoods Europe 2027 (18-20 May 2027 | Barcelona, Spain)",
        "address": "123 Science Road, 1000 Ljubljana, Slovenia",
        "email": "info@samplebio.com",
        "telephone": "+386 1 555 0100",
        "website": "https://www.samplebio.com",
        "extraction_status": "ok",
        "extraction_timestamp": "2026-12-05T15:00:00+00:00",
    }
    base.update(overrides)
    return base


class TestIngredientsCleaningAndValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.cleaner = DataCleaner()
        self.validator = DataValidator(required_columns=INGREDIENTS_REQUIRED_COLUMNS)

    def test_text_normalization_and_no_truncation(self) -> None:
        long_text = "<p>Line one &amp;   detail.</p>\n<br>  " + ("word " * 400) + "end!"
        cleaned = clean_ingredients_text(long_text)
        self.assertTrue(cleaned.startswith("Line one & detail."))
        self.assertTrue(cleaned.endswith("word end!"))
        self.assertNotIn("<p>", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertGreater(len(cleaned), 1900)

    def test_missing_values_normalized_without_dropping_rows(self) -> None:
        df = pd.DataFrame(
            [
                _make_row(
                    company_description="   ",
                    sales_markets="N/A",
                    telephone=None,
                    email="",
                    extraction_status="partial_missing:company_description,sales_markets,email,telephone",
                )
            ]
        )
        cleaned_df, meta = self.cleaner.clean_ingredients_data(df)
        self.assertEqual(meta["input_record_count"], 1)
        self.assertEqual(meta["output_record_count"], 1)
        self.assertTrue(pd.isna(cleaned_df.loc[0, "company_description"]))
        self.assertTrue(pd.isna(cleaned_df.loc[0, "sales_markets"]))
        self.assertTrue(pd.isna(cleaned_df.loc[0, "telephone"]))
        self.assertTrue(pd.isna(cleaned_df.loc[0, "email"]))

    def test_email_and_website_validation(self) -> None:
        self.assertEqual(clean_ingredients_email(" mailto:Info@Example.COM?subject=hi "), "info@example.com")
        self.assertTrue(is_valid_email_syntax("info@example.com"))
        self.assertFalse(is_valid_email_syntax("bad-email-no-domain"))

        self.assertEqual(
            clean_ingredients_website("  https://www.tiba-egy.com   //   www.tiba-trade.com "),
            "https://www.tiba-egy.com // www.tiba-trade.com",
        )
        self.assertTrue(is_valid_website_syntax("https://roelmihpc.com/"))
        self.assertFalse(is_valid_website_syntax("https://www.tiba-egy.com // www.tiba-trade.com"))
        self.assertFalse(is_valid_website_syntax("ftp://invalid-scheme.com"))

    def test_categories_events_telephone_and_address_preservation(self) -> None:
        cats = " Additives incl. Flavourings & Colours ; Specialised Finished Products: Biotic products, Dietary supplements ;  Additives incl. Flavourings & Colours "
        self.assertEqual(
            clean_delimited_items(cats),
            "Additives incl. Flavourings & Colours; Specialised Finished Products: Biotic products, Dietary supplements",
        )
        events = " Fi Europe 2026 (17-19 Nov 2026) ; Vitafoods Europe 2027 (18-20 May 2027) "
        self.assertEqual(
            clean_delimited_items(events),
            "Fi Europe 2026 (17-19 Nov 2026); Vitafoods Europe 2027 (18-20 May 2027)",
        )
        self.assertEqual(clean_ingredients_telephone(" + 32 2 255 62 21 "), "+ 32 2 255 62 21")
        self.assertEqual(
            clean_ingredients_address("19 bis rue de la lib\ufffdrain,, 35460, France"),
            "19 bis rue de la lib\ufffdrain, 35460, France",
        )

    def test_replacement_character_detection_preserves_text(self) -> None:
        df = pd.DataFrame([_make_row(address="19 bis rue de la lib\ufffdration, 35460, France")])
        cleaned_df, _ = self.cleaner.clean_ingredients_data(df)
        self.assertIn("\ufffd", cleaned_df.loc[0, "address"])

        hits = detect_replacement_characters(cleaned_df)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["field"], "address")
        self.assertEqual(hits[0]["company_name"], "Sample Bio Ltd")

    def test_duplicate_url_deduplication_and_detection(self) -> None:
        df = pd.DataFrame(
            [
                _make_row(
                    company_url="http://ingredientsnetwork.com/acme-comp10.html?ref=1",
                    email="",
                    telephone="",
                ),
                _make_row(
                    company_url="https://www.ingredientsnetwork.com/acme-comp10.html#top",
                    email="info@acme.com",
                    telephone="+1 555 0100",
                ),
            ]
        )
        cleaned_df, meta = self.cleaner.clean_ingredients_data(df)
        self.assertEqual(meta["duplicates_removed"], 1)
        self.assertEqual(len(cleaned_df), 1)
        # Kept fuller row
        self.assertEqual(cleaned_df.loc[0, "email"], "info@acme.com")

        # Direct validator check if duplicate slipped past cleaning
        raw_report = self.validator.validate_ingredients_data(df)
        self.assertFalse(raw_report.is_valid)
        self.assertEqual(raw_report.duplicate_url_count, 1)

    def test_complete_partial_and_invalid_classification(self) -> None:
        valid_mix = pd.DataFrame(
            [
                _make_row(company_url="https://www.ingredientsnetwork.com/complete-comp1.html"),
                _make_row(
                    company_url="https://www.ingredientsnetwork.com/partial-comp2.html",
                    telephone=pd.NA,
                    email=pd.NA,
                    extraction_status="partial_missing:email,telephone",
                ),
            ]
        )
        rep_ok = self.validator.validate_ingredients_data(valid_mix)
        self.assertTrue(rep_ok.is_valid)
        self.assertEqual(rep_ok.complete_record_count, 1)
        self.assertEqual(rep_ok.partial_record_count, 1)
        self.assertEqual(rep_ok.invalid_record_count, 0)

        bad_df = pd.DataFrame(
            [
                _make_row(company_url="https://www.ingredientsnetwork.com/not-company-prod9.html", company_name=""),
            ]
        )
        rep_bad = self.validator.validate_ingredients_data(bad_df)
        self.assertFalse(rep_bad.is_valid)
        self.assertEqual(rep_bad.invalid_record_count, 1)
        self.assertIn("invalid company_url", rep_bad.invalid_records[0]["reasons"])
        self.assertIn("empty company_name", rep_bad.invalid_records[0]["reasons"])

    def test_raw_to_processed_pipeline_consistency_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_path = tmp_path / "ingredients_raw.csv"
            out_path = tmp_path / "ingredients_results.csv"
            report_path = tmp_path / "ingredients_data_quality_report.txt"

            raw_rows = [
                _make_row(company_url="https://www.ingredientsnetwork.com/a-comp1.html"),
                _make_row(
                    company_url="https://www.ingredientsnetwork.com/b-comp2.html",
                    company_name="ARMOR",
                    address="19 bis rue de la lib\ufffdration, France",
                    telephone="",
                    website="https://www.a.com // www.b.com",
                    email="NOT-AN-EMAIL",
                    extraction_status="partial_missing:telephone",
                ),
            ]
            save_csv(raw_rows, raw_path)

            metrics = DataAnalyzer().run_ingredients_cleaning_pipeline(
                raw_path=raw_path,
                output_path=out_path,
                report_path=report_path,
            )

            self.assertTrue(metrics["is_valid"])
            self.assertEqual(metrics["input_record_count"], 2)
            self.assertEqual(metrics["output_record_count"], 2)
            self.assertEqual(metrics["complete_record_count"], 1)
            self.assertEqual(metrics["partial_record_count"], 1)
            self.assertEqual(len(metrics["email_validation_failures"]), 1)
            self.assertEqual(len(metrics["website_validation_failures"]), 1)
            self.assertEqual(len(metrics["replacement_char_occurrences"]), 1)

            reopened = load_csv(out_path)
            self.assertEqual(list(reopened.columns), INGREDIENTS_PRESERVED_COLUMNS)
            self.assertEqual(len(reopened), 2)
            self.assertTrue(report_path.exists())
            report_txt = report_path.read_text(encoding="utf-8")
            self.assertIn("Input record count      : 2", report_txt)
            self.assertIn("Replacement-Character", report_txt)


if __name__ == "__main__":
    unittest.main()
