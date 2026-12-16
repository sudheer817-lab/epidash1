import pandas as pd
import plotly.express as px
import streamlit as st
from streamlit_folium import st_folium
from frontend import ui
from frontend.maps import build_map


def render(api, ctx, flt, go_):
    st.title("Surveillance explorer")
    if "data.view" not in ctx["user"]["permissions"]:
        return ui.not_allowed()
    geo = api.get("/v1/geo-metrics", disease=flt["disease"], weeks=flt["weeks"], include_provisional=flt["include_provisional"])
    rows = geo["rows"]
    names = {r["geography_code"]: r["name"] for r in rows}
    if "pending_sel" in st.session_state:
        st.session_state["sel_geos"] = st.session_state.pop("pending_sel")
    c1, c2, c3 = st.columns([2, 4, 2])
    metric = c1.radio("Show", ["cases", "rate"], format_func={"cases": "Counts", "rate": "Rates (per 100,000)"}.get, horizontal=True)
    sel = c2.multiselect("Compare areas (up to 4)", list(names), format_func=names.get, max_selections=4, key="sel_geos")
    with c3:
        if "views.save" in ctx["user"]["permissions"]:
            vn = st.text_input("Save view as", key="vname", placeholder="e.g. Krishna dengue")
            if st.button("Save view") and vn:
                api.post("/v1/views", {"name": vn, "view": {**flt, "sel": sel, "metric": metric}}); st.success("View saved.")
    mc, tc = st.columns([5, 6])
    with mc:
        out = st_folium(build_map(rows, metric, sel), height=520, returned_objects=["last_object_clicked_tooltip"], key="map")
        clicked = (out or {}).get("last_object_clicked_tooltip")
        if clicked and clicked != st.session_state.get("last_click"):
            st.session_state["last_click"] = clicked
            code = next((c for c, n in names.items() if n == clicked), None)
            if code and code not in sel and len(sel) < 4:
                st.session_state["pending_sel"] = sel + [code]; st.rerun()
        st.caption("Click a marker to add it to the comparison. A keyboard-accessible table is on the right.")
    with tc:
        df = pd.DataFrame(rows)
        show = pd.DataFrame({"Rank": df["rank"], "District": df["name"], "Cases": df["new_cases"], "Previous": df["prev_cases"], "Change": df["change_text"],
                             "Per 100k": df["incidence"].round(1), "Positivity %": df["positivity"].round(1), "Reporting %": df["completeness"].round(1),
                             "Status": df["status"].map(lambda s: {"ok": "✅ ok", "suppressed": "🔒 suppressed", "denominator_missing": "⚠️ no denominator", "no_data": "➖ no data"}[s])})
        ui.table(show)
        st.caption(f"Period {geo['period']['start']} → {geo['period']['end']} vs previous equal window. Suppressed / missing areas never rank as zero. "
                   f"Small-cell threshold: counts of 1–{geo['small_cell_threshold']-1} hidden for roles without small-count access.")
    st.subheader("Epidemic curve" + (" and comparison" if sel else ""))
    ts = pd.DataFrame(api.get("/v1/timeseries", disease=flt["disease"], geography=",".join(sel) if sel else None)["rows"])
    ts["period_start"] = pd.to_datetime(ts["period_start"])
    ts["Area"] = ts["geography_code"].map(lambda c: names.get(c, "All districts"))
    ts = ts[ts["period_start"] >= ts["period_start"].max() - pd.Timedelta(weeks=52)]
    ycol = "incidence" if metric == "rate" else "new_cases"
    fig = px.bar(ts, x="period_start", y=ycol, color="Area", barmode="group") if not sel else px.line(ts, x="period_start", y=ycol, color="Area", markers=True)
    fig.update_layout(yaxis_title="per 100,000" if metric == "rate" else "reported cases", xaxis_title="Week starting")
    ui.plot(fig)
    with st.expander("View chart data as a table"):
        ui.table(ts[["period_start", "Area", "new_cases", "incidence", "suppressed"]])
    st.info("Demographic strata: this MVP dataset contains only the 'ALL' stratum, so no age/sex breakdown is available. Add stratum fields in the import mapping to enable it.")
