from __future__ import annotations
import json, secrets
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from .. import db, datastore, signals, forecast, assistant, reports, config
from ..security import Ctx, get_ctx, require, check_geographies, rate_limit, scope_key, scope_covers, now_iso
from ..utils import to_py

router = APIRouter(prefix="/v1")


# ------------------------------ signals & rules ------------------------------
@router.get("/signals")
def list_signals(status: str | None = None, disease: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
                 ctx: Ctx = Depends(require("data.view"))):
    rows = db.fetch_all("SELECT * FROM signals")
    cat = datastore.geographies()
    rows = [r for r in rows if (ctx.user.scope is None or r["geography_code"] in ctx.user.scope)
            and (not status or r["status"] == status) and (not disease or r["disease_code"] == disease)]
    rows.sort(key=lambda r: (-signals.SEV_RANK.get(r["severity"], 0), r["created_at"], r["signal_id"]))
    total = len(rows)
    rows = rows[(page - 1) * page_size: page * page_size]
    for r in rows:
        r["district"] = cat[r["geography_code"]]["name"]
        r["detail"] = json.loads(r.pop("detail_json") or "{}")
    return to_py({"items": rows, "page": page, "page_size": page_size, "total": total,
                  "filters": {"status": status, "disease": disease}, "ordering": "severity desc, created asc, id"})


@router.get("/signals/{signal_id}")
def get_signal(signal_id: int, ctx: Ctx = Depends(require("data.view"))):
    s = db.fetch_one("SELECT * FROM signals WHERE signal_id=?", (signal_id,))
    if not s or (ctx.user.scope is not None and s["geography_code"] not in ctx.user.scope):
        raise HTTPException(404, "Signal not found in your scope.")
    s["detail"] = json.loads(s.pop("detail_json") or "{}")
    s["district"] = datastore.geographies()[s["geography_code"]]["name"]
    s["actions"] = db.fetch_all("SELECT ts,username,action,note FROM signal_actions WHERE signal_id=? ORDER BY id", (signal_id,))
    rule = db.fetch_one("SELECT * FROM rules WHERE rule_id=? AND version=?", (s["rule_id"], s["rule_version"]))
    s["rule"] = rule
    return to_py(s)


class ActionIn(BaseModel):
    action: str
    note: str | None = None
    owner: str | None = None
    due_at: str | None = None
    expected_version: int | None = None


@router.post("/signals/{signal_id}/actions")
def signal_action(signal_id: int, body: ActionIn, ctx: Ctx = Depends(require("data.view"))):
    s = signals.apply_action(signal_id, body.action, ctx.user, body.note, body.owner, body.due_at, body.expected_version)
    ctx.audit(f"signal.{body.action}", str(signal_id), body.note or "")
    return {"signal_id": signal_id, "status": s["status"], "version": s["version"]}


@router.post("/signals/run")
def run_signals(ctx: Ctx = Depends(require("rule.manage"))):
    snap = datastore.get_snapshot()
    res = signals.run_rules(snap["snapshot_id"], ctx.user.username)
    ctx.audit("signals.run", snap["snapshot_id"], json.dumps(res))
    return res


class RuleIn(BaseModel):
    rule_id: str | None = None
    name: str
    disease_code: str
    geography_code: str = "*"
    metric: str
    window_weeks: int = Field(2, ge=1, le=12)
    comparator: str
    threshold: float
    min_cases: int = Field(10, ge=0)
    severity: str = "medium"
    cooldown_weeks: int = Field(2, ge=0, le=12)
    owner: str = "approver"
    preview_acknowledged: bool = False


def _validate_rule(b: RuleIn):
    datastore.require_disease(b.disease_code)
    if b.metric not in signals.METRICS or b.comparator not in signals.COMPARATORS or b.severity not in signals.SEV_RANK:
        raise HTTPException(422, "Invalid metric, comparator or severity.")
    if b.geography_code != "*" and b.geography_code not in datastore.geographies():
        raise HTTPException(422, "Unknown geography.")


@router.get("/rules")
def get_rules(ctx: Ctx = Depends(require("data.view"))):
    return {"rules": signals.all_rules(), "metrics": signals.METRICS, "comparators": signals.COMPARATORS}


@router.post("/rules/preview")
def preview_rule(body: RuleIn, ctx: Ctx = Depends(require("rule.manage"))):
    _validate_rule(body)
    snap = datastore.get_snapshot()
    return to_py(signals.preview({**body.model_dump(), "version": 0, "rule_id": body.rule_id or "preview"}, snap["snapshot_id"]))


@router.post("/rules")
def save_rule(body: RuleIn, ctx: Ctx = Depends(require("rule.manage"))):
    _validate_rule(body)
    if not body.preview_acknowledged:
        raise HTTPException(422, "Preview historical triggers before activating a rule (set preview_acknowledged).")
    rid = body.rule_id or "R-" + secrets.token_hex(2).upper()
    ver = (db.fetch_one("SELECT COALESCE(MAX(version),0) v FROM rules WHERE rule_id=?", (rid,)) or {"v": 0})["v"] + 1
    db.execute("INSERT INTO rules VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (rid, ver, body.name, body.disease_code, body.geography_code, body.metric, body.window_weeks, body.comparator,
                body.threshold, body.min_cases, body.severity, body.cooldown_weeks, body.owner, 1, ctx.user.username, now_iso()))
    ctx.audit("rule.save", rid, f"version {ver}")
    return {"rule_id": rid, "version": ver}


# ------------------------------ forecasts ------------------------------
def _series_df(ctx: Ctx, disease: str, geography: str):
    snap = datastore.get_snapshot()
    datastore.require_disease(disease)
    if geography != "ALL":
        check_geographies(ctx.user, [geography])
    return snap, datastore.scoped_df(snap["snapshot_id"], ctx.user.scope, disease)


@router.get("/forecasts/eligibility")
def forecast_eligibility(disease: str, geography: str = "ALL", ctx: Ctx = Depends(require("forecast.run"))):
    snap, df = _series_df(ctx, disease, geography)
    s, meta = forecast.build_series(df, geography)
    return to_py({"snapshot_id": snap["snapshot_id"], "forecast_enabled": config.FORECAST_ENABLED, **forecast.eligibility(s, meta)})


class ForecastIn(BaseModel):
    disease: str
    geography: str = "ALL"
    horizon: int = Field(4, ge=1, le=4)


def _do_forecast(run_id: str, disease: str, geography: str, horizon: int, scope: list | None):
    try:
        snap = datastore.get_snapshot()
        df = datastore.scoped_df(snap["snapshot_id"], scope, disease)
        res = forecast.run(df, geography, horizon, snap["snapshot_id"])
        db.execute("UPDATE forecast_runs SET status='completed', result_json=? WHERE run_id=?", (json.dumps(to_py(res)), run_id))
    except Exception as e:  # noqa
        db.execute("UPDATE forecast_runs SET status='failed', result_json=? WHERE run_id=?", (json.dumps({"reason": f"Forecast failed: {e}"}), run_id))


@router.post("/forecasts", status_code=202)
def create_forecast(body: ForecastIn, bg: BackgroundTasks, ctx: Ctx = Depends(require("forecast.run"))):
    if not config.FORECAST_ENABLED:
        raise HTTPException(422, "Forecasting is disabled for this deployment (EPIDASH_FORECAST_ENABLED=false).")
    snap, _ = _series_df(ctx, body.disease, body.geography)
    run_id = "fc-" + secrets.token_hex(4)
    db.execute("INSERT INTO forecast_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
               (run_id, "running", body.disease, body.geography, body.horizon, snap["snapshot_id"], scope_key(ctx.user), None, ctx.user.username, now_iso()))
    bg.add_task(_do_forecast, run_id, body.disease, body.geography, body.horizon, ctx.user.scope)
    ctx.audit("forecast.create", run_id, f"{body.disease}/{body.geography}")
    return {"run_id": run_id, "status": "running"}


@router.get("/forecasts/{run_id}")
def get_forecast(run_id: str, ctx: Ctx = Depends(require("forecast.run"))):
    r = db.fetch_one("SELECT * FROM forecast_runs WHERE run_id=?", (run_id,))
    if not r or not scope_covers(ctx.user, r["scope_key"]):
        raise HTTPException(404, "Forecast run not found in your scope.")
    return {"run_id": run_id, "status": r["status"], "disease": r["disease_code"], "geography": r["geography_code"], "horizon": r["horizon"],
            "created_at": r["created_at"], "result": json.loads(r["result_json"]) if r["result_json"] else None}


@router.get("/forecasts")
def list_forecasts(ctx: Ctx = Depends(require("forecast.run"))):
    rows = db.fetch_all("SELECT run_id,status,disease_code,geography_code,horizon,snapshot_id,created_by,created_at,scope_key,result_json FROM forecast_runs ORDER BY created_at DESC LIMIT 30")
    out = []
    for r in rows:
        if scope_covers(ctx.user, r.pop("scope_key")):
            res = json.loads(r.pop("result_json") or "{}")
            r["available"] = res.get("available"); out.append(r)
    return out


# ------------------------------ AI ------------------------------
class AIIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    context: dict = {}


@router.post("/ai/queries")
def ai_query(body: AIIn, ctx: Ctx = Depends(require("ai.ask"))):
    rate_limit(ctx, "ai")
    snap = datastore.get_snapshot()
    res = assistant.answer(body.question, body.context or {}, ctx.user, snap)
    ctx.audit("ai.query", res.get("evidence_id") or "", f"{res['status']}: {body.question[:120]}")
    return to_py(res)


@router.get("/evidence/{evidence_id}")
def get_evidence(evidence_id: str, ctx: Ctx = Depends(require("data.view"))):
    e = db.fetch_one("SELECT * FROM evidence WHERE evidence_id=?", (evidence_id,))
    if not e or not scope_covers(ctx.user, e["scope_key"]):
        raise HTTPException(404, "Evidence record not found in your scope.")
    rec = json.loads(e["record_json"])
    revs = db.fetch_all("SELECT snapshot_id,created_at,status FROM snapshots ORDER BY created_at")
    return {"evidence_id": evidence_id, "question": e["question"], "snapshot_id": e["snapshot_id"], "ts": e["ts"], "record": rec,
            "revisions": revs, "newer_snapshot_available": datastore.latest_snapshot()["snapshot_id"] != e["snapshot_id"]}


# ------------------------------ reports ------------------------------
class ReportIn(BaseModel):
    title: str = "Situation report"
    disease: str
    weeks: int = Field(4, ge=1, le=26)
    include_provisional: bool = False


class ReportEdit(BaseModel):
    expected_version: int
    title: str | None = None
    sections: list[dict]


class ReportTransition(BaseModel):
    expected_version: int
    comment: str | None = None


class InsertIn(BaseModel):
    expected_version: int
    heading: str
    body: str


@router.get("/reports")
def reports_list(ctx: Ctx = Depends(require("report.read", "report.draft"))):
    return reports.list_reports(ctx.user)


@router.post("/reports")
def reports_create(body: ReportIn, ctx: Ctx = Depends(require("report.draft"))):
    datastore.require_disease(body.disease)
    r = reports.create_report(ctx.user, body.title, body.disease, body.weeks, body.include_provisional)
    ctx.audit("report.create", r["report_id"])
    return to_py(r)


@router.get("/reports/{rid}")
def reports_get(rid: str, version: int | None = None, ctx: Ctx = Depends(require("report.read", "report.draft"))):
    return to_py(reports.get_report(rid, ctx.user, version))


@router.put("/reports/{rid}")
def reports_put(rid: str, body: ReportEdit, ctx: Ctx = Depends(require("report.draft"))):
    r = reports.update_report(rid, ctx.user, body.expected_version, body.title, body.sections)
    ctx.audit("report.edit", rid, f"v{r['version']}")
    return to_py(r)


@router.post("/reports/{rid}/insert")
def reports_insert(rid: str, body: InsertIn, ctx: Ctx = Depends(require("report.draft"))):
    r = reports.insert_text(rid, ctx.user, body.expected_version, body.heading, body.body)
    ctx.audit("report.insert", rid)
    return to_py(r)


@router.post("/reports/{rid}/submit")
def reports_submit(rid: str, body: ReportTransition, ctx: Ctx = Depends(require("report.draft"))):
    r = reports.transition(rid, ctx.user, body.expected_version, "submit")
    ctx.audit("report.submit", rid)
    return to_py(r)


@router.post("/reports/{rid}/approve")
def reports_approve(rid: str, body: ReportTransition, ctx: Ctx = Depends(require("report.approve"))):
    r = reports.transition(rid, ctx.user, body.expected_version, "approve", body.comment)
    ctx.audit("report.approve", rid, f"v{r['version']}")
    return to_py(r)


@router.post("/reports/{rid}/return")
def reports_return(rid: str, body: ReportTransition, ctx: Ctx = Depends(require("report.approve"))):
    r = reports.transition(rid, ctx.user, body.expected_version, "return", body.comment)
    ctx.audit("report.return", rid, body.comment or "")
    return to_py(r)


@router.post("/reports/{rid}/comments")
def reports_comment(rid: str, body: ReportTransition, ctx: Ctx = Depends(require("report.read", "report.draft"))):
    return to_py(reports.add_comment(rid, ctx.user, body.comment or ""))


@router.get("/reports/{rid}/export")
def reports_export(rid: str, format: str = "docx", version: int | None = None, ctx: Ctx = Depends(require("data.export"))):
    if format not in ("docx", "md"):
        raise HTTPException(422, "format must be docx or md")
    data, mime, name = reports.export(rid, ctx.user, format, version)
    ctx.audit("report.export", rid, name)
    return Response(data, media_type=mime, headers={"Content-Disposition": f"attachment; filename={name}"})
