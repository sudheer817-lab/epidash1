from __future__ import annotations
from datetime import date, datetime
import numpy as np
import pandas as pd


def to_py(o):
    """Recursively convert numpy/pandas objects to JSON-safe Python (NaN -> None)."""
    if o is None or o is pd.NaT:
        return None
    if isinstance(o, dict):
        return {str(k): to_py(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [to_py(v) for v in o]
    if isinstance(o, (bool, np.bool_)):
        return bool(o)
    if isinstance(o, (int, np.integer)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return None if (np.isnan(o) or np.isinf(o)) else float(o)
    if isinstance(o, pd.Timestamp):
        return o.strftime("%Y-%m-%d")
    if isinstance(o, datetime):
        return o.isoformat(timespec="seconds")
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, (np.ndarray, pd.Series)):
        return [to_py(v) for v in list(o)]
    return o


def records(df: pd.DataFrame, index_name: str | None = None) -> list[dict]:
    d = df.reset_index() if index_name else df
    if index_name and "index" in d.columns:
        d = d.rename(columns={"index": index_name})
    return to_py(d.to_dict("records"))


def neutralize_cell(v):
    """Spreadsheet formula-injection guard for CSV/XLSX exports."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v
