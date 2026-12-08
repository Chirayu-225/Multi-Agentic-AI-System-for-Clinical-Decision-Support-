import streamlit as st

import charts
import queries

st.set_page_config(page_title="Product speed", layout="wide")
st.title("Product speed")
st.caption("How long from upload to an approved report, and where jobs stall.")

overall, weekly, jobs = queries.speed_overall(), queries.speed_weekly(), queries.job_health()
if overall.empty:
    st.info("No data yet.")
    st.stop()
o = overall.iloc[0]
c1, c2, c3, c4 = st.columns(4)
c1.metric("Approval, median", f"{o['approval_hours_p50']:.1f} h", help="Upload to approval")
c2.metric("Approval, p95", f"{o['approval_hours_p95']:.1f} h")
c3.metric("Pipeline, median", f"{o['pipeline_seconds_p50']:.0f} s")
c4.metric("Awaiting review", f"{int(o['pending_review'])}")

st.subheader("Upload → approval, weekly median (hours)")
st.altair_chart(charts.lines(weekly, "period_start", "approval_hours_p50", None, None, "Hours",
                             ["period_start", "approvals", "approval_hours_p50", "approval_hours_p95"]),
                width="stretch")
st.subheader("Upload → approval, weekly p95 (hours)")
st.altair_chart(charts.lines(weekly, "period_start", "approval_hours_p95", None, None, "Hours",
                             ["period_start", "approvals", "approval_hours_p95"]), width="stretch")
c1, c2 = st.columns(2)
c1.metric("Dead upload jobs", f"{int(jobs['dead_jobs'].sum())}")
c2.metric("Jobs needing a retry", f"{int(jobs['retried_jobs'].sum())}")
with st.expander("Table view"):
    st.dataframe(weekly, hide_index=True, width="stretch")
    st.dataframe(jobs, hide_index=True, width="stretch")
