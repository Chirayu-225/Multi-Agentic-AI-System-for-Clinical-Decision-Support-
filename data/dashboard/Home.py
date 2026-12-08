"""Med2 data platform dashboard: maintainers and clinic admins, aggregates only.
Run: streamlit run data/dashboard/Home.py"""
import streamlit as st

import queries

st.set_page_config(page_title="Med2 metrics", layout="wide")
st.title("Med2 metrics")
st.caption("For maintainers and clinic admins. Aggregates from the gold layer only: "
           "no patient, report or clinician identifiers are available to this app.")

if not queries.available():
    st.warning("No gold data yet. Run the pipeline: `python -m medlake.pipeline run` (see README, Data platform).")
    st.stop()

h = queries.data_health().iloc[0]
s = queries.dbt_summary()
c1, c2, c3, c4 = st.columns(4)
c1.metric("Reports analysed", f"{int(h['report_events']):,}")
c2.metric("LOINC mapped", f"{h['loinc_mapped_pct']:.1%}")
c3.metric("dbt tests passing", f"{s.iloc[0]['pass_rate']:.0%}" if not s.empty else "n/a")
c4.metric("Last ingest", str(h["last_ingested_at"])[:10])
st.markdown("Pages: **AI quality and cost** · **Product speed** · **Data health** (sidebar).")
