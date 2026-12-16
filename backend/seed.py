"""Synthetic demo data + first-run seeding. ALL VALUES ARE SYNTHETIC and not real surveillance data."""
from __future__ import annotations
import json, secrets
from datetime import date, datetime, timedelta
import numpy as np
import pandas as pd
from . import db, datastore, ingestion, signals
from .config import DEMO_PASSWORD
from .security import DEMO_USERS, hash_password, now_iso

# code, name, lat, lon, synthetic population, expected facilities
DISTRICTS = [
    ("AP01", "Srikakulam", 18.30, 83.90, 2_700_000, 60), ("AP02", "Vizianagaram", 18.11, 83.40, 2_400_000, 45),
    ("AP03", "Visakhapatnam", 17.69, 83.22, 4_300_000, 110), ("AP04", "East Godavari", 17.20, 81.90, 5_200_000, 95),
    ("AP05", "West Godavari", 16.92, 81.34, 4_000_000, 85), ("AP06", "Krishna", 16.30, 80.90, 4_600_000, 80),
    ("AP07", "Guntur", 16.30, 80.44, 4_900_000, 100), ("AP08", "Prakasam", 15.35, 79.57, 3_400_000, 70),
    ("AP09", "Nellore", 14.44, 79.99, 2_900_000, 65), ("AP10", "Chittoor", 13.22, 79.10, 4_200_000, 90),
    ("AP11", "Kadapa", 14.47, 78.82, 2_900_000, 60), ("AP12", "Anantapur", 14.68, 77.60, 4_100_000, 85),
    ("AP13", "Kurnool", 15.83, 78.04, 4_100_000, 95),
]
DISEASES = [("DEN", "Dengue", "dengue-case-def-v1", 1), ("MAL", "Malaria", "malaria-case-def-v1", 1)]
N_WEEKS = 156


def generate(seed: int = 42, today: date | None = None) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    today = today or date.today()
    last = today - timedelta(days=today.weekday()) - timedelta(days=7)   # latest fully elapsed week (Monday)
    weeks = [last - timedelta(days=7 * i) for i in range(N_WEEKS - 1, -1, -1)]
    base = {"DEN": dict(rate=1.6, amp=0.85, peak=40), "MAL": dict(rate=0.9, amp=0.9, peak=33)}
    tribal = {"AP01": 2.6, "AP02": 2.4, "AP03": 2.2, "AP04": 1.0}   # malaria multiplier
    ramps = {("DEN", "AP06"): [1.3, 1.6, 2.0, 2.4, 2.8, 3.0], ("DEN", "AP07"): [1.2, 1.4, 1.7, 2.0, 2.3, 2.5],
             ("MAL", "AP03"): [1.0, 1.3, 1.6, 1.9, 2.2, 2.4]}
    rows = []
    now = datetime.now().isoformat(timespec="seconds")
    for dis, _, defv, _ in DISEASES:
        b = base[dis]
        for code, name, lat, lon, pop, fac in DISTRICTS:
            mult = tribal.get(code, 1.0) if dis == "MAL" else rng.uniform(0.7, 1.4)
            if dis == "MAL" and code not in tribal:
                mult = rng.uniform(0.15, 0.5)
            ramp = ramps.get((dis, code))
            for i, w in enumerate(weeks):
                woy = w.isocalendar()[1]
                season = 1 + b["amp"] * np.cos(2 * np.pi * (woy - b["peak"]) / 52.18)
                growth = 1.08 ** (i / 52)
                mu = pop / 1e5 * b["rate"] * mult * season * growth * 0.6
                if ramp and i >= N_WEEKS - len(ramp):
                    mu *= ramp[i - (N_WEEKS - len(ramp))]
                prov = i == N_WEEKS - 1
                if prov:
                    mu *= 0.86
                phi = 1.5
                mu = max(mu, 0.05)
                r = mu / (phi - 1)
                cases = int(rng.negative_binomial(r, r / (r + mu)))
                rate = rng.uniform(0.12, 0.25) if dis == "DEN" else rng.uniform(0.03, 0.08)
                pos = int(round(cases * rng.uniform(0.9, 1.0)))
                tests = int(round(pos / rate)) if pos else int(rng.integers(5, 40))
                if dis == "MAL" and code == "AP11" and i >= N_WEEKS - 6:
                    tests, pos = 0, 0
                rep = int(rng.binomial(fac, 0.85 if prov else 0.965))
                rows.append(dict(
                    source_id="SYN-DHIS", source_record_id=f"{dis}-{code}-{w}", disease_code=dis, geography_code=code,
                    period_start=pd.Timestamp(w), period_end=pd.Timestamp(w + timedelta(days=6)), case_definition_version=defv,
                    new_cases=cases, tests=tests, positive_tests=pos, deaths=None, admissions=None,
                    population=None if code == "AP13" else int(pop * (1.004 ** (i / 52))),
                    population_reference_year=None if code == "AP13" else 2021,
                    population_source=None if code == "AP13" else "Synthetic projection",
                    expected_facilities=fac, reporting_facilities=rep))
    return pd.DataFrame(rows)


def ensure_seed() -> None:
    db.init_db()
    if not db.fetch_one("SELECT 1 FROM users LIMIT 1"):
        with db.tx() as c:
            for u, dn, role, scope in DEMO_USERS:
                salt = secrets.token_hex(8)
                c.execute("INSERT INTO users VALUES (?,?,?,?,?,?,?)",
                          (u, dn, role, json.dumps(scope) if scope is not None else None, 1, hash_password(DEMO_PASSWORD, salt), salt))
    if not db.fetch_one("SELECT 1 FROM geographies LIMIT 1"):
        with db.tx() as c:
            c.executemany("INSERT INTO geographies VALUES (?,?,?,?,?)", [(d[0], d[1], d[2], d[3], "demo-boundary-v1") for d in DISTRICTS])
            c.executemany("INSERT INTO diseases VALUES (?,?,?,?)", DISEASES)
    if not datastore.latest_snapshot():
        df = generate()
        last_end = df["period_end"].max().strftime("%Y-%m-%d")
        src_asof = (pd.Timestamp(last_end) + pd.Timedelta(days=2)).strftime("%Y-%m-%dT09:00:00")
        res = ingestion.create_snapshot(df, "system", "Synthetic demo dataset (seed)", src_asof)
        signals.seed_default_rules()
        signals.run_rules(res["snapshot_id"], "system")
