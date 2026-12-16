from __future__ import annotations
import json, secrets
import pandas as pd
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from .. import db, datastore, ingestion, metrics, security
from ..security import Ctx, get_ctx, require, ROLE_PERMISSIONS
from ..utils import to_py

router = APIRouter(prefix="/v1")


# ------------------------------ auth ------------------------------
class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/auth/login")
def login(body: LoginIn):
    token = security.login(body.username.strip(), body.password)
    if not token:
        security.audit_log(body.username[:40], "?", "login.failed")
        raise HTTPException(401, "Incorrect username or password.")
    u = security.load_user(body.username.strip())
    security.audit_log(u.username, u.role, "login.ok")
    return {"token": token, "user": {"username": u.username, "display_name": u.display_name, "role": u.role}}


@router.post("/auth/logout")
def logout(ctx: Ctx = Depends(get_ctx)):
    security.SESSIONS.pop(ctx.token, None)
    ctx.audit("logout")
    return {"ok": True}


# ------------------------------ imports ------------------------------
@router.get("/imports/template")
def template():
    return Response(ingestion.template_csv(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=epidash_template.csv"})


@router.get("/imports/fields")
def fields(ctx: Ctx = Depends(require("data.import"))):
    return {"required": ingestion.REQUIRED, "optional": ingestion.OPTIONAL}


@router.post("/imports/inspect")
async def inspect(file: UploadFile = File(...), ctx: Ctx = Depends(require("data.import"))):
    content = await file.read()
    df = ingestion.read_upload(file.filename or "upload", content)
    return {"columns": list(df.columns), "suggested_mapping": ingestion.auto_mapping(list(df.columns)), "rows": len(df),
            "preview": to_py(df.head(5).to_dict("records"))}


@router.post("/imports", status_code=202)
async def create_import(file: UploadFile = File(...), mapping: str | None = Form(default=None),
                        idempotency_key: str | None = Header(default=None), ctx: Ctx = Depends(require("data.import"))):
    content = await file.read()
    key = idempotency_key or "auto-" + secrets.token_hex(6)
    res = ingestion.stage_import(file.filename or "upload", content, json.loads(mapping) if mapping else None, key, ctx.user.username)
    ctx.audit("import.stage", res["job_id"], file.filename or "")
    return to_py(res)


@router.get("/imports")
def list_imports(ctx: Ctx = Depends(require("data.import", "source.detail"))):
    rows = db.fetch_all("SELECT * FROM imports ORDER BY created_at DESC LIMIT 30")
    for r in rows:
        r["summary"] = json.loads(r.pop("summary_json") or "{}")
    return rows


@router.get("/imports/{job_id}")
def get_import(job_id: str, ctx: Ctx = Depends(require("data.import"))):
    j = db.fetch_one("SELECT * FROM imports WHERE job_id=?", (job_id,))
    if not j:
        raise HTTPException(404, "Import job not found.")
    j["summary"] = json.loads(j.pop("summary_json") or "{}")
    j["quarantine_sample"] = db.fetch_all("SELECT row_num, reason FROM import_rows WHERE job_id=? AND status='quarantined' ORDER BY row_num LIMIT 50", (job_id,))
    return j


@router.get("/imports/{job_id}/errors.csv")
def errors_csv(job_id: str, ctx: Ctx = Depends(require("data.import"))):
    rows = db.fetch_all("SELECT row_num, reason, payload_json FROM import_rows WHERE job_id=? AND status='quarantined' ORDER BY row_num", (job_id,))
    df = pd.DataFrame([{"row_num": r["row_num"], "reason": r["reason"], **json.loads(r["payload_json"])} for r in rows])
    from ..utils import neutralize_cell
    df = df.apply(lambda c: c.map(neutralize_cell)) if not df.empty else df
    return Response(df.to_csv(index=False), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename={job_id}_errors.csv"})


@router.post("/imports/{job_id}/publish")
def publish(job_id: str, ctx: Ctx = Depends(require("data.publish"))):
    res = ingestion.publish_import(job_id, ctx.user.username)
    ctx.audit("import.publish", job_id, res["snapshot_id"])
    return res


# ------------------------------ data quality ------------------------------
@router.get("/data-quality")
def data_quality(ctx: Ctx = Depends(require("data.view"))):
    snap = datastore.get_snapshot()
    df = datastore.scoped_df(snap["snapshot_id"], ctx.user.scope)
    cat = datastore.geographies()
    last_weeks = sorted(df["period_start"].unique())[-12:]
    d = df[df["period_start"].isin(last_weeks)]
    g = d.groupby(["geography_code", "period_start"]).agg(exp=("expected_facilities", "sum"), rep=("reporting_facilities", "sum")).reset_index()
    g["completeness"] = g["rep"] / g["exp"] * 100
    heat = [{"district": cat[r.geography_code]["name"], "week": r.period_start.strftime("%Y-%m-%d"), "completeness": r.completeness} for r in g.itertuples()]
    inv = [{"source_id": s, "records": int(n), "last_week": df[df["source_id"] == s]["period_start"].max().strftime("%Y-%m-%d"),
            "missing_population_districts": sorted(df[(df["source_id"] == s) & df["population"].isna()]["geography_code"].unique().tolist())}
           for s, n in df["source_id"].value_counts().items()]
    return to_py({"snapshot": snap, "inventory": inv, "heatmap": heat, "snapshots": db.fetch_all("SELECT * FROM snapshots ORDER BY created_at DESC"),
                  "last_ingestion": (db.fetch_one("SELECT MAX(created_at) m FROM snapshots") or {}).get("m"),
                  "stale_after_days": 10})


# ------------------------------ admin ------------------------------
@router.get("/metric-registry")
def registry(ctx: Ctx = Depends(get_ctx)):
    return metrics.METRIC_REGISTRY


@router.get("/admin/users")
def users(ctx: Ctx = Depends(require("admin.users"))):
    rows = db.fetch_all("SELECT username, display_name, role, scope_json, active FROM users ORDER BY username")
    return [{**{k: r[k] for k in ("username", "display_name", "role", "active")}, "scope": json.loads(r["scope_json"]) if r["scope_json"] else None,
             "permissions": sorted(ROLE_PERMISSIONS.get(r["role"], []))} for r in rows]


class UserPatch(BaseModel):
    role: str | None = None
    scope: list[str] | None = None
    all_geographies: bool = False
    active: bool | None = None
    confirm: bool = False


@router.patch("/admin/users/{username}")
def patch_user(username: str, body: UserPatch, ctx: Ctx = Depends(require("admin.users"))):
    u = db.fetch_one("SELECT * FROM users WHERE username=?", (username,))
    if not u:
        raise HTTPException(404, "User not found.")
    if body.role and body.role not in ROLE_PERMISSIONS:
        raise HTTPException(422, "Unknown role.")
    if body.active is False and not body.confirm:
        raise HTTPException(422, "Deactivation requires explicit confirmation (confirm=true).")
    if body.scope is not None and not set(body.scope) <= set(datastore.geographies()):
        raise HTTPException(422, "Unknown geography code in scope.")
    scope_json = u["scope_json"]
    if body.all_geographies:
        scope_json = None
    elif body.scope is not None:
        scope_json = json.dumps(body.scope)
    db.execute("UPDATE users SET role=COALESCE(?,role), scope_json=?, active=COALESCE(?,active) WHERE username=?",
               (body.role, scope_json, None if body.active is None else int(body.active), username))
    ctx.audit("admin.user.update", username, body.model_dump_json())
    return {"ok": True}


@router.get("/admin/permission-preview")
def perm_preview(username: str, ctx: Ctx = Depends(require("admin.users"))):
    u = security.load_user(username)
    if not u:
        raise HTTPException(404, "User not found or inactive.")
    cat = datastore.geographies()
    return {"username": username, "role": u.role, "permissions": sorted(u.perms),
            "data_access": "data.view" in u.perms,
            "geographies": [] if "data.view" not in u.perms else [g["name"] for c, g in cat.items() if u.scope is None or c in u.scope],
            "can_export": "data.export" in u.perms, "can_see_small_cells": "small_cells.view" in u.perms}


@router.get("/audit")
def audit(limit: int = 200, action: str | None = None, ctx: Ctx = Depends(require("audit.view"))):
    if action:
        return db.fetch_all("SELECT * FROM audit WHERE action LIKE ? ORDER BY id DESC LIMIT ?", (f"%{action}%", limit))
    return db.fetch_all("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
