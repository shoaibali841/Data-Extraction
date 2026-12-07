"""Unit tests for Phase 5 Ingredients Network analytical calculations."""

import json
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from processors.analyzer import (
    DataAnalyzer,
    compute_website_product_totals,
    count_companies_cognitive_mental_health,
    count_companies_herbs_and_spices,
    count_companies_physical_delivery_formats,
    extract_ingredients_category_tokens,
    parse_ingredients_category_groups,
)
from utils.csv_handler import load_csv, save_csv


def _company_row(url: str, name: str, categories: object = "", desc: str = "", **extra):
    return {
        "company_url": url,
        "company_name": name,
        "company_description": desc,
        "categories": categories,
        "sales_markets": "Asia",
        "primary_business_activity": "Supplier",
        "events": "",
        "address": "123 Street",
        "email": "",
        "telephone": "",
        "website": "",
        "extraction_status": "ok",
        "extraction_timestamp": "2026-12-05T00:00:00+00:00",
        **extra,
    }


class TestIngredientsAnalysis(unittest.TestCase):
    def test_distinct_company_counting_case_insensitive_and_duplicates(self) -> None:
        df = pd.DataFrame(
            [
                _company_row(
                    "http://ingredientsnetwork.com/alpha-comp1.html?ref=1",
                    "Alpha",
                    categories="HERBS, SPICES: Herbs, Spices; Herbs, Spices",
                ),
                _company_row(
                    "https://www.ingredientsnetwork.com/alpha-comp1.html#top",
                    "Alpha Duplicate URL",
                    categories="Herbs, Spices",
                ),
                _company_row(
                    "https://www.ingredientsnetwork.com/beta-comp2.html",
                    "Beta Leaf Only",
                    categories="Botanicals; Spices",
                ),
                _company_row(
                    "https://www.ingredientsnetwork.com/gamma-comp3.html",
                    "Gamma Desc Only",
                    categories="Vitamins, Minerals",
                    desc="We supply herbs and spices and cognitive & mental health extracts.",
                ),
            ]
        )
        res = count_companies_herbs_and_spices(df)
        self.assertEqual(res["count"], 2)
        self.assertEqual(
            res["matched_company_urls"],
            [
                "https://www.ingredientsnetwork.com/alpha-comp1.html",
                "https://www.ingredientsnetwork.com/beta-comp2.html",
            ],
        )

    def test_parent_subcategory_and_dosage_vs_physical_exclusion(self) -> None:
        df = pd.DataFrame(
            [
                _company_row(
                    "https://www.ingredientsnetwork.com/phys1-comp10.html",
                    "Phys Parent",
                    categories="Physical Formats: Ground, Liquid, Powdered",
                ),
                _company_row(
                    "https://www.ingredientsnetwork.com/phys2-comp11.html",
                    "Phys Leaf Only",
                    categories="Dried - freeze dried",
                ),
                _company_row(
                    "https://www.ingredientsnetwork.com/dosage-comp12.html",
                    "Dosage Only",
                    categories="Dosage Formats: Capsules, Liquids, Powders",
                    desc="Offers physical formats in brochures only.",
                ),
                _company_row(
                    "https://www.ingredientsnetwork.com/cog1-comp13.html",
                    "Cog Co",
                    categories="cognitive & mental health; Immune Support",
                ),
            ]
        )
        phys = count_companies_physical_delivery_formats(df)
        self.assertEqual(phys["count"], 2)
        cog = count_companies_cognitive_mental_health(df)
        self.assertEqual(cog["count"], 1)

    def test_empty_categories_and_parsing_helpers(self) -> None:
        self.assertEqual(parse_ingredients_category_groups(None), [])
        self.assertEqual(parse_ingredients_category_groups(pd.NA), [])
        self.assertEqual(extract_ingredients_category_tokens("   "), set())

        empty_df = pd.DataFrame(
            [
                _company_row("https://www.ingredientsnetwork.com/e1-comp1.html", "E1", categories=None),
                _company_row("https://www.ingredientsnetwork.com/e2-comp2.html", "E2", categories=""),
            ]
        )
        self.assertEqual(count_companies_herbs_and_spices(empty_df)["count"], 0)
        self.assertEqual(count_companies_physical_delivery_formats(empty_df)["count"], 0)
        self.assertEqual(count_companies_cognitive_mental_health(empty_df)["count"], 0)

    def test_separation_of_companies_ingredients_and_finished_products(self) -> None:
        mixed_df = pd.DataFrame(
            [
                _company_row(
                    "https://www.ingredientsnetwork.com/real-co-comp1.html",
                    "Real Supplier",
                    categories="Herbs, Spices",
                ),
                _company_row(
                    "https://www.ingredientsnetwork.com/item-prod999.html",
                    "Product Link Mistakenly Included",
                    categories="Herbs, Spices",
                ),
                _company_row(
                    "https://www.ingredientsnetwork.com/tagged-prod-comp2.html",
                    "Typed As Product",
                    categories="Herbs, Spices",
                    record_type="product",
                ),
            ]
        )
        self.assertEqual(count_companies_herbs_and_spices(mixed_df)["count"], 1)

    def test_website_product_totals_bitmask_parsing(self) -> None:
        synthetic_meta = {
            "source_url": "https://www.ingredientsnetwork.com/live/search/search46json.jsp",
            "homepage_summary_text": "Over 62,000 products",
            "search_json": {
                "facets": [
                    {"title": "Type", "filters": [{"name": "Products", "value": 0}, {"name": "Suppliers", "value": 1}]},
                    {
                        "title": "Ingredients",
                        "filters": [
                            {"name": "Botanicals", "value": 2},
                            {"name": "Herbs, Spices", "value": 3},
                        ],
                    },
                    {
                        "title": "Finished Products",
                        "filters": [
                            {"name": "Dietary supplements", "value": 4},
                        ],
                    },
                    {
                        "title": "Delivery Formats",
                        "filters": [{"name": "Physical Formats", "value": 5}],
                    },
                    {
                        "title": "Health &amp; Wellness",
                        "filters": [{"name": "Cognitive &amp; Mental Health", "value": 6}],
                    },
                ],
                "results": [
                    # Bit indices: 0=prod,1=comp,2=botanicals,3=herbs,4=dietary_supp,5=phys,6=cog
                    # Product 1: tagged Botanicals + Herbs (counts ONCE as 1 ingredient)
                    {"type": "product", "id": 1, "filterVal": "1011000"},
                    # Product 2: tagged Herbs AND Dietary supplements (counts in BOTH Q1 and Q2, overlap=1)
                    {"type": "product", "id": 2, "filterVal": "1001100"},
                    # Product 3: tagged Dietary supplements only (Finished product only)
                    {"type": "product", "id": 3, "filterVal": "1000100"},
                    # Product 4: tagged only Cognitive & Mental Health (neither ingredient nor finished product)
                    {"type": "product", "id": 4, "filterVal": "1000001"},
                    # Company 10: tagged Herbs + Dietary + Physical + Cognitive (MUST NOT count in Q1 or Q2)
                    {"type": "company", "id": 10, "filterVal": "0101111"},
                ],
            },
        }
        totals = compute_website_product_totals(synthetic_meta)
        self.assertEqual(totals["total_ingredients"], 2)
        self.assertEqual(totals["total_finished_products"], 2)
        self.assertEqual(totals["dual_tagged_product_overlap"], 1)
        self.assertEqual(totals["other_or_untagged_products"], 1)
        self.assertEqual(totals["ingredients_company_count"], 1)
        self.assertEqual(totals["finished_products_company_count"], 1)
        self.assertEqual(
            totals["website_company_facet_cross_check"],
            {"herbs_and_spices": 1, "physical_formats": 1, "cognitive_and_mental_health": 1},
        )

    def test_reproducibility_of_analysis_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            csv_in = tmp_path / "ingredients_results.csv"
            meta_in = tmp_path / "ingredients_search_metadata.json"
            rep_out = tmp_path / "report.txt"
            csv_out = tmp_path / "analysis.csv"

            save_csv(
                [
                    _company_row(
                        "https://www.ingredientsnetwork.com/a-comp1.html",
                        "A",
                        categories="Herbs, Spices; Physical Formats: Ground; Cognitive & Mental Health",
                    ),
                    _company_row(
                        "https://www.ingredientsnetwork.com/b-comp2.html",
                        "B",
                        categories="Dosage Formats: Capsules",
                    ),
                ],
                csv_in,
            )
            meta_in.write_text(
                json.dumps(
                    {
                        "source_url": "https://example.test/search46json.jsp",
                        "homepage_summary_text": "Synthetic",
                        "search_json": {
                            "facets": [
                                {"title": "Ingredients", "filters": [{"name": "Botanicals", "value": 0}]},
                                {"title": "Finished Products", "filters": [{"name": "Supplements", "value": 1}]},
                            ],
                            "results": [
                                {"type": "product", "id": 1, "filterVal": "10"},
                                {"type": "product", "id": 2, "filterVal": "01"},
                                {"type": "company", "id": 9, "filterVal": "11"},
                            ],
                        },
                    }
                ),
                encoding="utf-8",
            )

            analyzer = DataAnalyzer()
            res1 = analyzer.generate_ingredients_analysis_report(csv_in, meta_in, rep_out, csv_out)
            res2 = analyzer.generate_ingredients_analysis_report(csv_in, meta_in, rep_out, csv_out)

            self.assertEqual(res1["report_text"], res2["report_text"])
            out_df = load_csv(csv_out)
            self.assertEqual(len(out_df), 5)
            self.assertEqual(out_df["answer"].tolist(), [1, 1, 1, 1, 1])


if __name__ == "__main__":
    unittest.main()
