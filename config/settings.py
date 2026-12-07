
from pathlib import Path

# Project directory
BASE_DIR = Path(__file__).resolve().parent.parent

# Website URLs
DISNEY_URL = "https://disneycruise.disney.go.com/en-in/"
INGREDIENTS_URL = "https://www.ingredientsnetwork.com/"

# Data directories
RAW_DIR = BASE_DIR / "data" / "raw"
PROCESSED_DIR = BASE_DIR / "data" / "processed"

# Scraping configuration
HEADLESS = False
TIMEOUT = 30000
MAX_PAGES = 35

# Create directories if missing
RAW_DIR.mkdir(parents=True, exist_ok=True)
PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
