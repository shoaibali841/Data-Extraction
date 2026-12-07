"""General-purpose text, timing, and filename helpers."""

import random
import re
import time
from typing import Optional


def clean_text(value: Optional[str]) -> str:
    """Collapse consecutive whitespace and strip leading/trailing spaces."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def sanitize_filename(name: str, replacement: str = "_") -> str:
    """Replace filesystem-unsafe characters in a filename stem."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', replacement, name.strip())
    return cleaned or "unnamed"


def random_delay(min_seconds: float = 1.0, max_seconds: float = 3.0) -> float:
    """Sleep for a uniform random interval between min_seconds and max_seconds."""
    delay = random.uniform(min_seconds, max_seconds)
    time.sleep(delay)
    return delay
