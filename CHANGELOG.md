# Changelog

## Unreleased - data platform

### Added
- `data/`: a data platform around the app (design: `docs/DATA_PLATFORM_DESIGN.md`, run: README "Data platform").
  - Outbox consumer into an Iceberg bronze layer (PyIceberg, SQLite catalog) with idempotent appends,
    a contract quarantine and a JSONL replay tool; seeded synthetic data generator.
  - dbt (DuckDB) silver and gold: lab results mapped to LOINC with unit conversion; SCD2 ICMR reference
    ranges with flags graded on the report date and a re-runnable backfill that records changed flags;
    AI quality and cost marts; product speed; job health; data health; patient baseline features
    built from past visits only. dbt tests on every model plus custom unit, flag-logic, app-parity,
    SCD2 and no-leakage tests.
  - Streamlit metrics dashboard (three pages, gold aggregates only), Compose service `dashboard`
    under the `data` profile.
  - Dagster job with an hourly schedule, freshness check and failure-alert hook.
  - Cross-store erasure: app database, ChromaDB and every part of the lake, audited through the
    existing hash chain.
- Backend: analytics outbox events (`report.analysed`, `review.decided`, `llm.call`, `job.finished`,
  `patient.erased`), off by default (`ENABLE_ANALYTICS_EVENTS`, `ANALYTICS_PSEUDONYM_KEY`).
- CI: `data-platform` job (data tests including `dbt build`, bandit on `data/`).

### Changed
- Backend outbox: claims can be limited to event kinds; the history relay claims only
  `history.index`; rejecting a report cancels only its history write.
- Backend erasure moved to `src/privacy/erasure.py` (same endpoint behaviour) and now also deletes
  the patient's finished `upload_jobs` rows.
