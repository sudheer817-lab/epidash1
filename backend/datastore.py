"""Snapshot-aware data access. Snapshots are immutable, so loaded frames are safe to cache."""
from __future__ import annotations
import pandas as pd
from fastapi import HTTPException
from . import db

_CACHE: dict[str, pd.DataFrame] = {}
NUM_COLS = ["new_cases", "tests", "positive_tests", "deaths", "admissions", "population",
            "population_reference_year", "expected_facilities", "reporting_facilities"]


def latest_snapshot() -> dict | None:
    return db.fetch_one("SELECT * FROM snapshots WHERE status='published' ORDER BY created_at DESC, rowid DESC LIMIT 1")


def get_snapshot(snapshot_id: str | None = None) -> dict:
    snap = db.fetch_one("SELECT * FROM snapshots WHERE snapshot_id=?", (snapshot_id,)) if snapshot_id else latest_snapshot()
    if not snap:
        raise HTTPException(404, "Snapshot not available. No published dataset snapshot exists or the id is unknown.")
    return snap


def load_snapshot_df(snapshot_id: str) -> pd.DataFrame:
    if snapshot_id not in _CACHE:
        with db.tx() as c:
            df = pd.read_sql_query("SELECT * FROM observations WHERE snapshot_id=?", c, params=(snapshot_id,))
        df["period_start"] = pd.to_datetime(df["period_start"])
        df["period_end"] = pd.to_datetime(df["period_end"])
        for col in NUM_COLS:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        _CACHE[snapshot_id] = df
    return _CACHE[snapshot_id]


def scoped_df(snapshot_id: str, scope: list | None, disease: str | None = None,
              geographies: list[str] | None = None) -> pd.DataFrame:
    df = load_snapshot_df(snapshot_id)
    if scope is not None:
        df = df[df["geography_code"].isin(scope)]
    if geographies:
        df = df[df["geography_code"].isin(geographies)]
    if disease:
        df = df[df["disease_code"] == disease]
    return df


def geographies() -> dict[str, dict]:
    return {g["geography_code"]: g for g in db.fetch_all("SELECT * FROM geographies ORDER BY geography_code")}


def diseases() -> dict[str, dict]:
    return {d["disease_code"]: d for d in db.fetch_all("SELECT * FROM diseases ORDER BY disease_code")}


def require_disease(code: str) -> dict:
    d = diseases().get(code)
    if not d:
        raise HTTPException(422, f"Unknown disease code '{code}'.")
    return d
