"""Ingredients Network scraper: Phase 2 supplier discovery + Phase 3 company details."""

import argparse
from datetime import datetime, timezone
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit, urlunsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bs4 import BeautifulSoup, Tag
from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeoutError

from config.settings import HEADLESS, INGREDIENTS_URL, MAX_PAGES, RAW_DIR, TIMEOUT
from scrapers.base_scraper import BaseScraper
from utils.csv_handler import load_csv, save_csv
from utils.helpers import clean_text

SUPPLIERS_RAW_FILENAME = "ingredients_company_urls.csv"
DISCOVERY_ERRORS_FILENAME = "ingredients_discovery_errors.csv"
INGREDIENTS_RAW_FILENAME = "ingredients_raw.csv"
EXTRACTION_ERRORS_FILENAME = "ingredients_extraction_errors.csv"
SEARCH_METADATA_FILENAME = "ingredients_search_metadata.json"

DISCOVERY_CSV_COLUMNS = [
    "company_name",
    "company_url",
    "source",
    "discovery_timestamp",
]

ERROR_CSV_COLUMNS = [
    "company_name",
    "company_url",
    "source",
    "reason",
    "discovery_timestamp",
]

DETAIL_MANDATORY_FIELDS = [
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

DETAIL_CSV_COLUMNS = [
    "company_url",
    *DETAIL_MANDATORY_FIELDS,
    "extraction_status",
    "extraction_timestamp",
]

DETAIL_ERROR_CSV_COLUMNS = [
    "company_url",
    "company_name",
    "failed_field",
    "error_reason",
    "attempt_count",
]

DEFAULT_SOURCE = "ingredientsnetwork_suppliers_search"
COMPANY_PROFILE_RE = re.compile(r"-comp\d+\.html$", re.IGNORECASE)
PRODUCT_PROFILE_RE = re.compile(r"(?:-prod\d+\.html$|/product/)", re.IGNORECASE)
COUNT_LABEL_RE = re.compile(r"\(([\d,]+)\)")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

SELECTORS: Dict[str, str] = {
    "cookie_buttons": "button:has-text('Accept all'), button:has-text('Reject all')",
    "search_form": "form#SearchForm2.hero-search__form",
    "search_input": "input#search-input-main.hero-search__input[name='name']",
    "search_submit": "button.hero-search__button[type='submit']",
    "filter_container": "div#filters.span4.docu-facets-container.search-filter-2023",
    "type_accordion": "#filters h3:has-text('Type')",
    "type_options": "#more_Type",
    "suppliers_label": "#more_Type label:has-text('Suppliers')",
    "suppliers_checkbox_in_label": "#more_Type label:has-text('Suppliers') input[type='checkbox']",
    "suppliers_checkbox_legacy": "#more_Type input[type='checkbox'][value='0']",
    "results_container": ".docu-filter-results",
    "result_cards": ".docu-filter-results > div[id^='result']",
    "company_card": "div.result.result_company",
    "card_title": "h3",
    "card_link": "a[target='_blank'], a",
    "show_more_btn": "div.paging a.button.button-secondary",
    "detail_profile_root": "div.company-profile",
    "detail_company_name": "div.company-profile h1",
    "contact_modal_trigger": "a.omniture_contactinfo, div.contact-info [data-target='#company-information']",
    "contact_modal": "#company-information",
    "contact_modal_close": "#company-information a.close-popup",
}

EXTRACT_CARDS_JS = """
(cardsSelector) => Array.from(document.querySelectorAll(cardsSelector)).map((card, idx) => {
  const txt = (el) => (el ? (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim() : '');
  const box = card.querySelector('div.result');
  const link = card.querySelector("a[target='_blank']") || card.querySelector('a');
  const titleEl = card.querySelector('h3');
  const typeEl = card.querySelector('p.result-type');
  return {
    dom_index: idx,
    dom_id: card.id || '',
    card_class: box ? box.className : '',
    result_type: txt(typeEl),
    company_name: txt(titleEl),
    company_url: link ? (link.getAttribute('href') || '') : ''
  };
})
"""


def utc_timestamp_iso() -> str:
    """Return an ISO-8601 UTC timestamp string without microseconds."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_company_name(name: Optional[str]) -> str:
    """Trim and normalize whitespace in a company name."""
    if name is None:
        return ""
    text = str(name).strip()
    if text.lower() in ("nan", "none", "null"):
        return ""
    return clean_text(text)


def normalize_company_url(url: Optional[str], base_url: str = INGREDIENTS_URL) -> str:
    """Resolve relative company URLs and normalize scheme, host, and path."""
    if url is None:
        return ""
    raw = str(url).strip()
    if not raw or raw.lower() in ("nan", "none", "null"):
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

    path = parts.path or "/"
    # Strip query/fragment tracking noise while keeping canonical profile URL path
    return urlunsplit((scheme, netloc, path, "", ""))


def is_valid_company_profile_url(url: Optional[str]) -> Tuple[bool, str]:
    """Verify URL is valid HTTP(S) on Ingredients Network and points to a company profile."""
    if not url or not str(url).strip():
        return False, "Missing or empty company URL"

    parts = urlsplit(str(url).strip())
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return False, f"Invalid URL structure: {url}"

    host = parts.netloc.lower()
    if host != "ingredientsnetwork.com" and not host.endswith(".ingredientsnetwork.com"):
        return False, f"Unexpected domain in company URL: {host}"

    path = parts.path or ""
    if PRODUCT_PROFILE_RE.search(path):
        return False, f"URL points to a product page, not a company profile: {url}"

    if not COMPANY_PROFILE_RE.search(path):
        return False, f"URL does not match company profile pattern (-comp<id>.html): {url}"

    return True, ""


def extract_count_from_label(label_text: Optional[str]) -> Optional[int]:
    """Parse an integer count from a facet label such as 'Suppliers (243)'."""
    cleaned = clean_text(label_text)
    if not cleaned:
        return None
    match = COUNT_LABEL_RE.search(cleaned)
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def validate_and_clean_record(
    raw_record: Dict[str, Any],
    base_url: str = INGREDIENTS_URL,
    default_source: str = DEFAULT_SOURCE,
) -> Tuple[Optional[Dict[str, str]], Optional[Dict[str, str]]]:
    """Clean and validate a raw discovered card/record into a canonical row or error record."""
    company_name = normalize_company_name(raw_record.get("company_name"))
    raw_url = raw_record.get("company_url")
    normalized_url = normalize_company_url(raw_url, base_url=base_url)
    source = normalize_company_name(raw_record.get("source")) or default_source
    timestamp = clean_text(str(raw_record.get("discovery_timestamp") or "")) or utc_timestamp_iso()

    card_class = clean_text(str(raw_record.get("card_class") or "")).lower()
    result_type = clean_text(str(raw_record.get("result_type") or "")).lower()

    reasons: List[str] = []
    if result_type and result_type != "company":
        reasons.append(f"Non-company result_type '{result_type}'")
    if card_class and "result_company" not in card_class:
        reasons.append(f"Unexpected card_class '{card_class}'")
    if not company_name:
        reasons.append("Missing or empty company_name")

    url_ok, url_reason = is_valid_company_profile_url(normalized_url or (str(raw_url).strip() if raw_url else ""))
    if not url_ok:
        reasons.append(url_reason)

    if reasons:
        return None, {
            "company_name": company_name,
            "company_url": normalized_url or clean_text(str(raw_url or "")),
            "source": source,
            "reason": "; ".join(reasons),
            "discovery_timestamp": timestamp,
        }

    return {
        "company_name": company_name,
        "company_url": normalized_url,
        "source": source,
        "discovery_timestamp": timestamp,
    }, None


def deduplicate_company_records(
    records: List[Dict[str, Any]],
    base_url: str = INGREDIENTS_URL,
) -> Tuple[List[Dict[str, str]], int]:
    """Remove duplicate records by canonical company_url while preserving distinct profiles."""
    deduped: List[Dict[str, str]] = []
    index_by_url: Dict[str, int] = {}
    duplicates_removed = 0

    for item in records:
        valid_rec, _ = validate_and_clean_record(item, base_url=base_url)
        if valid_rec is None:
            continue

        canonical_url = valid_rec["company_url"]
        existing_idx = index_by_url.get(canonical_url)
        if existing_idx is None:
            index_by_url[canonical_url] = len(deduped)
            deduped.append(valid_rec)
            continue

        duplicates_removed += 1
        current = deduped[existing_idx]
        # Keep existing valid record, preferring non-empty source/timestamp if previously blank
        if not current.get("source") and valid_rec.get("source"):
            current["source"] = valid_rec["source"]

    return deduped, duplicates_removed


def merge_company_records(
    existing: List[Dict[str, Any]],
    incoming: List[Dict[str, Any]],
    base_url: str = INGREDIENTS_URL,
) -> Tuple[List[Dict[str, str]], int, int]:
    """Merge new discovery records into existing valid records without shrinking completeness."""
    base_deduped, _ = deduplicate_company_records(existing, base_url=base_url)
    seen_urls = {rec["company_url"] for rec in base_deduped}

    combined, total_dupes = deduplicate_company_records(base_deduped + incoming, base_url=base_url)
    newly_added = sum(1 for rec in combined if rec["company_url"] not in seen_urls)
    return combined, newly_added, total_dupes


def validate_discovery_dataset(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate final discovered supplier records for completeness and canonical integrity."""
    seen_urls: set[str] = set()
    invalid_entries: List[Dict[str, str]] = []
    duplicate_urls: List[str] = []

    for rec in records:
        cleaned, err = validate_and_clean_record(rec)
        if err is not None or cleaned is None:
            invalid_entries.append(
                err
                or {
                    "company_name": str(rec.get("company_name", "")),
                    "company_url": str(rec.get("company_url", "")),
                    "source": str(rec.get("source", DEFAULT_SOURCE)),
                    "reason": "Unknown validation error",
                    "discovery_timestamp": utc_timestamp_iso(),
                }
            )
            continue

        url = cleaned["company_url"]
        if url in seen_urls:
            duplicate_urls.append(url)
        else:
            seen_urls.add(url)

    is_valid = len(records) > 0 and not invalid_entries and not duplicate_urls
    return {
        "is_valid": is_valid,
        "total_records": len(records),
        "unique_urls": len(seen_urls),
        "invalid_count": len(invalid_entries),
        "duplicate_url_count": len(duplicate_urls),
        "invalid_entries": invalid_entries,
        "duplicate_urls": duplicate_urls,
    }


def format_discovery_report(stats: Dict[str, Any]) -> str:
    """Build the Phase 2 discovery summary report."""
    lines = [
        "=== Ingredients Network - Phase 2 Supplier Discovery Report ===",
        f"Website-reported supplier count     : {stats.get('website_reported_supplier_count', 'N/A')}",
        f"Initial result count                : {stats.get('initial_result_count', 0)}",
        f"Pagination batches processed        : {stats.get('pagination_batches_processed', 0)}",
        f"Total raw records discovered        : {stats.get('total_raw_records_discovered', 0)}",
        f"Total unique company URLs           : {stats.get('total_unique_company_urls', 0)}",
        f"Duplicate records removed           : {stats.get('duplicate_records_removed', 0)}",
        f"Invalid records                     : {stats.get('invalid_records', 0)}",
        f"Failed/retried pagination operations: {stats.get('pagination_retries', 0)} retries, "
        f"{stats.get('pagination_failures', 0)} failures",
        f"JSON endpoint company count         : {stats.get('json_company_count', 'N/A')} "
        f"(total JSON items: {stats.get('json_total_count', 'N/A')})",
        f"Completeness assessment             : {stats.get('completeness_assessment', 'Not evaluated')}",
        f"Suppliers CSV path                  : {stats.get('output_csv_path', '')}",
        f"Diagnostics CSV path                : {stats.get('errors_csv_path', '')}",
    ]
    return "\n".join(lines)


def _text_with_linebreaks(element: Optional[Tag], sep: str = " ") -> str:
    """Extract normalized text from a BeautifulSoup tag while preserving <br> spacing."""
    if element is None:
        return ""
    clone = BeautifulSoup(str(element), "lxml")
    for br in clone.find_all("br"):
        br.replace_with(sep)
    return clean_text(clone.get_text(" ", strip=True))


def normalize_email(value: Optional[str]) -> str:
    """Normalize an extracted mailto href or email text without fabricating missing values."""
    if not value:
        return ""
    raw = clean_text(value)
    if raw.lower().startswith("mailto:"):
        raw = raw[7:]
    raw = raw.split("?", 1)[0].strip().lower()
    if not raw or raw in ("nan", "none", "null"):
        return ""
    if EMAIL_RE.match(raw):
        return raw
    return ""


def normalize_website_url(value: Optional[str]) -> str:
    """Normalize a supplier website URL cleanly if non-empty and valid."""
    if not value:
        return ""
    raw = clean_text(value)
    if not raw or raw == "#" or raw.lower().startswith(("javascript:", "mailto:", "tel:")):
        return ""
    if raw.lower() in ("nan", "none", "null"):
        return ""
    parts = urlsplit(raw)
    if not parts.scheme and "." in raw:
        raw = f"https://{raw.lstrip('/')}"
        parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "", parts.query, ""))


def extract_company_description(soup: BeautifulSoup) -> str:
    """Extract company description text beneath its heading up to the next section/table."""
    for heading in soup.find_all(["h2", "h3", "h4"]):
        if clean_text(heading.get_text(" ", strip=True)).lower() == "company description":
            parts: List[str] = []
            for sibling in heading.find_next_siblings():
                if not isinstance(sibling, Tag):
                    continue
                if sibling.name in ("h2", "h3", "h4", "table"):
                    break
                text = _text_with_linebreaks(sibling, sep=" ")
                if text:
                    parts.append(text)
            if parts:
                return clean_text(" ".join(parts))

    # Fallback: some minimal profiles use <h2>About</h2> followed directly by <p> before quickfacts
    for heading in soup.find_all("h2"):
        if clean_text(heading.get_text(" ", strip=True)).lower() == "about":
            parts = []
            for sibling in heading.find_next_siblings():
                if not isinstance(sibling, Tag):
                    continue
                if sibling.name in ("h2", "h3", "table"):
                    break
                if sibling.name == "p":
                    text = _text_with_linebreaks(sibling, sep=" ")
                    if text:
                        parts.append(text)
            if parts:
                return clean_text(" ".join(parts))
    return ""


def extract_quickfacts(soup: BeautifulSoup) -> Tuple[str, str]:
    """Extract (sales_markets, primary_business_activity) from table.quickfacts."""
    sales_markets = ""
    primary_activity = ""

    for table in soup.select("table.quickfacts"):
        for row in table.select("tr"):
            th = row.find("th")
            td = row.find("td")
            if th is None or td is None:
                continue
            label = clean_text(th.get_text(" ", strip=True)).rstrip(":").lower()
            value = clean_text(td.get_text(" ", strip=True))
            if label == "sales markets" and not sales_markets:
                sales_markets = value
            elif label == "primary business activity" and not primary_activity:
                primary_activity = value

    return sales_markets, primary_activity


def extract_categories(soup: BeautifulSoup) -> str:
    """Extract full affiliated categories hierarchy from company-categories or quickfacts fallback."""
    groups: List[str] = []
    seen_groups: set[str] = set()

    for cat_block in soup.select("div.content-block.company-categories div.category"):
        top_link = cat_block.find("a", recursive=False)
        parent_name = clean_text(top_link.get_text(" ", strip=True)) if top_link else ""

        sub_names: List[str] = []
        seen_subs: set[str] = set()
        for sub_link in cat_block.select("ul.subcategories li a"):
            sub_text = clean_text(sub_link.get_text(" ", strip=True))
            if sub_text and sub_text.lower() not in seen_subs:
                seen_subs.add(sub_text.lower())
                sub_names.append(sub_text)

        if parent_name and sub_names:
            formatted = f"{parent_name}: {', '.join(sub_names)}"
        elif parent_name:
            formatted = parent_name
        elif sub_names:
            formatted = ", ".join(sub_names)
        else:
            continue

        key = formatted.lower()
        if key not in seen_groups:
            seen_groups.add(key)
            groups.append(formatted)

    if groups:
        return "; ".join(groups)

    # Fallback to summary categories in table.quickfacts when full section is absent
    quick_cats: List[str] = []
    seen_quick: set[str] = set()
    for link in soup.select("table.quickfacts td.category-list a"):
        classes = link.get("class") or []
        if "button-more-categories" in classes:
            continue
        name = clean_text(link.get_text(" ", strip=True))
        if name and name.lower() not in seen_quick:
            seen_quick.add(name.lower())
            quick_cats.append(name)
    return "; ".join(quick_cats)


def extract_events(soup: BeautifulSoup) -> str:
    """Extract upcoming and past events without duplicating sticky sidebar copies."""
    entries: List[str] = []
    seen: set[str] = set()

    for event_box in soup.select("div.event"):
        title_el = event_box.find("h3")
        title = clean_text(title_el.get_text(" ", strip=True)) if title_el else ""
        dates_el = event_box.select_one("span.event-dates")
        loc_el = event_box.select_one("span.event-location")
        stand_el = event_box.select_one("span.event-stand")

        meta_parts = [
            clean_text(el.get_text(" ", strip=True))
            for el in (dates_el, loc_el, stand_el)
            if el is not None and clean_text(el.get_text(" ", strip=True))
        ]
        if title and meta_parts:
            entry = f"{title} ({' | '.join(meta_parts)})"
        elif title:
            entry = title
        elif meta_parts:
            entry = " | ".join(meta_parts)
        else:
            continue

        key = entry.lower()
        if key not in seen:
            seen.add(key)
            entries.append(entry)

    if entries:
        return "; ".join(entries)

    # Fallback to sidebar events if main body div.event blocks are absent
    for side_event in soup.select("div.company-events div.company-event"):
        h4 = side_event.find("h4")
        p = side_event.find("p")
        title = clean_text(h4.get_text(" ", strip=True)) if h4 else ""
        dates = clean_text(p.get_text(" ", strip=True)) if p else ""
        entry = f"{title} ({dates})" if (title and dates) else (title or dates)
        if entry and entry.lower() not in seen:
            seen.add(entry.lower())
            entries.append(entry)

    return "; ".join(entries)


def extract_contact_info_from_modal(soup: BeautifulSoup) -> Dict[str, str]:
    """Extract unblurred Address, Email, Telephone, and Website from #company-information."""
    container = soup.select_one("#company-information .company-information") or soup.select_one("#company-information")
    if container is None:
        return {"address": "", "email": "", "telephone": "", "website": ""}

    # Address
    address_el = container.find("address")
    if address_el is None:
        addr_h3 = next(
            (h for h in container.find_all("h3") if clean_text(h.get_text()).lower() == "address"),
            None,
        )
        address_el = addr_h3.find_next_sibling() if addr_h3 else None
    raw_address = _text_with_linebreaks(address_el, sep=", ")
    address = clean_text(re.sub(r"(?:,\s*){2,}", ", ", raw_address)).strip(" ,")

    # Email
    email = ""
    mailto_link = container.select_one("a[href^='mailto:']")
    if mailto_link is not None:
        email = normalize_email(mailto_link.get("href")) or normalize_email(mailto_link.get_text(" ", strip=True))
    if not email:
        email_h3 = next(
            (h for h in container.find_all("h3") if clean_text(h.get_text()).lower() == "email"),
            None,
        )
        if email_h3 is not None:
            sib = email_h3.find_next_sibling()
            if sib is not None and sib.name != "h3":
                email = normalize_email(sib.get_text(" ", strip=True))

    # Telephone
    telephone = ""
    tel_link = container.select_one("a[href^='tel:']")
    if tel_link is not None:
        telephone = clean_text(tel_link.get_text(" ", strip=True))
        if not telephone:
            href_val = str(tel_link.get("href") or "")
            telephone = clean_text(href_val[4:] if href_val.lower().startswith("tel:") else href_val)
    if not telephone:
        tel_h3 = next(
            (h for h in container.find_all("h3") if clean_text(h.get_text()).lower() == "telephone"),
            None,
        )
        if tel_h3 is not None:
            sib = tel_h3.find_next_sibling()
            if sib is not None and sib.name not in ("h3", "ul"):
                telephone = clean_text(sib.get_text(" ", strip=True))

    # Website
    website = ""
    web_link = container.select_one("a.webLink")
    if web_link is not None:
        website = normalize_website_url(web_link.get("href")) or normalize_website_url(web_link.get_text(" ", strip=True))
    if not website:
        web_h3 = next(
            (h for h in container.find_all("h3") if clean_text(h.get_text()).lower() == "website"),
            None,
        )
        if web_h3 is not None:
            for sib in web_h3.find_next_siblings():
                if not isinstance(sib, Tag) or sib.name in ("h3", "ul"):
                    break
                if sib.name == "a":
                    website = normalize_website_url(sib.get("href")) or normalize_website_url(sib.get_text(" ", strip=True))
                    if website:
                        break

    return {
        "address": address,
        "email": email,
        "telephone": telephone,
        "website": website,
    }


def parse_company_detail_html(html: str, company_url: str, fallback_name: str = "") -> Dict[str, str]:
    """Parse all 10 mandatory company fields from a supplier profile HTML document."""
    soup = BeautifulSoup(html, "lxml")

    h1 = soup.select_one("div.company-profile h1") or soup.find("h1")
    company_name = normalize_company_name(h1.get_text(" ", strip=True)) if h1 else ""

    description = extract_company_description(soup)
    sales_markets, primary_activity = extract_quickfacts(soup)
    categories = extract_categories(soup)
    events = extract_events(soup)
    contact = extract_contact_info_from_modal(soup)

    record: Dict[str, str] = {
        "company_url": normalize_company_url(company_url) or clean_text(company_url),
        "company_name": company_name,
        "company_description": description,
        "sales_markets": sales_markets,
        "primary_business_activity": primary_activity,
        "categories": categories,
        "events": events,
        "address": contact["address"],
        "email": contact["email"],
        "telephone": contact["telephone"],
        "website": contact["website"],
        "extraction_status": "ok",
        "extraction_timestamp": utc_timestamp_iso(),
    }

    missing_optional = [field for field in DETAIL_MANDATORY_FIELDS if not record.get(field)]
    if missing_optional:
        record["extraction_status"] = f"partial_missing:{','.join(missing_optional)}"
    if not record["company_name"] and fallback_name:
        # Track missing detail title separately rather than silently pretending H1 existed
        record["extraction_status"] = "missing_company_name"

    return record


def deduplicate_detail_records(
    records: List[Dict[str, Any]],
    base_url: str = INGREDIENTS_URL,
) -> Tuple[List[Dict[str, str]], int]:
    """Clean and deduplicate extracted detail records by canonical company_url."""
    deduped: List[Dict[str, str]] = []
    index_by_url: Dict[str, int] = {}
    duplicates_removed = 0

    for item in records:
        canonical_url = normalize_company_url(item.get("company_url"), base_url=base_url)
        if not canonical_url:
            continue

        cleaned_row = {
            col: (
                ""
                if item.get(col) is None or str(item.get(col)).strip().lower() in ("nan", "none", "null")
                else clean_text(str(item.get(col)))
            )
            for col in DETAIL_CSV_COLUMNS
        }
        cleaned_row["company_url"] = canonical_url
        if cleaned_row["email"]:
            cleaned_row["email"] = normalize_email(cleaned_row["email"])
        if cleaned_row["website"]:
            cleaned_row["website"] = normalize_website_url(cleaned_row["website"]) or cleaned_row["website"]

        existing_idx = index_by_url.get(canonical_url)
        if existing_idx is None:
            index_by_url[canonical_url] = len(deduped)
            deduped.append(cleaned_row)
            continue

        duplicates_removed += 1
        existing = deduped[existing_idx]
        existing_score = sum(1 for f in DETAIL_MANDATORY_FIELDS if existing.get(f))
        incoming_score = sum(1 for f in DETAIL_MANDATORY_FIELDS if cleaned_row.get(f))
        if incoming_score > existing_score:
            deduped[existing_idx] = cleaned_row

    return deduped, duplicates_removed


def validate_detail_dataset(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate the Phase 3 raw company-detail dataset without fabricating missing fields."""
    seen_urls: set[str] = set()
    duplicate_urls: List[str] = []
    invalid_url_rows: List[str] = []
    missing_company_names = 0
    missing_by_field = {field: 0 for field in DETAIL_MANDATORY_FIELDS}

    for rec in records:
        url = normalize_company_url(rec.get("company_url"))
        ok_url, _ = is_valid_company_profile_url(url)
        if not ok_url:
            invalid_url_rows.append(str(rec.get("company_url") or ""))
        elif url in seen_urls:
            duplicate_urls.append(url)
        else:
            seen_urls.add(url)

        if not clean_text(str(rec.get("company_name") or "")):
            missing_company_names += 1

        for field in DETAIL_MANDATORY_FIELDS:
            val = rec.get(field)
            if val is None or not clean_text(str(val)) or str(val).strip().lower() in ("nan", "none"):
                missing_by_field[field] += 1

    is_valid = (
        len(records) > 0
        and not duplicate_urls
        and not invalid_url_rows
        and missing_company_names == 0
    )
    return {
        "is_valid": is_valid,
        "record_count": len(records),
        "unique_urls": len(seen_urls),
        "duplicate_url_count": len(duplicate_urls),
        "invalid_url_count": len(invalid_url_rows),
        "missing_company_names": missing_company_names,
        "missing_by_field": missing_by_field,
    }


def format_detail_extraction_report(stats: Dict[str, Any]) -> str:
    """Format concise Phase 3 extraction verification report."""
    missing = stats.get("missing_by_field") or {}
    missing_summary = ", ".join(f"{k}={v}" for k, v in missing.items()) if missing else "N/A"
    lines = [
        "=== Ingredients Network - Phase 3 Company Detail Extraction Report ===",
        f"Total input company URLs            : {stats.get('total_input_urls', 0)}",
        f"Resumed skipped profiles            : {stats.get('resumed_skipped', 0)}",
        f"Successfully extracted profiles     : {stats.get('succeeded', 0)}",
        f"Failed company profiles             : {stats.get('failed', 0)}",
        f"Retries performed                   : {stats.get('retries', 0)}",
        f"Duplicate records detected          : {stats.get('duplicates_detected', 0)}",
        f"Output CSV record count             : {stats.get('output_record_count', 0)}",
        f"Missing values by field             : {missing_summary}",
        f"Raw details CSV path                : {stats.get('details_csv_path', '')}",
        f"Extraction errors CSV path          : {stats.get('errors_csv_path', '')}",
    ]
    return "\n".join(lines)


class IngredientsScraper(BaseScraper):
    """Phase 2 scraper that discovers and validates all Ingredients Network supplier URLs."""

    SELECTORS = SELECTORS

    def __init__(
        self,
        base_url: str = INGREDIENTS_URL,
        output_filename: str = SUPPLIERS_RAW_FILENAME,
        errors_filename: str = DISCOVERY_ERRORS_FILENAME,
        details_filename: str = INGREDIENTS_RAW_FILENAME,
        detail_errors_filename: str = EXTRACTION_ERRORS_FILENAME,
        headless: bool = HEADLESS,
        timeout: int = TIMEOUT,
        max_pages: int = MAX_PAGES,
        max_retries: int = 3,
    ) -> None:
        super().__init__(
            name="ingredients_scraper",
            base_url=base_url,
            output_filename=output_filename,
            headless=headless,
            timeout=timeout,
            max_pages=max_pages,
        )
        self.errors_path = RAW_DIR / errors_filename
        self.details_path = RAW_DIR / details_filename
        self.detail_errors_path = RAW_DIR / detail_errors_filename
        self.max_retries = max_retries
        self.last_run_stats: Dict[str, Any] = {}
        self.last_detail_stats: Dict[str, Any] = {}

    def _load_existing_records(self) -> List[Dict[str, Any]]:
        """Load previously saved valid discovery records if the CSV exists."""
        if not self.output_path.exists():
            return []
        df = load_csv(self.output_path)
        if df.empty:
            return []
        records: List[Dict[str, Any]] = []
        for row in df.to_dict(orient="records"):
            valid_rec, _ = validate_and_clean_record(row, base_url=self.base_url)
            if valid_rec is not None:
                records.append(valid_rec)
        deduped, _ = deduplicate_company_records(records, base_url=self.base_url)
        return deduped

    def _load_existing_errors(self) -> List[Dict[str, str]]:
        """Load previously logged invalid discovery rows if diagnostic CSV exists."""
        if not self.errors_path.exists():
            return []
        df = load_csv(self.errors_path)
        if df.empty:
            return []
        errors: List[Dict[str, str]] = []
        for row in df.to_dict(orient="records"):
            errors.append(
                {
                    "company_name": normalize_company_name(row.get("company_name")),
                    "company_url": clean_text(str(row.get("company_url") or "")),
                    "source": normalize_company_name(row.get("source")) or DEFAULT_SOURCE,
                    "reason": clean_text(str(row.get("reason") or "")),
                    "discovery_timestamp": clean_text(str(row.get("discovery_timestamp") or "")),
                }
            )
        return errors

    def _save_records_csv(self, records: List[Dict[str, str]]) -> Path:
        """Persist validated, deduplicated discovery records in deterministic column order."""
        ordered = [
            {col: rec.get(col, "") for col in DISCOVERY_CSV_COLUMNS}
            for rec in records
        ]
        if not ordered:
            import pandas as pd

            return save_csv(pd.DataFrame(columns=DISCOVERY_CSV_COLUMNS), self.output_path)
        return save_csv(ordered, self.output_path)

    def _save_errors_csv(self, errors: List[Dict[str, str]]) -> Path:
        """Persist diagnostic validation failure entries to the errors CSV."""
        deduped: List[Dict[str, str]] = []
        seen_keys: set[Tuple[str, str, str]] = set()
        for err in errors:
            entry = {col: clean_text(str(err.get(col) or "")) for col in ERROR_CSV_COLUMNS}
            key = (entry["company_name"], entry["company_url"], entry["reason"])
            if key not in seen_keys:
                seen_keys.add(key)
                deduped.append(entry)

        if not deduped:
            import pandas as pd

            return save_csv(pd.DataFrame(columns=ERROR_CSV_COLUMNS), self.errors_path)
        return save_csv(deduped, self.errors_path)

    def save_raw(self, records: List[Dict[str, Any]]) -> Path:
        """Safely merge, validate, and save discovery records (preserving completeness)."""
        existing = self._load_existing_records()
        merged, _, _ = merge_company_records(existing, records, base_url=self.base_url)
        saved_path = self._save_records_csv(merged)
        self.logger.info("Saved %d unique supplier URLs to %s", len(merged), saved_path)
        return saved_path

    def _dismiss_cookie_banner(self, page: Page) -> bool:
        """Click Accept all / Reject all on the asynchronous cookie consent banner if visible."""
        try:
            buttons = page.locator(self.SELECTORS["cookie_buttons"])
            count = buttons.count()
            for idx in range(count):
                btn = buttons.nth(idx)
                if btn.is_visible():
                    btn.click(timeout=3000)
                    self.logger.info("Dismissed cookie consent banner.")
                    page.wait_for_timeout(250)
                    return True
        except Exception as exc:
            self.logger.debug("Cookie consent check ignored: %s", exc)
        return False

    def _goto_with_retries(self, page: Page, url: str) -> None:
        """Navigate to a URL with bounded retries for transient network interruptions."""
        last_exc: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=self.timeout)
                return
            except Exception as exc:
                last_exc = exc
                self.logger.warning(
                    "Navigation attempt %d/%d failed for %s: %s",
                    attempt,
                    self.max_retries,
                    url,
                    exc,
                )
                if attempt < self.max_retries:
                    page.wait_for_timeout(1000 * attempt)
        raise RuntimeError(f"Failed to navigate to {url} after {self.max_retries} attempts") from last_exc

    def navigate_to_suppliers_results(self, page: Page, json_stats: Dict[str, Any]) -> Optional[int]:
        """Follow the homepage search workflow, select Suppliers filter, and return reported count."""
        self._goto_with_retries(page, self.base_url)
        page.wait_for_selector(self.SELECTORS["search_form"], state="visible", timeout=self.timeout)
        page.wait_for_selector(self.SELECTORS["search_submit"], state="visible", timeout=self.timeout)
        self._dismiss_cookie_banner(page)

        search_input = page.locator(self.SELECTORS["search_input"]).first
        if search_input.count() == 0:
            raise RuntimeError("Homepage search input selector not found.")
        submit_btn = page.locator(self.SELECTORS["search_submit"]).first

        navigated = False
        for attempt in range(1, self.max_retries + 1):
            self._dismiss_cookie_banner(page)
            try:
                with page.expect_navigation(
                    url="**/searchresults46v2.jsp*",
                    timeout=self.timeout,
                    wait_until="domcontentloaded",
                ):
                    submit_btn.click(timeout=5000)
                navigated = True
                break
            except Exception as exc:
                self.logger.warning(
                    "Search submit attempt %d/%d failed: %s",
                    attempt,
                    self.max_retries,
                    exc,
                )
                if "searchresults46v2.jsp" in page.url:
                    navigated = True
                    break
                if attempt < self.max_retries:
                    page.wait_for_timeout(750 * attempt)

        if not navigated:
            raise RuntimeError("Homepage search submission did not navigate to search results page.")

        page.wait_for_selector(self.SELECTORS["filter_container"], state="visible", timeout=self.timeout)
        page.wait_for_selector(self.SELECTORS["type_accordion"], state="visible", timeout=self.timeout)
        page.wait_for_selector(self.SELECTORS["result_cards"], state="visible", timeout=self.timeout)

        # Wait briefly for search46json.jsp to hydrate live facets and counts before expanding Type
        for _ in range(30):
            if json_stats.get("loaded"):
                break
            page.wait_for_timeout(250)
        page.wait_for_timeout(400)

        self._dismiss_cookie_banner(page)

        type_accordion = page.locator(self.SELECTORS["type_accordion"]).first
        type_options = page.locator(self.SELECTORS["type_options"]).first
        if not type_options.is_visible():
            type_accordion.click(timeout=5000)

        page.wait_for_selector(self.SELECTORS["suppliers_label"], state="visible", timeout=self.timeout)
        suppliers_label = page.locator(self.SELECTORS["suppliers_label"]).first
        label_text = suppliers_label.inner_text()
        reported_count = extract_count_from_label(label_text)
        self.logger.info("Type filter option found: '%s' (parsed count=%s)", clean_text(label_text), reported_count)

        # Select the checkbox inside the Suppliers label (handles both hydrated value='1' and SSR value='0')
        checkbox = page.locator(self.SELECTORS["suppliers_checkbox_in_label"]).first
        if checkbox.count() == 0:
            checkbox = page.locator(self.SELECTORS["suppliers_checkbox_legacy"]).first
        if checkbox.count() == 0:
            raise RuntimeError("Suppliers checkbox element could not be located inside #more_Type.")

        if not checkbox.is_checked():
            suppliers_label.click(timeout=5000)

        page.wait_for_function(
            """
            (sel) => {
                const cards = Array.from(document.querySelectorAll(sel));
                if (!cards.length) return false;
                const allHydrated = cards.every(el => el.querySelector('a') && el.querySelector('h3'));
                const allCompany = cards.every(el => el.querySelector('div.result.result_company'));
                return allHydrated && allCompany;
            }
            """,
            arg=self.SELECTORS["result_cards"],
            timeout=self.timeout,
        )
        return reported_count

    def _wait_for_cards_hydrated(self, page: Page, expected_min_count: int = 1) -> None:
        """Wait until result containers exist and every rendered card's async JSON template has loaded."""
        page.wait_for_function(
            """
            ({ sel, minCount }) => {
                const cards = Array.from(document.querySelectorAll(sel));
                if (cards.length < minCount) return false;
                return cards.every(el => {
                    const box = el.querySelector('div.result');
                    const link = el.querySelector('a');
                    const title = el.querySelector('h3');
                    return Boolean(box && link && link.getAttribute('href') && title && title.innerText.trim());
                });
            }
            """,
            arg={"sel": self.SELECTORS["result_cards"], "minCount": expected_min_count},
            timeout=min(self.timeout, 15000),
        )

    def _extract_rendered_cards(self, page: Page) -> List[Dict[str, Any]]:
        """Read all currently rendered search result cards from the DOM."""
        return page.evaluate(EXTRACT_CARDS_JS, self.SELECTORS["result_cards"])

    def _click_show_more_with_retries(
        self,
        page: Page,
        before_count: int,
        stats: Dict[str, Any],
    ) -> Tuple[bool, int]:
        """Click Show More Results with bounded retries; return (has_more_loaded, after_count)."""
        btn = page.locator(self.SELECTORS["show_more_btn"]).first
        if btn.count() == 0 or not btn.is_visible():
            return False, before_count

        for attempt in range(1, self.max_retries + 1):
            self._dismiss_cookie_banner(page)
            try:
                btn = page.locator(self.SELECTORS["show_more_btn"]).first
                if btn.count() == 0 or not btn.is_visible():
                    return False, page.locator(self.SELECTORS["result_cards"]).count()

                btn.scroll_into_view_if_needed(timeout=5000)
                btn.click(timeout=5000)

                page.wait_for_function(
                    "(arg) => document.querySelectorAll(arg.sel).length > arg.prev",
                    arg={"sel": self.SELECTORS["result_cards"], "prev": before_count},
                    timeout=min(self.timeout, 10000),
                )
                after_count = page.locator(self.SELECTORS["result_cards"]).count()
                self._wait_for_cards_hydrated(page, expected_min_count=after_count)
                return after_count > before_count, after_count
            except PlaywrightTimeoutError as exc:
                current_count = page.locator(self.SELECTORS["result_cards"]).count()
                if current_count > before_count:
                    # Cards loaded even if per-card template wait hit edge timing
                    try:
                        self._wait_for_cards_hydrated(page, expected_min_count=current_count)
                    except Exception:
                        pass
                    return True, current_count

                btn_still_visible = btn.count() > 0 and btn.is_visible()
                if not btn_still_visible:
                    return False, current_count

                if attempt < self.max_retries:
                    stats["pagination_retries"] += 1
                    self.logger.warning(
                        "Pagination click attempt %d/%d timed out at %d cards; retrying (%s).",
                        attempt,
                        self.max_retries,
                        before_count,
                        exc,
                    )
                    page.wait_for_timeout(1000 * attempt)
                else:
                    stats["pagination_failures"] += 1
                    self.logger.error(
                        "Pagination click exhausted %d retries at %d cards.",
                        self.max_retries,
                        before_count,
                    )
                    return False, current_count
            except Exception as exc:
                if attempt < self.max_retries:
                    stats["pagination_retries"] += 1
                    self.logger.warning(
                        "Pagination click error on attempt %d/%d at %d cards: %s",
                        attempt,
                        self.max_retries,
                        before_count,
                        exc,
                    )
                    page.wait_for_timeout(1000 * attempt)
                else:
                    stats["pagination_failures"] += 1
                    self.logger.error(
                        "Pagination failed permanently after %d retries: %s",
                        self.max_retries,
                        exc,
                    )
                    return False, page.locator(self.SELECTORS["result_cards"]).count()

        return False, before_count

    def process_batch_records(
        self,
        raw_cards: List[Dict[str, Any]],
        existing_records: List[Dict[str, Any]],
        existing_errors: List[Dict[str, str]],
        seen_card_keys: set[str],
        source: str = DEFAULT_SOURCE,
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], Dict[str, int]]:
        """Clean, validate, deduplicate, and incrementally persist a batch of extracted cards."""
        batch_valid: List[Dict[str, str]] = []
        batch_errors: List[Dict[str, str]] = []
        raw_discovered = 0
        duplicates_in_batch = 0
        batch_urls_seen: set[str] = set()

        for idx, card in enumerate(raw_cards):
            card_key = clean_text(str(card.get("dom_id") or "")) or (
                f"{clean_text(str(card.get('company_url') or ''))}::{clean_text(str(card.get('company_name') or ''))}::{idx}"
            )
            if card_key in seen_card_keys:
                continue
            seen_card_keys.add(card_key)
            raw_discovered += 1

            enriched = {
                **card,
                "source": card.get("source") or source,
                "discovery_timestamp": card.get("discovery_timestamp") or utc_timestamp_iso(),
            }
            valid_rec, err_rec = validate_and_clean_record(enriched, base_url=self.base_url, default_source=source)
            if err_rec is not None:
                batch_errors.append(err_rec)
                continue

            assert valid_rec is not None
            if valid_rec["company_url"] in batch_urls_seen:
                duplicates_in_batch += 1
                continue
            batch_urls_seen.add(valid_rec["company_url"])
            batch_valid.append(valid_rec)

        merged_records, newly_added, merge_dupes = merge_company_records(
            existing_records, batch_valid, base_url=self.base_url
        )
        all_errors = existing_errors + batch_errors

        if batch_valid or not self.output_path.exists():
            self._save_records_csv(merged_records)
        if batch_errors or not self.errors_path.exists():
            self._save_errors_csv(all_errors)

        batch_stats = {
            "raw_discovered": raw_discovered,
            "valid_in_batch": len(batch_valid),
            "newly_added": newly_added,
            "duplicates_removed": duplicates_in_batch + merge_dupes,
            "invalid_in_batch": len(batch_errors),
        }
        return merged_records, all_errors, batch_stats

    def run_paginated_collection(
        self,
        fetch_batch: Callable[[int], Tuple[List[Dict[str, Any]], bool]],
        initial_existing: Optional[List[Dict[str, Any]]] = None,
        initial_errors: Optional[List[Dict[str, str]]] = None,
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], Dict[str, Any]]:
        """Generic testable pagination loop coordinating incremental validation and loop guards."""
        records: List[Dict[str, Any]] = list(initial_existing or [])
        errors: List[Dict[str, str]] = list(initial_errors or [])
        seen_card_keys: set[str] = set()

        total_raw = 0
        total_dupes = 0
        total_invalid = 0
        batches_processed = 0
        stagnant_batches = 0

        for batch_index in range(max(1, self.max_pages)):
            cards, has_more = fetch_batch(batch_index)

            records, errors, bstats = self.process_batch_records(
                cards, records, errors, seen_card_keys
            )
            batches_processed += 1
            total_raw += bstats["raw_discovered"]
            total_dupes += bstats["duplicates_removed"]
            total_invalid += bstats["invalid_in_batch"]

            if batch_index > 0 and bstats["newly_added"] == 0:
                stagnant_batches += 1
            else:
                stagnant_batches = 0

            if not has_more:
                break
            if stagnant_batches >= 2:
                self.logger.warning(
                    "Stopping pagination after %d repeated stagnant batches.", stagnant_batches
                )
                break

        summary = {
            "pagination_batches_processed": batches_processed,
            "total_raw_records_discovered": total_raw,
            "total_unique_company_urls": len(records),
            "duplicate_records_removed": total_dupes,
            "invalid_records": total_invalid,
        }
        return records, errors, summary

    def scrape(self) -> List[Dict[str, Any]]:
        """Discover all supplier company URLs via search, Type=Suppliers filter, and pagination."""
        existing_records = self._load_existing_records()
        existing_errors = self._load_existing_errors()
        seen_card_keys: set[str] = set()

        json_stats: Dict[str, Any] = {
            "loaded": False,
            "json_url": None,
            "json_total_count": None,
            "json_company_count": None,
            "json_product_count": None,
        }
        run_stats: Dict[str, Any] = {
            "website_reported_supplier_count": None,
            "initial_result_count": 0,
            "pagination_batches_processed": 0,
            "total_raw_records_discovered": 0,
            "total_unique_company_urls": len(existing_records),
            "duplicate_records_removed": 0,
            "invalid_records": 0,
            "pagination_retries": 0,
            "pagination_failures": 0,
            "json_company_count": None,
            "json_total_count": None,
            "output_csv_path": str(self.output_path),
            "errors_csv_path": str(self.errors_path),
        }

        browser: Optional[Any] = None
        try:
            with self.create_browser() as browser:
                assert browser.page is not None
                page = browser.page

                def on_response(resp) -> None:
                    if "search46json.jsp" not in resp.url:
                        return
                    try:
                        payload = resp.json()
                    except Exception:
                        return
                    results = payload.get("results", []) if isinstance(payload, dict) else []
                    json_stats["loaded"] = True
                    json_stats["json_url"] = resp.url
                    json_stats["json_total_count"] = len(results)
                    json_stats["json_company_count"] = sum(
                        1 for r in results if r.get("type") == "company"
                    )
                    json_stats["json_product_count"] = sum(
                        1 for r in results if r.get("type") == "product"
                    )

                page.on("response", on_response)

                reported_count = self.navigate_to_suppliers_results(page, json_stats)
                run_stats["website_reported_supplier_count"] = reported_count
                run_stats["json_company_count"] = json_stats["json_company_count"]
                run_stats["json_total_count"] = json_stats["json_total_count"]

                self._wait_for_cards_hydrated(page, expected_min_count=1)
                initial_cards = self._extract_rendered_cards(page)
                run_stats["initial_result_count"] = len(initial_cards)

                existing_records, existing_errors, bstats = self.process_batch_records(
                    initial_cards, existing_records, existing_errors, seen_card_keys
                )
                run_stats["pagination_batches_processed"] = 1
                run_stats["total_raw_records_discovered"] += bstats["raw_discovered"]
                run_stats["duplicate_records_removed"] += bstats["duplicates_removed"]
                run_stats["invalid_records"] += bstats["invalid_in_batch"]

                self.logger.info(
                    "Initial batch 1: rendered=%d | newly_added=%d | total_unique=%d",
                    len(initial_cards),
                    bstats["newly_added"],
                    len(existing_records),
                )

                while run_stats["pagination_batches_processed"] < self.max_pages:
                    before_count = page.locator(self.SELECTORS["result_cards"]).count()
                    has_more, after_count = self._click_show_more_with_retries(
                        page, before_count, run_stats
                    )
                    if not has_more:
                        self.logger.info(
                            "Pagination complete after %d batches (%d rendered cards).",
                            run_stats["pagination_batches_processed"],
                            after_count,
                        )
                        break

                    cards = self._extract_rendered_cards(page)
                    existing_records, existing_errors, bstats = self.process_batch_records(
                        cards, existing_records, existing_errors, seen_card_keys
                    )
                    run_stats["pagination_batches_processed"] += 1
                    run_stats["total_raw_records_discovered"] += bstats["raw_discovered"]
                    run_stats["duplicate_records_removed"] += bstats["duplicates_removed"]
                    run_stats["invalid_records"] += bstats["invalid_in_batch"]

                    self.logger.info(
                        "Batch %d: rendered=%d -> %d | newly_added=%d | total_unique=%d | dupes=%d | invalid=%d",
                        run_stats["pagination_batches_processed"],
                        before_count,
                        len(cards),
                        bstats["newly_added"],
                        len(existing_records),
                        bstats["duplicates_removed"],
                        bstats["invalid_in_batch"],
                    )
        except Exception as exc:
            self.logger.exception("Error during supplier discovery (preserving incremental progress): %s", exc)
            # Ensure incremental progress collected so far is safely persisted
            self._save_records_csv(
                [r for r in existing_records if isinstance(r, dict)]
            )
            self._save_errors_csv(existing_errors)
            raise
        finally:
            run_stats["total_unique_company_urls"] = len(existing_records)

        validation = validate_discovery_dataset(existing_records)
        reported = run_stats["website_reported_supplier_count"]
        json_comp = run_stats["json_company_count"]
        unique_count = len(existing_records)

        if reported is not None and unique_count == reported and validation["is_valid"]:
            if json_comp is not None and json_comp == unique_count:
                run_stats["completeness_assessment"] = (
                    f"Complete for the Homepage Search -> Suppliers flow: {unique_count}/{reported} "
                    f"rendered suppliers captured (matches JSON company count {json_comp}; "
                    "note separate Featured Suppliers feed lists 297 companies)."
                )
            else:
                run_stats["completeness_assessment"] = (
                    f"Matched website-reported Suppliers filter count ({unique_count}/{reported}), "
                    f"while JSON reported {json_comp}."
                )
        else:
            run_stats["completeness_assessment"] = (
                f"Collected {unique_count} unique company URLs vs reported={reported}, "
                f"json_company_count={json_comp}, dataset_valid={validation['is_valid']}."
            )

        self.last_run_stats = {
            **run_stats,
            "validation": validation,
            "json_url": json_stats.get("json_url"),
            "json_product_count": json_stats.get("json_product_count"),
        }
        return existing_records

    def _load_existing_detail_records(self, details_path: Optional[Path] = None) -> List[Dict[str, str]]:
        """Load previously extracted company detail records for safe resume/deduplication."""
        target = details_path or self.details_path
        if not target.exists():
            return []
        df = load_csv(target)
        if df.empty:
            return []
        deduped, _ = deduplicate_detail_records(df.to_dict(orient="records"), base_url=self.base_url)
        return deduped

    def _load_existing_detail_errors(self, errors_path: Optional[Path] = None) -> List[Dict[str, Any]]:
        """Load existing extraction error rows if present."""
        target = errors_path or self.detail_errors_path
        if not target.exists():
            return []
        df = load_csv(target)
        if df.empty:
            return []
        rows: List[Dict[str, Any]] = []
        for row in df.to_dict(orient="records"):
            rows.append(
                {
                    "company_url": clean_text(str(row.get("company_url") or "")),
                    "company_name": clean_text(str(row.get("company_name") or "")),
                    "failed_field": clean_text(str(row.get("failed_field") or "")),
                    "error_reason": clean_text(str(row.get("error_reason") or "")),
                    "attempt_count": int(row.get("attempt_count") or 1),
                }
            )
        return rows

    def _save_detail_records_csv(
        self, records: List[Dict[str, Any]], details_path: Optional[Path] = None
    ) -> Path:
        """Persist cleaned, deduplicated company details in deterministic column order."""
        target = details_path or self.details_path
        deduped, _ = deduplicate_detail_records(records, base_url=self.base_url)
        if not deduped:
            import pandas as pd

            return save_csv(pd.DataFrame(columns=DETAIL_CSV_COLUMNS), target)
        ordered = [{col: rec.get(col, "") for col in DETAIL_CSV_COLUMNS} for rec in deduped]
        return save_csv(ordered, target)

    def _save_detail_errors_csv(
        self, errors: List[Dict[str, Any]], errors_path: Optional[Path] = None
    ) -> Path:
        """Persist extraction error diagnostic entries."""
        target = errors_path or self.detail_errors_path
        deduped: List[Dict[str, Any]] = []
        seen_urls: Dict[str, int] = {}
        for err in errors:
            entry = {
                "company_url": clean_text(str(err.get("company_url") or "")),
                "company_name": clean_text(str(err.get("company_name") or "")),
                "failed_field": clean_text(str(err.get("failed_field") or "")),
                "error_reason": clean_text(str(err.get("error_reason") or "")),
                "attempt_count": int(err.get("attempt_count") or 1),
            }
            url_key = entry["company_url"]
            if url_key in seen_urls:
                deduped[seen_urls[url_key]] = entry
            else:
                seen_urls[url_key] = len(deduped)
                deduped.append(entry)

        if not deduped:
            import pandas as pd

            return save_csv(pd.DataFrame(columns=DETAIL_ERROR_CSV_COLUMNS), target)
        return save_csv(deduped, target)

    def _reveal_contact_modal(self, page: Page) -> Tuple[bool, str]:
        """Click the visible Contact Information link and wait for #company-information."""
        triggers = page.locator(self.SELECTORS["contact_modal_trigger"])
        visible_trigger: Optional[Locator] = None
        for idx in range(triggers.count()):
            candidate = triggers.nth(idx)
            try:
                if candidate.is_visible():
                    visible_trigger = candidate
                    break
            except Exception:
                continue

        if visible_trigger is None:
            # Profiles without a contact trigger may genuinely omit public contact info
            has_dom_modal = page.locator(self.SELECTORS["contact_modal"]).count() > 0
            return True, "dom_modal_only" if has_dom_modal else "no_contact_section"

        try:
            self._dismiss_cookie_banner(page)
            visible_trigger.scroll_into_view_if_needed(timeout=4000)
            visible_trigger.click(timeout=5000)
            page.wait_for_selector(self.SELECTORS["contact_modal"], state="visible", timeout=5000)
            return True, "modal_opened"
        except Exception as exc:
            # If the modal DOM already holds content even though UI toggle stalled, surface clearly
            return False, f"Failed opening contact modal: {exc}"

    def _close_contact_modal(self, page: Page) -> None:
        """Close #company-information modal cleanly if open."""
        try:
            close_btn = page.locator(self.SELECTORS["contact_modal_close"]).first
            if close_btn.count() > 0 and close_btn.is_visible():
                close_btn.click(timeout=2000)
        except Exception:
            pass

    def extract_company_detail(
        self,
        page: Page,
        company_url: str,
        expected_name: str = "",
    ) -> Tuple[Optional[Dict[str, str]], Optional[Dict[str, Any]], int]:
        """Navigate to a company detail page, open contact modal, and extract all 10 fields."""
        last_field = "navigation"
        last_reason = "Unknown extraction failure"
        attempts_used = 0

        for attempt in range(1, self.max_retries + 1):
            attempts_used = attempt
            try:
                page.goto(company_url, wait_until="domcontentloaded", timeout=self.timeout)
                self._dismiss_cookie_banner(page)
                page.wait_for_selector(
                    self.SELECTORS["detail_company_name"],
                    state="visible",
                    timeout=min(self.timeout, 15000),
                )
                # Allow any immediate post-domcontentloaded scripts to settle cleanly
                page.wait_for_timeout(150)

                modal_ok, modal_note = self._reveal_contact_modal(page)
                if not modal_ok:
                    last_field = "contact_modal"
                    last_reason = modal_note
                    if attempt < self.max_retries:
                        self.logger.warning(
                            "Retry %d/%d for %s (%s): %s",
                            attempt,
                            self.max_retries,
                            company_url,
                            last_field,
                            last_reason,
                        )
                        page.wait_for_timeout(1000 * attempt)
                        continue
                    break

                html = page.content()
                self._close_contact_modal(page)

                record = parse_company_detail_html(
                    html, company_url=company_url, fallback_name=expected_name
                )
                if not record["company_name"]:
                    last_field = "company_name"
                    last_reason = "Extracted company_name (div.company-profile h1) is empty"
                    if attempt < self.max_retries:
                        page.wait_for_timeout(1000 * attempt)
                        continue
                    break

                if expected_name:
                    exp_norm = normalize_company_name(expected_name).lower()
                    got_norm = record["company_name"].lower()
                    if exp_norm and got_norm and exp_norm != got_norm and exp_norm not in got_norm and got_norm not in exp_norm:
                        self.logger.warning(
                            "Name mismatch for %s: discovery=%r vs detail=%r",
                            company_url,
                            expected_name,
                            record["company_name"],
                        )

                if modal_note == "no_contact_section":
                    record["extraction_status"] = f"{record['extraction_status']}|no_contact_modal"

                return record, None, max(0, attempts_used - 1)
            except Exception as exc:
                last_field = "page_load"
                last_reason = clean_text(str(exc))
                if attempt < self.max_retries:
                    self.logger.warning(
                        "Attempt %d/%d failed for %s: %s",
                        attempt,
                        self.max_retries,
                        company_url,
                        last_reason,
                    )
                    page.wait_for_timeout(1000 * attempt)

        error_entry = {
            "company_url": company_url,
            "company_name": normalize_company_name(expected_name),
            "failed_field": last_field,
            "error_reason": last_reason,
            "attempt_count": attempts_used,
        }
        return None, error_entry, max(0, attempts_used - 1)

    def _load_discovery_inputs(self, input_path: Path) -> Tuple[List[Dict[str, str]], int]:
        """Load and deduplicate Phase 2 discovered company URLs for detail scraping."""
        df = load_csv(input_path)
        if df.empty:
            return [], 0
        deduped, dupes_removed = deduplicate_company_records(
            df.to_dict(orient="records"), base_url=self.base_url
        )
        return deduped, dupes_removed

    def scrape_details(
        self,
        input_filename: str = SUPPLIERS_RAW_FILENAME,
        details_filename: Optional[str] = None,
        detail_errors_filename: Optional[str] = None,
        limit: Optional[int] = None,
        force: bool = False,
    ) -> List[Dict[str, Any]]:
        """Extract all 10 company fields for every unique URL in ingredients_company_urls.csv."""
        input_path = RAW_DIR / input_filename
        details_path = RAW_DIR / details_filename if details_filename else self.details_path
        errors_path = RAW_DIR / detail_errors_filename if detail_errors_filename else self.detail_errors_path

        targets, input_dupes = self._load_discovery_inputs(input_path)
        if limit is not None:
            targets = targets[:limit]

        existing_records = [] if force else self._load_existing_detail_records(details_path)
        existing_errors = [] if force else self._load_existing_detail_errors(errors_path)

        records_by_url: Dict[str, Dict[str, str]] = {
            rec["company_url"]: rec for rec in existing_records if rec.get("company_name")
        }
        completed_urls = set(records_by_url.keys())
        pending_targets = [t for t in targets if t["company_url"] not in completed_urls]
        resumed_skipped = len(targets) - len(pending_targets)

        succeeded_in_session = 0
        failed_in_session = 0
        retries_in_session = 0
        session_errors: Dict[str, Dict[str, Any]] = {
            err["company_url"]: err
            for err in existing_errors
            if err.get("company_url") and err["company_url"] not in completed_urls
        }

        self.logger.info(
            "Starting Phase 3 detail extraction: total_inputs=%d | already_completed=%d | pending=%d",
            len(targets),
            resumed_skipped,
            len(pending_targets),
        )

        # Ensure output CSV files exist cleanly even if all targets are already resumed
        self._save_detail_records_csv(list(records_by_url.values()), details_path)
        self._save_detail_errors_csv(list(session_errors.values()), errors_path)

        if pending_targets:
            try:
                with self.create_browser() as browser:
                    assert browser.page is not None
                    page = browser.page

                    for idx, target in enumerate(pending_targets, start=1):
                        url = target["company_url"]
                        expected_name = target["company_name"]
                        remaining = len(pending_targets) - idx

                        self.logger.info(
                            "Extracting [%d/%d pending | total %d]: %s (%s)",
                            idx,
                            len(pending_targets),
                            len(targets),
                            expected_name,
                            url,
                        )
                        record, err_entry, retries_used = self.extract_company_detail(
                            page, url, expected_name=expected_name
                        )
                        retries_in_session += retries_used

                        if record is not None:
                            records_by_url[record["company_url"]] = record
                            session_errors.pop(record["company_url"], None)
                            succeeded_in_session += 1
                            self._save_detail_records_csv(list(records_by_url.values()), details_path)
                            self._save_detail_errors_csv(list(session_errors.values()), errors_path)
                        else:
                            failed_in_session += 1
                            if err_entry is not None:
                                session_errors[url] = err_entry
                            self._save_detail_errors_csv(list(session_errors.values()), errors_path)
                            self.logger.error(
                                "Failed profile [%d/%d]: %s | reason=%s",
                                idx,
                                len(pending_targets),
                                url,
                                err_entry.get("error_reason") if err_entry else "unknown",
                            )

                        if idx % 10 == 0 or remaining == 0:
                            self.logger.info(
                                "Progress checkpoint: total_targets=%d | completed=%d | session_ok=%d | failed=%d | retries=%d | remaining=%d",
                                len(targets),
                                len(records_by_url),
                                succeeded_in_session,
                                len(session_errors),
                                retries_in_session,
                                remaining,
                            )

                        # Polite delay between company detail pages to avoid bursting requests
                        page.wait_for_timeout(150)
            except Exception as exc:
                self.logger.exception("Interrupted during detail extraction (progress saved): %s", exc)
                self._save_detail_records_csv(list(records_by_url.values()), details_path)
                self._save_detail_errors_csv(list(session_errors.values()), errors_path)
                raise

        final_records = list(records_by_url.values())
        self._save_detail_records_csv(final_records, details_path)
        self._save_detail_errors_csv(list(session_errors.values()), errors_path)

        validation = validate_detail_dataset(final_records)
        self.last_detail_stats = {
            "total_input_urls": len(targets),
            "resumed_skipped": resumed_skipped,
            "succeeded": len(final_records),
            "succeeded_in_session": succeeded_in_session,
            "failed": len(session_errors),
            "failed_in_session": failed_in_session,
            "retries": retries_in_session,
            "duplicates_detected": input_dupes + validation["duplicate_url_count"],
            "output_record_count": len(final_records),
            "missing_by_field": validation["missing_by_field"],
            "validation": validation,
            "details_csv_path": str(details_path),
            "errors_csv_path": str(errors_path),
        }
        return final_records

    def fetch_search_metadata(
        self,
        output_filename: str = SEARCH_METADATA_FILENAME,
    ) -> Path:
        """Capture verbatim search46json.jsp taxonomy/count payload via homepage search workflow."""
        target_path = RAW_DIR / output_filename
        captured: Dict[str, Any] = {}
        homepage_summary = ""

        with self.create_browser() as browser:
            assert browser.page is not None
            page = browser.page

            def on_response(resp) -> None:
                if "search46json.jsp" not in resp.url:
                    return
                try:
                    payload = resp.json()
                    if isinstance(payload, dict) and payload.get("results"):
                        captured["source_url"] = resp.url
                        captured["status"] = resp.status
                        captured["payload"] = payload
                except Exception:
                    pass

            page.on("response", on_response)
            self._goto_with_retries(page, self.base_url)
            page.wait_for_selector(self.SELECTORS["search_submit"], state="visible", timeout=self.timeout)
            self._dismiss_cookie_banner(page)

            try:
                body_text = page.locator("body").inner_text(timeout=3000)
                match = re.search(
                    r"Over\s+[\d,]+\s+products\s+from\s+more\s+than\s+[\d,]+\s+suppliers",
                    body_text,
                    flags=re.IGNORECASE,
                )
                if match:
                    homepage_summary = clean_text(match.group(0))
            except Exception:
                pass

            submit_btn = page.locator(self.SELECTORS["search_submit"]).first
            for attempt in range(1, self.max_retries + 1):
                self._dismiss_cookie_banner(page)
                try:
                    with page.expect_navigation(
                        url="**/searchresults46v2.jsp*",
                        timeout=self.timeout,
                        wait_until="domcontentloaded",
                    ):
                        submit_btn.click(timeout=5000)
                    break
                except Exception as exc:
                    self.logger.warning(
                        "Search metadata submit attempt %d/%d failed: %s",
                        attempt,
                        self.max_retries,
                        exc,
                    )
                    if "searchresults46v2.jsp" in page.url:
                        break
                    if attempt < self.max_retries:
                        page.wait_for_timeout(750 * attempt)

            page.wait_for_selector(self.SELECTORS["filter_container"], state="visible", timeout=self.timeout)
            for _ in range(30):
                if "payload" in captured:
                    break
                page.wait_for_timeout(250)

            if "payload" not in captured:
                raise RuntimeError("Did not capture search46json.jsp response payload.")

            snapshot = {
                "source_url": captured["source_url"],
                "page_url": page.url,
                "status": captured["status"],
                "captured_at": utc_timestamp_iso(),
                "homepage_summary_text": homepage_summary,
                "search_json": captured["payload"],
            }

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        self.logger.info(
            "Saved search taxonomy metadata (%d results) to %s",
            len(captured["payload"].get("results", [])),
            target_path,
        )
        return target_path


def main() -> None:
    """CLI entrypoint supporting discovery, detail extraction, and search metadata snapshot."""
    parser = argparse.ArgumentParser(description="Ingredients Network Scraper (Phases 2-5)")
    parser.add_argument(
        "--mode",
        choices=("discovery", "details", "search-metadata", "all"),
        default="details",
        help="Execution stage: discovery (Phase 2), details (Phase 3), or all.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional cap on number of detail profiles to scrape.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-extract company details even if already present in ingredients_raw.csv.",
    )
    args = parser.parse_args()

    scraper = IngredientsScraper()
    if args.mode in ("discovery", "all"):
        records = scraper.scrape()
        print(format_discovery_report(scraper.last_run_stats))
        scraper.logger.info(
            "Discovery validation passed=%s (%d unique URLs)",
            scraper.last_run_stats.get("validation", {}).get("is_valid"),
            len(records),
        )

    if args.mode in ("search-metadata",):
        meta_path = scraper.fetch_search_metadata()
        print(f"Saved search metadata snapshot to: {meta_path}")

    if args.mode in ("details", "all"):
        detail_records = scraper.scrape_details(limit=args.limit, force=args.force)
        print(format_detail_extraction_report(scraper.last_detail_stats))
        scraper.logger.info(
            "Detail extraction finished (%d records saved, valid=%s)",
            len(detail_records),
            scraper.last_detail_stats.get("validation", {}).get("is_valid"),
        )


if __name__ == "__main__":
    main()
