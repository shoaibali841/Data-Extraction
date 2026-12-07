"""Data cleaning utilities for extracted datasets."""

import html
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit, urlunsplit

import pandas as pd

from utils.helpers import clean_text

_CURRENCY_EDGE_PATTERN = re.compile(
    r"^(?:[₹$€£]|INR|USD|EUR|GBP|RS\.?|\s)+|(?:[₹$€£]|INR|USD|EUR|GBP|RS\.?|\s)+$",
    flags=re.IGNORECASE,
)
_NUMERIC_PATTERN = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_COMMA_RE = re.compile(r"(?:,\s*){2,}")
_NULL_LIKE_VALUES = {"", "nan", "none", "null", "n/a", "na"}

INGREDIENTS_PRESERVED_COLUMNS = [
    "company_url",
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
    "extraction_status",
    "extraction_timestamp",
]


def normalize_missing_text(value: Any) -> str:
    """Return empty string for missing/whitespace/null-like values without truncating text."""
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip()
    if text.lower() in _NULL_LIKE_VALUES:
        return ""
    return text


def clean_ingredients_text(value: Any) -> str:
    """Clean whitespace, line breaks, and HTML artifacts while preserving full text & punctuation."""
    raw = normalize_missing_text(value)
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    without_tags = _HTML_TAG_RE.sub(" ", unescaped)
    return clean_text(without_tags)


def clean_delimited_items(value: Any, separator: str = "; ") -> str:
    """Normalize semicolon-separated categories, events, or markets without dropping values."""
    cleaned = clean_ingredients_text(value)
    if not cleaned:
        return ""
    items: List[str] = []
    seen: set[str] = set()
    for part in cleaned.split(";"):
        item = clean_text(part)
        if not item:
            continue
        key = item.lower()
        if key not in seen:
            seen.add(key)
            items.append(item)
    return separator.join(items)


def clean_ingredients_address(value: Any) -> str:
    """Normalize whitespace and commas in addresses while preserving original characters verbatim."""
    cleaned = clean_ingredients_text(value)
    if not cleaned:
        return ""
    collapsed_commas = _MULTI_COMMA_RE.sub(", ", cleaned)
    return clean_text(collapsed_commas).strip(" ,")


def clean_ingredients_email(value: Any) -> str:
    """Trim whitespace, strip mailto prefix/query, and lowercase email without fabricating missing values."""
    cleaned = clean_ingredients_text(value)
    if not cleaned:
        return ""
    if cleaned.lower().startswith("mailto:"):
        cleaned = cleaned[7:].strip()
    cleaned = cleaned.split("?", 1)[0].strip().lower()
    return cleaned


def clean_ingredients_telephone(value: Any) -> str:
    """Normalize whitespace in telephone numbers while preserving country codes and formatting."""
    return clean_ingredients_text(value)


def clean_ingredients_website(value: Any) -> str:
    """Normalize website whitespace without silently rewriting or deleting unusual URLs."""
    cleaned = clean_ingredients_text(value)
    if not cleaned or cleaned == "#":
        return ""
    return cleaned


def canonicalize_ingredients_url(value: Any, base_url: str = "https://www.ingredientsnetwork.com/") -> str:
    """Normalize an Ingredients Network company URL into canonical form."""
    raw = clean_ingredients_text(value)
    if not raw:
        return ""
    resolved = urljoin(base_url, raw)
    parts = urlsplit(resolved)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if scheme not in ("http", "https") or not netloc:
        return ""
    if netloc == "ingredientsnetwork.com":
        netloc = "www.ingredientsnetwork.com"
    if netloc.endswith("ingredientsnetwork.com"):
        scheme = "https"
    return urlunsplit((scheme, netloc, parts.path or "/", "", ""))


def parse_numeric_price(value: Any) -> Optional[float]:
    """Safely extract a numeric price from currency-formatted text without fabricating values."""
    if value is None or pd.isna(value):
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None

    cleaned = clean_text(str(value)).replace(",", "")
    if not cleaned or cleaned.upper() in {"N/A", "NA", "NULL", "NONE", "-"}:
        return None

    stripped = _CURRENCY_EDGE_PATTERN.sub("", cleaned).strip()
    if not _NUMERIC_PATTERN.match(stripped):
        return None

    num = float(stripped)
    return num if math.isfinite(num) else None


class DataCleaner:
    """Standardizes text columns, normalizes missing values, and removes duplicates."""

    def clean(
        self,
        df: pd.DataFrame,
        dedup_subset: Optional[Iterable[str]] = None,
        drop_empty_rows: bool = True,
    ) -> pd.DataFrame:
        """Return a cleaned copy of the input DataFrame."""
        if df.empty:
            return df.copy()

        cleaned = df.copy()
        cleaned.columns = [clean_text(str(col)).lower().replace(" ", "_") for col in cleaned.columns]

        for col in cleaned.select_dtypes(include=["object", "string"]).columns:
            cleaned[col] = cleaned[col].map(
                lambda val: clean_text(val) if pd.notna(val) else pd.NA
            )
            cleaned[col] = cleaned[col].replace({"": pd.NA, "N/A": pd.NA, "null": pd.NA})

        if drop_empty_rows:
            cleaned = cleaned.dropna(how="all")

        subset = list(dedup_subset) if dedup_subset is not None else None
        cleaned = cleaned.drop_duplicates(subset=subset).reset_index(drop=True)
        return cleaned

    def clean_disney_data(self, df: pd.DataFrame) -> pd.DataFrame:
        """Clean Disney Cruise raw extraction data while preserving optional-null rows."""
        cleaned = self.clean(df, dedup_subset=None, drop_empty_rows=True)
        if cleaned.empty:
            return cleaned

        if "booking_dates_count" in cleaned.columns:
            cleaned["booking_dates_count"] = pd.to_numeric(
                cleaned["booking_dates_count"], errors="coerce"
            ).astype("Int64")

        if "starting_price" in cleaned.columns:
            cleaned["starting_price_inr_numeric"] = pd.to_numeric(
                cleaned["starting_price"].map(parse_numeric_price), errors="coerce"
            )
        if "starting_price_usd" in cleaned.columns:
            cleaned["starting_price_usd_numeric"] = pd.to_numeric(
                cleaned["starting_price_usd"].map(parse_numeric_price), errors="coerce"
            )

        # Collapse duplicate URLs or composite (product_id, sailing_locations) keeping fullest row.
        if "cruise_details_url" in cleaned.columns:
            cleaned = cleaned.drop_duplicates(subset=["cruise_details_url"], keep="first")
        if {"product_id", "sailing_locations"}.issubset(cleaned.columns):
            loc_key = cleaned["sailing_locations"].fillna("")
            cleaned = cleaned.assign(_loc_key=loc_key).drop_duplicates(
                subset=["product_id", "_loc_key"], keep="first"
            ).drop(columns=["_loc_key"])

        return cleaned.reset_index(drop=True)

    def clean_ingredients_data(
        self, df: pd.DataFrame
    ) -> Tuple[pd.DataFrame, Dict[str, Any]]:
        """Clean extracted Ingredients Network company data without dropping partial profiles."""
        if df.empty:
            empty_df = pd.DataFrame(columns=INGREDIENTS_PRESERVED_COLUMNS)
            return empty_df, {
                "input_record_count": 0,
                "output_record_count": 0,
                "duplicates_removed": 0,
                "excluded_records": [],
            }

        working = df.copy()
        working.columns = [clean_text(str(col)).lower().replace(" ", "_") for col in working.columns]
        input_count = int(len(working))

        for col in INGREDIENTS_PRESERVED_COLUMNS:
            if col not in working.columns:
                working[col] = ""

        rows = working[INGREDIENTS_PRESERVED_COLUMNS].to_dict(orient="records")
        cleaned_rows: List[Dict[str, Any]] = []
        index_by_url: Dict[str, int] = {}
        duplicates_removed = 0

        for raw_row in rows:
            canonical_url = canonicalize_ingredients_url(raw_row.get("company_url"))
            cleaned_row: Dict[str, Any] = {
                "company_url": canonical_url or clean_ingredients_text(raw_row.get("company_url")),
                "company_name": clean_ingredients_text(raw_row.get("company_name")),
                "company_description": clean_ingredients_text(raw_row.get("company_description")),
                "sales_markets": clean_delimited_items(raw_row.get("sales_markets")),
                "primary_business_activity": clean_ingredients_text(raw_row.get("primary_business_activity")),
                "categories": clean_delimited_items(raw_row.get("categories")),
                "events": clean_delimited_items(raw_row.get("events")),
                "address": clean_ingredients_address(raw_row.get("address")),
                "email": clean_ingredients_email(raw_row.get("email")),
                "telephone": clean_ingredients_telephone(raw_row.get("telephone")),
                "website": clean_ingredients_website(raw_row.get("website")),
                "extraction_status": clean_ingredients_text(raw_row.get("extraction_status")),
                "extraction_timestamp": clean_ingredients_text(raw_row.get("extraction_timestamp")),
            }

            dedup_key = canonical_url or f"__no_url__{len(cleaned_rows)}"
            if dedup_key in index_by_url:
                duplicates_removed += 1
                existing_idx = index_by_url[dedup_key]
                existing = cleaned_rows[existing_idx]
                existing_filled = sum(1 for c in INGREDIENTS_PRESERVED_COLUMNS[1:11] if existing.get(c))
                new_filled = sum(1 for c in INGREDIENTS_PRESERVED_COLUMNS[1:11] if cleaned_row.get(c))
                if new_filled > existing_filled:
                    cleaned_rows[existing_idx] = cleaned_row
                continue

            index_by_url[dedup_key] = len(cleaned_rows)
            cleaned_rows.append(cleaned_row)

        result_df = pd.DataFrame(cleaned_rows, columns=INGREDIENTS_PRESERVED_COLUMNS)
        # Convert empty strings to pd.NA consistently while saving to empty CSV cells via pandas
        for col in INGREDIENTS_PRESERVED_COLUMNS:
            result_df[col] = result_df[col].map(lambda val: pd.NA if not str(val).strip() else val)

        meta = {
            "input_record_count": input_count,
            "output_record_count": int(len(result_df)),
            "duplicates_removed": duplicates_removed,
            "excluded_records": [],
        }
        return result_df.reset_index(drop=True), meta
