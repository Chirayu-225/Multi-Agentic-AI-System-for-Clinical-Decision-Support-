# Add a data platform around the app

> Status: the review's high-severity issues are fixed and tested. Before merging: run Docker Compose on a
> machine with Docker Desktop, and let GitHub CI run. Neither has happened. See "Known issues".

## Summary

Adds `data/`: analytics events from the app's outbox go into an Iceberg bronze layer, dbt (DuckDB)
builds silver and gold tables, and a Streamlit dashboard shows aggregates. Uses free local tools and
synthetic data. Analytics events are off by default. Design: `docs/DATA_PLATFORM_DESIGN.md`.

## Features

### Foundation: events and lake
Five event kinds (`report.analysed`, `review.decided`, `llm.call`, `job.finished`, `patient.erased`)
are staged in the outbox in the same transaction as their data. Test names and units are sent only if
allow-listed, otherwise `UNMAPPED`. A consumer appends events to Iceberg, dropping repeated
idempotency keys; a run fails while any failed event is unwritten. Includes a contract quarantine, JSONL replay and a seeded
synthetic generator.

### 1. Lab results
One row per test per report, mapped to LOINC with an unmapped bucket, converted to one unit per test.
The LOINC codes in the seed have not been verified against the LOINC release.

### 2. Versioned ICMR ranges
Dated range versions (SCD2), grading on the report date, and a re-runnable backfill that records
changed flags. A dbt test compares the SQL grading with the app's Python grading.

### 3. AI quality and cost
Edit, rejection and verifier failure rates and cost by prompt version and model; cost per report;
upload-to-approval median and p95; job retries and dead jobs.

### 4. Dashboard
Three Streamlit pages reading allow-listed gold Parquet files. Unmapped tests are shown as counts and
share only. Compose services `pipeline` (ingest + dbt on a schedule) and `dashboard` (127.0.0.1:8501),
profile `data`.

### 5. Patient features
Baselines from strictly earlier visits, excluding rejected reports, with a leakage test.

### 6. Erasure
`python -m medlake.privacy erase` covers the app database, ChromaDB and the lake, or the lake alone.
The audit entry is written before the database rows are deleted; partial failures are audited.
Erased pseudonyms go on a suppression list that ingest, replay and dbt respect. Tombstones are never
abandoned.

### Orchestration and CI
Dagster job with hourly schedule, freshness check and alert hook. New `data-platform` CI job.

## Changes to the existing app

- `src/jobs/analytics_events.py` (new): event producers, off unless `ENABLE_ANALYTICS_EVENTS=true`
  and `ANALYTICS_PSEUDONYM_KEY` is set.
- Outbox: `claim_due`, `drain` and `OutboxRelay` accept `kinds`. The history relay and the upload
  drain claim only `history.index`. Rejecting a report cancels only its history write.
- Review, job queue and upload code stage events.
- Erasure moved to `src/privacy/erasure.py`. The endpoint's status codes and messages are unchanged.
  It now also deletes finished `upload_jobs` rows, stages a tombstone whenever a pseudonym key is set,
  and audits a failed erasure (`outcome=failure`).
- Outbox backoff exponent is capped, so a very high attempt count cannot overflow.
- Compose passes the two analytics settings to the backend; `backend/.env.example` lists them.
- No existing backend test from `master` was deleted or weakened. `tests/patching.py` has one module
  path updated. Within this branch, one data assertion changed with the new unmapped behaviour, and
  one flaky leak test now uses a report id that cannot appear inside a random UUID.

## How to run and test

Windows Command Prompt, from the repo root, using the backend's venv:

```cmd
backend\med\Scripts\activate
pip install -r data\requirements.txt
cd backend
python -m pytest -q
python -m eval.run_eval --check
cd ..\data
python -m pytest tests -q
python -m medlake.pipeline demo
streamlit run dashboard\Home.py
```

Containers (not yet run anywhere): `docker compose --profile data up --build -d`

## Test results (2026-12-09, Windows 11, Python 3.11.9, final commit of this branch)

Run on a fresh export of the branch, with `pyarrow` 23.0.1.

| Check | Result |
|---|---|
| Backend tests | 792 passed, 1 skipped, 0 failed |
| Data tests | 67 passed, 0 failed |
| `dbt build` on 120 synthetic patients | PASS=124 WARN=0 ERROR=0 SKIP=0 (2 seeds, 19 models, 103 tests) |
| Eval gate | All thresholds met (live Verifier not measured) |
| Dashboard, run locally without Docker | HTTP 200 on all pages (checked earlier on this branch; not re-run in the final pass); no page exceptions or warnings |
| Bandit (backend and data) | No issues at medium or higher (checked earlier; not re-run in the final pass) |
| Compose file | Parsed and checked by tests; **not run** |
| Pipeline container | Rehearsed locally with only its files and packages; image **not built** |
| `docker compose up` | Not run: Docker is not installed |
| GitHub CI, PostgreSQL | Not run |
| `pip check` | One failure that predates this branch: kubernetes requires aiohttp |

The dashboard's "flags changed" query returns no rows on demo data because no range update has been
applied. All other page queries return rows.

## Known limits

- Pseudonymous, not anonymous: report dates, age, sex and values of known tests are in the lake.
- Marts do not suppress small groups: an aggregate may describe very few reports.
- The audit log and free pages inside database files are not erased.
- Queued or running upload jobs are not erased and can finish after an erasure.
- Changing `ANALYTICS_PSEUDONYM_KEY` stops erasure from finding earlier rows.
- Suppression is permanent: a patient id registered again is left out of analytics.
- The suppression list lives in the lake. Deleting the lake (or its Docker volume) and then replaying
  an old export would restore erased rows.
- `DELETE /patient/{id}` still answers "not found" for a patient only the lake holds; use the erase
  command for that.
- A lake built before the allow-list fix may hold raw test names and units: delete it and rebuild.
  Test names not on the list can no longer be seen anywhere in the platform.
- While a failed event is backing off, pipeline runs fail and the dashboard is not rebuilt. Two
  consumers running at once could make one run fail for the other's in-flight events.
- With events enabled and no consumer running, pending outbox rows accumulate. With only the key set,
  erasure tombstones do.
- Only synthetic data has been tested.

## Known issues (left for later)

Review problems 7, 9, 10 and 11:

- **7. Partly done.** `pyarrow` is fixed and CI now audits `data/requirements.txt`; the rest of the
  advisories below are accepted in `data/.pip-audit-ignore` until upgraded.
- **9.** `/ready` and the `outbox_events` metric, described as history-store counts, include analytics
  events.
- **10.** `job_finished` reads the database outside its error guard, so it can fail the caller.
- **11.** The upload-job delete count is not in the audit entry.

Security advisories (pip-audit). Fixed: `pyarrow` 21.0.0 -> 23.0.1 (PYSEC-2026-113). Still open, each
accepted in `data/.pip-audit-ignore` with a reason and a review date (2027-03-09), checked in CI by
`data/tools/check_pip_audit.py`:

| Package | Advisories | Why not yet |
|---|---|---|
| dbt-common 1.27.1, deepdiff 7.0.1, sqlparse 0.5.5 | 1 + 2 + 5 | The fixed versions need protobuf 6, which the pinned dbt-core 1.10.8 blocks. Not upgraded here |
| pillow 12.3.0 | 42 | Locally, Streamlit 1.56 caps Pillow below the fixed 13.0.0. The Docker image does not install Streamlit, so it is unaffected |
| pytest 8.2.2 | 1 | Same pin as the backend's `requirements-dev.txt`, so it is not listed in `data/requirements.txt` and cannot be accepted in the data list |

The audit step cannot hide a backend advisory: the data list rejects any entry naming a package that
`backend/requirements*.txt` lists, and an entry covers only its own package.

Not yet verified (the Docker Compose run is **NOT verified**: Docker is not installed on the machine used):

- **Docker Compose run.** Docker was not available. The Compose file was parsed and reviewed; the
  `pipeline` image and healthchecks have never been built or run.
- **GitHub CI.** The workflow has not run. Its new steps were run locally.
- **A real PostgreSQL run.** Everything ran on SQLite.

To run the dashboard with Docker (needs a root `.env` with `GEMINI_API_KEY`, `JWT_SECRET`,
`POSTGRES_PASSWORD`, `ENABLE_ANALYTICS_EVENTS=true` and `ANALYTICS_PSEUDONYM_KEY`):

```
docker compose --profile data up --build -d
docker compose --profile data ps
docker compose logs pipeline
```

Then open http://127.0.0.1:8501 once `pipeline` is healthy.

The dashboard itself was run without Docker, on synthetic data, for the screenshots in `docs/images/`.

Noticed while fixing, not changed:

- When a tombstone is applied by the consumer (the app's delete path), the DuckDB file is not
  rewritten as the erase command does. Deleted rows leave its tables at the next build but may remain
  in free blocks of the file.
