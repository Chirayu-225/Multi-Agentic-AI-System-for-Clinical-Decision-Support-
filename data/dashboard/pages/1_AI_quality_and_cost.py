import streamlit as st

import charts
import queries

st.set_page_config(page_title="AI quality and cost", layout="wide")
st.title("AI quality and cost")
st.caption("Did a prompt or model change help? Clinician edits and rejections are the ground truth.")

q = queries.ai_quality()
if q.empty:
    st.info("No data yet.")
    st.stop()

versions = list(dict.fromkeys(q.sort_values("first_seen")["prompt_version"]))   # fixed: first seen
st.subheader("Clinician edit rate by prompt version and model")
st.altair_chart(charts.bars(q, "model", "clinician_edit_rate", "prompt_version", versions, "Edit rate",
                            ["prompt_version", "model", "reports", "approved", "edited",
                             "clinician_edit_rate"]), width="stretch")
c1, c2 = st.columns(2)
with c1:
    st.subheader("Verifier failure rate")
    st.altair_chart(charts.bars(q, "model", "verifier_failure_rate", "prompt_version", versions,
                                "Verifier failure rate", ["prompt_version", "model", "reports", "verifier_failure_rate"]),
                    width="stretch")
with c2:
    st.subheader("Average notional cost per report (USD)")
    st.altair_chart(charts.bars(q, "model", "avg_cost_per_report_usd", "prompt_version", versions,
                                "USD per report", ["prompt_version", "model", "reports", "avg_cost_per_report_usd"],
                                y_format="$.4f"), width="stretch")

cpr = queries.cost_per_report()
st.subheader("Cost per report by month")
st.altair_chart(charts.lines(cpr, "month", "avg_cost_usd", "prompt_version", versions, "USD per report",
                             ["month", "prompt_version", "reports", "avg_cost_usd", "p95_cost_usd"], y_format="$.4f"),
                width="stretch")

daily = queries.llm_cost_daily()
purposes = ["orchestrator", "summarizer", "verifier", "translator"]      # fixed order = fixed colours
st.subheader("Notional cost per day by call purpose (USD)")
st.altair_chart(charts.lines(daily, "day", "cost_usd", "purpose", purposes, "USD",
                             ["day", "purpose", "sum(calls)", "sum(cost_usd)"], y_format="$.3f", sum_y=True),
                width="stretch")
with st.expander("Table view"):
    st.dataframe(q, hide_index=True, width="stretch")
