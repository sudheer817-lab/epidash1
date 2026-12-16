import pandas as pd
import streamlit as st
from frontend import ui
from frontend.api import ApiError


def render(api, ctx, flt, go_):
    st.title("Investigations")
    perms = ctx["user"]["permissions"]
    if "data.view" not in perms:
        return ui.not_allowed()
    top = st.columns([2, 2, 3])
    status = top[0].selectbox("Status", ["(all)", "new", "assigned", "investigating", "verified", "dismissed", "closed"])
    if "rule.manage" in perms and top[2].button("Run rules on latest snapshot"):
        r = api.post("/v1/signals/run"); st.success(f"Created {r['created']} new signal(s); duplicates are never re-created.")
    sig = api.get("/v1/signals", status=None if status == "(all)" else status, page_size=100)
    if not sig["items"]:
        return st.info("No signals match. Clear the status filter or run the rules.")
    df = pd.DataFrame(sig["items"])
    ui.table(df[["signal_id", "severity", "district", "disease_code", "rule_name", "status", "owner", "due_at", "window_end", "value"]])
    st.caption(f"{sig['total']} signals · deterministic ordering: {sig['ordering']}")
    labels = {r["signal_id"]: f"#{r['signal_id']} · {r['district']} · {r['rule_name']} ({r['status']})" for r in sig["items"]}
    sid = st.selectbox("Open signal", list(labels), format_func=labels.get)
    s = api.get(f"/v1/signals/{sid}")
    l, r_ = st.columns([3, 2])
    with l:
        st.subheader(f"Signal #{s['signal_id']} – {s['district']}")
        rule = s["rule"] or {}
        st.write(f"**Rule:** {s['rule_name']} (v{s['rule_version']}) · metric `{rule.get('metric')}` · comparator `{rule.get('comparator')}` {rule.get('threshold')} · window {rule.get('window_weeks')} wk")
        st.write(f"**Observed value:** {ui.fmt_num(s['value'], 1)} · **Window:** {s['window_start']} → {s['window_end']} · **Snapshot:** {s['snapshot_id']}")
        d = s["detail"]
        st.write("**Evidence:** " + ", ".join(f"{k}={round(v, 2) if isinstance(v, float) else v}" for k, v in d.items() if v is not None))
        st.warning("Verification means confirmed for operational follow-up; it does not declare an outbreak.")
        st.subheader("Timeline")
        for a in s["actions"]:
            st.markdown(f"- `{a['ts']}` **{a['action']}** by {a['username']} — {a['note'] or ''}")
    with r_:
        st.subheader("Actions")
        st.caption(f"Status: **{s['status']}** · version {s['version']} · owner {s['owner']} · due {s['due_at']}")
        note = st.text_area("Note / reason (required to dismiss, verify, close, reopen)", key=f"note_{sid}")
        owner = st.text_input("Owner (for assign)", value=s["owner"] or "", key=f"own_{sid}")
        due = st.date_input("Due date (for assign)", key=f"due_{sid}")
        for act in ["assign", "start", "verify", "dismiss", "close", "reopen", "comment"]:
            if st.button(act.capitalize(), key=f"{act}_{sid}"):
                try:
                    api.post(f"/v1/signals/{sid}/actions", {"action": act, "note": note, "owner": owner, "due_at": str(due), "expected_version": s["version"]})
                    st.success(f"{act} recorded."); st.rerun()
                except ApiError as e:
                    st.error(e.message)
