import time
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from frontend import ui


def render(api, ctx, flt, go_):
    st.title("Forecast studio")
    perms = ctx["user"]["permissions"]
    if "forecast.run" not in perms:
        return ui.not_allowed("Forecasting is available to analysts and approvers.")
    dis = {d["disease_code"]: d["name"] for d in ctx["diseases"]}
    geos = {"ALL": "All districts in my scope"} | {g["geography_code"]: g["name"] for g in ctx["geographies"]}
    c1, c2, c3 = st.columns(3)
    d = c1.selectbox("Disease", list(dis), format_func=dis.get)
    g = c2.selectbox("Area", list(geos), format_func=geos.get)
    h = c3.select_slider("Horizon (weeks)", [1, 2, 3, 4], value=4)
    el = api.get("/v1/forecasts/eligibility", disease=d, geography=g)
    with st.container(border=True):
        st.subheader("Eligibility")
        st.write(f"{'✅ Eligible' if el['eligible'] else '⛔ Not eligible'} · {el['n_observations']} weekly observations · period completeness {el['period_completeness']:.0%} · "
                 f"definitions: {', '.join(el['definition_versions'])}")
        for r in el["reasons"]:
            st.error(r)
        if not el["eligible"]:
            st.info("Observed trend is still available in Surveillance explorer.")
    if st.button("Run forecast", type="primary", disabled=not el["eligible"]):
        run = api.post("/v1/forecasts", {"disease": d, "geography": g, "horizon": h})
        with st.status("Running validation backtest and forecast…", expanded=False) as s:
            for _ in range(120):
                res = api.get(f"/v1/forecasts/{run['run_id']}")
                if res["status"] != "running":
                    break
                time.sleep(1)
            s.update(label=f"Run {res['run_id']}: {res['status']}", state="complete")
        st.session_state["fc_run"] = res
    res = st.session_state.get("fc_run")
    if res and res["result"]:
        r = res["result"]
        st.caption(f"Run {res['run_id']} · snapshot {r.get('snapshot_id')} · training cutoff {r.get('training_cutoff')} · {r.get('method')}")
        if not r.get("available"):
            st.error(r.get("reason", "Forecast unavailable."))
        bt = r.get("backtest")
        if r.get("history"):
            hist = pd.DataFrame(r["history"]); hist["period_start"] = pd.to_datetime(hist["period_start"])
            fig = go.Figure(go.Scatter(x=hist["period_start"], y=hist["value"], name="Observed", line=dict(color=ui.NAVY)))
            if r.get("available"):
                f = pd.DataFrame(r["forecast"]); f["period_start"] = pd.to_datetime(f["period_start"])
                b = pd.DataFrame(r["baseline_forecast"]); b["period_start"] = pd.to_datetime(b["period_start"])
                for lo, hi, name, op in (("q0025", "q0975", "95% interval", 0.15), ("q0100", "q0900", "80% interval", 0.3)):
                    fig.add_trace(go.Scatter(x=list(f["period_start"]) + list(f["period_start"][::-1]), y=list(f[hi]) + list(f[lo][::-1]), fill="toself",
                                             fillcolor=f"rgba(8,126,139,{op})", line=dict(width=0), name=name))
                fig.add_trace(go.Scatter(x=f["period_start"], y=f["q0500"], name="Median forecast", line=dict(color=ui.TEAL, width=3)))
                fig.add_trace(go.Scatter(x=b["period_start"], y=b["q0500"], name="Seasonal-naive baseline", line=dict(color="#92400E", dash="dot")))
            fig.update_layout(title="Observed weekly cases and forecast", yaxis_title="cases per week")
            ui.plot(fig)
            if r.get("available"):
                st.caption("Intervals are statistical prediction intervals, not 'AI confidence'. " + r["intervals_note"])
                ui.table(f.rename(columns=lambda c: c.replace("q0500", "median").replace("q0100", "10%").replace("q0900", "90%").replace("q0025", "2.5%").replace("q0975", "97.5%")))
        if bt and bt.get("n_eval"):
            st.subheader("Backtest and release gates")
            ui.table(pd.DataFrame({"Model": bt["model"], "Seasonal-naive": bt["baseline"]}).T.rename(columns={"wis": "Weighted interval score", "mae": "MAE", "coverage80": "80% coverage"}).reset_index(names="Method"))
            for c in r["gates"]["checks"]:
                st.write(("✅ " if c["passed"] else "⛔ ") + f"{c['name']} — {c['detail']}")
            st.caption(f"{bt['n_eval']} rolling-origin evaluation cases · validation period {bt['validation_period'][0]} → {bt['validation_period'][1]}. "
                       "Limitation: only the latest snapshot is available, so past data-revision leakage is not simulated.")
    runs = api.get("/v1/forecasts")
    if runs:
        with st.expander("Saved runs"):
            ui.table(pd.DataFrame(runs)[["run_id", "disease_code", "geography_code", "horizon", "available", "created_by", "created_at", "snapshot_id"]])
