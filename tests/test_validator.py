"""Unit tests for processors.validator.DataValidator."""

import unittest

import pandas as pd

from processors.validator import DISNEY_REQUIRED_COLUMNS, DataValidator


class TestDataValidator(unittest.TestCase):
    def test_validate_passes_on_valid_dataframe(self) -> None:
        df = pd.DataFrame(
            [
                {"id": 1, "name": "Item A"},
                {"id": 2, "name": "Item B"},
            ]
        )
        validator = DataValidator(required_columns=["id", "name"])

        result = validator.validate(df, non_null_columns=["id", "name"], unique_columns=["id"])

        self.assertTrue(result.is_valid)
        self.assertEqual(result.row_count, 2)
        self.assertEqual(result.errors, [])

    def test_validate_detects_missing_columns_nulls_and_duplicates(self) -> None:
        df = pd.DataFrame(
            [
                {"id": 1, "name": None},
                {"id": 1, "name": "Item B"},
            ]
        )
        validator = DataValidator(required_columns=["id", "name", "url"])

        result = validator.validate(df, non_null_columns=["name"], unique_columns=["id"])

        self.assertFalse(result.is_valid)
        self.assertEqual(result.missing_columns, ["url"])
        self.assertEqual(result.null_counts["name"], 1)
        self.assertEqual(result.duplicate_count, 1)
        self.assertGreaterEqual(len(result.errors), 3)

    def test_validate_disney_data_passes_and_detects_mismatches(self) -> None:
        valid_row = {
            "product_id": "3_singapore",
            "cruise_title": "3-Night Cruise from Singapore",
            "cruise_duration": "3-Night",
            "destination_itinerary": "3-Night Cruise from Singapore",
            "departure_port": "Singapore",
            "sailing_locations": pd.NA,
            "starting_price": "₹1,00,000",
            "currency": "INR",
            "starting_price_usd": "$1,100 USD",
            "starting_price_inr_numeric": 100000.0,
            "starting_price_usd_numeric": 1100.0,
            "guest_info": "2 Guests",
            "special_offers": pd.NA,
            "booking_dates_count": 2,
            "cruise_details_url": "https://disneycruise.disney.go.com/en-in/cruises-destinations/list/SG1/",
            "ships": "Disney Adventure",
            "sailing_dates": "1 - 4 Jan 2027 | 8 - 11 Jan 2027",
            "stateroom_prices": "1 - 4 Jan 2027: Inside: $1,100 USD | 8 - 11 Jan 2027: Inside: $1,200 USD",
        }
        validator = DataValidator(required_columns=DISNEY_REQUIRED_COLUMNS)
        ok_report = validator.validate_disney_data(pd.DataFrame([valid_row]))

        self.assertTrue(ok_report.is_valid)
        self.assertEqual(ok_report.expected_sailing_dates, 2)
        self.assertEqual(ok_report.actual_captured_sailing_dates, 2)
        self.assertEqual(ok_report.booking_date_mismatches, [])

        bad_row = {
            **valid_row,
            "booking_dates_count": 5,
            "cruise_details_url": "not-a-url",
            "starting_price_inr_numeric": -50.0,
        }
        bad_report = validator.validate_disney_data(pd.DataFrame([bad_row]))

        self.assertFalse(bad_report.is_valid)
        self.assertEqual(len(bad_report.booking_date_mismatches), 1)
        self.assertEqual(len(bad_report.invalid_records), 1)
        self.assertIn("invalid starting_price_inr_numeric", bad_report.invalid_records[0]["reasons"])


if __name__ == "__main__":
    unittest.main()
