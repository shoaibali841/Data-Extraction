"""Schema and data quality validation for scraped datasets."""

from dataclasses import dataclass, field
import math
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlsplit

import pandas as pd

from processors.cleaner import INGREDIENTS_PRESERVED_COLUMNS, canonicalize_ingredients_url
from utils.helpers import clean_text

_EMAIL_SYNTAX_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_COMPANY_PROFILE_URL_RE = re.compile(r"-comp\d+\.html$", re.IGNORECASE)

INGREDIENTS_REQUIRED_COLUMNS = list(INGREDIENTS_PRESERVED_COLUMNS)
INGREDIENTS_MANDATORY_FIELDS = [
    "company_name",
    "company_description",
    "sales_markets",
    "primary_business_activity",
    "categories",
    "events",
    "address",
    "email",
    "telephone",
    "website",
]
INGREDIENTS_NON_NULL_COLUMNS = [
    "company_url",
    "company_name",
    "extraction_status",
]

DISNEY_REQUIRED_COLUMNS = [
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
    "starting_price_inr_numeric",
    "starting_price_usd_numeric",
]

DISNEY_NON_NULL_COLUMNS = [
    "product_id",
    "cruise_title",
    "cruise_duration",
    "destination_itinerary",
    "departure_port",
    "starting_price",
    "currency",
    "booking_dates_count",
    "cruise_details_url",
    "ships",
    "sailing_dates",
    "stateroom_prices",
]


def count_captured_sailing_dates(value: Any) -> int:
    """Count pipe-delimited sailing date entries in a record's sailing_dates field."""
    if value is None or pd.isna(value):
        return 0
    raw = clean_text(str(value))
    if not raw:
        return 0
    return len([part for part in raw.split(" | ") if clean_text(part)])


@dataclass
class ValidationResult:
    """Outcome of validating a DataFrame against required rules."""

    is_valid: bool
    row_count: int
    missing_columns: List[str] = field(default_factory=list)
    null_counts: Dict[str, int] = field(default_factory=dict)
    duplicate_count: int = 0
    errors: List[str] = field(default_factory=list)


@dataclass
class DisneyValidationReport:
    """Detailed validation report for cleaned Disney Cruise datasets."""

    base_result: ValidationResult
    unique_cruise_count: int
    duplicate_url_count: int
    duplicate_composite_count: int
    expected_sailing_dates: int
    actual_captured_sailing_dates: int
    booking_date_mismatches: List[Dict[str, Any]] = field(default_factory=list)
    invalid_records: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return (
            self.base_result.is_valid
            and self.duplicate_url_count == 0
            and self.duplicate_composite_count == 0
            and len(self.invalid_records) == 0
            and len(self.booking_date_mismatches) == 0
        )


def is_valid_email_syntax(value: Any) -> bool:
    """Return True if a populated email string matches basic RFC-practical syntax."""
    if value is None or pd.isna(value):
        return False
    text = str(value).strip()
    return bool(_EMAIL_SYNTAX_RE.match(text))


def is_valid_website_syntax(value: Any) -> bool:
    """Return True if a populated website string is a single valid HTTP(S) URL without whitespace."""
    if value is None or pd.isna(value):
        return False
    text = str(value).strip()
    if not text or any(ch.isspace() for ch in text):
        return False
    parts = urlsplit(text)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return False
    if "." not in parts.netloc or parts.netloc.startswith(".") or parts.netloc.endswith("."):
        return False
    return True


def detect_replacement_characters(
    df: pd.DataFrame, columns: Optional[Iterable[str]] = None
) -> List[Dict[str, str]]:
    """Detect Unicode replacement characters (\\ufffd) without altering source text."""
    if df.empty:
        return []
    target_cols = list(columns) if columns is not None else list(df.columns)
    occurrences: List[Dict[str, str]] = []
    for _, row in df.iterrows():
        url = clean_text(str(row.get("company_url", ""))) if pd.notna(row.get("company_url")) else ""
        name = clean_text(str(row.get("company_name", ""))) if pd.notna(row.get("company_name")) else ""
        for col in target_cols:
            if col not in df.columns:
                continue
            val = row.get(col)
            if val is None or pd.isna(val):
                continue
            text = str(val)
            if "\ufffd" in text:
                occurrences.append(
                    {
                        "company_url": url,
                        "company_name": name,
                        "field": col,
                        "count": str(text.count("\ufffd")),
                        "value": text,
                    }
                )
    return occurrences


@dataclass
class IngredientsValidationReport:
    """Detailed validation and data-quality report for processed Ingredients datasets."""

    base_result: ValidationResult
    input_record_count: int
    output_record_count: int
    complete_record_count: int
    partial_record_count: int
    invalid_record_count: int
    duplicate_url_count: int
    duplicates_removed: int
    missing_values_by_field: Dict[str, int] = field(default_factory=dict)
    email_validation_failures: List[Dict[str, str]] = field(default_factory=list)
    website_validation_failures: List[Dict[str, str]] = field(default_factory=list)
    replacement_char_occurrences: List[Dict[str, str]] = field(default_factory=list)
    invalid_records: List[Dict[str, Any]] = field(default_factory=list)
    excluded_records: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return (
            self.base_result.is_valid
            and self.duplicate_url_count == 0
            and self.invalid_record_count == 0
            and self.input_record_count == self.output_record_count + self.duplicates_removed + len(self.excluded_records)
        )


class DataValidator:
    """Validates DataFrame completeness, required columns, and uniqueness."""

    def __init__(self, required_columns: Iterable[str] = ()) -> None:
        self.required_columns = list(required_columns)

    def validate(
        self,
        df: pd.DataFrame,
        non_null_columns: Iterable[str] = (),
        unique_columns: Iterable[str] = (),
    ) -> ValidationResult:
        """Validate df and return a structured ValidationResult."""
        errors: List[str] = []
        missing_columns = [col for col in self.required_columns if col not in df.columns]
        if missing_columns:
            errors.append(f"Missing required columns: {', '.join(missing_columns)}")

        if df.empty:
            errors.append("Dataset is empty.")

        null_counts: Dict[str, int] = {}
        for col in non_null_columns:
            if col not in df.columns:
                continue
            count = int(df[col].isna().sum())
            null_counts[col] = count
            if count > 0:
                errors.append(f"Column '{col}' contains {count} null value(s).")

        unique_cols = [col for col in unique_columns if col in df.columns]
        duplicate_count = int(df.duplicated(subset=unique_cols).sum()) if unique_cols else 0
        if duplicate_count > 0:
            errors.append(
                f"Found {duplicate_count} duplicate row(s) on columns: {', '.join(unique_cols)}"
            )

        return ValidationResult(
            is_valid=len(errors) == 0,
            row_count=len(df),
            missing_columns=missing_columns,
            null_counts=null_counts,
            duplicate_count=duplicate_count,
            errors=errors,
        )

    def validate_disney_data(self, df: pd.DataFrame) -> DisneyValidationReport:
        """Run schema, field-format, uniqueness, and sailing-date consistency checks."""
        base_result = self.validate(
            df,
            non_null_columns=DISNEY_NON_NULL_COLUMNS,
            unique_columns=["cruise_details_url"],
        )

        duplicate_url_count = (
            int(df["cruise_details_url"].duplicated().sum())
            if "cruise_details_url" in df.columns
            else 0
        )
        if {"product_id", "sailing_locations"}.issubset(df.columns):
            comp_df = df[["product_id", "sailing_locations"]].fillna("")
            duplicate_composite_count = int(comp_df.duplicated().sum())
        else:
            duplicate_composite_count = 0

        invalid_records: List[Dict[str, Any]] = []
        booking_date_mismatches: List[Dict[str, Any]] = []
        expected_total = 0
        actual_total = 0

        for idx, row in df.iterrows():
            reasons: List[str] = []
            pid = clean_text(str(row.get("product_id", ""))) if pd.notna(row.get("product_id")) else ""
            title = clean_text(str(row.get("cruise_title", ""))) if pd.notna(row.get("cruise_title")) else ""
            port = clean_text(str(row.get("departure_port", ""))) if pd.notna(row.get("departure_port")) else ""
            url = clean_text(str(row.get("cruise_details_url", ""))) if pd.notna(row.get("cruise_details_url")) else ""
            currency = clean_text(str(row.get("currency", ""))) if pd.notna(row.get("currency")) else ""
            price = clean_text(str(row.get("starting_price", ""))) if pd.notna(row.get("starting_price")) else ""

            if not pid:
                reasons.append("empty product_id")
            if not title:
                reasons.append("empty cruise_title")
            if not port:
                reasons.append("empty departure_port")
            if not re.match(r"^https?://\S+", url):
                reasons.append("invalid cruise_details_url")
            if not re.match(r"^[A-Z]{3}$", currency):
                reasons.append("invalid currency")
            if not re.search(r"\d", price):
                reasons.append("invalid starting_price")

            for num_col in ("starting_price_inr_numeric", "starting_price_usd_numeric"):
                if num_col in df.columns and pd.notna(row.get(num_col)):
                    try:
                        num_val = float(row.get(num_col))
                        if not math.isfinite(num_val) or num_val < 0:
                            reasons.append(f"invalid {num_col}")
                    except (TypeError, ValueError):
                        reasons.append(f"invalid {num_col}")

            raw_count = row.get("booking_dates_count")
            try:
                expected = int(raw_count) if pd.notna(raw_count) else -1
            except (TypeError, ValueError):
                expected = -1
            if expected < 0:
                reasons.append("invalid booking_dates_count")
                expected = 0

            captured = count_captured_sailing_dates(row.get("sailing_dates"))
            expected_total += expected
            actual_total += captured

            if expected != captured:
                booking_date_mismatches.append(
                    {
                        "row_index": int(idx),
                        "product_id": pid,
                        "cruise_title": title,
                        "expected": expected,
                        "captured": captured,
                    }
                )

            if reasons:
                invalid_records.append(
                    {
                        "row_index": int(idx),
                        "product_id": pid,
                        "cruise_title": title,
                        "reasons": reasons,
                    }
                )

        unique_cruise_count = (
            int(df["cruise_details_url"].nunique(dropna=True))
            if "cruise_details_url" in df.columns
            else len(df)
        )

        return DisneyValidationReport(
            base_result=base_result,
            unique_cruise_count=unique_cruise_count,
            duplicate_url_count=duplicate_url_count,
            duplicate_composite_count=duplicate_composite_count,
            expected_sailing_dates=expected_total,
            actual_captured_sailing_dates=actual_total,
            booking_date_mismatches=booking_date_mismatches,
            invalid_records=invalid_records,
        )

    def validate_ingredients_data(
        self,
        df: pd.DataFrame,
        *,
        input_record_count: Optional[int] = None,
        duplicates_removed: int = 0,
        excluded_records: Optional[List[Dict[str, Any]]] = None,
    ) -> IngredientsValidationReport:
        """Validate Ingredients dataset schema, canonical URL uniqueness, optional completeness, and formats."""
        base_result = self.validate(
            df,
            non_null_columns=INGREDIENTS_NON_NULL_COLUMNS,
            unique_columns=["company_url"],
        )

        canonical_urls: List[str] = []
        seen_urls: set[str] = set()
        duplicate_url_count = 0

        complete_count = 0
        partial_count = 0
        invalid_records: List[Dict[str, Any]] = []
        email_failures: List[Dict[str, str]] = []
        website_failures: List[Dict[str, str]] = []

        missing_by_field = {field: 0 for field in INGREDIENTS_MANDATORY_FIELDS}

        for idx, row in df.iterrows():
            raw_url = clean_text(str(row.get("company_url", ""))) if pd.notna(row.get("company_url")) else ""
            canon_url = canonicalize_ingredients_url(raw_url)
            name = clean_text(str(row.get("company_name", ""))) if pd.notna(row.get("company_name")) else ""
            ext_status = clean_text(str(row.get("extraction_status", ""))) if pd.notna(row.get("extraction_status")) else ""

            structural_reasons: List[str] = []
            if not raw_url:
                structural_reasons.append("missing company_url")
            elif not canon_url or not _COMPANY_PROFILE_URL_RE.search(urlsplit(canon_url).path or ""):
                structural_reasons.append("invalid company_url")
            else:
                if canon_url in seen_urls:
                    duplicate_url_count += 1
                    structural_reasons.append("duplicate canonical company_url")
                else:
                    seen_urls.add(canon_url)
                canonical_urls.append(canon_url)

            if not name:
                structural_reasons.append("empty company_name")
            if not ext_status:
                structural_reasons.append("missing extraction_status")

            row_missing_fields: List[str] = []
            for field_name in INGREDIENTS_MANDATORY_FIELDS:
                val = row.get(field_name)
                is_empty = val is None or pd.isna(val) or not clean_text(str(val))
                if is_empty:
                    missing_by_field[field_name] += 1
                    if field_name != "company_name":
                        row_missing_fields.append(field_name)

            email_val = row.get("email")
            if email_val is not None and pd.notna(email_val) and clean_text(str(email_val)):
                if not is_valid_email_syntax(email_val):
                    email_failures.append(
                        {
                            "company_url": canon_url or raw_url,
                            "company_name": name,
                            "value": clean_text(str(email_val)),
                            "reason": "invalid email syntax",
                        }
                    )

            website_val = row.get("website")
            if website_val is not None and pd.notna(website_val) and clean_text(str(website_val)):
                if not is_valid_website_syntax(website_val):
                    website_failures.append(
                        {
                            "company_url": canon_url or raw_url,
                            "company_name": name,
                            "value": clean_text(str(website_val)),
                            "reason": "invalid or multi-URL website format",
                        }
                    )

            if structural_reasons:
                invalid_records.append(
                    {
                        "row_index": int(idx),
                        "company_url": canon_url or raw_url,
                        "company_name": name,
                        "reasons": structural_reasons,
                    }
                )
            elif row_missing_fields:
                partial_count += 1
            else:
                complete_count += 1

        replacement_occurrences = detect_replacement_characters(df, columns=INGREDIENTS_PRESERVED_COLUMNS)
        output_count = int(len(df))
        in_count = input_record_count if input_record_count is not None else output_count

        return IngredientsValidationReport(
            base_result=base_result,
            input_record_count=in_count,
            output_record_count=output_count,
            complete_record_count=complete_count,
            partial_record_count=partial_count,
            invalid_record_count=len(invalid_records),
            duplicate_url_count=duplicate_url_count,
            duplicates_removed=duplicates_removed,
            missing_values_by_field=missing_by_field,
            email_validation_failures=email_failures,
            website_validation_failures=website_failures,
            replacement_char_occurrences=replacement_occurrences,
            invalid_records=invalid_records,
            excluded_records=list(excluded_records or []),
        )
