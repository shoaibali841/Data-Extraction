"""Unit tests for Disney Cruise analytical question functions in processors.analyzer."""

from pathlib import Path
import tempfile
import unittest

import pandas as pd

from processors.analyzer import (
    DataAnalyzer,
    count_cruises_with_more_than_two_dates,
    count_holiday_cruises,
    count_miami_and_london_departures,
    count_pacific_destination_cruises,
    count_total_cruises,
)


def _sample_disney_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "product_id": "4_pacific_coast_san_diego_vancouver",
                "cruise_title": "4-Night Pacific Coast Cruise from San Diego",
                "destination_itinerary": "pacific coast",
                "departure_port": "San Diego",
                "sailing_locations": "Vancouver (British Columbia), Canada",
                "special_offers": pd.NA,
                "booking_dates_count": 3,
                "cruise_details_url": "https://example.com/1",
            },
            {
                "product_id": "3_bahamian_miami_merrytime",
                "cruise_title": "3-Night Bahamian Cruise from Miami",
                "destination_itinerary": "Bahamian",
                "departure_port": "miami",
                "sailing_locations": "Nassau, Bahamas",
                "special_offers": "Very Merrytime",
                "booking_dates_count": 2,
                "cruise_details_url": "https://example.com/2",
            },
            {
                "product_id": "7_europe_london_halloween",
                "cruise_title": "7-Night Europe Cruise from London",
                "destination_itinerary": "Northern Europe",
                "departure_port": "London, England",
                "sailing_locations": "Oslo, Norway",
                "special_offers": pd.NA,
                "booking_dates_count": 5,
                "cruise_details_url": "https://example.com/3",
            },
            {
                "product_id": "5_western_caribbean_galveston_marvel",
                "cruise_title": "5-Night Western Caribbean Cruise from Galveston",
                "destination_itinerary": "Western Caribbean",
                "departure_port": "Galveston",
                "sailing_locations": "Cozumel, Mexico",
                "special_offers": pd.NA,
                "booking_dates_count": 1,
                "cruise_details_url": "https://example.com/4",
            },
            {
                "product_id": "4_baja_san_diego",
                "cruise_title": "4-Night Baja Cruise from San Diego",
                "destination_itinerary": "Baja",
                "departure_port": "San Diego",
                "sailing_locations": "South Pacific Island Resort",
                "special_offers": pd.NA,
                "booking_dates_count": 4,
                "cruise_details_url": "https://example.com/5",
            },
        ]
    )


class TestDisneyAnalyzer(unittest.TestCase):
    def setUp(self) -> None:
        self.df = _sample_disney_df()
        self.analyzer = DataAnalyzer()

    def test_count_pacific_destination_cruises(self) -> None:
        result = count_pacific_destination_cruises(self.df)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["total_booking_dates"], 7)

    def test_count_total_cruises(self) -> None:
        result = count_total_cruises(self.df)
        self.assertEqual(result["total_unique_cruises"], 5)
        self.assertEqual(result["total_booking_dates"], 15)

    def test_count_holiday_cruises_excludes_non_holiday_themes(self) -> None:
        result = count_holiday_cruises(self.df)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["total_booking_dates"], 7)
        self.assertEqual(result["theme_breakdown"]["Very Merrytime"], 1)
        self.assertEqual(result["theme_breakdown"]["Halloween on the High Seas"], 1)

    def test_count_cruises_with_more_than_two_dates(self) -> None:
        result = count_cruises_with_more_than_two_dates(self.df)
        # Rows with booking_dates_count > 2: 3, 5, 4 (excludes 2 and 1)
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["total_booking_dates"], 12)

    def test_count_miami_and_london_departures(self) -> None:
        result = count_miami_and_london_departures(self.df)
        self.assertEqual(result["miami_count"], 1)
        self.assertEqual(result["london_count"], 1)
        self.assertEqual(result["combined_count"], 2)

    def test_generate_disney_analysis_report_writes_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            csv_path = tmp_path / "disney_results.csv"
            report_path = tmp_path / "reports" / "disney_analysis_report.txt"
            self.df.to_csv(csv_path, index=False)

            out_path = self.analyzer.generate_disney_analysis_report(
                results_path=csv_path, report_path=report_path
            )
            self.assertTrue(out_path.exists())
            content = out_path.read_text(encoding="utf-8")
            self.assertIn("Total Unique Cruise Itinerary Records: 5", content)
            self.assertIn("Total Booking / Sailing Dates Across All Cruises: 15", content)
            self.assertIn("Miami: 1, London: 1", content)


if __name__ == "__main__":
    unittest.main()
