import pandas as pd
import streamlit as st
from frontend import ui
from frontend.api import ApiError

BADGE = {"draft": "📝 Draft", "in_review": "🔍 In review", "approved": "✅ Approved"}


def render(api, ctx, flt, go_):
    st.title("Reports")
    perms = ctx["user"]["permissions"]
    if not ({"report.read", "report.draft"} & set(perms)):
        return ui.not_allowed()
    lst = api.get("/v1/reports")
    if "report.draft" in perms:
        with st.expander("Create situation report", expanded=not lst):
            dis = {d["disease_code"]: d["name"] for d in ctx["diseases"]}
            c = st.columns([3, 2, 1])
            t = c[0].text_input("Title", "Situation report")
            d = c[1].selectbox("Disease", list(dis), format_func=dis.get, key="rp_d")
            w = c[2].selectbox("Weeks", [2, 4, 8, 12], index=1, key="rp_w")
            if st.button("Create draft from current snapshot", type="primary"):
                r = api.post("/v1/reports", {"title": t, "disease": d, "weeks": w}); st.session_state["open_report"] = r["report_id"]; st.rerun()
    if not lst:
        return st.info("No reports yet.")
    ids = [r["report_id"] for r in lst]
    default = ids.index(st.session_state["open_report"]) if st.session_state.get("open_report") in ids else 0
    rid = st.selectbox("Report", ids, index=default, format_func=lambda x: f"{x} – {next(r['title'] for r in lst if r['report_id']==x)} ({next(r['status'] for r in lst if r['report_id']==x)})")
    r = api.get(f"/v1/reports/{rid}")
    c = r["content"]
    st.markdown(f"### {BADGE[r['status']]} · v{r['version']} · owner {r['author']} · snapshot `{r['snapshot_id']}` · saved {r['updated_at']}")
    if r["newer_snapshot_available"]:
        st.warning("A newer data snapshot exists. This report still reproduces exactly from its pinned snapshot.")
    left, mid, right = st.columns([1, 4, 2])
    left.markdown("**Sections**")
    for s in c["sections"]:
        left.write("• " + s["title"])
    editable = "report.draft" in perms and r["status"] in ("draft", "approved")
    with mid:
        edits = []
        for s in c["sections"]:
            st.subheader(s["title"])
            body = st.text_area("Narrative", s["body"], key=f"b_{rid}_{r['version']}_{s['id']}", disabled=not editable, label_visibility="collapsed")
            flag = st.checkbox("Flag as unsupported narrative", s.get("flagged", False), key=f"f_{rid}_{r['version']}_{s['id']}", disabled=not editable)
            if s.get("table"):
                ui.table(pd.DataFrame(s["table"]))
            edits.append({"id": s["id"], "body": body, "flagged": flag})
        if editable and st.button("Save changes"):
            if r["status"] == "approved":
                st.info("Editing an approved report creates a new draft that needs approval.")
            api.put(f"/v1/reports/{rid}", {"expected_version": r["version"], "sections": edits}); st.rerun()
    with right:
        st.markdown("**Quality checks**")
        for k in r["checks"]:
            st.write(("✅ " if k["passed"] else "⛔ ") + k["name"] + (f" — {k['detail']}" if k["detail"] else ""))
        st.markdown("**Comments**")
        for k in c["comments"]:
            st.caption(f"{k['ts']} · {k['user']} ({k['action']}): {k['text']}")
        cm = st.text_area("Comment / return reason", key=f"cm_{rid}_{r['version']}")
        try:
            if st.button("Add comment") and cm:
                api.post(f"/v1/reports/{rid}/comments", {"expected_version": r["version"], "comment": cm}); st.rerun()
            if r["status"] == "draft" and "report.draft" in perms and st.button("Submit for review", type="primary"):
                api.post(f"/v1/reports/{rid}/submit", {"expected_version": r["version"]}); st.rerun()
            if r["status"] == "in_review" and "report.approve" in perms:
                blocked = any(not k["passed"] for k in r["checks"])
                if st.button("Approve", type="primary", disabled=blocked):
                    api.post(f"/v1/reports/{rid}/approve", {"expected_version": r["version"], "comment": cm or None}); st.rerun()
                if st.button("Return with comments"):
                    api.post(f"/v1/reports/{rid}/return", {"expected_version": r["version"], "comment": cm}); st.rerun()
        except ApiError as e:
            st.error(e.message)
        if r["last_approved_version"] and "data.export" in perms:
            fmt = st.radio("Export format", ["docx", "md"], horizontal=True)
            try:
                data = api.download(f"/v1/reports/{rid}/export", format=fmt, version=r["last_approved_version"])
                st.download_button(f"Download approved v{r['last_approved_version']} (.{fmt})", data, file_name=f"{rid}_v{r['last_approved_version']}.{fmt}")
            except ApiError as e:
                st.error(e.message)
