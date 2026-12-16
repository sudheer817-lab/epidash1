import pandas as pd
import streamlit as st
from frontend import ui
from frontend.api import ApiError

SUGGEST = ["Which districts increased most over the previous four complete weeks?", "Which districts have the highest incidence per 100,000?",
           "What is the test positivity this period?", "Which districts have the lowest reporting completeness?"]


def render(api, ctx, flt, go_):
    st.title("Ask EpiDash")
    perms = ctx["user"]["permissions"]
    if "ai.ask" not in perms:
        return ui.not_allowed("Ask EpiDash is available to analysts and approvers.")
    dis = {d["disease_code"]: d["name"] for d in ctx["diseases"]}
    c1, c2 = st.columns(2)
    d = c1.selectbox("Disease context", list(dis), format_func=dis.get, key="ask_dis")
    w = c2.select_slider("Default window (weeks)", [1, 2, 4, 8, 12], value=4, key="ask_w")
    sc = ctx["user"]["scope"]
    st.markdown(ui.chip(f"Disease: {dis[d]}") + ui.chip(f"Window: {w} complete weeks") + ui.chip("Snapshot: " + ctx["snapshot"]["snapshot_id"]) +
                ui.chip("Scope: " + ("all districts" if sc is None else ", ".join(sc))), unsafe_allow_html=True)
    st.caption("Answers use only your authorised data. Numbers come from deterministic services; the assistant cannot publish, edit data or change thresholds.")
    q = None
    cols = st.columns(2)
    for i, s in enumerate(SUGGEST):
        if cols[i % 2].button(s, key=f"sg{i}"):
            q = s
    typed = st.chat_input("Ask about cases, incidence, positivity or reporting completeness…")
    q = typed or q
    hist = st.session_state.setdefault("ask_hist", [])
    if q:
        with st.status("Interpreting question → running approved analytics tools…") as s:
            try:
                a = api.post("/v1/ai/queries", {"question": q, "context": {"disease": d, "weeks": w}})
                s.update(label="Completed", state="complete")
                hist.insert(0, a)
            except ApiError as e:
                s.update(label="Failed", state="error"); st.error(e.message)
    reports = None
    for i, a in enumerate(hist[:6]):
        with st.container(border=True):
            st.markdown(f"**Q:** {a['question']}")
            st.caption(f"Interpretation: {a['interpretation']}")
            if a["status"] != "answered":
                (st.warning if a["status"] in ("refused", "unsupported") else st.info)(a["summary"])
                if a.get("options"):
                    st.write("Options: " + ", ".join(a["options"]))
                continue
            for c in a["claims"]:
                st.markdown(f"**{c['kind'].capitalize()}:** {c['text']}")
            st.write(a["summary"])
            ui.table(pd.DataFrame(a["result"]["table"]))
            for c in a["caveats"]:
                st.warning(c)
            st.caption(f"Method: {a['method']} · Data as of {a['data_as_of'][:16]} · {a['snapshot_id']} · model: {a['model']}")
            b1, b2 = st.columns(2)
            if b1.button("Inspect evidence", key=f"ev{i}"):
                ui.evidence_dialog(api, a["evidence_id"])
            if "report.draft" in perms:
                if reports is None:
                    reports = [r for r in api.get("/v1/reports") if r["status"] in ("draft", "approved")]
                if reports:
                    pick = b2.selectbox("Insert into draft", [r["report_id"] for r in reports], key=f"pk{i}",
                                        format_func=lambda x: f"{x} – {next(r['title'] for r in reports if r['report_id']==x)}")
                    if b2.button("Insert answer", key=f"ins{i}"):
                        rep = next(r for r in reports if r["report_id"] == pick)
                        api.post(f"/v1/reports/{pick}/insert", {"expected_version": rep["version"], "heading": "AI-assisted finding",
                                                                "body": " ".join(c["text"] for c in a["claims"]) + " (Evidence " + a["evidence_id"] + ")"})
                        st.success("Inserted. A reviewer must approve before publication.")
