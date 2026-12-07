"""Command-line entry point for the relu-data-extraction pipelines."""

import argparse
import sys
from pathlib import Path
from typing import Dict, Optional, Sequence

if __package__ in (None, ""):
    project_root = Path(__file__).resolve().parent
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

from config.settings import BASE_DIR, HEADLESS, MAX_PAGES, PROCESSED_DIR, RAW_DIR, TIMEOUT
from processors.analyzer import DataAnalyzer, print_disney_validation_report
from scrapers.disney_scraper import DisneyScraper
from scrapers.ingredients_scraper import IngredientsScraper
from utils.csv_handler import load_csv
from utils.logger import get_logger

DISNEY_RAW_PATH = RAW_DIR / "disney_raw.csv"
DISNEY_RESULTS_PATH = PROCESSED_DIR / "disney_results.csv"
DISNEY_REFERENCE_RESULTS_PATH = PROCESSED_DIR / "disney_reference_results.csv"
DISNEY_REPORT_PATH = BASE_DIR / "reports" / "disney_analysis_report.txt"

INGREDIENTS_RAW_PATH = RAW_DIR / "ingredients_raw.csv"
INGREDIENTS_METADATA_PATH = RAW_DIR / "ingredients_search_metadata.json"
INGREDIENTS_RESULTS_PATH = PROCESSED_DIR / "ingredients_results.csv"
INGREDIENTS_QUALITY_REPORT_PATH = BASE_DIR / "reports" / "ingredients_data_quality_report.txt"
INGREDIENTS_REPORT_PATH = BASE_DIR / "reports" / "ingredients_analysis_report.txt"
INGREDIENTS_ANALYSIS_CSV_PATH = PROCESSED_DIR / "ingredients_analysis_results.csv"


def run_disney_pipeline(
    *,
    process_only: bool = False,
    headless: bool = HEADLESS,
    timeout: int = TIMEOUT,
    max_pages: int = MAX_PAGES,
    limit: Optional[int] = None,
) -> bool:
    """Execute the Disney Cruise scraping (optional), cleaning, validation, and analysis flow."""
    logger = get_logger("main")
    analyzer = DataAnalyzer()

    if not process_only:
        logger.info(
            "Starting Disney Cruise scraper (headless=%s, timeout=%s, max_pages=%s, limit=%s)...",
            headless,
            timeout,
            max_pages,
            limit,
        )
        scraper = DisneyScraper(headless=headless, timeout=timeout, max_pages=max_pages)
        records = scraper.scrape(limit=limit)
        logger.info("Disney Cruise scraping completed (%d unique records).", len(records))
    else:
        logger.info("Skipping scraping (--process-only); using raw file: %s", DISNEY_RAW_PATH)
        if not DISNEY_RAW_PATH.exists() or load_csv(DISNEY_RAW_PATH).empty:
            logger.error("Raw Disney dataset not found or empty: %s", DISNEY_RAW_PATH)
            return False

    logger.info("Running Disney Cruise cleaning and validation...")
    metrics = analyzer.run_disney_cleaning_pipeline(
        raw_path=DISNEY_RAW_PATH,
        output_path=DISNEY_RESULTS_PATH,
    )
    print_disney_validation_report(metrics)

    if not metrics["is_valid"]:
        logger.warning("Disney Cruise validation reported issues; check report above.")

    logger.info("Generating Disney Cruise analytical report...")
    analyzer.generate_disney_analysis_report(
        results_path=DISNEY_RESULTS_PATH,
        report_path=DISNEY_REPORT_PATH,
    )
    analyzer.export_disney_reference_csv(
        results_path=DISNEY_RESULTS_PATH,
        output_path=DISNEY_REFERENCE_RESULTS_PATH,
    )
    return bool(metrics["is_valid"])


def run_ingredients_pipeline(
    *,
    process_only: bool = False,
    headless: bool = HEADLESS,
    timeout: int = TIMEOUT,
    max_pages: int = MAX_PAGES,
    limit: Optional[int] = None,
) -> bool:
    """Execute the Ingredients Network scraping (optional), cleaning, validation, and analysis flow."""
    logger = get_logger("main")
    analyzer = DataAnalyzer()

    if not process_only:
        logger.info(
            "Starting Ingredients Network scraper (headless=%s, timeout=%s, max_pages=%s, limit=%s)...",
            headless,
            timeout,
            max_pages,
            limit,
        )
        scraper = IngredientsScraper(headless=headless, timeout=timeout, max_pages=max_pages)
        discovered = scraper.scrape()
        logger.info("Ingredients Network supplier discovery completed (%d unique URLs).", len(discovered))
        scraper.fetch_search_metadata()
        logger.info("Ingredients Network search metadata captured: %s", INGREDIENTS_METADATA_PATH)
        details = scraper.scrape_details(limit=limit)
        logger.info("Ingredients Network profile extraction completed (%d records).", len(details))
    else:
        logger.info(
            "Skipping Ingredients scraping (--process-only); checking raw inputs: %s and %s",
            INGREDIENTS_RAW_PATH,
            INGREDIENTS_METADATA_PATH,
        )
        if not INGREDIENTS_RAW_PATH.exists() or load_csv(INGREDIENTS_RAW_PATH).empty:
            logger.error("Raw Ingredients dataset not found or empty: %s", INGREDIENTS_RAW_PATH)
            return False
        if not INGREDIENTS_METADATA_PATH.exists() or INGREDIENTS_METADATA_PATH.stat().st_size == 0:
            logger.error("Ingredients search metadata snapshot not found or empty: %s", INGREDIENTS_METADATA_PATH)
            return False

    logger.info("Running Ingredients Network cleaning and validation...")
    clean_metrics = analyzer.run_ingredients_cleaning_pipeline(
        raw_path=INGREDIENTS_RAW_PATH,
        output_path=INGREDIENTS_RESULTS_PATH,
        report_path=INGREDIENTS_QUALITY_REPORT_PATH,
    )
    print(clean_metrics["report_text"])

    if not clean_metrics.get("is_valid"):
        logger.warning("Ingredients Network validation reported issues; check report above.")

    logger.info("Generating Ingredients Network analytical report...")
    analyzer.generate_ingredients_analysis_report(
        results_path=INGREDIENTS_RESULTS_PATH,
        metadata_path=INGREDIENTS_METADATA_PATH,
        report_path=INGREDIENTS_REPORT_PATH,
        csv_output_path=INGREDIENTS_ANALYSIS_CSV_PATH,
    )
    return bool(clean_metrics.get("is_valid"))


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser with config-driven defaults."""
    parser = argparse.ArgumentParser(
        description="Relu Consultancy Data Extraction Challenge runner."
    )
    parser.add_argument(
        "--target",
        choices=("disney", "ingredients", "all"),
        default="disney",
        help="Pipeline objective to run (default: disney).",
    )
    parser.add_argument(
        "--process-only",
        "--skip-scrape",
        action="store_true",
        dest="process_only",
        help="Run cleaning, validation, and analysis on existing raw data without scraping.",
    )
    parser.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=HEADLESS,
        help=f"Run Playwright browser in headless mode (default from settings: {HEADLESS}).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=TIMEOUT,
        help=f"Playwright timeout in milliseconds (default from settings: {TIMEOUT}).",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=MAX_PAGES,
        help=f"Maximum pagination batches to traverse (default from settings: {MAX_PAGES}).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional cap on number of cruise cards or supplier profiles to extract during scraping.",
    )
    return parser


def _print_execution_summary(results: Dict[str, bool], process_only: bool) -> None:
    """Print a concise CLI execution summary covering every requested pipeline."""
    mode = "process-only" if process_only else "full-scrape+process"
    print("\n============================================================")
    print(f"Pipeline Execution Summary ({mode})")
    print("============================================================")
    for name, passed in results.items():
        status = "PASSED" if passed else "FAILED"
        print(f"  - {name}: {status}")
    overall = "PASSED" if results and all(results.values()) else "FAILED"
    print(f"Overall Status: {overall}")
    print("============================================================")


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point returning process exit code."""
    logger = get_logger("main")
    parser = build_parser()
    args = parser.parse_args(argv)

    results: Dict[str, bool] = {}

    if args.target in ("disney", "all"):
        try:
            results["disney"] = run_disney_pipeline(
                process_only=args.process_only,
                headless=args.headless,
                timeout=args.timeout,
                max_pages=args.max_pages,
                limit=args.limit,
            )
        except FileNotFoundError as exc:
            logger.error("Disney required input file missing: %s", exc)
            results["disney"] = False
        except Exception as exc:
            logger.exception("Disney pipeline execution failed: %s", exc)
            results["disney"] = False

    if args.target in ("ingredients", "all"):
        try:
            results["ingredients"] = run_ingredients_pipeline(
                process_only=args.process_only,
                headless=args.headless,
                timeout=args.timeout,
                max_pages=args.max_pages,
                limit=args.limit,
            )
        except FileNotFoundError as exc:
            logger.error("Ingredients required input file missing: %s", exc)
            results["ingredients"] = False
        except Exception as exc:
            logger.exception("Ingredients pipeline execution failed: %s", exc)
            results["ingredients"] = False

    _print_execution_summary(results, process_only=args.process_only)
    return 0 if results and all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
