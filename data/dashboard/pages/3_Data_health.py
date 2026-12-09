import streamlit as st

import queries

st.set_page_config(page_title="Data health", layout="wide")
st.title("Data health")
st.caption("Is the data complete, fresh and passing its tests?")

h = queries.data_health()
if h.empty:
    st.info("No data yet.")
    st.stop()
h = h.iloc[0]
s = queries.dbt_summary()
c1, c2, c3, c4 = st.columns(4)
c1.metric("LOINC mapped", f"{h['loinc_mapped_pct']:.1%}", help=f"{int(h['unmapped_results'])} results unmapped")
c2.metric("Units standardised", f"{h['unit_standardised_pct']:.1%}")
c3.metric("dbt tests passing", f"{s.iloc[0]['pass_rate']:.1%}" if not s.empty else "n/a",
          help=None if s.empty else f"{int(s.iloc[0]['passed'])}/{int(s.iloc[0]['tests'])} passed, "
                                    f"{int(s.iloc[0]['warned'])} warned, {int(s.iloc[0]['failed'])} failed")
c4.metric("Last ingest", str(h["last_ingested_at"])[:10],
          help=f"Last event ingested {str(h['last_ingested_at'])[:16]} UTC; warehouse built {str(h['built_at'])[:16]} UTC")
c1, c2, c3 = st.columns(3)
c1.metric("Events", f"{int(h['events']):,}")
c2.metric("Quarantined events", f"{int(h['quarantined_events'])}")
c3.metric("Duplicates dropped", f"{int(h['duplicate_events_dropped'])}")

st.subheader("Flags changed by range updates")
fc = queries.flag_changes()
if fc.empty:
    st.write("No range update has changed a flag yet.")
else:
    st.dataframe(fc, hide_index=True, width="stretch")

st.subheader("Unmapped tests")
u = queries.unmapped_tests()
if not u.empty:
    u = u.iloc[0]
    c1, c2, c3 = st.columns(3)
    c1.metric("Unmapped results", f"{int(u['unmapped_results']):,}")
    c2.metric("Share of all results", f"{u['unmapped_share']:.1%}" if u["results"] else "n/a")
    c3.metric("Reports with an unmapped result", f"{int(u['reports_with_unmapped']):,}")
with st.expander("dbt tests in the last build"):
    st.dataframe(queries.dbt_tests(), hide_index=True, width="stretch")
