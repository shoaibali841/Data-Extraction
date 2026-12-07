# Relu Consultancy — Data Extraction Engineer Hiring Challenge

End-to-end data extraction, cleaning, validation, and analytical reporting pipelines for **both** challenge objectives:

1. **Objective 1 — Disney Cruise Line** (`https://disneycruise.disney.go.com/en-in/`)
2. **Objective 2 — Ingredients Network** (`https://www.ingredientsnetwork.com/`)

---

## Project Architecture

```text
relu-data-extraction/
├── main.py                              # Unified CLI runner for both pipelines (--target disney|ingredients|all)
├── requirements.txt                     # Python dependencies
├── .env.example                         # Environment variable defaults
├── config/
│   └── settings.py                      # Central URLs, paths, timeouts, pagination settings
├── scrapers/
│   ├── base_scraper.py                  # Shared Playwright/HTTP lifecycle, retries, helpers
│   ├── disney_scraper.py                # Objective 1 scraper (150 itineraries, 860 sailings)
│   └── ingredients_scraper.py           # Objective 2 discovery, metadata capture, detail extraction (243 suppliers)
├── processors/
│   ├── cleaner.py                       # Objective-specific cleaning & normalization
│   ├── validator.py                     # Schema, uniqueness, format, and integrity validation
│   └── analyzer.py                      # Analytical Q&A calculations, reports, and PDF-aligned CSV export
├── utils/
│   ├── browser.py                       # Playwright browser/page context management
│   ├── csv_handler.py                   # UTF-8-SIG CSV load/save utilities
│   ├── helpers.py                       # Text normalization, URL canonicalization, parsing helpers
│   └── logger.py                        # Structured console + rotating file logging
├── data/
│   ├── raw/                             # Raw immutable extraction snapshots (CSV & JSON metadata)
│   └── processed/                       # Cleaned result CSVs and structured analytical CSV
├── reports/                             # Generated validation & analytical text reports
├── tests/                               # Unit & CLI integration test suite
└── submission/                          # Self-contained deliverable bundle + Google Colab notebook
```

---

## Setup & Installation

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
playwright install chromium
```

Optional environment overrides (`.env.example`):

- `HEADLESS=False`
- `TIMEOUT=30000`
- `MAX_PAGES=35`
- `LOG_LEVEL=INFO`

---

## CLI Execution (`main.py`)

Both pipelines share a unified entry point (`main.py`) with non-zero exit codes (`1`) whenever required inputs are missing or validation fails:

```bash
# Re-run cleaning, validation, companion exports, and all 10 analytical answers from raw snapshots (no network requests)
python main.py --target all --process-only

# Run individual objectives in process-only mode (alias: --skip-scrape)
python main.py --target disney --process-only
python main.py --target ingredients --process-only

# Run full live scraping + cleaning + analysis (optional --headless / --limit / --max-pages / --timeout)
python main.py --target disney --headless --max-pages 35
python main.py --target ingredients --headless
python main.py --target all --headless
```

### Key CLI Flags

| Flag | Default | Description |
|---|---|---|
| `--target` | `disney` | Select `disney`, `ingredients`, or `all` |
| `--process-only` / `--skip-scrape` | `False` | Skip live scraping and run cleaning, validation, and analysis on saved raw files |
| `--headless` / `--no-headless` | `HEADLESS` (`False`) | Run Playwright Chromium headlessly or visually |
| `--timeout` | `TIMEOUT` (`30000`) | Playwright timeout in milliseconds |
| `--max-pages` | `MAX_PAGES` (`35`) | Maximum pagination batches to traverse |
| `--limit` | `None` | Optional cap on scraped cruise cards / supplier profiles |

---

## Output Datasets & Reports

### Objective 1: Disney Cruise Line

- Raw snapshot: `data/raw/disney_raw.csv` (`150` unique cruise itineraries, `860` sailing dates)
- Cleaned itinerary dataset: `data/processed/disney_results.csv` (`150` rows, `18` columns — preserves aggregated `sailing_dates` and `stateroom_prices`, plus numeric INR/USD price columns)
- PDF-reference companion dataset: `data/processed/disney_reference_results.csv` (`860` sailing rows expanded with columns `Product ID, Title, Ship, Departing From, Duration, Destination, Itinerary, Date Range, Weekday Range, Interior Price, Oceanview Price, Balcony Price, Suite Price, Booking URL, Bonuses`)
- Report: `reports/disney_analysis_report.txt`

### Objective 2: Ingredients Network

- Discovered URLs: `data/raw/ingredients_company_urls.csv` (`243` canonical supplier URLs)
- Search index snapshot: `data/raw/ingredients_search_metadata.json` (`4,244` indexed items from `search46json.jsp`: `4,001` products + `243` suppliers)
- Raw profiles: `data/raw/ingredients_raw.csv` (`243` unique profiles, all 10 mandatory contact/profile fields)
- Cleaned dataset: `data/processed/ingredients_results.csv` (`243` unique profiles)
- Analytical results CSV: `data/processed/ingredients_analysis_results.csv` (`5` structured Q&A rows)
- Reports: `reports/ingredients_data_quality_report.txt`, `reports/ingredients_analysis_report.txt`

---

## Verified Analytical Results (All 10 Questions)

### Objective 1 — Disney Cruise Line

| # | Question | Answer | Methodology |
|---:|---|---:|---|
| 1 | Total cruises with Pacific as a destination | **2** (`5` sailing dates) | Case-insensitive `'pacific'` match in `destination_itinerary` / `sailing_locations` |
| 2 | Total cruises | **150** itineraries (**860** booking dates) | Distinct `cruise_details_url` records (`sum(booking_dates_count) = 860`) |
| 3 | Total holiday cruises | **58** (`158` sailing dates) | Regex (`merrytime\|halloween\|holiday\|christmas\|thanksgiving\|new[ _-]*year`) across `cruise_title`, `product_id`, `cruise_details_url`, `special_offers` (`37` Very Merrytime + `21` Halloween on the High Seas) |
| 4 | Cruises offering more than 2 dates for booking | **58** (`744` sailing dates) | Numeric filter `booking_dates_count > 2` |
| 5 | Cruises departing from Miami or London | **0** (`Miami: 0`, `London: 0`) | Word-boundary regex (`\bmiami\b`, `\blondon\b`) on `departure_port` |

### Objective 2 — Ingredients Network

| # | Question | Answer | Source & Methodology |
|---:|---|---:|---|
| 1 | How many total ingredients are there? | **2,546** | Distinct `type == "product"` records matching any of the 529 facet bits under `Ingredients` in `search46json.jsp` (excludes `195` company profiles; `2,741` incl. companies) |
| 2 | How many total finished products are there? | **862** | Distinct `type == "product"` records matching any of the 33 facet bits under `Finished Products` in `search46json.jsp` (excludes `194` company profiles; `1,056` incl. companies) |
| 3 | How many companies have herbs and spices? | **24** | Distinct canonical `company_url` rows in `ingredients_results.csv` matching exact category tokens `'Herbs, Spices'`, `'Herbs'`, or `'Spices'` (verified `24` on live website Suppliers facet) |
| 4 | How many companies have physical delivery formats? | **62** | Distinct canonical `company_url` rows matching `'Physical Formats'` or its 17 child physical format subcategories (excluding `'Dosage Formats'`; verified `62` on live website Suppliers facet) |
| 5 | How many companies are in Cognitive & Mental Health? | **62** | Distinct canonical `company_url` rows matching exact token `'Cognitive & Mental Health'` (verified `62` on live website Suppliers facet) |

---

## Known Website & Data Limitations

- **Disney API Pagination Cap:** Requesting up to `--max-pages 35` yields **30 live API pages** (`150` unique itineraries / `860` sailing dates) available on `disneycruise.disney.go.com/en-in/` at extraction time.
- **Disney Roundtrip Itineraries Without Port Stops:** Two Singapore itineraries (`3_singapore`, `4_singapore`) legitimately have empty `sailing_locations` / `Itinerary` because they have no intermediate ports of call.
- **Ingredients Network Public Search Index vs Homepage Banner:** The website banner states *"Over 62,000 products from more than 5,000 suppliers"*, whereas the public `search46json.jsp` search index exposes **4,001 product listings** and **243 supplier profiles**. Questions 1 and 2 report the verifiable public search-index distinct counts (**2,546** and **862**) explicitly scoped to `search46json.jsp`.
- **Ingredients Network Profile Completeness & Upstream Artifacts:** Out of `243` suppliers, `91` have all 10 mandatory fields populated and `152` are partial (`19` profiles omit category affiliations; `99` omit telephone; `50` omit email; `55` omit website). All `243` unique suppliers are retained without dropping rows. Upstream anomalies preserved and logged in `reports/ingredients_data_quality_report.txt`: one multi-URL website string (`Tiba Starch & Glucose Manufacturing Co.`) and one Unicode replacement character `\ufffd` present in the source page for `ARMOR PROTEINES`.

---

## Testing

Run the full automated unit and CLI integration test suite:

```bash
python -m unittest discover -s tests -v
```

Verify Python bytecode compilation:

```bash
python -m compileall main.py config scrapers processors utils tests
```

---

## Google Colab & Submission Package

A clean standalone bundle is prepared in `submission/` containing `Relu_Data_Extraction_Challenge.ipynb`, `main.py`, `requirements.txt`, `README.md`, cleaned result CSVs, analytical reports, and all required modules/raw datasets.

To run the notebook in Google Colab:
1. Open [Google Colab](https://colab.research.google.com/) and upload `submission/Relu_Data_Extraction_Challenge.ipynb`.
2. Either upload the `submission/` folder contents to Google Drive / Colab session files (`/content/submission`) or clone this repository into Colab.
3. Run all notebook cells sequentially to install lightweight analysis dependencies (`pandas`, `beautifulsoup4`, `lxml`), execute cleaning/validation on both raw datasets via `processors/analyzer.py`, preview the CSV deliverables, and display all 10 analytical answers.
4. Set Colab notebook sharing to **Anyone with the link can view** when copying the URL for submission.

---

## Optional Bonus — Supabase Persistence & Web Dashboard

The optional dashboard is included in `app/`:

- `app/main.py` — FastAPI API and Supabase REST integration
- `app/static/index.html` — responsive dashboard for both datasets
- `SUPABASE_URL` and `SUPABASE_ANON_KEY` are read from the root `.env` file
- The application uses the Supabase public/anon key and the two read-only `SELECT` RLS policies. Do **not** use or expose a service-role/secret key.

### Configure and run locally

1. Create a `.env` file in the project root (same level as `main.py`) using `.env.example`.
2. Set `SUPABASE_URL` to the Supabase Project URL.
3. Set `SUPABASE_ANON_KEY` to the Supabase publishable/anon key from Project Settings → API Keys.
4. Install the added dependencies:

```bash
pip install -r requirements.txt
```

5. Start the dashboard from the project root:

```bash
uvicorn app.main:app --reload
```

6. Open `http://127.0.0.1:8000`.

### API endpoints

- `GET /health` — service health
- `GET /api/summary` — exact record counts for both tables
- `GET /api/data/disney?limit=10&offset=0&search=bahamian`
- `GET /api/data/ingredients?limit=10&offset=0&search=vitamins`

The API is read-only and supports server-side search and pagination. The dashboard displays the records dynamically from Supabase; it does not read local CSV files.
