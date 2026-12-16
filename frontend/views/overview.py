import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from frontend import ui


def render(api, ctx, flt, go_):
    st.title("Overview")
    if "data.view" not in ctx["user"]["permissions"]:
        return ui.not_allowed("Administrators do not get automatic access to health data. Use Administration.")
    perms = ctx["user"]["permissions"]
    q = dict(disease=flt["disease"], weeks=flt["weeks"], include_provisional=flt["include_provisional"])
    res = api.get("/v1/metrics", **q)
    st.caption(f"Period {res['period']['start']} → {res['period']['end']} · previous {res['previous_period']['start']} → {res['previous_period']['end']}")
    cols = st.columns(4)
    for col, k in zip(cols, res["kpis"]):
        with col:
            ui.kpi_card(k)
            if st.button("Inspect definition", key=f"insp_{k['key']}"):
                ui.kpi_dialog(k, res["snapshot_id"])
    left, right = st.columns([8, 4])
    with left:
        st.subheader("Weekly reported cases")
        ts = pd.DataFrame(api.get("/v1/timeseries", disease=flt["disease"], start=None)["rows"])
        ts["period_start"] = pd.to_datetime(ts["period_start"])
        ts = ts.tail(78)
        fig = go.Figure(go.Scatter(x=ts["period_start"], y=ts["new_cases"], mode="lines+markers", name="Reported cases", line=dict(color=ui.TEAL)))
        for w in res["provisional_weeks"]:
            fig.add_vrect(x0=pd.Timestamp(w), x1=pd.Timestamp(w) + pd.Timedelta(days=7), fillcolor="#F59E0B", opacity=0.25, line_width=0,
                          annotation_text="provisional", annotation_position="top left")
        fig.update_layout(yaxis_title="cases per week", title=f"{flt['disease_name']} – all districts in scope")
        ui.plot(fig)
        last = ts.dropna(subset=["new_cases"]).iloc[-1]
        st.caption(f"Text summary: the latest week shown ({last['period_start']:%Y-%m-%d}) has {int(last['new_cases']):,} reported cases. Shaded weeks are provisional.")
        with st.expander("View chart data as a table"):
            ui.table(ts[["period_start", "new_cases", "completeness"]].rename(columns={"completeness": "completeness %"}))
    with right:
        st.subheader("Evidence brief")
        b = api.get("/v1/brief", disease=flt["disease"], weeks=flt["weeks"])
        if b["status"] == "answered":
            for c in b["claims"]:
                st.write(c["text"])
            for c in b["caveats"]:
                st.warning(c)
            if b.get("evidence_id") and st.button("Inspect evidence", key="brief_ev"):
                ui.evidence_dialog(api, b["evidence_id"])
        else:
            st.info(b["summary"])
        a, c = st.columns(2)
        if "ai.ask" in perms:
            a.button("Ask EpiDash", on_click=go_, args=("Ask EpiDash",), key="ov_ask")
        if "report.draft" in perms and c.button("Create situation report", type="primary", key="ov_rep"):
            r = api.post("/v1/reports", {"title": f"{flt['disease_name']} situation report", **q})
            st.session_state["open_report"] = r["report_id"]
            go_("Reports"); st.rerun()
    st.subheader("Signal queue")
    sig = api.get("/v1/signals", page_size=10)
    if not sig["items"]:
        st.info("No signals. Rules run against each new snapshot.")
    else:
        df = pd.DataFrame(sig["items"])[["signal_id", "severity", "district", "disease_code", "rule_name", "status", "owner", "due_at"]]
        df["severity"] = df["severity"].map(lambda s: {"high": "⛔ high", "critical": "⛔ critical", "medium": "⚠️ medium", "low": "ℹ️ low"}[s])
        ui.table(df)
        st.caption(f"{sig['total']} signals · ordered by {sig['ordering']}. A signal prompts review; it is not an outbreak declaration.")
        st.button("Open investigations", on_click=go_, args=("Investigations",), key="ov_inv")
