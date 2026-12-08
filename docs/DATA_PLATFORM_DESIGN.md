# Data platform design (Phase 0)

A data layer around the existing app: outbox events -> lake (bronze) -> dbt (silver, gold) ->
a metrics dashboard for maintainers. Everything here runs offline on synthetic data.

## a) What exists today (10 lines)

1. FastAPI app (`backend/`), SQLAlchemy models in `src/db/models.py`; SQLite locally, Postgres in Docker.
2. Uploads are queued in `upload_jobs` (durable queue with leases, retries, `failed` = dead job) and analysed by a background worker (`src/pipeline/upload.py`).
3. A transactional outbox (`src/jobs/outbox.py`, table `outbox_events`) keeps ChromaDB in step with the database; only one kind exists (`history.index`), delivery is at-least-once and the handler is idempotent.
4. Flagging is deterministic: `src/flagging/risk_flagging.py` grades each value against `icmr_reference_ranges.json` (13 tests, age/sex-specific keys, critical thresholds, 20 % HIGH/MODERATE split).
5. `reports` holds the whole analysis as JSON (lab_values, rule_flags, ...), `report_date` as a free `YYYY-MM-DD` string, and review fields (status, reviewer, `review_edited`, `edit_ratio`, AI originals).
6. `agent_runs`: one row per report (model, prompt versions, tokens, duration, `was_corrected`).
7. `llm_calls`: one row per model call attempt (purpose, model, prompt version, status, latency, tokens, notional cost). Metadata only, no text.
8. Review decisions (`src/api/routes/reviews.py`) are a state machine pending -> approved/rejected, audited first and fail-closed.
9. Audit log (`src/security/audit.py`) is hash-chained; erasure (`DELETE /patient/{id}`) clears ChromaDB first, then SQL rows and outbox events.
10. CI (`.github/workflows/security.yml`, `reliability.yml`): pytest (SQLite + Postgres), eval gate, bandit, pip-audit, npm audit, gitleaks, prod build, no tracked `.db`/`.pdf`.

## b) Event contract

**Transport.** The existing `outbox_events` table. New kinds are written in the *same transaction*
as the data they describe, so an event exists if and only if its data committed. Emission is
**off by default** (`ENABLE_ANALYTICS_EVENTS=false`): with no lake consumer running, pending
events would only accumulate. The existing relay only claims `history.index`; the lake consumer
only claims the analytics kinds (new optional `kinds` filter on `claim_due`/`drain`).

| kind | emitted when | idempotency key |
|---|---|---|
| `report.analysed` | final report row saved (`process_upload`) | `report.analysed:{pseudo_report_id}` |
| `review.decided` | a review decision commits | `review.decided:{pseudo_report_id}:{new_status}` (each status is reached at most once by the state machine) |
| `llm.call` | `llm_calls` rows are written | `llm.call:{llm_calls.id}` |
| `job.finished` | an upload job reaches `complete` or `failed` | `job.finished:{pseudo_job_id}:{status}` |
| `patient.erased` | `DELETE /patient/{id}`, whenever the pseudonym key is set (even with events off) | `patient.erased:{pseudo_patient_id}` (tombstone) |

`job.finished` and `patient.erased` were added beyond the three requested kinds: job retries/dead
jobs cannot be derived from the other events (a failed job never produces a report), and the
tombstone lets erasure through the HTTP endpoint reach the lake.

**Envelope** (the outbox `payload` column; JSON Schemas in `data/medlake/contract.py`):

```json
{"schema": "report.analysed", "schema_version": 1, "event_id": "<uuid4>",
 "idempotency_key": "report.analysed:<report_id>", "occurred_at": "2026-01-02T10:00:00Z",
 "pseudo_patient_id": "p_<hmac16>", "pseudo_report_id": "r_<hmac16>", "data": {...}}
```

* **Pseudonyms.** `HMAC-SHA256(ANALYTICS_PSEUDONYM_KEY, id)`, truncated, prefixed. The raw
  patient id, report id, filename, names and report text never enter a payload. Without the key
  the backend emits nothing (logged once): no silent fallback key.
* **Versioning.** `schema_version` is an integer per kind. Additive changes (new optional field)
  keep the version; anything else bumps it and silver models branch on it. The consumer rejects
  unknown kinds/versions to a quarantine table instead of guessing.
* **At-least-once -> exactly-once results.** The outbox can redeliver (crash between "written" and
  "marked done"). (1) The consumer drops keys already in bronze before appending (one Iceberg
  commit per batch, atomic). (2) Silver deduplicates on `idempotency_key` (first ingested wins).
  (3) Gold is rebuilt from silver, so a replay cannot double-count. Tested by delivering the same
  batch twice and by a forced crash before `mark_done`.

## c) Storage layout

```
data/.lake/                       (git-ignored; DATA_LAKE_DIR overrides)
  catalog.db                      PyIceberg SQLite catalog
  warehouse/bronze/events/        Iceberg: raw envelopes, partitioned by event_type, month(occurred_at)
  warehouse/bronze/quarantine/    Iceberg: events that failed the contract
  warehouse/reference/icmr_ranges/ Iceberg: SCD2 range versions
  warehouse/audit/flag_changes/   Iceberg: what each backfill changed
  medlake.duckdb                  dbt target: silver (stg_*, int_*) and gold (fct_*, mart_*)
  gold/*.parquet                  allow-listed aggregate marts exported for the dashboard
```

* **Bronze = Iceberg (PyIceberg, SQLite catalog).** Chosen over plain Parquet because appends are
  atomic commits (a crashed writer leaves no half-visible file), snapshots give replay and
  "what did we know when", and row-level delete + snapshot expiry is the clean way to honour
  erasure. Cost: snapshot expiry and orphan-file removal must be done by us
  (`medlake.lake.purge_unreferenced_files`) or deleted rows survive in old files.
* **Silver/gold = DuckDB tables built by dbt-duckdb.** The data is small; DuckDB is a single file,
  free, and fast. dbt reads bronze through a DuckDB table loaded from the current Iceberg snapshot
  (no network-installed DuckDB extension needed).
* **Serving = Parquet exports of gold.** The dashboard reads `gold/*.parquet` only. This decouples
  it from the DuckDB file lock (a writer would block readers) and makes "reads gold only" a
  physical fact: nothing else is in that directory.
* **Partitioning.** Bronze by `event_type` + `month(occurred_at)`; silver/gold unpartitioned
  (thousands of rows, not billions). Revisit above ~10 M rows.

## d) Dashboard decision

| Question | Decision |
|---|---|
| Where it lives | A **separate Streamlit service** (`data/dashboard/`), Compose service `dashboard` on `127.0.0.1:8501`. |
| What it reads | **Only** `gold/*.parquet` (allow-listed aggregate marts). No SQL against silver, no business logic: every number is computed in dbt, so it is tested once and shown the same everywhere. |
| Who it is for | Maintainers and clinic admins: AI quality/cost, product speed, data health. Not a clinical tool. |
| What it must never show | Patient identifiers, pseudonyms, report ids, free text. Gold marts exposed to it have no id columns; a test asserts no column named like `*patient*`/`*report_id*` exists in any exported file. Events carry only allow-listed test names and units (anything else is `UNMAPPED`). Small groups are **not** suppressed: an aggregate may describe very few reports. |
| How it runs | `docker compose --profile data up --build -d` (with the `pipeline` service that feeds it) or locally `streamlit run data/dashboard/Home.py`. |
| How it is tested | Streamlit `AppTest`: each page renders without exceptions against a freshly built synthetic lake, and each page's query returns rows. |
| AI-quality loop | Edit rate, verifier failure rate and cost are broken down by `prompt_version` and `model`, so a prompt change is judged by what clinicians did afterwards. |

Rejected alternatives:
* **Inside the Angular app** - would mix maintainer analytics into the clinical UI, require new
  API routes (and nginx/CSP changes) and put aggregate-but-sensitive data behind the clinician
  login. Different audience, different release cadence.
* **Metabase/Superset** - heavier (JVM / its own metadata DB), harder to test in CI, and lets
  users write ad-hoc SQL against tables that might hold pseudonyms.
* **Reading DuckDB directly** - file-lock contention with dbt on Windows, and nothing physically
  stops a page from querying silver.

## e) Build order, test plan, risks

**Build order.** 0 design -> 1 contract + backend emission + consumer + Iceberg bronze + synthetic
generator + replay -> F1 lab results/LOINC/units -> F2 SCD2 ranges + backfill -> F3 AI marts ->
F5 patient features -> F4 dashboard -> F6 erasure -> Dagster + CI + docs.

**Test plan.**
* Backend: new tests for emission (same transaction, off by default, no raw ids), relay kind
  isolation, rejection does not cancel analytics events, erasure tombstone; the full existing
  suite after every phase (baseline: 780 passed, 1 skipped).
* Data (`data/tests`, pytest, no network): contract validation, idempotent append, redelivery,
  replay, LOINC/unit normalisation, SCD2 merge, backfill diff, flag parity with the app's Python
  flagging, no-leakage feature test, dashboard AppTest, erasure across Postgres/SQLite, ChromaDB
  and every lake file, Dagster job in-process.
* dbt: generic tests on every model + custom tests (unit consistency, flag logic, no future
  visits in features).
* E2E: generate synthetic -> backend DB + outbox -> consumer -> dbt build -> gold export ->
  dashboard queries.

**Risks.**
1. Dependency conflicts with the backend venv (latest Streamlit pulls starlette 1.x, which the
   backend's FastAPI pin cannot use; latest dbt pulls protobuf 6). Mitigation: install with the current environment as constraints; pinned
   versions in `data/requirements.txt`.
2. Unconsumed analytics events pile up in the outbox -> off by default, depth already exported.
3. SQL flag logic drifting from Python flagging -> parity test against the app's `flag_lab_values`.
4. Erasure leaving copies in Iceberg snapshots / DuckDB free blocks -> snapshot expiry, orphan
   file removal, DuckDB file rebuild, and a test that scans every store.
5. Pseudonyms are not anonymity: report dates and lab values remain; the lake is internal-only.
6. LOINC codes in the seed are from memory of common codes and must be verified before any
   clinical or interoperability use.
7. Windows file locking (DuckDB, Parquet replace) -> short-lived connections, retrying replace.

## f) What changed while building it

* **Dependencies.** Installed into `backend/med` with the backend's installed versions as
  constraints. Latest Streamlit would have upgraded starlette (0.37 -> 1.x, breaking the backend's
  FastAPI 0.111), and latest dbt would have upgraded protobuf (5 -> 6), so dbt-core 1.10.8 and
  Streamlit 1.56 are pinned. The backend requirement files do not pin protobuf. pyarrow
  22+ imports only with NumPy 2 (the backend pins 1.26.4) although pip metadata does not say so;
  pyarrow 21 is pinned. Month partitioning needs `pyiceberg-core`. `pip check` reports only the
  pre-existing `kubernetes requires aiohttp`.
* **Known advisories in the pins** (pip-audit, Dec 2026): dbt-common 1.27.1 (fixed in 1.34.2; the
  pinned dbt packages cap protobuf below 6, so the whole dbt set has to move together; no backend
  pin is involved), pyarrow 21.0.0 (fixed in 23.0.1), pytest 8.2.2 (also the backend's pin), and
  advisories in deepdiff, sqlparse and multidict. Not yet addressed; see docs/PR_DESCRIPTION.md.
* **Windows.** PyIceberg's PyArrow IO mangles `file://` URIs, so the warehouse is a POSIX path;
  dbt-duckdb keeps its DuckDB handle open in-process, so it is released after every run.
* **Quarantine reasons** name the failing path and rule, never the offending value.
* **Erasure gap found in the app:** finished `upload_jobs` rows kept the patient id and original
  filename until the 24 h prune. Erasure now deletes them.
* **Plausibility** of standardised values is a `warn` test: one OCR slip should be visible on the
  data-health page, not stop every build.
* **Fixed after review.** Events send only allow-listed names and units. A run fails while any
  failed event is unwritten (no Dagster step retry; lake events are never marked dead). Erasure
  writes its tombstone whenever a key exists, can act on the lake alone, and keeps a suppression
  list (hashes of erased pseudonyms) that ingest, replay and dbt respect. Compose has a `pipeline`
  service.
