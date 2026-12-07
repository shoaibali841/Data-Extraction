"""Unit tests for processors.cleaner.DataCleaner."""

import unittest

import pandas as pd

from processors.cleaner import DataCleaner, parse_numeric_price


class TestDataCleaner(unittest.TestCase):
    def setUp(self) -> None:
        self.cleaner = DataCleaner()

    def test_clean_normalizes_whitespace_columns_and_duplicates(self) -> None:
        raw = pd.DataFrame(
            [
                {"Company Name": "  Acme   Corp ", "Country": " USA "},
                {"Company Name": "Acme Corp", "Country": "USA"},
                {"Company Name": "", "Country": None},
            ]
        )

        cleaned = self.cleaner.clean(raw)

        self.assertEqual(list(cleaned.columns), ["company_name", "country"])
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned.loc[0, "company_name"], "Acme Corp")
        self.assertEqual(cleaned.loc[0, "country"], "USA")

    def test_clean_empty_dataframe(self) -> None:
        empty = pd.DataFrame(columns=["Name"])
        cleaned = self.cleaner.clean(empty)
        self.assertTrue(cleaned.empty)

    def test_clean_disney_data_preserves_optional_nulls_and_distinct_itineraries(self) -> None:
        raw = pd.DataFrame(
            [
                {
                    "product_id": "3_singapore",
                    "cruise_title": " 3-Night   Cruise from Singapore ",
                    "sailing_locations": "",
                    "special_offers": None,
                    "booking_dates_count": "2",
                    "cruise_details_url": "https://disneycruise.disney.go.com/en-in/cruises-destinations/list/SG1/",
                },
                {
                    "product_id": "3_bahamian_fort_lauderdale",
                    "cruise_title": "3-Night Bahamian Cruise from Fort Lauderdale",
                    "sailing_locations": "Nassau, Bahamas",
                    "special_offers": "Guaranteed with Restrictions",
                    "booking_dates_count": "1",
                    "cruise_details_url": "https://disneycruise.disney.go.com/en-in/cruises-destinations/list/DD1/",
                },
                {
                    "product_id": "3_bahamian_fort_lauderdale",
                    "cruise_title": "3-Night Bahamian Cruise from Fort Lauderdale",
                    "sailing_locations": "Disney Castaway Cay",
                    "special_offers": "",
                    "booking_dates_count": "1",
                    "cruise_details_url": "https://disneycruise.disney.go.com/en-in/cruises-destinations/list/DD2/",
                },
                {
                    "product_id": "3_bahamian_fort_lauderdale",
                    "cruise_title": "3-Night Bahamian Cruise from Fort Lauderdale",
                    "sailing_locations": "Disney Castaway Cay",
                    "special_offers": "",
                    "booking_dates_count": "1",
                    "cruise_details_url": "https://disneycruise.disney.go.com/en-in/cruises-destinations/list/DD2/",
                },
            ]
        )

        cleaned = self.cleaner.clean_disney_data(raw)

        self.assertEqual(len(cleaned), 3)
        self.assertEqual(cleaned.loc[0, "cruise_title"], "3-Night Cruise from Singapore")
        self.assertTrue(pd.isna(cleaned.loc[0, "sailing_locations"]))
        self.assertTrue(pd.isna(cleaned.loc[0, "special_offers"]))
        self.assertEqual(int(cleaned.loc[0, "booking_dates_count"]), 2)

    def test_parse_numeric_price_variants_and_malformed(self) -> None:
        self.assertEqual(parse_numeric_price("1361"), 1361.0)
        self.assertEqual(parse_numeric_price("₹1,26,540"), 126540.0)
        self.assertEqual(parse_numeric_price("$1,361 USD"), 1361.0)
        self.assertEqual(parse_numeric_price("USD $1,361.50"), 1361.5)
        self.assertIsNone(parse_numeric_price(None))
        self.assertIsNone(parse_numeric_price(""))
        self.assertIsNone(parse_numeric_price("N/A"))
        self.assertIsNone(parse_numeric_price("Free"))
        self.assertIsNone(parse_numeric_price("12.34.56"))

    def test_clean_disney_data_preserves_raw_prices_and_adds_numeric_columns(self) -> None:
        raw = pd.DataFrame(
            [
                {
                    "product_id": "p1",
                    "starting_price": "₹1,26,540",
                    "starting_price_usd": "$1,361 USD",
                    "sailing_locations": "Nassau",
                    "cruise_details_url": "https://example.com/1",
                },
                {
                    "product_id": "p2",
                    "starting_price": "₹95000",
                    "starting_price_usd": "malformed",
                    "sailing_locations": "Progreso",
                    "cruise_details_url": "https://example.com/2",
                },
            ]
        )

        cleaned = self.cleaner.clean_disney_data(raw)

        self.assertEqual(cleaned.loc[0, "starting_price"], "₹1,26,540")
        self.assertEqual(cleaned.loc[0, "starting_price_usd"], "$1,361 USD")
        self.assertEqual(cleaned.loc[0, "starting_price_inr_numeric"], 126540.0)
        self.assertEqual(cleaned.loc[0, "starting_price_usd_numeric"], 1361.0)
        self.assertEqual(cleaned.loc[1, "starting_price_inr_numeric"], 95000.0)
        self.assertTrue(pd.isna(cleaned.loc[1, "starting_price_usd_numeric"]))


if __name__ == "__main__":
    unittest.main()
