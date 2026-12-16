import pandas as pd
import streamlit as st
from frontend import ui
from frontend.api import ApiError


def render(api, ctx, flt, go_):
    st.title("Administration")
    perms = set(ctx["user"]["permissions"])
    tabs = st.tabs(["Metric registry", "Thresholds", "Users & roles", "Audit log"])
    with tabs[0]:
        ui.table(pd.DataFrame(api.get("/v1/metric-registry"))[["label", "version", "formula", "denominator", "note"]])
    with tabs[1]:
        if "data.view" not in perms:
            ui.not_allowed()
        else:
            rl = api.get("/v1/rules")
            ui.table(pd.DataFrame(rl["rules"])[["rule_id", "version", "name", "disease_code", "metric", "window_weeks", "comparator", "threshold", "min_cases", "severity", "cooldown_weeks", "owner", "active"]])
            if "rule.manage" in perms:
                st.subheader("New or updated threshold")
                dis = [d["disease_code"] for d in ctx["diseases"]]
                c = st.columns(4)
                name = c[0].text_input("Name", "Custom rule"); rid = c[1].text_input("Rule ID (blank = new; existing ID creates new version)")
                d = c[2].selectbox("Disease", dis, key="r_d"); met = c[3].selectbox("Metric", list(rl["metrics"]), format_func=rl["metrics"].get)
                c = st.columns(5)
                comp = c[0].selectbox("Comparator", list(rl["comparators"]), format_func=rl["comparators"].get)
                thr = c[1].number_input("Threshold", value=50.0); win = c[2].number_input("Window (weeks)", 1, 12, 2)
                minc = c[3].number_input("Min cases", 0, 1000, 10); sev = c[4].selectbox("Severity", ["low", "medium", "high", "critical"], index=1)
                body = dict(name=name, rule_id=rid or None, disease_code=d, metric=met, comparator=comp, threshold=thr, window_weeks=int(win), min_cases=int(minc), severity=sev)
                try:
                    if st.button("Preview historical triggers"):
                        st.session_state["rule_prev"] = api.post("/v1/rules/preview", body)
                    pv = st.session_state.get("rule_prev")
                    if pv:
                        st.info(f"Over {pv['weeks_evaluated']} past complete weeks this rule would have fired {pv['trigger_count']} time(s).")
                        if pv["triggers"]:
                            ui.table(pd.DataFrame(pv["triggers"]).tail(30))
                    if st.button("Activate (new version)", type="primary", disabled=not pv):
                        r = api.post("/v1/rules", {**body, "preview_acknowledged": True}); st.success(f"Saved {r['rule_id']} v{r['version']}."); st.session_state.pop("rule_prev", None)
                except ApiError as e:
                    st.error(e.message)
    with tabs[2]:
        if "admin.users" not in perms:
            ui.not_allowed("Only workspace administrators manage users and roles.")
        else:
            us = api.get("/v1/admin/users")
            ui.table(pd.DataFrame(us)[["username", "display_name", "role", "scope", "active"]])
            u = st.selectbox("Preview permission scope", [x["username"] for x in us])
            p = api.get("/v1/admin/permission-preview", username=u)
            st.json(p, expanded=False)
            st.subheader("Change access (takes effect on the user's next request)")
            c = st.columns(3)
            role = c[0].selectbox("Role", ["(unchanged)", "viewer", "analyst", "approver", "steward", "admin"])
            geos = c[1].text_input("Scope codes (comma-separated, e.g. AP06,AP07)")
            all_g = c[2].checkbox("All geographies")
            deact = st.checkbox("Deactivate this account (requires confirmation)")
            confirm = st.checkbox("I confirm this change") if deact else False
            if st.button("Apply"):
                try:
                    api.patch(f"/v1/admin/users/{u}", {"role": None if role == "(unchanged)" else role, "scope": [g.strip() for g in geos.split(",") if g.strip()] or None,
                                                       "all_geographies": all_g, "active": False if deact else None, "confirm": confirm})
                    st.success("Updated and audited."); st.rerun()
                except ApiError as e:
                    st.error(e.message)
    with tabs[3]:
        if "audit.view" not in perms:
            ui.not_allowed("Only administrators can read the audit log.")
        else:
            a = st.text_input("Filter by action (e.g. report, access.denied)")
            ui.table(pd.DataFrame(api.get("/v1/audit", action=a or None, limit=300)))
