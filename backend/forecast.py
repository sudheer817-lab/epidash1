"""Forecasting with eligibility + validation gates (PRD section 5).
Baseline: seasonal-naive. Model: Poisson GLM (Fourier seasonality + trend) with quasi-overdispersion, simulated as
negative binomial including parameter uncertainty. Backtest: rolling origin; WIS, MAE and 80% interval coverage."""
from __future__ import annotations
import numpy as np
import pandas as pd
import statsmodels.api as sm
from . import metrics
from .config import (FORECAST_MIN_WEEKS, FORECAST_MIN_COMPLETENESS, FORECAST_MIN_EVAL_CASES, FORECAST_COVERAGE_RANGE)

QS = [0.025, 0.10, 0.25, 0.50, 0.75, 0.90, 0.975]
PERIOD = 52.1775


def build_series(df: pd.DataFrame, geography: str) -> tuple[pd.Series, dict]:
    d = df if geography == "ALL" else df[df["geography_code"] == geography]
    if d.empty:
        return pd.Series(dtype=float), {"definition_versions": []}
    ws = metrics.week_summary(df)
    last_ok = ws[~ws["provisional"]].index.max()           # never train on provisional weeks
    d = d[d["period_start"] <= last_ok]
    s = d.groupby("period_start")["new_cases"].sum(min_count=1)
    s = s.reindex(pd.date_range(s.index.min(), last_ok, freq="7D"))
    return s, {"definition_versions": sorted(d["case_definition_version"].dropna().unique().tolist()), "last_complete_week": last_ok}


def eligibility(s: pd.Series, meta: dict) -> dict:
    reasons = []
    n_obs = int(s.notna().sum())
    comp = n_obs / len(s) if len(s) else 0.0
    if n_obs < FORECAST_MIN_WEEKS:
        reasons.append(f"Only {n_obs} weekly observations; at least {FORECAST_MIN_WEEKS} are required for the annual-seasonality model.")
    if comp < FORECAST_MIN_COMPLETENESS:
        reasons.append(f"Period completeness is {comp:.0%}; at least {FORECAST_MIN_COMPLETENESS:.0%} is required.")
    if len(meta.get("definition_versions", [])) > 1:
        reasons.append("Unresolved case-definition break in the series: " + ", ".join(meta["definition_versions"]))
    return {"eligible": not reasons, "reasons": reasons, "n_observations": n_obs, "period_completeness": comp,
            "definition_versions": meta.get("definition_versions", []), "min_weeks": FORECAST_MIN_WEEKS}


def _design(dates: pd.DatetimeIndex, t0: pd.Timestamp) -> np.ndarray:
    t = ((dates - t0).days.values / 7.0)
    w = 2 * np.pi * t / PERIOD
    return np.column_stack([np.ones_like(t), t / 52.0, np.sin(w), np.cos(w), np.sin(2 * w), np.cos(2 * w)])


def _sample_nb(mu: np.ndarray, phi: float, rng) -> np.ndarray:
    mu = np.maximum(mu, 0.01)
    if phi <= 1.001:
        return rng.poisson(mu)
    r = mu / (phi - 1)
    return rng.negative_binomial(r, r / (r + mu))


def fit_forecast(y: pd.Series, horizon: int, n_draws: int = 1500, seed: int = 7) -> dict:
    rng = np.random.default_rng(seed)
    yy = y.dropna()
    t0 = yy.index[0]
    X = _design(yy.index, t0)
    fit = sm.GLM(yy.values.astype(float), X, family=sm.families.Poisson()).fit()
    phi = max(1.0, float(fit.pearson_chi2 / max(fit.df_resid, 1)))
    fut = pd.date_range(y.index[-1] + pd.Timedelta(days=7), periods=horizon, freq="7D")
    Xf = _design(fut, t0)
    betas = rng.multivariate_normal(fit.params, fit.cov_params() * phi, size=n_draws)
    mu = np.exp(np.clip(Xf @ betas.T, -10, 12))                  # horizon x draws
    sims = _sample_nb(mu, phi, rng)
    return {"dates": fut, "q": np.quantile(sims, QS, axis=1).T, "phi": phi}   # horizon x len(QS)


def naive_forecast(y: pd.Series, horizon: int, seed: int = 11) -> dict:
    rng = np.random.default_rng(seed)
    yf = y.ffill().bfill()
    fut = pd.date_range(y.index[-1] + pd.Timedelta(days=7), periods=horizon, freq="7D")
    pts = []
    for d in fut:
        lag = d - pd.Timedelta(days=364)
        pts.append(float(yf.get(lag, yf.iloc[-52] if len(yf) >= 52 else yf.iloc[-1])))
    pts = np.array(pts)
    # dispersion from in-sample seasonal-naive errors
    lagged = yf.shift(52)
    ok = lagged.notna() & yf.notna()
    err2 = ((yf[ok] - lagged[ok]) ** 2 / (2 * np.maximum(lagged[ok], 1))).mean() if ok.any() else 2.0
    phi = max(1.0, float(err2))
    sims = _sample_nb(np.repeat(np.maximum(pts, 0.5)[:, None], 1500, axis=1), phi, rng)
    return {"dates": fut, "q": np.quantile(sims, QS, axis=1).T, "phi": phi}


def wis(y: float, q: np.ndarray) -> float:
    """Weighted interval score from quantiles QS (alphas 0.05, 0.2, 0.5) plus median."""
    med = q[3]
    total = 0.5 * abs(y - med)
    for alpha, (lo, hi) in {0.05: (q[0], q[6]), 0.2: (q[1], q[5]), 0.5: (q[2], q[4])}.items():
        score = (hi - lo) + (2 / alpha) * max(lo - y, 0) + (2 / alpha) * max(y - hi, 0)
        total += (alpha / 2) * score
    return total / (3 + 0.5)


def backtest(y: pd.Series, max_h: int = 4, n_origins: int = 13, step: int = 2) -> dict:
    n = len(y)
    origins = [n - max_h - step * k for k in range(n_origins)][::-1]
    recs = []
    for o in origins:
        train, actual = y.iloc[:o], y.iloc[o:o + max_h]
        try:
            m, b = fit_forecast(train, max_h, n_draws=800), naive_forecast(train, max_h)
        except Exception:
            continue
        for h in range(len(actual)):
            if pd.isna(actual.iloc[h]):
                continue
            a = float(actual.iloc[h])
            for name, f in (("model", m), ("baseline", b)):
                q = f["q"][h]
                recs.append({"origin": o, "h": h + 1, "name": name, "wis": wis(a, q), "ae": abs(a - q[3]),
                             "cov80": q[1] <= a <= q[5]})
    r = pd.DataFrame(recs)
    if r.empty:
        return {"n_eval": 0}
    summ = lambda nm, d=r: {"wis": float(d[d.name == nm]["wis"].mean()), "mae": float(d[d.name == nm]["ae"].mean()),
                            "coverage80": float(d[d.name == nm]["cov80"].mean())}
    by_h = []
    for h, g in r.groupby("h"):
        by_h.append({"horizon": int(h), "n": int((g.name == "model").sum()), "model_wis": float(g[g.name == "model"]["wis"].mean()),
                     "baseline_wis": float(g[g.name == "baseline"]["wis"].mean())})
    return {"n_eval": int((r.name == "model").sum()), "model": summ("model"), "baseline": summ("baseline"), "by_horizon": by_h,
            "validation_period": [y.index[origins[0]].strftime("%Y-%m-%d"), y.index[-1].strftime("%Y-%m-%d")]}


def gates(bt: dict) -> dict:
    if bt.get("n_eval", 0) < FORECAST_MIN_EVAL_CASES:
        return {"passed": False, "checks": [{"name": "Enough evaluation cases", "passed": False,
                "detail": f"{bt.get('n_eval', 0)} < {FORECAST_MIN_EVAL_CASES}"}]}
    m, b = bt["model"], bt["baseline"]
    lo, hi = FORECAST_COVERAGE_RANGE
    worst = [h for h in bt["by_horizon"] if h["n"] >= 8 and h["model_wis"] > 1.10 * h["baseline_wis"]]
    checks = [
        {"name": "Model WIS below seasonal-naive WIS", "passed": m["wis"] < b["wis"], "detail": f"{m['wis']:.2f} vs {b['wis']:.2f}"},
        {"name": f"80% interval coverage within {lo:.0%}-{hi:.0%}", "passed": lo <= m["coverage80"] <= hi, "detail": f"{m['coverage80']:.0%}"},
        {"name": "No horizon >10% worse than baseline", "passed": not worst,
         "detail": "ok" if not worst else "horizon " + ", ".join(str(h["horizon"]) for h in worst)},
    ]
    return {"passed": all(c["passed"] for c in checks), "checks": checks}


def run(df: pd.DataFrame, geography: str, horizon: int, snapshot_id: str) -> dict:
    s, meta = build_series(df, geography)
    elig = eligibility(s, meta)
    base = {"geography_code": geography, "horizon": horizon, "snapshot_id": snapshot_id, "eligibility": elig,
            "method": "Poisson GLM (trend + annual Fourier terms), quasi-overdispersed, simulated as negative binomial; "
                      "baseline = seasonal-naive (same week last year).",
            "available": False}
    if not elig["eligible"]:
        base["reason"] = "Forecast unavailable: " + " ".join(elig["reasons"])
        return base
    bt = backtest(s)
    g = gates(bt)
    base.update({"backtest": bt, "gates": g, "training_cutoff": s.index[-1].strftime("%Y-%m-%d"),
                 "history": [{"period_start": d.strftime("%Y-%m-%d"), "value": None if pd.isna(v) else float(v)} for d, v in s.iloc[-104:].items()]})
    if not g["passed"]:
        base["reason"] = "Forecast unavailable: validation gate not passed (" + "; ".join(c["name"] for c in g["checks"] if not c["passed"]) + ")."
        return base
    m, b = fit_forecast(s, horizon), naive_forecast(s, horizon)
    mk = lambda f: [{"period_start": d.strftime("%Y-%m-%d"), **{f"q{round(q*1000):04d}": float(v) for q, v in zip(QS, row)}}
                    for d, row in zip(f["dates"], f["q"])]
    base.update({"available": True, "forecast": mk(m), "baseline_forecast": mk(b),
                 "intervals_note": "80% and 95% prediction intervals; these are not 'AI confidence'."})
    return base
