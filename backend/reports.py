"""Evidence-backed situation reports with a Draft -> In review -> Approved workflow and DOCX/Markdown export."""
from __future__ import annotations
import io, json, secrets
import pandas as pd
from docx import Document
from docx.shared import Pt
from fastapi import HTTPException
from . import db, datastore, metrics, assistant
from .security import now_iso, scope_key, scope_covers


def build_sections(user, snap: dict, disease: str, weeks: int, include_prov: bool) -> tuple[list[dict], dict]:
    cat, dcat = datastore.geographies(), datastore.diseases()
    df = datastore.scoped_df(snap["snapshot_id"], user.scope, disease)
    k = metrics.build_kpis(df, snap, weeks, None, include_prov, dcat[disease], cat)
    g = metrics.build_geo_metrics(df, weeks, None, include_prov, user.perms, cat)
    per = k["period"]
    dn = dcat[disease]["name"]
    kt = [{"Indicator": x["label"], "Value": x["display"], "Note": x["change_text"]} for x in k["kpis"]]
    top = [r for r in g["rows"] if r["status"] == "ok" and r["change_pct"] is not None]
    top = sorted(top, key=lambda r: -(r["new_cases"] - (r["prev_cases"] or 0)))[:5]
    tt = [{"District": r["name"], "Current": int(r["new_cases"]), "Previous": int(r["prev_cases"]), "Change": r["change_text"]} for r in top]
    sigs = db.fetch_all("SELECT * FROM signals WHERE disease_code=? AND status IN ('new','assigned','investigating','verified') ORDER BY signal_id", (disease,))
    sigs = [s for s in sigs if user.scope is None or s["geography_code"] in user.scope]
    st = [{"Signal": f"#{s['signal_id']}", "District": cat[s["geography_code"]]["name"], "Rule": s["rule_name"], "Status": s["status"]} for s in sigs[:10]]
    case_kpi = k["kpis"][0]
    sections = [
        {"id": "summary", "title": "Summary", "flagged": False, "table": None,
         "body": f"{dn}: {case_kpi['display']} reported cases in the {weeks} complete weeks from {per['start']} to {per['end']} "
                 f"({case_kpi['change_text']}). Figures are reporting-date counts from snapshot {snap['snapshot_id']} (source as of {snap['source_as_of'][:10]}). "
                 "Changes are descriptive and do not establish an outbreak or a cause."},
        {"id": "indicators", "title": "Key indicators", "flagged": False, "table": kt, "body": "Definitions are in the metric registry."},
        {"id": "districts", "title": "Districts with the largest increases", "flagged": False, "table": tt,
         "body": "Ranked by absolute change versus the previous comparable period. Suppressed or non-calculable areas are excluded."},
        {"id": "signals", "title": "Signals under review", "flagged": False, "table": st,
         "body": f"{len(sigs)} open signal(s). A signal is a prompt for review, not an outbreak declaration." if sigs else "No open signals."},
        {"id": "quality", "title": "Data quality and caveats", "flagged": False, "table": None,
         "body": " ".join([x["caveat"] for x in k["kpis"] if x["caveat"]]) +
                 (f" Provisional weeks excluded: {', '.join(k['provisional_weeks'][-1:])}." if k["provisional_weeks"] and not include_prov else "")},
        {"id": "methods", "title": "Methods and definitions", "flagged": False, "table": None,
         "body": "; ".join(f"{m['label']}: {m['formula']}" for m in metrics.METRIC_REGISTRY)},
    ]
    return sections, {"disease": disease, "weeks": weeks, "include_provisional": include_prov, "period": per}


def create_report(user, title: str, disease: str, weeks: int, include_prov: bool) -> dict:
    snap = datastore.get_snapshot()
    sections, filters = build_sections(user, snap, disease, weeks, include_prov)
    rid = "rpt-" + secrets.token_hex(3)
    content = {"title": title, "filters": filters, "sections": sections, "comments": []}
    now = now_iso()
    with db.tx() as c:
        c.execute("INSERT INTO reports VALUES (?,?,?,?,?)", (rid, title, user.username, now, scope_key(user)))
        c.execute("INSERT INTO report_versions VALUES (?,?,?,?,?,?,?,?)", (rid, 1, "draft", snap["snapshot_id"], json.dumps(content), user.username, None, now))
    return get_report(rid, user)


def _latest(rid: str) -> dict:
    r = db.fetch_one("SELECT * FROM report_versions WHERE report_id=? ORDER BY version DESC LIMIT 1", (rid,))
    if not r:
        raise HTTPException(404, "Report not found.")
    return r


def get_report(rid: str, user, version: int | None = None) -> dict:
    head = db.fetch_one("SELECT * FROM reports WHERE report_id=?", (rid,))
    if not head or not scope_covers(user, head["scope_key"]):
        raise HTTPException(404, "Report not found in your scope.")
    v = db.fetch_one("SELECT * FROM report_versions WHERE report_id=? AND version=?", (rid, version)) if version else _latest(rid)
    if not v:
        raise HTTPException(404, "Report version not found.")
    latest_snap = datastore.latest_snapshot()
    last_approved = db.fetch_one("SELECT MAX(version) m FROM report_versions WHERE report_id=? AND status='approved'", (rid,))["m"]
    return {"report_id": rid, "title": head["title"], "version": v["version"], "status": v["status"], "snapshot_id": v["snapshot_id"],
            "author": v["author"], "reviewer": v["reviewer"], "updated_at": v["updated_at"], "content": json.loads(v["content_json"]),
            "newer_snapshot_available": bool(latest_snap and latest_snap["snapshot_id"] != v["snapshot_id"]),
            "latest_version": _latest(rid)["version"], "last_approved_version": last_approved,
            "checks": checks(json.loads(v["content_json"]))}


def checks(content: dict) -> list[dict]:
    flagged = [s["title"] for s in content["sections"] if s.get("flagged")]
    return [{"name": "No sections flagged as unsupported narrative", "passed": not flagged, "detail": ", ".join(flagged)},
            {"name": "Every section has content", "passed": all(s["body"].strip() or s.get("table") for s in content["sections"]), "detail": ""}]


def list_reports(user) -> list[dict]:
    out = []
    for h in db.fetch_all("SELECT * FROM reports ORDER BY created_at DESC"):
        if scope_covers(user, h["scope_key"]):
            r = get_report(h["report_id"], user)
            out.append({k: r[k] for k in ("report_id", "title", "version", "status", "author", "updated_at", "snapshot_id", "newer_snapshot_available")})
    return out


def update_report(rid: str, user, expected_version: int, title: str | None, sections: list[dict]) -> dict:
    cur = get_report(rid, user)
    if expected_version != cur["latest_version"]:
        raise HTTPException(409, "The report changed since you opened it. Reload to continue.")
    content = cur["content"]
    if title:
        content["title"] = title
    by_id = {s["id"]: s for s in sections}
    for s in content["sections"]:
        if s["id"] in by_id:
            s["body"] = by_id[s["id"]]["body"]
            s["flagged"] = bool(by_id[s["id"]].get("flagged", False))
    for s in sections:                                  # user-added sections
        if s["id"].startswith("custom-") and s["id"] not in [x["id"] for x in content["sections"]]:
            content["sections"].append({"id": s["id"], "title": s.get("title", "Notes"), "body": s["body"], "flagged": bool(s.get("flagged")), "table": None})
    now = now_iso()
    if cur["status"] == "approved":                      # edits after approval => new draft needing approval
        with db.tx() as c:
            c.execute("INSERT INTO report_versions VALUES (?,?,?,?,?,?,?,?)", (rid, cur["version"] + 1, "draft", cur["snapshot_id"], json.dumps(content), user.username, None, now))
    else:
        db.execute("UPDATE report_versions SET content_json=?, status='draft', updated_at=?, reviewer=NULL WHERE report_id=? AND version=?",
                   (json.dumps(content), now, rid, cur["version"]))
    return get_report(rid, user)


def transition(rid: str, user, expected_version: int, action: str, comment: str | None = None) -> dict:
    cur = get_report(rid, user)
    if expected_version != cur["latest_version"]:
        raise HTTPException(409, "Stale version: the report has been updated. Reload and review again.")
    now = now_iso()
    content = cur["content"]
    if action == "submit":
        if cur["status"] != "draft":
            raise HTTPException(422, "Only drafts can be submitted for review.")
        new_status, reviewer = "in_review", None
    elif action in ("approve", "return"):
        if cur["status"] != "in_review":
            raise HTTPException(422, "Only reports that are in review can be approved or returned.")
        if cur["author"] == user.username:
            raise HTTPException(403, "Self-approval is not allowed: a different approver must review this report.")
        if action == "approve":
            bad = [c for c in cur["checks"] if not c["passed"]]
            if bad:
                raise HTTPException(422, "Approval is blocked: " + "; ".join(c["name"] for c in bad))
            new_status, reviewer = "approved", user.username
        else:
            if not (comment or "").strip():
                raise HTTPException(422, "Add a comment explaining why the report is returned.")
            new_status, reviewer = "draft", user.username
    else:
        raise HTTPException(422, "Unknown action.")
    if comment:
        content["comments"].append({"user": user.username, "ts": now, "text": comment, "action": action})
    db.execute("UPDATE report_versions SET status=?, reviewer=?, content_json=?, updated_at=? WHERE report_id=? AND version=?",
               (new_status, reviewer, json.dumps(content), now, rid, cur["version"]))
    return get_report(rid, user)


def add_comment(rid: str, user, text: str) -> dict:
    cur = get_report(rid, user)
    content = cur["content"]
    content["comments"].append({"user": user.username, "ts": now_iso(), "text": text, "action": "comment"})
    db.execute("UPDATE report_versions SET content_json=? WHERE report_id=? AND version=?", (json.dumps(content), rid, cur["version"]))
    return get_report(rid, user)


def insert_text(rid: str, user, expected_version: int, heading: str, body: str) -> dict:
    """Used for 'insert AI answer into draft'. The user explicitly applies it; review is still required."""
    cur = get_report(rid, user)
    if cur["status"] not in ("draft", "approved"):
        raise HTTPException(422, "Return the report to draft before inserting content.")
    secs = [{"id": s["id"], "body": s["body"], "flagged": s.get("flagged", False)} for s in cur["content"]["sections"]]
    secs.append({"id": f"custom-{secrets.token_hex(2)}", "title": heading[:80], "body": body, "flagged": False})
    return update_report(rid, user, expected_version, None, secs)


def export(rid: str, user, fmt: str, version: int | None = None) -> tuple[bytes, str, str]:
    r = get_report(rid, user, version)
    if r["status"] != "approved":
        raise HTTPException(403, "Only approved report versions can be exported.")
    c = r["content"]
    meta = f"Report {rid} v{r['version']} | snapshot {r['snapshot_id']} | author {r['author']} | approved by {r['reviewer']} | {r['updated_at']}"
    if fmt == "md":
        lines = [f"# {c['title']}", f"_{meta}_", ""]
        for s in c["sections"]:
            lines += [f"## {s['title']}", s["body"], ""]
            if s.get("table"):
                cols = list(s["table"][0].keys()) if s["table"] else []
                if cols:
                    lines += ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
                    lines += ["| " + " | ".join(str(row.get(k, "")) for k in cols) + " |" for row in s["table"]] + [""]
        lines.append("_Synthetic demonstration data. Descriptive reporting; not an outbreak declaration._")
        return "\n".join(lines).encode(), "text/markdown", f"{rid}_v{r['version']}.md"
    doc = Document()
    doc.styles["Normal"].font.size = Pt(11)
    doc.add_heading(c["title"], 0)
    p = doc.add_paragraph(meta); p.runs[0].italic = True
    for s in c["sections"]:
        doc.add_heading(s["title"], 1)
        doc.add_paragraph(s["body"])
        if s.get("table"):
            cols = list(s["table"][0].keys())
            t = doc.add_table(rows=1, cols=len(cols)); t.style = "Light Grid Accent 1"
            for i, k in enumerate(cols):
                t.rows[0].cells[i].text = str(k)
            for row in s["table"]:
                cells = t.add_row().cells
                for i, k in enumerate(cols):
                    cells[i].text = str(row.get(k, ""))
    doc.add_paragraph("Synthetic demonstration data. Descriptive reporting; not an outbreak declaration.")
    buf = io.BytesIO(); doc.save(buf)
    return buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", f"{rid}_v{r['version']}.docx"
