"""Threshold rules (versioned), signal generation (deduplicated), lifecycle."""
from __future__ import annotations
import json
import numpy as np
import pandas as pd
from fastapi import HTTPException
from . import db, datastore, metrics
from .security import now_iso

COMPARATORS = {"pct_change_gt": "% change vs previous equal window >", "gte": "value >=", "zscore_gt": "z-score vs prior windows >"}
METRICS = {"new_cases": "Reported cases", "incidence": "Incidence per 100,000", "positivity": "Test positivity (%)"}
SEV_RANK = {"critical": 3, "high": 2, "medium": 1, "low": 0}

TRANSITIONS = {  # status -> {action: new_status}
    "new": {"assign": "assigned", "dismiss": "dismissed"},
    "assigned": {"start": "investigating", "dismiss": "dismissed", "assign": "assigned"},
    "investigating": {"verify": "verified", "dismiss": "dismissed", "assign": "investigating"},
    "verified": {"close": "closed"},
    "dismissed": {"close": "closed", "reopen": "new"},
    "closed": {"reopen": "investigating"},
}
REASON_REQUIRED = {"dismiss", "close", "reopen", "verify"}
ACTION_PERM = {"assign": "signal.assign", "start": "signal.assign", "dismiss": "signal.dismiss", "verify": "signal.verify",
               "close": "signal.close", "reopen": "signal.reopen", "comment": "signal.assign"}


def seed_default_rules():
    if db.fetch_one("SELECT 1 FROM rules LIMIT 1"):
        return
    now = now_iso()
    base = [
        ("R-DEN-RISE", "Dengue: cases rise sharply", "DEN", "new_cases", 2, "pct_change_gt", 50, 20, "high", 2),
        ("R-DEN-Z", "Dengue: unusual vs recent baseline", "DEN", "new_cases", 2, "zscore_gt", 2.5, 20, "high", 2),
        ("R-MAL-RISE", "Malaria: cases rise sharply", "MAL", "new_cases", 2, "pct_change_gt", 40, 10, "medium", 2),
        ("R-MAL-POS", "Malaria: high test positivity", "MAL", "positivity", 2, "gte", 12, 10, "medium", 2),
    ]
    for rid, name, dis, met, win, comp, thr, minc, sev, cd in base:
        db.execute("INSERT INTO rules VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (rid, 1, name, dis, "*", met, win, comp, thr, minc, sev, cd, "approver", 1, "system", now))


def active_rules() -> list[dict]:
    return db.fetch_all("""SELECT r.* FROM rules r JOIN (SELECT rule_id, MAX(version) v FROM rules GROUP BY rule_id) m
                           ON r.rule_id=m.rule_id AND r.version=m.v WHERE r.active=1""")


def all_rules() -> list[dict]:
    return db.fetch_all("""SELECT r.* FROM rules r JOIN (SELECT rule_id, MAX(version) v FROM rules GROUP BY rule_id) m
                           ON r.rule_id=m.rule_id AND r.version=m.v ORDER BY r.rule_id""")


def _metric_value(agg: pd.DataFrame, code: str, metric: str):
    if code not in agg.index:
        return np.nan
    return agg.loc[code, metric]


def evaluate(rule: dict, df_dis: pd.DataFrame, end: pd.Timestamp) -> list[dict]:
    """Evaluate one rule for every district at window ending `end`."""
    w = int(rule["window_weeks"])
    cur_w = [end - pd.Timedelta(days=7 * i) for i in range(w - 1, -1, -1)]
    prev_w = [cur_w[0] - pd.Timedelta(days=7 * i) for i in range(w, 0, -1)]
    cur, prev = metrics.aggregate(df_dis, cur_w), metrics.aggregate(df_dis, prev_w)
    base_aggs = []
    if rule["comparator"] == "zscore_gt":
        for k in range(1, 7):
            ws_ = [cur_w[0] - pd.Timedelta(days=7 * (k * w - j)) for j in range(0, w)]
            ws_ = [x for x in ws_]
            ws_ = sorted([cur_w[0] - pd.Timedelta(days=7 * (k * w - j)) for j in range(w)])
            base_aggs.append(metrics.aggregate(df_dis, ws_))
    codes = [rule["geography_code"]] if rule["geography_code"] != "*" else sorted(cur.index)
    out = []
    for code in codes:
        v = _metric_value(cur, code, rule["metric"])
        cases = _metric_value(cur, code, "new_cases")
        res = {"geography_code": code, "value": v, "triggered": False, "previous": None, "detail": {}}
        if pd.isna(v) or pd.isna(cases) or cases < rule["min_cases"]:
            res["detail"]["note"] = "minimum-data rule not met"
            out.append(res); continue
        if rule["comparator"] == "gte":
            res["triggered"] = bool(v >= rule["threshold"])
        elif rule["comparator"] == "pct_change_gt":
            p = _metric_value(prev, code, rule["metric"])
            res["previous"] = p
            if pd.isna(p):
                res["detail"]["note"] = "previous window unavailable"
            elif p == 0:
                res["triggered"] = bool(v > 0)
                res["detail"]["note"] = "from zero"
            else:
                pct = (v - p) / p * 100
                res["detail"]["pct_change"] = pct
                res["triggered"] = bool(pct > rule["threshold"])
        elif rule["comparator"] == "zscore_gt":
            vals = [_metric_value(a, code, rule["metric"]) for a in base_aggs]
            vals = [x for x in vals if not pd.isna(x)]
            if len(vals) < 4:
                res["detail"]["note"] = "insufficient baseline windows"
            else:
                mu, sd = float(np.mean(vals)), float(np.std(vals, ddof=1))
                z = (v - mu) / max(sd, 1.0)
                res["previous"] = mu
                res["detail"].update({"baseline_mean": mu, "baseline_sd": sd, "zscore": z})
                res["triggered"] = bool(z > rule["threshold"])
        out.append(res)
    return out


def run_rules(snapshot_id: str, username: str, end_week: str | None = None) -> dict:
    df = datastore.load_snapshot_df(snapshot_id)
    created, skipped = 0, 0
    for rule in active_rules():
        d = df[df["disease_code"] == rule["disease_code"]]
        if d.empty:
            continue
        ws = metrics.week_summary(d)
        end = pd.Timestamp(end_week) if end_week else ws[~ws["provisional"]].index.max()
        for r in evaluate(rule, d, end):
            if not r["triggered"]:
                continue
            w = int(rule["window_weeks"])
            wstart = end - pd.Timedelta(days=7 * (w - 1))
            key = f"{rule['disease_code']}|{r['geography_code']}|{rule['rule_id']}|v{rule['version']}|{end:%Y-%m-%d}"
            recent = db.fetch_one("""SELECT 1 FROM signals WHERE rule_id=? AND geography_code=? AND disease_code=? AND window_end>=?""",
                                  (rule["rule_id"], r["geography_code"], rule["disease_code"],
                                   (end - pd.Timedelta(days=7 * int(rule["cooldown_weeks"]))).strftime("%Y-%m-%d")))
            if recent and not db.fetch_one("SELECT 1 FROM signals WHERE dedupe_key=?", (key,)):
                skipped += 1; continue
            now = now_iso()
            with db.tx() as c:
                cur = c.execute("""INSERT OR IGNORE INTO signals(dedupe_key,rule_id,rule_version,rule_name,disease_code,geography_code,
                    window_start,window_end,severity,status,owner,due_at,value,threshold,detail_json,snapshot_id,version,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (key, rule["rule_id"], rule["version"], rule["name"], rule["disease_code"], r["geography_code"],
                     f"{wstart:%Y-%m-%d}", f"{end + pd.Timedelta(days=6):%Y-%m-%d}", rule["severity"], "new", rule["owner"],
                     (pd.Timestamp.now() + pd.Timedelta(days=3)).strftime("%Y-%m-%d"),
                     None if pd.isna(r["value"]) else float(r["value"]), rule["threshold"],
                     json.dumps({"metric": rule["metric"], "comparator": rule["comparator"], "previous": None if r["previous"] is None or pd.isna(r["previous"]) else float(r["previous"]),
                                 **{k: (None if isinstance(v, float) and np.isnan(v) else v) for k, v in r["detail"].items()}}),
                     snapshot_id, 1, now, now))
                if cur.rowcount:
                    created += 1
                    c.execute("INSERT INTO signal_actions(signal_id,ts,username,action,note) VALUES (?,?,?,?,?)",
                              (cur.lastrowid, now, username, "created", f"Generated by {rule['rule_id']} v{rule['version']}"))
    return {"created": created, "skipped_cooldown": skipped}


def preview(rule: dict, snapshot_id: str, n_weeks: int = 26) -> dict:
    """Show historical triggers before activating a rule."""
    df = datastore.load_snapshot_df(snapshot_id)
    d = df[df["disease_code"] == rule["disease_code"]]
    ws = metrics.week_summary(d)
    ends = list(ws[~ws["provisional"]].index[-n_weeks:])
    hits = []
    for e in ends:
        for r in evaluate(rule, d, e):
            if r["triggered"]:
                hits.append({"week_end": e.strftime("%Y-%m-%d"), "geography_code": r["geography_code"],
                             "value": None if pd.isna(r["value"]) else float(r["value"])})
    return {"weeks_evaluated": len(ends), "trigger_count": len(hits), "triggers": hits[:200]}


def apply_action(signal_id: int, action: str, user, note: str | None, owner: str | None, due_at: str | None, expected_version: int | None):
    s = db.fetch_one("SELECT * FROM signals WHERE signal_id=?", (signal_id,))
    if not s or (user.scope is not None and s["geography_code"] not in user.scope):
        raise HTTPException(404, "Signal not found in your scope.")
    if ACTION_PERM.get(action) is None:
        raise HTTPException(422, f"Unknown action '{action}'.")
    if ACTION_PERM[action] not in user.perms:
        raise HTTPException(403, f"Your role ({user.role}) cannot '{action}' signals.")
    if expected_version is not None and expected_version != s["version"]:
        raise HTTPException(409, "This signal was changed by someone else. Reload to see the latest version.")
    if action in REASON_REQUIRED and not (note or "").strip():
        raise HTTPException(422, f"A reason is required to {action} a signal.")
    new_status = s["status"]
    if action != "comment":
        allowed = TRANSITIONS.get(s["status"], {})
        if action not in allowed:
            raise HTTPException(422, f"Cannot {action} a signal that is '{s['status']}'. Allowed: {', '.join(allowed) or 'none'}.")
        new_status = allowed[action]
        if action == "assign" and not owner:
            raise HTTPException(422, "Choose an owner to assign.")
    now = now_iso()
    with db.tx() as c:
        c.execute("""UPDATE signals SET status=?, owner=COALESCE(?,owner), due_at=COALESCE(?,due_at), version=version+1, updated_at=?,
                     closed_reason=CASE WHEN ? IN ('close','dismiss') THEN ? ELSE closed_reason END WHERE signal_id=?""",
                  (new_status, owner if action == "assign" else None, due_at if action == "assign" else None, now, action, note, signal_id))
        c.execute("INSERT INTO signal_actions(signal_id,ts,username,action,note) VALUES (?,?,?,?,?)",
                  (signal_id, now, user.username, action, (note or "") + (f" [owner={owner}]" if owner and action == "assign" else "")))
    return db.fetch_one("SELECT * FROM signals WHERE signal_id=?", (signal_id,))
