"""CSV reading and writing helpers using pandas."""

from pathlib import Path
from typing import Any, Dict, List, Union

import pandas as pd


def save_csv(
    records: Union[List[Dict[str, Any]], pd.DataFrame],
    file_path: Union[str, Path],
    index: bool = False,
) -> Path:
    """Persist a list of dicts or DataFrame to a UTF-8 CSV file."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    df = records if isinstance(records, pd.DataFrame) else pd.DataFrame(records)
    df.to_csv(path, index=index, encoding="utf-8-sig")
    return path


def load_csv(file_path: Union[str, Path]) -> pd.DataFrame:
    """Load a CSV file into a pandas DataFrame, returning empty DataFrame if empty."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"CSV file not found: {path}")
    if path.stat().st_size == 0:
        return pd.DataFrame()
    try:
        return pd.read_csv(path, encoding="utf-8-sig")
    except pd.errors.EmptyDataError:
        return pd.DataFrame()
