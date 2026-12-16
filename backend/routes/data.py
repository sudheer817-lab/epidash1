from __future__ import annotations
import io, json
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel
from .. import db, datastore, metrics, assistant
from ..security import Ctx, get_ctx, require, check_geographies
from ..utils import to_py, records, neutralize_cell
from ..security import now_iso, ROLE_PERMISSIONS

router = APIRouter(prefix="/v1")


def _df(ctx: Ctx, disease: str, snapshot_id: str | None, geos: str | None = None):
    snap = datastore.get_snapshot(snapshot_id)
    datastore.require_disease(disease)
    codes = [g for g in (geos or "").split(",") if g] or None
    check_geographies(ctx.user, codes)
    return snap, datastore.scoped_df(snap["snapshot_id"], ctx.user.scope, disease, codes)


@router.get("/context")
def context(ctx: Ctx = Depends(get_ctx)):
    u = ctx.user
    out = {"user": {"username": u.username, "display_name": u.display_name, "role": u.role, "scope": u.scope,
                    "permissions": sorted(u.perms)}}
    if "data.view" in u.perms:
        snap = datastore.get_snapshot()
        cat = datastore.geographies()
        geos = [g for c, g in cat.items() if u.scope is None or c in u.scope]
        df = datastore.load_snapshot_df(snap["snapshot_id"])
        ws = metrics.week_summary(df[df["geography_code"].isin([g["geography_code"] for g in geos])])
        ok = ws[~ws["provisional"]]
        out.update({"diseases": list(datastore.diseases().values()), "geographies": geos, "snapshot": snap,
                    "latest_week": ws.index.max().strftime("%Y-%m-%d"),
                    "latest_complete_week": ok.index.max().strftime("%Y-%m-%d") if len(ok) else None,
                    "provisional_weeks": [w.strftime("%Y-%m-%d") for w in ws.index[ws["provisional"]]]})
    return out


@router.get("/metrics")
def get_metrics(disease: str, weeks: int = Query(4, ge=1, le=26), end_week: str | None = None, include_provisional: bool = False,
                geography: str | None = None, snapshot_id: str | None = None, ctx: Ctx = Depends(require("data.view"))):
    snap, df = _df(ctx, disease, snapshot_id, geography)
    res = metrics.build_kpis(df, snap, weeks, end_week, include_provisional, datastore.diseases()[disease], datastore.geographies())
    ctx.audit("metrics.read", disease)
    return to_py(res)


@router.get("/geo-metrics")
def geo_metrics(disease: str, weeks: int = Query(4, ge=1, le=26), end_week: str | None = None, include_provisional: bool = False,
                snapshot_id: str | None = None, ctx: Ctx = Depends(require("data.view"))):
    snap, df = _df(ctx, disease, snapshot_id)
    res = metrics.build_geo_metrics(df, weeks, end_week, include_provisional, ctx.user.perms, datastore.geographies())
    return to_py({"snapshot_id": snap["snapshot_id"], **res})


@router.get("/timeseries")
def timeseries(disease: str, geography: str | None = None, start: str | None = None, end: str | None = None,
               snapshot_id: str | None = None, ctx: Ctx = Depends(require("data.view"))):
    snap, df = _df(ctx, disease, snapshot_id, geography)
    res = metrics.build_timeseries(df, [g for g in (geography or "").split(",") if g] or None, start, end, ctx.user.perms)
    return {"snapshot_id": snap["snapshot_id"], **res}


@router.get("/districts/{code}")
def district(code: str, disease: str, weeks: int = Query(4, ge=1, le=26), ctx: Ctx = Depends(require("data.view"))):
    check_geographies(ctx.user, [code])
    cat = datastore.geographies()
    if code not in cat:
        raise HTTPException(404, "Unknown district.")
    snap, df = _df(ctx, disease, None, code)
    geo = metrics.build_geo_metrics(df, weeks, None, False, ctx.user.perms, cat)["rows"]
    summary = next((r for r in geo if r["geography_code"] == code), None)
    ts = metrics.build_timeseries(df, [code], None, None, ctx.user.perms)["rows"][-104:]
    cov = df.sort_values("period_start").tail(12)
    coverage = [{"period_start": r.period_start.strftime("%Y-%m-%d"), "expected": int(r.expected_facilities), "reporting": int(r.reporting_facilities)}
                for r in cov.itertuples()]
    defs = (df.groupby("case_definition_version")["period_start"].min().reset_index())
    pop = df.dropna(subset=["population"]).sort_values("period_start").tail(1)
    revisions = []
    for s in db.fetch_all("SELECT * FROM snapshots ORDER BY created_at"):
        d = datastore.load_snapshot_df(s["snapshot_id"])
        d = d[(d["geography_code"] == code) & (d["disease_code"] == disease)].sort_values("period_start").tail(weeks)
        revisions.append({"snapshot_id": s["snapshot_id"], "created_at": s["created_at"], "status": s["status"],
                          "cases_in_window": d["new_cases"].sum(min_count=1), "max_revision": d["revision_number"].max()})
    return to_py({"geography": cat[code], "summary": summary, "series": ts, "coverage": coverage,
                  "definitions": [{"version": r.case_definition_version, "first_week": r.period_start} for r in defs.itertuples()],
                  "population": None if pop.empty else {"value": pop.iloc[0]["population"], "reference_year": pop.iloc[0]["population_reference_year"],
                                                        "source": pop.iloc[0]["population_source"]},
                  "revisions": revisions, "snapshot_id": snap["snapshot_id"]})


@router.get("/brief")
def brief(disease: str, weeks: int = Query(4, ge=1, le=26), ctx: Ctx = Depends(require("data.view"))):
    """Short evidence brief for the Overview. Same deterministic tools as Ask EpiDash."""
    snap = datastore.get_snapshot()
    q = f"Which districts increased most over the previous {weeks} complete weeks?"
    ans = assistant.answer(q, {"disease": disease, "weeks": weeks}, ctx.user, snap, store="ai.ask" in ctx.user.perms)
    if "ai.ask" not in ctx.user.perms:       # viewers get the brief but no stored evidence record
        ans["evidence_id"] = None
        for c in ans.get("claims", []):
            c["evidence_id"] = None
    return to_py(ans)


@router.get("/snapshots")
def snapshots(ctx: Ctx = Depends(require("data.view"))):
    return db.fetch_all("SELECT * FROM snapshots ORDER BY created_at DESC")


class ViewIn(BaseModel):
    name: str
    view: dict


@router.get("/views")
def list_views(ctx: Ctx = Depends(get_ctx)):
    rows = db.fetch_all("SELECT id,name,view_json,created_at FROM saved_views WHERE username=? ORDER BY id DESC", (ctx.user.username,))
    return [{**r, "view": json.loads(r["view_json"])} for r in rows]


@router.post("/views")
def save_view(body: ViewIn, ctx: Ctx = Depends(require("views.save"))):
    vid = db.execute("INSERT INTO saved_views(username,name,view_json,created_at) VALUES (?,?,?,?)",
                     (ctx.user.username, body.name[:80], json.dumps(body.view), now_iso()))
    return {"id": vid}


@router.get("/export/observations.csv")
def export_csv(disease: str, ctx: Ctx = Depends(require("data.export"))):
    snap, df = _df(ctx, disease, None)
    out = df.drop(columns=["snapshot_id"]).copy()
    out["period_start"] = out["period_start"].dt.strftime("%Y-%m-%d")
    out["period_end"] = out["period_end"].dt.strftime("%Y-%m-%d")
    out = out.apply(lambda col: col.map(neutralize_cell) if col.dtype == object else col)
    ctx.audit("data.export", disease, f"snapshot={snap['snapshot_id']} rows={len(out)}")
    return Response(out.to_csv(index=False), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=epidash_{disease}_{snap['snapshot_id']}.csv"})
