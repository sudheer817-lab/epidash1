"""Shared UI helpers and the EpiDash design system (PRD section 8)."""
from __future__ import annotations
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

NAVY, TEAL, CANVAS, TEXT, MUTED = "#11243B", "#087E8B", "#F4F7FB", "#172B4D", "#526176"
OK, WARN, CRIT = "#166534", "#92400E", "#B91C1C"
ICON = {"ok": "✅", "warning": "⚠️", "critical": "⛔", "info": "ℹ️", "not_calculable": "➖"}

CSS = f"""
<style>
.stApp {{ background:{CANVAS}; color:{TEXT}; }}
[data-testid="stSidebar"] {{ background:{NAVY}; }}
[data-testid="stSidebar"] * {{ color:#E6EEF7 !important; }}
[data-testid="stSidebar"] .stRadio label {{ padding:6px 4px; font-size:16px; }}
h1 {{ font-size:28px !important; line-height:36px; }} h2, h3 {{ font-size:20px !important; }}
.kpi {{ background:#fff; border:1px solid #DDE5EE; border-radius:12px; padding:16px; min-height:128px; }}
.kpi .l {{ color:{MUTED}; font-size:14px; }} .kpi .v {{ font-size:30px; font-weight:700; font-variant-numeric:tabular-nums; }}
.kpi .c {{ color:{MUTED}; font-size:13px; }}
.card {{ background:#fff; border:1px solid #DDE5EE; border-radius:12px; padding:16px; margin-bottom:12px; }}
.chip {{ display:inline-block; padding:2px 10px; border-radius:999px; border:1px solid #CBD5E1; background:#fff; font-size:13px; margin:0 6px 6px 0; }}
.banner {{ background:#FFF7E6; border:1px solid #F3D9A4; color:{WARN}; border-radius:10px; padding:8px 12px; font-size:14px; margin-bottom:12px; }}
.sev-critical, .sev-high {{ color:{CRIT}; font-weight:600; }} .sev-medium {{ color:{WARN}; font-weight:600; }}
.stButton>button[kind="primary"] {{ background:{TEAL}; border-color:{TEAL}; }}
.stButton>button, .stDownloadButton>button {{ min-height:44px; }}
:focus-visible {{ outline:3px solid {TEAL} !important; outline-offset:2px; }}
</style>
"""


def inject_css():
    st.markdown(CSS, unsafe_allow_html=True)


def plot(fig, key=None):
    fig.update_layout(font=dict(color=TEXT), margin=dict(l=10, r=10, t=40, b=10), paper_bgcolor="white", plot_bgcolor="white",
                      legend=dict(orientation="h", y=-0.2))
    try:
        st.plotly_chart(fig, width="stretch", key=key)
    except TypeError:
        st.plotly_chart(fig, use_container_width=True, key=key)


def table(df: pd.DataFrame, **kw):
    try:
        st.dataframe(df, width="stretch", hide_index=True, **kw)
    except TypeError:
        st.dataframe(df, use_container_width=True, hide_index=True, **kw)


def fmt_num(v, d=0, suffix=""):
    return "—" if v is None or (isinstance(v, float) and pd.isna(v)) else f"{v:,.{d}f}{suffix}"


def chip(text: str):
    return f'<span class="chip">{text}</span>'


def kpi_card(k: dict):
    icon = ICON.get(k.get("status", "ok"), "")
    st.markdown(f'<div class="kpi" role="group" aria-label="{k["label"]}"><div class="l">{k["label"]} {icon if k["status"]!="ok" else ""}</div>'
                f'<div class="v">{k["display"]}</div><div class="c">{k["change_text"]}</div></div>', unsafe_allow_html=True)


@st.dialog("Metric definition and evidence", width="large")
def kpi_dialog(k: dict, snapshot_id: str):
    st.subheader(k["label"])
    st.write(f"**Value:** {k['display']}  ·  **Period:** {k['period']['start']} to {k['period']['end']} ({k['period']['weeks']} weeks)")
    st.write(f"**Formula:** {k['formula']}")
    st.write(f"**Denominator:** {k.get('denominator') or 'n/a'}")
    st.write(f"**Source / snapshot:** {k['source']}")
    st.info(f"Data-quality caveat: {k['caveat']}")
    st.caption(f"Snapshot id: {snapshot_id}")


@st.dialog("Evidence", width="large")
def evidence_dialog(api, evidence_id: str):
    ev = api.get(f"/v1/evidence/{evidence_id}")
    rec = ev["record"]
    t1, t2, t3, t4 = st.tabs(["Summary", "Calculation", "Source", "Revisions"])
    with t1:
        st.write(f"**Question:** {ev['question']}")
        for c in rec.get("response", {}).get("claims", []):
            st.write(f"- ({c['kind']}) {c['text']}")
        for c in rec.get("response", {}).get("caveats", []):
            st.warning(c)
    with t2:
        st.write(f"**Method:** {rec.get('method')}")
        st.write("**Tool calls:** " + ", ".join(rec.get("tool_calls", [])))
        st.json({"plan": rec.get("plan"), "formulas": rec.get("formulas")}, expanded=False)
        table(pd.DataFrame(rec.get("returned_aggregates", [])))
    with t3:
        p, pp = rec.get("period", {}), rec.get("previous_period", {})
        st.write(f"**Snapshot:** {ev['snapshot_id']}  ·  **Recorded:** {ev['ts']}  ·  **Model:** {rec.get('model')}")
        st.write(f"**Current window:** {p.get('start')} → {p.get('end')}  ·  **Previous window:** {pp.get('start')} → {pp.get('end')}")
        st.code(f"provenance: {ev['evidence_id']}", language="text")
    with t4:
        if ev["newer_snapshot_available"]:
            st.warning("A newer data snapshot exists. This answer still reproduces from its pinned snapshot.")
        table(pd.DataFrame(ev["revisions"]))


def not_allowed(msg="Your role does not have access to this screen."):
    st.warning(f"🔒 {msg}")
