"""FastAPI read-only dashboard API for the Relu data extraction challenge."""

import os
import re
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

BASE_DIR = Path(__file__).resolve().parent.parent
APP_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "")

DATASETS = {
    "disney": {
        "table": "disney_cruises",
        "order": "cruise_title.asc",
        "search_columns": [
            "product_id", "cruise_title", "destination_itinerary",
            "departure_port", "ships",
        ],
    },
    "ingredients": {
        "table": "ingredients_companies",
        "order": "company_name.asc",
        "search_columns": [
            "company_name", "company_description", "sales_markets",
            "primary_business_activity", "categories",
        ],
    },
}

app = FastAPI(
    title="Relu Data Explorer API",
    description="Read-only API for the Disney Cruise and Ingredients Network datasets.",
    version="1.0.0",
)

app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")


def _supabase_headers() -> dict[str, str]:
    if not SUPABASE_URL or not SUPABASE_ANON_KEY:
        raise HTTPException(
            status_code=503,
            detail=(
                "Supabase is not configured. Add SUPABASE_URL and "
                "SUPABASE_ANON_KEY to the project-root .env file."
            ),
        )
    headers = {
        "apikey": SUPABASE_ANON_KEY,
        "Accept": "application/json",
        "Prefer": "count=exact",
    }
    # Legacy anon keys are JWTs and can also be sent as Bearer tokens.
    # New sb_publishable_* keys belong in the apikey header only.
    if not SUPABASE_ANON_KEY.startswith("sb_publishable_"):
        headers["Authorization"] = f"Bearer {SUPABASE_ANON_KEY}"
    return headers


def _count_from_response(response: httpx.Response) -> int:
    content_range = response.headers.get("content-range", "")
    match = re.search(r"/(\d+)$", content_range)
    return int(match.group(1)) if match else 0


def _safe_search_term(value: str) -> str:
    # Remove PostgREST filter syntax characters; keep ordinary company/cruise text.
    cleaned = re.sub(r"[^A-Za-z0-9 .@&+-]", " ", value)
    return " ".join(cleaned.split())[:100]


def _fetch_dataset(
    dataset: str,
    *,
    limit: int,
    offset: int,
    search: str | None,
) -> dict[str, Any]:
    config = DATASETS[dataset]
    params: dict[str, str | int] = {
        "select": "*",
        "order": config["order"],
        "limit": limit,
        "offset": offset,
    }

    term = _safe_search_term(search or "")
    if term:
        pattern = f"*{term}*"
        filters = ",".join(
            f"{column}.ilike.{pattern}" for column in config["search_columns"]
        )
        params["or"] = f"({filters})"

    url = f"{SUPABASE_URL}/rest/v1/{config['table']}"
    try:
        response = httpx.get(
            url,
            params=params,
            headers=_supabase_headers(),
            timeout=25.0,
        )
        response.raise_for_status()
    except HTTPException:
        raise
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            detail = (
                "Supabase denied this read. Check that the Data API is enabled "
                "and that the table has a SELECT policy for the anon role."
            )
        else:
            detail = f"Supabase returned HTTP {status} while reading {config['table']}."
        raise HTTPException(status_code=502, detail=detail) from exc
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=502,
            detail="Could not connect to Supabase. Check the project URL and network.",
        ) from exc

    return {
        "dataset": dataset,
        "total": _count_from_response(response),
        "limit": limit,
        "offset": offset,
        "data": response.json(),
    }


@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(APP_DIR / "static" / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "relu-data-explorer"}


@app.get("/api/summary")
def summary() -> dict[str, Any]:
    disney = _fetch_dataset("disney", limit=1, offset=0, search=None)
    ingredients = _fetch_dataset("ingredients", limit=1, offset=0, search=None)
    return {
        "disney_cruises": disney["total"],
        "ingredients_companies": ingredients["total"],
        "total_records": disney["total"] + ingredients["total"],
    }


@app.get("/api/data/{dataset}")
def read_data(
    dataset: str,
    limit: int = Query(default=10, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None, max_length=150),
) -> dict[str, Any]:
    if dataset not in DATASETS:
        raise HTTPException(
            status_code=404,
            detail="Unknown dataset. Use 'disney' or 'ingredients'.",
        )
    return _fetch_dataset(dataset, limit=limit, offset=offset, search=search)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.getenv("APP_PORT", "8000")))
