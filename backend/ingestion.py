"""Import pipeline: parse -> map -> validate/quarantine -> stage -> publish as a new immutable snapshot."""
from __future__ import annotations
import io, json, secrets
from datetime import datetime, timedelta
import numpy as np
import pandas as pd
from fastapi import HTTPException
from . import db, datastore
from .config import TENANT_ID, DATASET_ID, MAX_UPLOAD_MB, MAX_UPLOAD_ROWS

OBS_COLS = ["snapshot_id", "tenant_id", "dataset_id", "source_id", "source_record_id", "disease_code", "geography_code",
            "geography_boundary_version", "period_start", "period_end", "reporting_calendar", "date_basis",
            "case_definition_version", "stratum", "aggregation_level", "new_cases", "tests", "positive_tests", "deaths",
            "admissions", "population", "population_reference_year", "population_source", "expected_facilities",
            "reporting_facilities", "received_at", "source_as_of", "revision_number", "schema_version", "quality_flags"]
REQUIRED = ["disease_code", "geography_code", "period_start", "new_cases"]
OPTIONAL = ["tests", "positive_tests", "deaths", "admissions", "population", "population_reference_year", "population_source",
            "expected_facilities", "reporting_facilities", "period_end", "source_record_id", "case_definition_version"]
COUNT_COLS = ["new_cases", "tests", "positive_tests", "deaths", "admissions", "population", "expected_facilities", "reporting_facilities"]
KEY = ["disease_code", "geography_code", "period_start", "stratum"]


def template_csv() -> str:
    return ("disease_code,geography_code,period_start,new_cases,tests,positive_tests,population,population_reference_year,"
            "population_source,expected_facilities,reporting_facilities\n"
            "DEN,AP06,2026-12-14,120,500,110,2400000,2021,Census projection,95,90\n")


def read_upload(filename: str, content: bytes) -> pd.DataFrame:
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(422, f"File exceeds {MAX_UPLOAD_MB} MB. Split the file and retry. Template: GET /v1/imports/template")
    name = filename.lower()
    try:
        if name.endswith(".csv"):
            df = pd.read_csv(io.BytesIO(content), dtype=str, keep_default_na=False)
        elif name.endswith(".xlsx"):
            if content[:2] != b"PK":
                raise ValueError("not a valid xlsx container")
            df = pd.read_excel(io.BytesIO(content), dtype=str, engine="openpyxl").fillna("")
        else:
            raise HTTPException(422, "Unsupported file type. Upload .csv or .xlsx (macro-enabled .xlsm/.xls are rejected). "
                                     "Template: GET /v1/imports/template")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(422, f"Could not read file: {e}. Use the template at GET /v1/imports/template")
    if len(df) > MAX_UPLOAD_ROWS:
        raise HTTPException(422, f"File has {len(df):,} rows; the limit is {MAX_UPLOAD_ROWS:,}.")
    df.columns = [str(c).strip() for c in df.columns]
    return df


def auto_mapping(columns: list[str]) -> dict:
    low = {c.lower().replace(" ", "_"): c for c in columns}
    return {f: low[f] for f in REQUIRED + OPTIONAL if f in low}


def validate(df: pd.DataFrame, mapping: dict, geos: dict, diseases: dict) -> tuple[list[dict], list[dict]]:
    missing = [f for f in REQUIRED if f not in mapping or mapping[f] not in df.columns]
    if missing:
        raise HTTPException(422, f"Mapping is missing required field(s): {', '.join(missing)}.")
    valid, bad, seen = [], [], {}
    for i, raw in enumerate(df.to_dict("records"), start=2):  # row 1 = header
        r = {f: str(raw.get(mapping[f], "")).strip() for f in mapping if mapping[f] in df.columns}
        reasons = []
        if r["disease_code"] not in diseases:
            reasons.append(f"unknown disease_code '{r['disease_code']}'")
        if r["geography_code"] not in geos:
            reasons.append(f"unknown geography_code '{r['geography_code']}'")
        ps = pd.to_datetime(r["period_start"], errors="coerce")
        if pd.isna(ps):
            reasons.append("period_start is not a valid date (use YYYY-MM-DD)")
        elif ps.weekday() != 0:
            reasons.append("period_start is not a Monday (ISO reporting week start)")
        nums = {}
        for c in COUNT_COLS:
            v = r.get(c, "")
            if v == "":
                nums[c] = None
                continue
            try:
                f = float(v.replace(",", ""))
            except ValueError:
                reasons.append(f"{c} is not numeric ('{v}')"); continue
            if f < 0:
                reasons.append(f"{c} is negative ({v}); negative counts need an explicit correction schema")
            elif f != int(f):
                reasons.append(f"{c} is not a whole number ({v})")
            else:
                nums[c] = int(f)
        if nums.get("new_cases") is None and "new_cases" not in [x.split(" ")[0] for x in reasons]:
            reasons.append("new_cases is required (missing is not zero)")
        if nums.get("tests") is not None and nums.get("positive_tests") is not None and nums["positive_tests"] > nums["tests"]:
            reasons.append("positive_tests exceeds tests")
        if nums.get("expected_facilities") is not None and nums.get("reporting_facilities") is not None \
                and nums["reporting_facilities"] > nums["expected_facilities"]:
            reasons.append("reporting_facilities exceeds expected_facilities")
        key = (r["disease_code"], r["geography_code"], str(ps.date()) if not pd.isna(ps) else r["period_start"])
        if not reasons:
            if key in seen:
                reasons.append(f"duplicate key; conflicts with row {seen[key]}. Rule applied: first occurrence kept, this row quarantined")
            else:
                seen[key] = i
        if reasons:
            bad.append({"row_num": i, "reason": "; ".join(reasons), "payload": raw})
        else:
            rec = {"disease_code": r["disease_code"], "geography_code": r["geography_code"],
                   "period_start": str(ps.date()), "period_end": str((ps + timedelta(days=6)).date()), **nums,
                   "population_reference_year": int(float(r["population_reference_year"])) if r.get("population_reference_year") else None,
                   "population_source": r.get("population_source") or None,
                   "source_record_id": r.get("source_record_id") or f"upload-row-{i}",
                   "case_definition_version": r.get("case_definition_version") or None}
            valid.append(rec)
    return valid, bad


def stage_import(filename: str, content: bytes, mapping: dict | None, idem_key: str, username: str) -> dict:
    existing = db.fetch_one("SELECT * FROM imports WHERE idempotency_key=?", (idem_key,))
    if existing:
        return {"job_id": existing["job_id"], "status": existing["status"], "idempotent_replay": True}
    df = read_upload(filename, content)
    mapping = mapping or auto_mapping(list(df.columns))
    valid, bad = validate(df, mapping, datastore.geographies(), datastore.diseases())
    job_id = "imp-" + secrets.token_hex(4)
    summary = {"rows_total": len(df), "rows_valid": len(valid), "rows_quarantined": len(bad), "mapping": mapping,
               "disease_codes": sorted({v["disease_code"] for v in valid}),
               "weeks": [min((v["period_start"] for v in valid), default=None), max((v["period_start"] for v in valid), default=None)]}
    with db.tx() as c:
        c.execute("INSERT INTO imports VALUES (?,?,?,?,?,?,?,?)", (job_id, idem_key, filename, "validated", username,
                  datetime.now().isoformat(timespec="seconds"), json.dumps(summary), None))
        c.executemany("INSERT INTO import_rows VALUES (?,?,?,?,?)",
                      [(job_id, i + 2, "valid", None, json.dumps(v)) for i, v in enumerate(valid)] +
                      [(job_id, b["row_num"], "quarantined", b["reason"], json.dumps(b["payload"])) for b in bad])
    return {"job_id": job_id, "status": "validated", "summary": summary}


def create_snapshot(new_rows: pd.DataFrame, username: str, note: str, source_as_of: str, base: str | None = None) -> dict:
    """Atomically create a new immutable snapshot = base snapshot rows overlaid with new_rows (revisions bump revision_number)."""
    now = datetime.now().isoformat(timespec="seconds")
    snap_id = "snap-" + datetime.now().strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(2)
    geos, dis = datastore.geographies(), datastore.diseases()
    n = new_rows.copy()
    n["period_start"] = pd.to_datetime(n["period_start"]).dt.strftime("%Y-%m-%d")
    n["period_end"] = (pd.to_datetime(n["period_end"]) if "period_end" in n.columns else pd.to_datetime(n["period_start"]) + pd.Timedelta(days=6)).dt.strftime("%Y-%m-%d")
    defaults = {"tenant_id": TENANT_ID, "dataset_id": DATASET_ID, "source_id": "UPLOAD", "stratum": "ALL",
                "aggregation_level": "total", "reporting_calendar": "ISO-week", "date_basis": "reporting_date",
                "schema_version": "1.0", "received_at": now, "source_as_of": source_as_of, "quality_flags": ""}
    for k, v in defaults.items():
        if k not in n.columns:
            n[k] = v
    n["geography_boundary_version"] = n["geography_code"].map(lambda g: geos.get(g, {}).get("boundary_version", "v1"))
    if "case_definition_version" not in n.columns:
        n["case_definition_version"] = None
    n["case_definition_version"] = n["case_definition_version"].fillna(n["disease_code"].map(lambda d: dis.get(d, {}).get("case_definition_version", "v1")))
    n["revision_number"] = 1
    n["snapshot_id"] = snap_id
    for c in OBS_COLS:
        if c not in n.columns:
            n[c] = None
    n = n[OBS_COLS]
    if base:
        old = datastore.load_snapshot_df(base).copy()
        old["period_start"] = old["period_start"].dt.strftime("%Y-%m-%d")
        old["period_end"] = old["period_end"].dt.strftime("%Y-%m-%d")
        okey = old[KEY].agg("|".join, axis=1) if len(old) else pd.Series(dtype=str)
        nkey = n[KEY].agg("|".join, axis=1)
        rev = old.set_index(okey)["revision_number"].to_dict() if len(old) else {}
        n["revision_number"] = [int(rev.get(k, 0)) + 1 for k in nkey]
        n.loc[n["revision_number"] > 1, "quality_flags"] = "revised"
        old = old[~okey.isin(set(nkey))].copy()
        old["snapshot_id"] = snap_id
        merged = pd.concat([old[OBS_COLS], n], ignore_index=True)
    else:
        merged = n
    for c in datastore.NUM_COLS:
        merged[c] = pd.to_numeric(merged[c], errors="coerce").astype("Int64")
    merged = merged.astype(object).where(merged.notna(), None)
    rows = [tuple(None if pd.isna(v) else (int(v) if isinstance(v, (np.integer,)) else v) for v in r)
            for r in merged.itertuples(index=False, name=None)]
    with db.tx() as c:
        rev_no = (c.execute("SELECT COALESCE(MAX(revision_number),0) FROM snapshots").fetchone()[0]) + 1
        c.execute("UPDATE snapshots SET status='superseded' WHERE status='published'")
        c.execute("INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,?)", (snap_id, DATASET_ID, now, source_as_of, rev_no, "published", len(rows), note, username))
        c.executemany(f"INSERT INTO observations VALUES ({','.join('?' * len(OBS_COLS))})", rows)
    return {"snapshot_id": snap_id, "revision_number": rev_no, "row_count": len(rows)}


def publish_import(job_id: str, username: str) -> dict:
    job = db.fetch_one("SELECT * FROM imports WHERE job_id=?", (job_id,))
    if not job:
        raise HTTPException(404, "Import job not found.")
    if job["status"] == "published":
        raise HTTPException(409, "This import was already published.")
    rows = [json.loads(r["payload_json"]) for r in db.fetch_all("SELECT payload_json FROM import_rows WHERE job_id=? AND status='valid'", (job_id,))]
    if not rows:
        raise HTTPException(422, "No valid rows to publish. Fix the quarantined rows and re-upload.")
    base = datastore.latest_snapshot()
    res = create_snapshot(pd.DataFrame(rows), username, f"Import {job['filename']} ({job_id})",
                          datetime.now().isoformat(timespec="seconds"), base["snapshot_id"] if base else None)
    db.execute("UPDATE imports SET status='published', snapshot_id=? WHERE job_id=?", (res["snapshot_id"], job_id))
    return res
