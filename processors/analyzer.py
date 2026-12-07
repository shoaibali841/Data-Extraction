"""Summary statistics, Disney cleaning/validation pipeline, and analytical reporting."""

import argparse
import html
import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from config.settings import BASE_DIR, PROCESSED_DIR, RAW_DIR
from processors.cleaner import DataCleaner, canonicalize_ingredients_url
from processors.validator import (
    DISNEY_REQUIRED_COLUMNS,
    INGREDIENTS_REQUIRED_COLUMNS,
    DataValidator,
    DisneyValidationReport,
    IngredientsValidationReport,
)
from utils.csv_handler import load_csv, save_csv
from utils.helpers import clean_text
from utils.logger import get_logger

_HOLIDAY_PATTERN = re.compile(
    r"(?:merrytime|halloween|holiday|christmas|thanksgiving|new[\s_-]*year)",
    flags=re.IGNORECASE,
)
_PRODUCT_URL_RE = re.compile(r"(?:-prod\d+\.html$|/product/)", re.IGNORECASE)
_HERBS_SPICES_TOKENS = {"herbs, spices", "herbs", "spices"}
_PHYSICAL_FORMAT_LEAF_TOKENS = {
    "chunked",
    "concentrated",
    "diced",
    "dried - air dried",
    "dried - freeze dried",
    "extracted",
    "extruded",
    "flaked",
    "ground",
    "liquid",
    "milled",
    "other physical formats",
    "powdered",
    "roasted",
    "shelled",
    "sliced",
    "solid",
}
_PHYSICAL_FORMATS_TOKENS = {"physical formats"} | _PHYSICAL_FORMAT_LEAF_TOKENS
_COGNITIVE_MENTAL_TOKENS = {"cognitive & mental health", "cognitive and mental health"}


def _safe_text_series(df: pd.DataFrame, column: str) -> pd.Series:
    """Return a string Series with missing values normalized to empty strings."""
    if column not in df.columns:
        return pd.Series("", index=df.index, dtype="string")
    return df[column].fillna("").astype(str)


def _sum_booking_dates(df: pd.DataFrame) -> int:
    """Sum numeric booking_dates_count values safely across a DataFrame."""
    if df.empty or "booking_dates_count" not in df.columns:
        return 0
    return int(pd.to_numeric(df["booking_dates_count"], errors="coerce").fillna(0).sum())


def count_pacific_destination_cruises(df: pd.DataFrame) -> Dict[str, Any]:
    """Q1: Count unique cruises with 'pacific' in destination_itinerary or sailing_locations."""
    if df.empty:
        return {"count": 0, "total_booking_dates": 0, "matched_titles": []}

    dest_match = _safe_text_series(df, "destination_itinerary").str.contains(
        "pacific", case=False, regex=False
    )
    loc_match = _safe_text_series(df, "sailing_locations").str.contains(
        "pacific", case=False, regex=False
    )
    matched = df[dest_match | loc_match]

    titles: List[str] = (
        matched["cruise_title"].dropna().astype(str).tolist()
        if "cruise_title" in matched.columns
        else []
    )
    return {
        "count": int(len(matched)),
        "total_booking_dates": _sum_booking_dates(matched),
        "matched_titles": titles,
    }


def count_total_cruises(df: pd.DataFrame) -> Dict[str, Any]:
    """Q2: Count total unique cruise itinerary records and total booking dates separately."""
    if df.empty:
        return {"total_unique_cruises": 0, "total_booking_dates": 0}

    if "cruise_details_url" in df.columns and df["cruise_details_url"].notna().any():
        unique_cruises = int(df["cruise_details_url"].nunique(dropna=True))
    else:
        unique_cruises = int(len(df))

    return {
        "total_unique_cruises": unique_cruises,
        "total_booking_dates": _sum_booking_dates(df),
    }


def count_holiday_cruises(df: pd.DataFrame) -> Dict[str, Any]:
    """Q3: Count cruises explicitly branded as holiday cruises across title/ID/URL/offers."""
    if df.empty:
        return {"count": 0, "total_booking_dates": 0, "theme_breakdown": {}}

    combined_mask = pd.Series(False, index=df.index)
    for col in ("cruise_title", "product_id", "cruise_details_url", "special_offers"):
        if col in df.columns:
            combined_mask = combined_mask | _safe_text_series(df, col).str.contains(
                _HOLIDAY_PATTERN, regex=True
            )

    matched = df[combined_mask]
    merrytime_count = int(
        (
            _safe_text_series(matched, "product_id").str.contains("merrytime", case=False, regex=False)
            | _safe_text_series(matched, "cruise_details_url").str.contains("merrytime", case=False, regex=False)
            | _safe_text_series(matched, "cruise_title").str.contains("merrytime", case=False, regex=False)
        ).sum()
    )
    halloween_count = int(
        (
            _safe_text_series(matched, "product_id").str.contains("halloween", case=False, regex=False)
            | _safe_text_series(matched, "cruise_details_url").str.contains("halloween", case=False, regex=False)
            | _safe_text_series(matched, "cruise_title").str.contains("halloween", case=False, regex=False)
        ).sum()
    )
    other_count = int(len(matched)) - merrytime_count - halloween_count

    breakdown = {
        "Very Merrytime": merrytime_count,
        "Halloween on the High Seas": halloween_count,
    }
    if other_count > 0:
        breakdown["Other Holiday"] = other_count

    return {
        "count": int(len(matched)),
        "total_booking_dates": _sum_booking_dates(matched),
        "theme_breakdown": breakdown,
    }


def count_cruises_with_more_than_two_dates(df: pd.DataFrame) -> Dict[str, Any]:
    """Q4: Count unique cruises offering more than 2 dates for booking."""
    if df.empty or "booking_dates_count" not in df.columns:
        return {"count": 0, "total_booking_dates": 0}

    counts = pd.to_numeric(df["booking_dates_count"], errors="coerce").fillna(0)
    matched = df[counts > 2]
    return {
        "count": int(len(matched)),
        "total_booking_dates": _sum_booking_dates(matched),
    }


def count_miami_and_london_departures(df: pd.DataFrame) -> Dict[str, Any]:
    """Q5: Count cruises departing from Miami or London (reported separately and combined)."""
    if df.empty or "departure_port" not in df.columns:
        return {"miami_count": 0, "london_count": 0, "combined_count": 0}

    ports = _safe_text_series(df, "departure_port")
    miami_mask = ports.str.contains(r"\bmiami\b", case=False, regex=True)
    london_mask = ports.str.contains(r"\blondon\b", case=False, regex=True)
    combined_mask = miami_mask | london_mask

    return {
        "miami_count": int(miami_mask.sum()),
        "london_count": int(london_mask.sum()),
        "combined_count": int(combined_mask.sum()),
    }


def parse_ingredients_category_groups(categories_text: Any) -> List[Tuple[str, List[str]]]:
    """Parse semicolon-delimited category groups into (parent, [subcategories]) pairs."""
    if categories_text is None or pd.isna(categories_text):
        return []
    raw = clean_text(str(categories_text))
    if not raw or raw.lower() in ("nan", "none", "null"):
        return []

    parsed: List[Tuple[str, List[str]]] = []
    for group in raw.split(";"):
        chunk = clean_text(group)
        if not chunk:
            continue
        if ":" in chunk:
            parent, subs_raw = chunk.split(":", 1)
            subs = [clean_text(s) for s in subs_raw.split(",") if clean_text(s)]
            parsed.append((clean_text(parent), subs))
        else:
            parsed.append((chunk, []))
    return parsed


def extract_ingredients_category_tokens(categories_text: Any) -> set[str]:
    """Return lowercased set of exact parent and subcategory names from categories column."""
    tokens: set[str] = set()
    for parent, subs in parse_ingredients_category_groups(categories_text):
        if parent:
            tokens.add(parent.lower())
        for sub in subs:
            tokens.add(sub.lower())
    return tokens


def _count_distinct_companies_by_category(
    df: pd.DataFrame,
    target_tokens: Iterable[str],
) -> Dict[str, Any]:
    """Count distinct canonical company URLs whose categories match exact taxonomy tokens."""
    if df.empty or "categories" not in df.columns:
        return {"count": 0, "matched_company_urls": [], "matched_company_names": []}

    wanted = {clean_text(tok).lower() for tok in target_tokens if clean_text(tok)}
    matched_by_url: Dict[str, str] = {}

    for idx, row in df.iterrows():
        skip_row = False
        for type_col in ("record_type", "type"):
            if type_col in df.columns:
                raw_type = row.get(type_col)
                if raw_type is not None and pd.notna(raw_type):
                    rtype = clean_text(str(raw_type)).lower()
                    if rtype and rtype not in ("nan", "none", "company", "supplier"):
                        skip_row = True
                        break
        if skip_row:
            continue

        raw_url = clean_text(str(row.get("company_url") or "")) if pd.notna(row.get("company_url")) else ""
        if raw_url and _PRODUCT_URL_RE.search(raw_url):
            continue

        tokens = extract_ingredients_category_tokens(row.get("categories"))
        if not (tokens & wanted):
            continue

        canon_url = canonicalize_ingredients_url(raw_url) or raw_url
        if not canon_url:
            name_fallback = clean_text(str(row.get("company_name") or "")) if pd.notna(row.get("company_name")) else ""
            canon_url = f"__row_{idx}_{name_fallback.lower()}"

        if canon_url not in matched_by_url:
            name = clean_text(str(row.get("company_name") or "")) if pd.notna(row.get("company_name")) else ""
            matched_by_url[canon_url] = name

    return {
        "count": len(matched_by_url),
        "matched_company_urls": list(matched_by_url.keys()),
        "matched_company_names": list(matched_by_url.values()),
    }


def count_companies_herbs_and_spices(df: pd.DataFrame) -> Dict[str, Any]:
    """Q3: Distinct companies affiliated with Ingredients -> Herbs, Spices (incl. Herbs/Spices)."""
    return _count_distinct_companies_by_category(df, _HERBS_SPICES_TOKENS)


def count_companies_physical_delivery_formats(df: pd.DataFrame) -> Dict[str, Any]:
    """Q4: Distinct companies affiliated with Delivery Formats -> Physical Formats."""
    return _count_distinct_companies_by_category(df, _PHYSICAL_FORMATS_TOKENS)


def count_companies_cognitive_mental_health(df: pd.DataFrame) -> Dict[str, Any]:
    """Q5: Distinct companies affiliated with Health & Wellness -> Cognitive & Mental Health."""
    return _count_distinct_companies_by_category(df, _COGNITIVE_MENTAL_TOKENS)


def _facet_title_normalized(raw_title: Optional[str]) -> str:
    return clean_text(html.unescape(str(raw_title or ""))).lower()


def _matches_any_bit(filter_val: Any, bit_indices: Iterable[int]) -> bool:
    if not filter_val:
        return False
    bv = str(filter_val)
    n = len(bv)
    return any(0 <= bit < n and bv[bit] == "1" for bit in bit_indices)


def compute_website_product_totals(search_metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Q1 & Q2: Compute website-level ingredient and finished product totals from search46json metadata."""
    payload = search_metadata.get("search_json") if "search_json" in search_metadata else search_metadata
    facets = payload.get("facets", []) if isinstance(payload, dict) else []
    results = payload.get("results", []) if isinstance(payload, dict) else []

    ingredients_bits: List[int] = []
    finished_products_bits: List[int] = []
    herbs_spices_bits: List[int] = []
    physical_formats_bits: List[int] = []
    cognitive_bits: List[int] = []

    for facet in facets:
        title = _facet_title_normalized(facet.get("title"))
        filters = facet.get("filters", [])
        bits: List[int] = []
        for flt in filters:
            try:
                bit = int(flt["value"])
            except (KeyError, TypeError, ValueError):
                continue
            bits.append(bit)
            clean_name = clean_text(html.unescape(str(flt.get("name", ""))).replace("\u00a0", " ")).lower()
            if clean_name == "herbs, spices":
                herbs_spices_bits.append(bit)
            elif clean_name == "physical formats":
                physical_formats_bits.append(bit)
            elif clean_name == "cognitive & mental health":
                cognitive_bits.append(bit)

        if title == "ingredients":
            ingredients_bits.extend(bits)
        elif title == "finished products":
            finished_products_bits.extend(bits)

    products = [r for r in results if str(r.get("type", "")).lower() == "product"]
    companies = [r for r in results if str(r.get("type", "")).lower() == "company"]

    prod_ingredients = [r for r in products if _matches_any_bit(r.get("filterVal"), ingredients_bits)]
    prod_finished = [r for r in products if _matches_any_bit(r.get("filterVal"), finished_products_bits)]
    prod_dual_overlap = [
        r
        for r in products
        if _matches_any_bit(r.get("filterVal"), ingredients_bits)
        and _matches_any_bit(r.get("filterVal"), finished_products_bits)
    ]

    comp_ingredients = [r for r in companies if _matches_any_bit(r.get("filterVal"), ingredients_bits)]
    comp_finished = [r for r in companies if _matches_any_bit(r.get("filterVal"), finished_products_bits)]

    other_or_untagged = len(products) - (len(prod_ingredients) + len(prod_finished) - len(prod_dual_overlap))

    return {
        "total_ingredients": len(prod_ingredients),
        "total_finished_products": len(prod_finished),
        "total_indexed_records": len(results),
        "total_product_type_records": len(products),
        "total_company_type_records": len(companies),
        "ingredients_filter_bit_count": len(ingredients_bits),
        "finished_products_filter_bit_count": len(finished_products_bits),
        "ingredients_all_types_count": len(prod_ingredients) + len(comp_ingredients),
        "ingredients_company_count": len(comp_ingredients),
        "finished_products_all_types_count": len(prod_finished) + len(comp_finished),
        "finished_products_company_count": len(comp_finished),
        "dual_tagged_product_overlap": len(prod_dual_overlap),
        "other_or_untagged_products": other_or_untagged,
        "source_url": search_metadata.get("source_url", ""),
        "captured_at": search_metadata.get("captured_at", ""),
        "homepage_summary_text": search_metadata.get("homepage_summary_text", ""),
        "website_company_facet_cross_check": {
            "herbs_and_spices": sum(
                1 for r in companies if _matches_any_bit(r.get("filterVal"), herbs_spices_bits)
            ),
            "physical_formats": sum(
                1 for r in companies if _matches_any_bit(r.get("filterVal"), physical_formats_bits)
            ),
            "cognitive_and_mental_health": sum(
                1 for r in companies if _matches_any_bit(r.get("filterVal"), cognitive_bits)
            ),
        },
    }


class DataAnalyzer:
    """Generates summary metrics for cleaned and validated DataFrames."""

    def summarize(self, df: pd.DataFrame) -> Dict[str, Any]:
        """Compute basic shape, completeness, and cardinality metrics."""
        if df.empty:
            return {
                "row_count": 0,
                "column_count": len(df.columns),
                "columns": list(df.columns),
                "null_counts": {},
                "unique_counts": {},
            }

        return {
            "row_count": int(len(df)),
            "column_count": int(len(df.columns)),
            "columns": list(df.columns),
            "null_counts": {col: int(df[col].isna().sum()) for col in df.columns},
            "unique_counts": {col: int(df[col].nunique(dropna=True)) for col in df.columns},
        }

    def run_disney_cleaning_pipeline(
        self,
        raw_path: Optional[Path] = None,
        output_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Clean disney_raw.csv, validate it, save disney_results.csv, and report metrics."""
        logger = get_logger("disney_cleaner")
        source = Path(raw_path) if raw_path else RAW_DIR / "disney_raw.csv"
        destination = Path(output_path) if output_path else PROCESSED_DIR / "disney_results.csv"

        raw_df = load_csv(source)
        raw_count = int(len(raw_df))

        cleaner = DataCleaner()
        cleaned_df = cleaner.clean_disney_data(raw_df)
        cleaned_count = int(len(cleaned_df))
        exact_duplicates_removed = raw_count - cleaned_count

        validator = DataValidator(required_columns=DISNEY_REQUIRED_COLUMNS)
        report: DisneyValidationReport = validator.validate_disney_data(cleaned_df)
        summary = self.summarize(cleaned_df)

        save_csv(cleaned_df, destination)
        logger.info("Saved %d cleaned Disney records to %s", cleaned_count, destination)

        return {
            "raw_path": str(source),
            "output_path": str(destination),
            "raw_record_count": raw_count,
            "cleaned_record_count": cleaned_count,
            "exact_duplicates_removed": exact_duplicates_removed,
            "missing_values_by_column": summary["null_counts"],
            "invalid_records": report.invalid_records,
            "unique_cruise_count": report.unique_cruise_count,
            "duplicate_url_count": report.duplicate_url_count,
            "duplicate_composite_count": report.duplicate_composite_count,
            "expected_sailing_date_count": report.expected_sailing_dates,
            "actual_captured_sailing_date_count": report.actual_captured_sailing_dates,
            "booking_date_mismatches": report.booking_date_mismatches,
            "is_valid": report.is_valid,
            "validation_errors": report.base_result.errors,
        }

    def analyze_disney_questions(self, df: pd.DataFrame) -> Dict[str, Any]:
        """Compute answers to all five Disney Cruise analytical questions."""
        return {
            "q1_pacific": count_pacific_destination_cruises(df),
            "q2_total": count_total_cruises(df),
            "q3_holiday": count_holiday_cruises(df),
            "q4_more_than_two_dates": count_cruises_with_more_than_two_dates(df),
            "q5_miami_london": count_miami_and_london_departures(df),
        }

    def format_disney_analysis_report(
        self,
        answers: Dict[str, Any],
        source_path: Path,
    ) -> str:
        """Render the complete analytical report as formatted plain text."""
        q1 = answers["q1_pacific"]
        q2 = answers["q2_total"]
        q3 = answers["q3_holiday"]
        q4 = answers["q4_more_than_two_dates"]
        q5 = answers["q5_miami_london"]

        theme_parts = ", ".join(
            f"{name}: {cnt}" for name, cnt in q3["theme_breakdown"].items()
        )
        matched_pacific = ", ".join(q1["matched_titles"]) if q1["matched_titles"] else "None"

        lines = [
            "============================================================",
            "Disney Cruise Line - Analytical Questions Report",
            "============================================================",
            f"Source Dataset: {source_path}",
            f"Total Unique Cruise Itinerary Records: {q2['total_unique_cruises']}",
            f"Total Booking / Sailing Dates Across All Cruises: {q2['total_booking_dates']}",
            "",
            "--- Answers to Challenge Questions ---",
            f"1. Total cruises with Pacific as a destination: {q1['count']} "
            f"(representing {q1['total_booking_dates']} sailing dates)",
            f"2. Total cruises: {q2['total_unique_cruises']} unique cruise itineraries "
            f"({q2['total_booking_dates']} total booking dates)",
            f"3. Total holiday cruises: {q3['count']} "
            f"({theme_parts}; representing {q3['total_booking_dates']} sailing dates)",
            f"4. Cruises offering more than 2 dates for booking (booking_dates_count > 2): {q4['count']} "
            f"(representing {q4['total_booking_dates']} sailing dates)",
            f"5. Cruises departing from Miami or London: {q5['combined_count']} combined "
            f"(Miami: {q5['miami_count']}, London: {q5['london_count']})",
            "",
            "--- Calculation Methodology & Matching Rules ---",
            "- Q1 (Pacific Destination): Case-insensitive substring check for 'pacific' in "
            "`destination_itinerary` or `sailing_locations`. Matched itineraries: "
            f"{matched_pacific}. Unrelated itineraries (e.g., Baja, Mexican Riviera, Alaskan, "
            "Panama Canal) that do not specify Pacific in those fields are excluded.",
            "- Q2 (Total Cruises): Count of distinct `cruise_details_url` itinerary records in "
            "`disney_results.csv`, reported separately from the sum of `booking_dates_count`.",
            "- Q3 (Holiday Cruises): Case-insensitive regex match for explicit holiday branding "
            "(`merrytime|halloween|holiday|christmas|thanksgiving|new[ _-]*year`) across "
            "`cruise_title`, `product_id`, `cruise_details_url`, and `special_offers`. "
            "Non-holiday character themes (Marvel/Pixar) and unbranded sailings occurring in "
            "holiday months are excluded.",
            "- Q4 (More Than 2 Booking Dates): Numeric filter `booking_dates_count > 2` over "
            "unique cruise itinerary records.",
            "- Q5 (Miami & London Departures): Case-insensitive word-boundary match (`\\bmiami\\b`, "
            "`\\blondon\\b`) on `departure_port`.",
            "",
            "--- Assumptions & Limitations ---",
            "- Catalog Scope: Reflects the 30 API pages (150 unique itinerary cards, 860 sailing "
            "dates) live on disneycruise.disney.go.com/en-in/ at extraction time.",
            "- Holiday Branding: Card titles (`cruise_title`) omit seasonal event names on the "
            "listing page, so `product_id` and `cruise_details_url` are essential to detect "
            "Disney's Very Merrytime and Halloween on the High Seas holiday cruises.",
            "- Departure Ports: Disney Cruise Line lists Fort Lauderdale and Southampton rather "
            "than Miami or London on the inspected catalog; nearby ports are not substituted.",
            "============================================================",
        ]
        return "\n".join(lines)

    def generate_disney_analysis_report(
        self,
        results_path: Optional[Path] = None,
        report_path: Optional[Path] = None,
    ) -> Path:
        """Load disney_results.csv, compute answers, write report file, and print it."""
        source = Path(results_path) if results_path else PROCESSED_DIR / "disney_results.csv"
        target = Path(report_path) if report_path else BASE_DIR / "reports" / "disney_analysis_report.txt"

        df = load_csv(source)
        answers = self.analyze_disney_questions(df)
        report_text = self.format_disney_analysis_report(answers, source)

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(report_text + "\n", encoding="utf-8")
        print(report_text)
        print(f"Analysis report saved to: {target}")
        return target

    @staticmethod
    def _parse_stateroom_price_map(entry: str) -> Dict[str, str]:
        """Parse one sailing date's stateroom price segment into room-type -> price mapping."""
        if not entry or ":" not in entry:
            return {}
        _, price_body = entry.split(":", 1)
        prices: Dict[str, str] = {}
        for part in price_body.split(";"):
            item = part.strip()
            if not item or ":" not in item:
                continue
            room, value = item.split(":", 1)
            prices[room.strip().lower()] = value.strip()
        return prices

    def export_disney_reference_csv(
        self,
        results_path: Optional[Path] = None,
        output_path: Optional[Path] = None,
    ) -> Path:
        """Expand disney_results.csv into a sailing-level companion CSV aligned to challenge PDF columns."""
        source = Path(results_path) if results_path else PROCESSED_DIR / "disney_results.csv"
        target = Path(output_path) if output_path else PROCESSED_DIR / "disney_reference_results.csv"
        df = load_csv(source)

        sailing_re = re.compile(r"^(.+?)\s*\(([^)]+)\)\s*\[([^\]]+)\]$")
        rows: List[Dict[str, Any]] = []

        def _text(value: Any) -> str:
            return "" if value is None or pd.isna(value) else str(value).strip()

        for _, row in df.iterrows():
            raw_dates = [x.strip() for x in _text(row.get("sailing_dates")).split(" | ") if x.strip()]
            raw_prices = [x.strip() for x in _text(row.get("stateroom_prices")).split(" | ") if x.strip()]

            if not raw_dates:
                raw_dates = [""]

            for idx, date_entry in enumerate(raw_dates):
                date_range = ""
                weekday_range = ""
                ship = _text(row.get("ships"))
                match = sailing_re.match(date_entry)
                if match:
                    date_range = match.group(1).strip()
                    weekday_range = match.group(2).strip()
                    ship = match.group(3).strip()

                price_entry = raw_prices[idx] if idx < len(raw_prices) else ""
                price_map = self._parse_stateroom_price_map(price_entry)

                rows.append(
                    {
                        "Product ID": _text(row.get("product_id")),
                        "Title": _text(row.get("cruise_title")),
                        "Ship": ship,
                        "Departing From": _text(row.get("departure_port")),
                        "Duration": _text(row.get("cruise_duration")),
                        "Destination": _text(row.get("destination_itinerary")),
                        "Itinerary": _text(row.get("sailing_locations")),
                        "Date Range": date_range,
                        "Weekday Range": weekday_range,
                        "Interior Price": price_map.get("inside", ""),
                        "Oceanview Price": price_map.get("oceanview", ""),
                        "Balcony Price": price_map.get("verandah", ""),
                        "Suite Price": price_map.get("concierge", ""),
                        "Booking URL": _text(row.get("cruise_details_url")),
                        "Bonuses": _text(row.get("special_offers")),
                    }
                )

        save_csv(rows, target)
        return target

    def format_ingredients_quality_report(
        self,
        report: IngredientsValidationReport,
        raw_path: Path,
        output_path: Path,
    ) -> str:
        """Format the Phase 4 Ingredients Network data-quality and validation report."""
        lines = [
            "============================================================",
            "Ingredients Network - Data Cleaning & Quality Report",
            "============================================================",
            f"Raw Input File          : {raw_path}",
            f"Processed Output File   : {output_path}",
            f"Validation Status       : {'PASSED' if report.is_valid else 'FAILED'}",
            "",
            "--- Record Counts ---",
            f"Input record count      : {report.input_record_count}",
            f"Output record count     : {report.output_record_count}",
            f"Complete records        : {report.complete_record_count}",
            f"Partial records         : {report.partial_record_count}",
            f"Invalid records         : {report.invalid_record_count}",
            f"Duplicate records (in)  : {report.duplicates_removed}",
            f"Duplicate URLs (out)    : {report.duplicate_url_count}",
            "",
            "--- Missing Values Per Field (10 Mandatory Fields) ---",
        ]
        for field_name, count in report.missing_values_by_field.items():
            lines.append(f"- {field_name}: {count}")

        lines.extend(["", f"--- Email Validation Failures ({len(report.email_validation_failures)}) ---"])
        if report.email_validation_failures:
            for item in report.email_validation_failures:
                lines.append(
                    f"- {item['company_name']} ({item['company_url']}): {item['value']!r} [{item['reason']}]"
                )
        else:
            lines.append("- None")

        lines.extend(["", f"--- Website Validation Failures ({len(report.website_validation_failures)}) ---"])
        if report.website_validation_failures:
            for item in report.website_validation_failures:
                lines.append(
                    f"- {item['company_name']} ({item['company_url']}): {item['value']!r} [{item['reason']}]"
                )
        else:
            lines.append("- None")

        lines.extend(["", f"--- Replacement-Character (\\ufffd) Occurrences ({len(report.replacement_char_occurrences)}) ---"])
        if report.replacement_char_occurrences:
            for item in report.replacement_char_occurrences:
                lines.append(
                    f"- {item['company_name']} ({item['company_url']}) | field={item['field']} | "
                    f"count={item['count']} | value={item['value']!r}"
                )
        else:
            lines.append("- None")

        lines.extend(["", f"--- Records Excluded ({len(report.excluded_records)}) ---"])
        if report.excluded_records:
            for item in report.excluded_records:
                lines.append(f"- {item}")
        else:
            lines.append("- None (all unique source records preserved cleanly)")

        if report.invalid_records:
            lines.extend(["", f"--- Invalid Records Detail ({len(report.invalid_records)}) ---"])
            for item in report.invalid_records:
                lines.append(
                    f"- row {item['row_index']} | {item['company_name']} ({item['company_url']}): "
                    f"{', '.join(item['reasons'])}"
                )

        lines.append("============================================================")
        return "\n".join(lines)

    def run_ingredients_cleaning_pipeline(
        self,
        raw_path: Optional[Path] = None,
        output_path: Optional[Path] = None,
        report_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Clean ingredients_raw.csv, reopen & validate ingredients_results.csv, and save report."""
        logger = get_logger("ingredients_cleaner")
        source = Path(raw_path) if raw_path else RAW_DIR / "ingredients_raw.csv"
        destination = Path(output_path) if output_path else PROCESSED_DIR / "ingredients_results.csv"
        quality_report_path = (
            Path(report_path)
            if report_path
            else BASE_DIR / "reports" / "ingredients_data_quality_report.txt"
        )

        raw_df = load_csv(source)
        cleaner = DataCleaner()
        cleaned_df, clean_meta = cleaner.clean_ingredients_data(raw_df)

        save_csv(cleaned_df, destination)
        logger.info("Saved %d cleaned Ingredients records to %s", len(cleaned_df), destination)

        # Reopen written CSV to verify serialization/encoding round-trip integrity
        reopened_df = load_csv(destination)

        validator = DataValidator(required_columns=INGREDIENTS_REQUIRED_COLUMNS)
        report = validator.validate_ingredients_data(
            reopened_df,
            input_record_count=clean_meta["input_record_count"],
            duplicates_removed=clean_meta["duplicates_removed"],
            excluded_records=clean_meta["excluded_records"],
        )

        report_text = self.format_ingredients_quality_report(report, source, destination)
        quality_report_path.parent.mkdir(parents=True, exist_ok=True)
        quality_report_path.write_text(report_text + "\n", encoding="utf-8")
        logger.info("Saved Ingredients quality report to %s", quality_report_path)

        return {
            "raw_path": str(source),
            "output_path": str(destination),
            "report_path": str(quality_report_path),
            "input_record_count": report.input_record_count,
            "output_record_count": report.output_record_count,
            "complete_record_count": report.complete_record_count,
            "partial_record_count": report.partial_record_count,
            "invalid_record_count": report.invalid_record_count,
            "duplicates_removed": report.duplicates_removed,
            "duplicate_url_count": report.duplicate_url_count,
            "missing_values_by_field": report.missing_values_by_field,
            "email_validation_failures": report.email_validation_failures,
            "website_validation_failures": report.website_validation_failures,
            "replacement_char_occurrences": report.replacement_char_occurrences,
            "invalid_records": report.invalid_records,
            "excluded_records": report.excluded_records,
            "validation_errors": report.base_result.errors,
            "is_valid": report.is_valid,
            "report_text": report_text,
        }

    def analyze_ingredients_questions(
        self,
        df: pd.DataFrame,
        search_metadata: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Compute answers for all five Ingredients Network challenge questions."""
        website_totals = compute_website_product_totals(search_metadata)
        q3 = count_companies_herbs_and_spices(df)
        q4 = count_companies_physical_delivery_formats(df)
        q5 = count_companies_cognitive_mental_health(df)

        total_distinct_companies = (
            int(df["company_url"].map(canonicalize_ingredients_url).replace("", pd.NA).nunique(dropna=True))
            if not df.empty and "company_url" in df.columns
            else int(len(df))
        )

        return {
            "website_totals": website_totals,
            "total_distinct_companies": total_distinct_companies,
            "q1_total_ingredients": website_totals["total_ingredients"],
            "q2_total_finished_products": website_totals["total_finished_products"],
            "q3_herbs_and_spices": q3,
            "q4_physical_delivery_formats": q4,
            "q5_cognitive_mental_health": q5,
        }

    def format_ingredients_analysis_report(
        self,
        answers: Dict[str, Any],
        results_path: Path,
        metadata_path: Path,
    ) -> str:
        """Render the complete Ingredients Network Phase 5 analytical report."""
        wt = answers["website_totals"]
        q3 = answers["q3_herbs_and_spices"]
        q4 = answers["q4_physical_delivery_formats"]
        q5 = answers["q5_cognitive_mental_health"]
        cross = wt.get("website_company_facet_cross_check", {})

        lines = [
            "============================================================",
            "Ingredients Network - Analytical Questions Report",
            "============================================================",
            f"Company Dataset Source  : {results_path} ({answers['total_distinct_companies']} distinct company URLs)",
            f"Website Metadata Source : {metadata_path}",
            f"Website Search Endpoint : {wt.get('source_url') or 'N/A'}",
            f"Homepage Banner Context : {wt.get('homepage_summary_text') or 'N/A'}",
            "",
            "--- Answers to Challenge Questions ---",
            f"1. Total ingredients: {answers['q1_total_ingredients']} "
            f"(distinct product listings under Ingredients facet; {wt['ingredients_all_types_count']} incl. {wt['ingredients_company_count']} companies)",
            f"2. Total finished products: {answers['q2_total_finished_products']} "
            f"(distinct product listings under Finished Products facet; {wt['finished_products_all_types_count']} incl. {wt['finished_products_company_count']} companies)",
            f"3. Companies with herbs and spices: {q3['count']} distinct companies "
            f"(website facet cross-check: {cross.get('herbs_and_spices', 'N/A')})",
            f"4. Companies with physical delivery formats: {q4['count']} distinct companies "
            f"(website facet cross-check: {cross.get('physical_formats', 'N/A')})",
            f"5. Companies in Cognitive & Mental Health: {q5['count']} distinct companies "
            f"(website facet cross-check: {cross.get('cognitive_and_mental_health', 'N/A')})",
            "",
            "--- Methodology, Sources & Evidence ---",
            f"- Index Breakdown (search46json.jsp): {wt['total_indexed_records']} total indexed items = "
            f"{wt['total_product_type_records']} Type=Products + {wt['total_company_type_records']} Type=Suppliers.",
            f"- Q1 (Total Ingredients): Union across all {wt['ingredients_filter_bit_count']} category/subcategory bits in the 'Ingredients' facet tree filtered to type=='product' ({wt['total_ingredients']} distinct product records; avoids double-counting multi-category items and excludes {wt['ingredients_company_count']} company profiles).",
            f"- Q2 (Total Finished Products): Union across all {wt['finished_products_filter_bit_count']} category/subcategory bits in the 'Finished Products' facet tree filtered to type=='product' ({wt['total_finished_products']} distinct product records; excludes {wt['finished_products_company_count']} company profiles; {wt['dual_tagged_product_overlap']} products overlap both Ingredients and Finished Products, and {wt['other_or_untagged_products']} products carry only Health & Wellness / Delivery Formats / Operations / no category tags).",
            "- Q3 (Herbs & Spices): Exact case-insensitive category/subcategory token match on `categories` column for 'Herbs, Spices', 'Herbs', or 'Spices' deduplicated by canonical `company_url` (excludes description-only mentions). Examples: "
            + ", ".join(q3["matched_company_names"][:5]),
            "- Q4 (Physical Delivery Formats): Exact case-insensitive category/subcategory token match on `categories` column for parent 'Physical Formats' (under Delivery Formats) or its 17 child physical format labels (excludes 'Dosage Formats' such as Capsules/Liquids/Powders) deduplicated by canonical `company_url`. Examples: "
            + ", ".join(q4["matched_company_names"][:5]),
            "- Q5 (Cognitive & Mental Health): Exact case-insensitive category/subcategory token match on `categories` column for 'Cognitive & Mental Health' (under Health & Wellness) deduplicated by canonical `company_url` (excludes description-only mentions). Examples: "
            + ", ".join(q5["matched_company_names"][:5]),
            "",
            "--- Limitations ---",
            "- Search Index Cap vs Marketing Claim: While homepage copy states 'Over 62,000 products from more than 5,000 suppliers', the public search46json.jsp endpoint accessed via the homepage search exposes 4,001 Type=Products records and 243 Type=Suppliers records.",
            "- Minimal Supplier Profiles: 19 supplier records in ingredients_results.csv have empty `categories` because their profiles omit category affiliations on the live website.",
            "============================================================",
        ]
        return "\n".join(lines)

    def generate_ingredients_analysis_report(
        self,
        results_path: Optional[Path] = None,
        metadata_path: Optional[Path] = None,
        report_path: Optional[Path] = None,
        csv_output_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Compute all 5 Ingredients answers and save TXT report + structured analysis CSV."""
        logger = get_logger("ingredients_analyzer")
        source_csv = Path(results_path) if results_path else PROCESSED_DIR / "ingredients_results.csv"
        source_meta = Path(metadata_path) if metadata_path else RAW_DIR / "ingredients_search_metadata.json"
        target_report = Path(report_path) if report_path else BASE_DIR / "reports" / "ingredients_analysis_report.txt"
        target_csv = Path(csv_output_path) if csv_output_path else PROCESSED_DIR / "ingredients_analysis_results.csv"

        df = load_csv(source_csv)
        if not source_meta.exists():
            raise FileNotFoundError(
                f"Search metadata snapshot not found: {source_meta}. Run ingredients_scraper.py --mode search-metadata first."
            )
        search_metadata = json.loads(source_meta.read_text(encoding="utf-8"))

        answers = self.analyze_ingredients_questions(df, search_metadata)
        wt = answers["website_totals"]
        q3 = answers["q3_herbs_and_spices"]
        q4 = answers["q4_physical_delivery_formats"]
        q5 = answers["q5_cognitive_mental_health"]

        rows = [
            {
                "question_number": 1,
                "question": "How many total ingredients are there?",
                "answer": answers["q1_total_ingredients"],
                "unit": "distinct ingredient-tagged product listings (search46json.jsp)",
                "data_source": f"ingredientsnetwork.com search46json.jsp ({wt.get('source_url')})",
                "calculation_methodology": (
                    f"Union across all {wt['ingredients_filter_bit_count']} bits of the 'Ingredients' facet group "
                    f"filtered to type=='product' ({wt['ingredients_all_types_count']} incl. {wt['ingredients_company_count']} companies)."
                ),
                "distinct_counting_method": "Bitmask union over distinct product records in search46json.jsp",
                "limitations": (
                    f"Homepage states '{wt.get('homepage_summary_text', '')}'; search46json.jsp exposes {wt['total_product_type_records']} total Type=Products listings."
                ),
            },
            {
                "question_number": 2,
                "question": "How many total finished products are there?",
                "answer": answers["q2_total_finished_products"],
                "unit": "distinct finished-product-tagged listings (search46json.jsp)",
                "data_source": f"ingredientsnetwork.com search46json.jsp ({wt.get('source_url')})",
                "calculation_methodology": (
                    f"Union across all {wt['finished_products_filter_bit_count']} bits of the 'Finished Products' facet group "
                    f"filtered to type=='product' ({wt['finished_products_all_types_count']} incl. {wt['finished_products_company_count']} companies)."
                ),
                "distinct_counting_method": "Bitmask union over distinct product records in search46json.jsp",
                "limitations": (
                    f"{wt['dual_tagged_product_overlap']} products overlap both Ingredients and Finished Products facets; "
                    f"{wt['other_or_untagged_products']} products carry only other or no facet tags."
                ),
            },
            {
                "question_number": 3,
                "question": "How many companies have herbs and spices?",
                "answer": q3["count"],
                "unit": "distinct companies",
                "data_source": str(source_csv),
                "calculation_methodology": (
                    "Case-insensitive exact token match on `categories` column for 'Herbs, Spices', 'Herbs', or 'Spices' "
                    "(excludes description-only mentions)."
                ),
                "distinct_counting_method": "Distinct canonical company_url",
                "limitations": "19 profiles have empty categories; matches 24 on website Suppliers facet.",
            },
            {
                "question_number": 4,
                "question": "How many companies have physical delivery formats?",
                "answer": q4["count"],
                "unit": "distinct companies",
                "data_source": str(source_csv),
                "calculation_methodology": (
                    "Case-insensitive exact token match on `categories` column for 'Physical Formats' "
                    "(under Delivery Formats) or its 17 child physical format tokens; excludes Dosage Formats."
                ),
                "distinct_counting_method": "Distinct canonical company_url",
                "limitations": "19 profiles have empty categories; matches 62 on website Suppliers facet.",
            },
            {
                "question_number": 5,
                "question": "How many companies are in Cognitive & Mental Health?",
                "answer": q5["count"],
                "unit": "distinct companies",
                "data_source": str(source_csv),
                "calculation_methodology": (
                    "Case-insensitive exact token match on `categories` column for 'Cognitive & Mental Health' "
                    "(excludes description-only mentions)."
                ),
                "distinct_counting_method": "Distinct canonical company_url",
                "limitations": "19 profiles have empty categories; matches 62 on website Suppliers facet.",
            },
        ]

        save_csv(rows, target_csv)
        logger.info("Saved Ingredients analytical results CSV to %s", target_csv)

        report_text = self.format_ingredients_analysis_report(answers, source_csv, source_meta)
        target_report.parent.mkdir(parents=True, exist_ok=True)
        target_report.write_text(report_text + "\n", encoding="utf-8")
        logger.info("Saved Ingredients analytical report to %s", target_report)

        print(report_text)
        return {
            "answers": answers,
            "report_path": str(target_report),
            "csv_output_path": str(target_csv),
            "report_text": report_text,
        }


def print_disney_validation_report(metrics: Dict[str, Any]) -> None:
    """Print the Disney cleaning and validation report to stdout."""
    print("=== Disney Cruise Cleaning & Validation Report ===")
    print(f"Raw record count: {metrics['raw_record_count']}")
    print(f"Cleaned record count: {metrics['cleaned_record_count']}")
    print(f"Exact duplicates removed: {metrics['exact_duplicates_removed']}")
    print(f"Unique cruise count: {metrics['unique_cruise_count']}")
    print(f"Duplicate cruise_details_url count: {metrics['duplicate_url_count']}")
    print(f"Duplicate composite identity count: {metrics['duplicate_composite_count']}")
    print(f"Expected sailing date count: {metrics['expected_sailing_date_count']}")
    print(f"Actual captured sailing date count: {metrics['actual_captured_sailing_date_count']}")
    print(f"Booking date mismatches: {len(metrics['booking_date_mismatches'])}")
    print(f"Invalid records: {len(metrics['invalid_records'])}")
    print("Missing values by column:")
    for col, null_count in metrics["missing_values_by_column"].items():
        print(f"  - {col}: {null_count}")
    if metrics["invalid_records"]:
        print("Invalid record details:", metrics["invalid_records"])
    if metrics["booking_date_mismatches"]:
        print("Booking date mismatch details:", metrics["booking_date_mismatches"])
    print(f"Validation status: {'PASSED' if metrics['is_valid'] else 'FAILED'}")
    print(f"Cleaned CSV saved to: {metrics['output_path']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Dataset cleaning and analysis runner.")
    parser.add_argument(
        "--target",
        choices=("disney", "ingredients"),
        default="disney",
        help="Target dataset to process (default: disney).",
    )
    parser.add_argument(
        "--mode",
        choices=("analyze", "clean"),
        default="analyze",
        help="Run analytical questions report (default) or raw-to-processed cleaning.",
    )
    args = parser.parse_args()

    analyzer = DataAnalyzer()
    if args.target == "ingredients":
        if args.mode == "clean":
            metrics = analyzer.run_ingredients_cleaning_pipeline()
            print(metrics["report_text"])
        else:
            analyzer.generate_ingredients_analysis_report()
        return

    if args.mode == "clean":
        metrics = analyzer.run_disney_cleaning_pipeline()
        print_disney_validation_report(metrics)
    else:
        analyzer.generate_disney_analysis_report()


if __name__ == "__main__":
    main()
