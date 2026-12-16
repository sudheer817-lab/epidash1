import json
import pandas as pd
import plotly.express as px
import streamlit as st
from frontend import ui
from frontend.api import ApiError


def render(api, ctx, flt, go_):
    st.title("Data quality")
    perms = ctx["user"]["permissions"]
    if "data.view" not in perms:
        return ui.not_allowed()
    q = api.get("/v1/data-quality")
    st.write(f"**Active snapshot:** `{q['snapshot']['snapshot_id']}` · source as of {q['snapshot']['source_as_of'][:16]} · last ingestion {q['last_ingestion']}")
    st.subheader("Source inventory")
    inv = pd.DataFrame(q["inventory"]); inv["missing_population_districts"] = inv["missing_population_districts"].map(lambda x: ", ".join(x) or "none")
    ui.table(inv)
    h = pd.DataFrame(q["heatmap"])
    pv = h.pivot(index="district", columns="week", values="completeness")
    fig = px.imshow(pv, aspect="auto", color_continuous_scale="Teal", labels=dict(color="Reporting %"), title="Facility reporting completeness (last 12 weeks)")
    ui.plot(fig)
    with st.expander("View as table"):
        ui.table(pv.round(1).reset_index())
    st.subheader("Revision history")
    ui.table(pd.DataFrame(q["snapshots"])[["snapshot_id", "revision_number", "status", "row_count", "created_at", "created_by", "note"]])
    if "data.import" in perms:
        st.subheader("Import wizard")
        st.download_button("Download CSV template", api.download("/v1/imports/template"), file_name="epidash_template.csv")
        f = st.file_uploader("Upload CSV or XLSX (≤50 MB / 250,000 rows)", type=["csv", "xlsx"])
        if f:
            try:
                info = api.post("/v1/imports/inspect", files={"file": (f.name, f.getvalue())})
                st.write(f"{info['rows']:,} rows · {len(info['columns'])} columns")
                fields = api.get("/v1/imports/fields")
                mapping = {}
                cols = ["(none)"] + info["columns"]
                grid = st.columns(3)
                for i, fld in enumerate(fields["required"] + fields["optional"]):
                    sm = info["suggested_mapping"].get(fld)
                    v = grid[i % 3].selectbox(fld + (" *" if fld in fields["required"] else ""), cols, index=cols.index(sm) if sm else 0, key=f"map_{fld}")
                    if v != "(none)": mapping[fld] = v
                if st.button("Validate", type="primary"):
                    j = api.post("/v1/imports", files={"file": (f.name, f.getvalue())}, data={"mapping": json.dumps(mapping)})
                    st.session_state["job"] = j["job_id"]
            except ApiError as e:
                st.error(e.message)
        if st.session_state.get("job"):
            j = api.get(f"/v1/imports/{st.session_state['job']}")
            s = j["summary"]
            st.write(f"Job `{j['job_id']}` · {j['status']} · valid **{s['rows_valid']}** · quarantined **{s['rows_quarantined']}**")
            if j["quarantine_sample"]:
                ui.table(pd.DataFrame(j["quarantine_sample"]))
                st.download_button("Download error rows", api.download(f"/v1/imports/{j['job_id']}/errors.csv"), file_name=f"{j['job_id']}_errors.csv")
            if "data.publish" in perms and j["status"] == "validated" and s["rows_valid"] and st.button("Publish validated rows as a new snapshot"):
                try:
                    r = api.post(f"/v1/imports/{j['job_id']}/publish"); st.success(f"Published snapshot {r['snapshot_id']}. Quarantined rows were NOT included."); st.rerun()
                except ApiError as e:
                    st.error(e.message)
