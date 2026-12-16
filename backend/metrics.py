"""Metric registry and deterministic calculations (PRD section 3). All numbers shown anywhere come from here."""
from __future__ import annotations
import numpy as np
import pandas as pd
from fastapi import HTTPException
from .config import SMALL_CELL_THRESHOLD, PROVISIONAL_COMPLETENESS_PCT
from . import datastore

METRIC_REGISTRY = [
    {"key": "reported_cases", "label": "Reported new cases", "version": "1.0",
     "formula": "Sum of deduplicated new_cases for the selected weeks and compatible case definition.",
     "denominator": None, "note": "Reporting-date count; not onset-date incidence."},
    {"key": "incidence", "label": "Reported incidence per 100,000", "version": "1.0",
     "formula": "new_cases / population x 100,000", "denominator": "Matching population (reference year shown per district).",
     "note": "Blocked when population is missing, zero or invalid."},
    {"key": "positivity", "label": "Test positivity", "version": "1.0",
     "formula": "positive_tests / tests x 100", "denominator": "Total tests in matching period.",
     "note": "Zero or missing tests => 'Not calculable', never 0%."},
    {"key": "period_change", "label": "Period change", "version": "1.0",
     "formula": "(current - previous) / previous x 100 for equal, comparable periods",
     "denominator": "Previous equal-length period.", "note": "Previous = 0 displays 'From 0 to X'."},
    {"key": "completeness", "label": "Reporting completeness", "version": "1.0",
     "formula": "facilities reporting / facilities expected x 100", "denominator": "Facilities expected to report.",
     "note": "Does not measure case ascertainment or surveillance sensitivity."},
]

SUPPRESS_COLS = ["new_cases", "incidence", "positivity", "tests", "positive_tests", "prev_cases", "change_pct"]


# ---------- weeks & windows ----------
def week_summary(df: pd.DataFrame) -> pd.DataFrame:
    g = df.groupby("period_start").agg(exp=("expected_facilities", "sum"), rep=("reporting_facilities", "sum"))
    g["completeness"] = np.where(g["exp"] > 0, g["rep"] / g["exp"].where(g["exp"] > 0) * 100, np.nan)
    g["provisional"] = g["completeness"] < PROVISIONAL_COMPLETENESS_PCT
    return g.sort_index()


def resolve_window(df: pd.DataFrame, weeks: int, end_week: str | None = None, include_provisional: bool = False) -> dict:
    if df.empty:
        raise HTTPException(404, "No data available in your scope for this disease.")
    ws = week_summary(df)
    cands = ws if include_provisional else ws[~ws["provisional"]]
    if end_week:
        end = pd.Timestamp(end_week)
        if end not in ws.index:
            raise HTTPException(422, f"No reporting week starts on {end_week}.")
    else:
        if cands.empty:
            raise HTTPException(404, "No complete reporting weeks available.")
        end = cands.index.max()
    cur = [end - pd.Timedelta(days=7 * i) for i in range(weeks - 1, -1, -1)]
    prev = [cur[0] - pd.Timedelta(days=7 * i) for i in range(weeks, 0, -1)]
    return {"end": end, "cur": cur, "prev": prev, "ws": ws,
            "provisional": [d for d in ws.index[ws["provisional"]]]}


def period_dict(weeks: list) -> dict:
    return {"start": weeks[0].strftime("%Y-%m-%d"), "end": (weeks[-1] + pd.Timedelta(days=6)).strftime("%Y-%m-%d"),
            "first_week_start": weeks[0].strftime("%Y-%m-%d"), "last_week_start": weeks[-1].strftime("%Y-%m-%d"),
            "weeks": len(weeks)}


# ---------- aggregation ----------
def derive(g: pd.DataFrame) -> pd.DataFrame:
    g = g.copy()
    pop_ok = g["population"].notna() & (g["population"] > 0)
    g["denominator_ok"] = pop_ok
    g["incidence"] = np.where(pop_ok & g["new_cases"].notna(), g["new_cases"] / g["population"].where(pop_ok) * 1e5, np.nan)
    t_ok = g["tests"].fillna(0) > 0
    g["positivity"] = np.where(t_ok & g["positive_tests"].notna(), g["positive_tests"] / g["tests"].where(t_ok) * 100, np.nan)
    e_ok = g["expected"] > 0
    g["completeness"] = np.where(e_ok, g["reporting"] / g["expected"].where(e_ok) * 100, np.nan)
    return g


def aggregate(df: pd.DataFrame, weeks: list) -> pd.DataFrame:
    """District-level aggregate for a list of week starts. Index = geography_code."""
    w = df[df["period_start"].isin(weeks)].sort_values("period_start")
    cols = ["new_cases", "tests", "positive_tests", "population", "expected", "reporting", "weeks_present"]
    if w.empty:
        return derive(pd.DataFrame(columns=cols, index=pd.Index([], name="geography_code"), dtype=float))
    g = w.groupby("geography_code").agg(
        new_cases=("new_cases", lambda s: s.sum(min_count=1)),
        tests=("tests", lambda s: s.sum(min_count=1)),
        positive_tests=("positive_tests", lambda s: s.sum(min_count=1)),
        population=("population", "last"),
        expected=("expected_facilities", "sum"),
        reporting=("reporting_facilities", "sum"),
        weeks_present=("new_cases", "count"))
    return derive(g)


def rollup(d: pd.DataFrame) -> tuple[pd.Series, list[str]]:
    """Roll district aggregates up to one row. Incidence uses only districts with a valid denominator (numerator too)."""
    ok = d["denominator_ok"] if len(d) else pd.Series(dtype=bool)
    row = {"new_cases": d["new_cases"].sum(min_count=1), "tests": d["tests"].sum(min_count=1),
           "positive_tests": d["positive_tests"].sum(min_count=1),
           "population": d.loc[ok, "population"].sum() if len(d) and ok.any() else np.nan,
           "expected": d["expected"].sum(), "reporting": d["reporting"].sum(),
           "weeks_present": d["weeks_present"].max() if len(d) else 0}
    out = derive(pd.DataFrame([row], index=["ALL"])).iloc[0].copy()
    excluded = list(d.index[~ok]) if len(d) else []
    if len(d) and ok.any():
        out["incidence"] = d.loc[ok, "new_cases"].sum() / d.loc[ok, "population"].sum() * 1e5
    return out, excluded


def change(cur, prev) -> tuple[float | None, str]:
    if pd.isna(cur) or pd.isna(prev):
        return None, "unavailable"
    if prev == 0:
        return None, "from_zero" if cur > 0 else "no_change"
    return float((cur - prev) / prev * 100), "pct"


def change_text(pct, kind, cur) -> str:
    if kind == "pct":
        return f"{pct:+.1f}%"
    if kind == "from_zero":
        return f"From 0 to {int(cur):,}"
    return {"no_change": "No change (0 to 0)"}.get(kind, "Not available")


def suppress(d: pd.DataFrame, perms: set, col: str = "new_cases", complementary: bool = True) -> pd.DataFrame:
    """Small-cell suppression for roles without 'small_cells.view'. Adds a complementary cell when exactly one is hidden."""
    d = d.copy()
    d["suppressed"] = False
    if "small_cells.view" in perms or SMALL_CELL_THRESHOLD <= 0 or d.empty:
        return d
    m = (d[col] > 0) & (d[col] < SMALL_CELL_THRESHOLD)
    if complementary and m.sum() == 1:
        rest = d[(~m) & d[col].notna()]
        if not rest.empty:
            m = m | (d.index == rest[col].idxmin())
    d.loc[m, [c for c in SUPPRESS_COLS if c in d.columns]] = np.nan
    d.loc[m, "suppressed"] = True
    return d


# ---------- API-level builders ----------
def build_kpis(df: pd.DataFrame, snap: dict, weeks: int, end_week: str | None, include_provisional: bool,
               disease: dict, catalog: dict) -> dict:
    win = resolve_window(df, weeks, end_week, include_provisional)
    cur_d, prev_d = aggregate(df, win["cur"]), aggregate(df, win["prev"])
    cur, excluded = rollup(cur_d)
    prev, _ = rollup(prev_d)
    pct, kind = change(cur["new_cases"], prev["new_cases"]) if len(prev_d) else (None, "unavailable")
    src = f"Snapshot {snap['snapshot_id']} (source as of {snap['source_as_of'][:10]})"
    per, pper = period_dict(win["cur"]), period_dict(win["prev"])
    miss_weeks = int(weeks - cur["weeks_present"]) if cur["weeks_present"] else weeks
    cav_cases = "Reporting-date counts. " + ("Window includes a provisional week. " if any(w in win["provisional"] for w in win["cur"]) else "")
    inc_cav = (f"Excludes {len(excluded)} district(s) without a valid population denominator: "
               f"{', '.join(catalog[c]['name'] for c in excluded if c in catalog)}." if excluded else "All districts have valid denominators.")
    pos_ok = not pd.isna(cur["positivity"])
    kpis = [
        {"key": "reported_cases", "label": "Reported cases", "value": cur["new_cases"], "display": _fmt(cur["new_cases"], "{:,.0f}"),
         "unit": "cases", "change_pct": pct, "change_kind": kind,
         "change_text": change_text(pct, kind, cur["new_cases"]) + f" vs previous {weeks} wk",
         "previous_value": prev["new_cases"], "formula": METRIC_REGISTRY[0]["formula"], "denominator": None,
         "caveat": cav_cases.strip(), "status": "ok"},
        {"key": "incidence", "label": "Incidence per 100,000", "value": cur["incidence"], "display": _fmt(cur["incidence"], "{:,.1f}"),
         "unit": "per 100,000", "change_text": f"{weeks}-week cumulative", "formula": METRIC_REGISTRY[1]["formula"],
         "denominator": "Population of districts with valid denominators", "caveat": inc_cav,
         "status": "ok" if not pd.isna(cur["incidence"]) else "not_calculable"},
        {"key": "positivity", "label": "Test positivity", "value": cur["positivity"],
         "display": _fmt(cur["positivity"], "{:.1f}%") if pos_ok else "Not calculable", "unit": "%",
         "change_text": "positive tests / tests", "formula": METRIC_REGISTRY[2]["formula"],
         "denominator": f"{_fmt(cur['tests'], '{:,.0f}')} tests" if pos_ok else "No matching tests",
         "caveat": "Case counts are never substituted for positive tests.", "status": "ok" if pos_ok else "not_calculable"},
        {"key": "completeness", "label": "Reporting completeness", "value": cur["completeness"],
         "display": _fmt(cur["completeness"], "{:.1f}%"), "unit": "%", "change_text": "facilities reporting",
         "formula": METRIC_REGISTRY[4]["formula"], "denominator": f"{_fmt(cur['expected'], '{:,.0f}')} expected facility-reports",
         "caveat": METRIC_REGISTRY[4]["note"],
         "status": "warning" if (not pd.isna(cur["completeness"]) and cur["completeness"] < PROVISIONAL_COMPLETENESS_PCT) else "ok"},
    ]
    for k in kpis:
        k["source"] = src
        k["period"] = per
    return {"snapshot_id": snap["snapshot_id"], "source_as_of": snap["source_as_of"], "period": per, "previous_period": pper,
            "provisional_weeks": [w.strftime("%Y-%m-%d") for w in win["provisional"]],
            "excluded_districts": excluded, "missing_weeks_in_window": miss_weeks, "kpis": kpis}


def _fmt(v, f):
    return "—" if v is None or pd.isna(v) else f.format(v)


def build_geo_metrics(df: pd.DataFrame, weeks: int, end_week, include_provisional, perms: set, catalog: dict) -> dict:
    win = resolve_window(df, weeks, end_week, include_provisional)
    cur, prev = aggregate(df, win["cur"]), aggregate(df, win["prev"])
    d = cur.join(prev[["new_cases"]].rename(columns={"new_cases": "prev_cases"}), how="left")
    ch = [change(a, b) for a, b in zip(d["new_cases"], d["prev_cases"])]
    d["change_pct"] = [c[0] for c in ch]
    d["change_kind"] = [c[1] for c in ch]
    d = suppress(d, perms)
    rows = []
    for code, r in d.iterrows():
        g = catalog.get(code, {})
        if r["suppressed"]:
            status = "suppressed"
        elif not r["denominator_ok"]:
            status = "denominator_missing"
        elif pd.isna(r["new_cases"]):
            status = "no_data"
        else:
            status = "ok"
        rows.append({"geography_code": code, "name": g.get("name", code), "lat": g.get("lat"), "lon": g.get("lon"),
                     "new_cases": r["new_cases"], "prev_cases": r["prev_cases"], "change_pct": r["change_pct"],
                     "change_kind": r["change_kind"] if not r["suppressed"] else "suppressed",
                     "change_text": change_text(r["change_pct"], r["change_kind"], r["new_cases"]) if not r["suppressed"] else "Suppressed",
                     "incidence": r["incidence"], "positivity": r["positivity"], "completeness": r["completeness"],
                     "population": r["population"], "status": status, "suppressed": bool(r["suppressed"])})
    rows.sort(key=lambda x: (x["new_cases"] is None, -(x["new_cases"] or 0), x["name"]))
    rank = 0
    for r in rows:
        if r["status"] in ("ok", "denominator_missing") and r["new_cases"] is not None:
            rank += 1
            r["rank"] = rank
        else:
            r["rank"] = None
    return {"period": period_dict(win["cur"]), "previous_period": period_dict(win["prev"]), "rows": rows,
            "small_cell_threshold": SMALL_CELL_THRESHOLD}


def build_timeseries(df: pd.DataFrame, geos: list[str] | None, start: str | None, end: str | None, perms: set) -> dict:
    ws = week_summary(df)
    d = df.copy()
    if start:
        d = d[d["period_start"] >= pd.Timestamp(start)]
    if end:
        d = d[d["period_start"] <= pd.Timestamp(end)]
    rows = []
    if geos:
        for code, g in d[d["geography_code"].isin(geos)].groupby("geography_code"):
            t = g.set_index("period_start").sort_index()
            ok = t["population"].notna() & (t["population"] > 0)
            t["incidence"] = np.where(ok, t["new_cases"] / t["population"].where(ok) * 1e5, np.nan)
            t = t[["new_cases", "incidence"]].copy()
            t["suppressed"] = False
            if "small_cells.view" not in perms and SMALL_CELL_THRESHOLD > 0:
                m = (t["new_cases"] > 0) & (t["new_cases"] < SMALL_CELL_THRESHOLD)
                t.loc[m, ["new_cases", "incidence"]] = np.nan
                t.loc[m, "suppressed"] = True
            for p, r in t.iterrows():
                rows.append({"period_start": p, "geography_code": code, "new_cases": r["new_cases"],
                             "incidence": r["incidence"], "suppressed": bool(r["suppressed"])})
    else:
        for p, g in d.groupby("period_start"):
            ok = g["population"].notna() & (g["population"] > 0)
            inc = g.loc[ok, "new_cases"].sum() / g.loc[ok, "population"].sum() * 1e5 if ok.any() else np.nan
            rows.append({"period_start": p, "geography_code": "ALL", "new_cases": g["new_cases"].sum(min_count=1),
                         "incidence": inc, "suppressed": False})
    out = pd.DataFrame(rows)
    if not out.empty:
        out = out.merge(ws[["completeness", "provisional"]], left_on="period_start", right_index=True, how="left")
    from .utils import records
    return {"rows": records(out) if not out.empty else []}
