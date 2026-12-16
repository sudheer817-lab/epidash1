"""EpiDash Streamlit front end.   Run:  streamlit run frontend/app.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import streamlit as st
from frontend.api import Api, ApiError
from frontend import ui
from frontend.views import overview, explorer, district, investigations, forecast, ask, reports, quality, admin

st.set_page_config(page_title="EpiDash", page_icon="🩺", layout="wide")
ui.inject_css()

PAGES = {"Overview": overview, "Surveillance explorer": explorer, "District detail": district, "Investigations": investigations,
         "Forecast studio": forecast, "Ask EpiDash": ask, "Reports": reports, "Data quality": quality, "Administration": admin}
if "_goto" in st.session_state:                      # programmatic navigation (set by callbacks)
    st.session_state["nav"] = st.session_state.pop("_goto")


def go(page: str):
    st.session_state["_goto"] = page


def login_screen():
    st.title("🩺 EpiDash")
    st.caption("An AI-native epidemiological analytics engine · demo environment with synthetic data")
    c1, c2 = st.columns([1, 1])
    with c1:
        with st.form("login"):
            u = st.text_input("Username")
            p = st.text_input("Password", type="password")
            if st.form_submit_button("Sign in", type="primary"):
                try:
                    r = Api().post("/v1/auth/login", {"username": u, "password": p})
                    st.session_state.update(token=r["token"], user=r["user"])
                    st.rerun()
                except ApiError as e:
                    st.error(e.message)
    with c2:
        st.markdown("**Demo accounts** (password `EpiDash@2026`)")
        st.markdown("- `viewer` – program administrator (small counts suppressed)\n- `analyst` – epidemiologist\n- `analyst_krishna` – district analyst (Krishna + Guntur only)\n"
                    "- `approver` – surveillance lead (approves reports, verifies signals, manages rules)\n- `steward` – data steward (imports/publishes)\n- `admin` – workspace admin (no data access)")


def main():
    if "token" not in st.session_state:
        return login_screen()
    api = Api(st.session_state["token"])
    try:
        ctx = api.get("/v1/context")
    except ApiError as e:
        if e.status == 401:
            st.session_state.clear(); st.rerun()
        st.error(f"{e.message}  (request ref: {e.request_id or 'n/a'})")
        if st.button("Retry"): st.rerun()
        return
    u = ctx["user"]
    with st.sidebar:
        st.markdown("## 🩺 EpiDash")
        st.caption(f"{u['display_name']}")
        page = st.radio("Navigate", list(PAGES), key="nav", label_visibility="collapsed")
        st.divider()
        if st.button("Sign out"):
            try: api.post("/v1/auth/logout")
            except ApiError: pass
            st.session_state.clear(); st.rerun()
        st.caption("Synthetic demonstration data. Descriptive reporting only; signals are not outbreak declarations.")
    flt = {}
    if "data.view" in u["permissions"] and page in ("Overview", "Surveillance explorer", "Investigations", "Reports"):
        flt = filters_bar(ctx)
    try:
        PAGES[page].render(api, ctx, flt, go)
    except ApiError as e:
        if e.status == 401:
            st.session_state.clear(); st.rerun()
        st.error(f"**Something went wrong:** {e.message}\n\nRequest reference: `{e.request_id or 'n/a'}`. Your filters and work are preserved.")
        if st.button("Retry"): st.rerun()


def filters_bar(ctx):
    dis = {d["disease_code"]: d["name"] for d in ctx["diseases"]}
    c1, c2, c3 = st.columns([2, 2, 3])
    d = c1.selectbox("Disease", list(dis), format_func=dis.get, key="f_disease")
    w = c2.select_slider("Window (complete weeks)", [1, 2, 4, 8, 12, 26], value=4, key="f_weeks")
    p = c3.toggle("Include provisional week(s)", value=False, key="f_prov",
                  help="Weeks with statewide facility reporting below 90% are provisional and excluded by default.")
    prov = ctx.get("provisional_weeks", [])
    st.markdown(f'<div class="banner">Synthetic demo data · Snapshot <b>{ctx["snapshot"]["snapshot_id"]}</b> · source as of {ctx["snapshot"]["source_as_of"][:10]}'
                f'{" · provisional week(s): " + ", ".join(prov) if prov else ""}</div>', unsafe_allow_html=True)
    return {"disease": d, "weeks": w, "include_provisional": p, "disease_name": dis[d]}


main()
