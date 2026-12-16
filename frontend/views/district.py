import pandas as pd
import plotly.express as px
import streamlit as st
from frontend import ui


def render(api, ctx, flt, go_):
    st.title("District detail")
    if "data.view" not in ctx["user"]["permissions"]:
        return ui.not_allowed()
    dis = {d["disease_code"]: d["name"] for d in ctx["diseases"]}
    names = {g["geography_code"]: g["name"] for g in ctx["geographies"]}
    c1, c2, c3 = st.columns(3)
    code = c1.selectbox("District", list(names), format_func=names.get)
    d = c2.selectbox("Disease", list(dis), format_func=dis.get, key="dd_dis")
    w = c3.select_slider("Window (weeks)", [1, 2, 4, 8, 12], value=4, key="dd_w")
    r = api.get(f"/v1/districts/{code}", disease=d, weeks=w)
    st.caption(f"Statewide › {names[code]} · boundary version {r['geography']['boundary_version']} · snapshot {r['snapshot_id']}")
    s = r["summary"] or {}
    k = st.columns(4)
    k[0].metric("Cases", ui.fmt_num(s.get("new_cases")) if not s.get("suppressed") else "Suppressed", s.get("change_text"))
    k[1].metric("Incidence /100k", ui.fmt_num(s.get("incidence"), 1) if s.get("status") != "denominator_missing" else "Not calculable")
    k[2].metric("Positivity", ui.fmt_num(s.get("positivity"), 1, "%") if s.get("positivity") is not None else "Not calculable")
    k[3].metric("Reporting", ui.fmt_num(s.get("completeness"), 1, "%"))
    ts = pd.DataFrame(r["series"]); ts["period_start"] = pd.to_datetime(ts["period_start"])
    ui.plot(px.line(ts, x="period_start", y="new_cases", markers=True, title="Weekly reported cases (last 104 weeks)"))
    a, b = st.columns(2)
    with a:
        st.subheader("Source coverage (last 12 weeks)")
        cov = pd.DataFrame(r["coverage"]); cov["completeness %"] = (cov["reporting"] / cov["expected"] * 100).round(1)
        ui.table(cov)
        p = r["population"]
        st.write("**Population:** " + (f"{int(p['value']):,} (reference year {p['reference_year']}, {p['source']})" if p else "⚠️ missing — incidence cannot be calculated"))
    with b:
        st.subheader("Definitions and revisions")
        ui.table(pd.DataFrame(r["definitions"]))
        ui.table(pd.DataFrame(r["revisions"]))
