# Environmental Sensor Batch Monitoring

## Context

A prototype for IU Project: Data Engineering (DLBDSEDE02), Task 1. It simulates a municipal environmental monitoring service using historical IoT readings. The environmental analyst examines readings by station and date, identifies unusual measurements and investigates suspected data gaps. The municipal IT operator verifies imports and retries failures. This is the data-processing layer of a possible future monitoring service, not a real-time warning system. No station locations or verified calibration records are available.

Dataset: [Environmental Sensor Telemetry Data (Stafford, 2020)](https://www.kaggle.com/datasets/garystafford/environmental-sensor-data-132k). The reviewed file contains 405,184 rows from three devices and covers 12–20 July 2020 (UTC). See [data/README.md](data/README.md) for source and checksum.

## Architecture

```text
CSV -> Python validation -> batch upserts -> MongoDB
           |                       |          |
           +-> rejected rows       +-> audit  +-> analyst CSV reports
```

The project follows a similar structure to the earlier Docker-based project (separate configuration, database access and application code), but uses MongoDB and batch ingestion rather than streaming. The collection stores the device ID, UTC BSON date, integer Unix microsecond timestamp, and a nested `measurements` document. MongoDB dates have millisecond precision; the separate microsecond timestamp provides the unique compound key `(device, timestamp_us)`. Rounding to microseconds does not introduce extra duplicate keys in the supplied dataset. A separate device/date index supports historical queries. Future sensor fields can be represented in the document; validation and report definitions must also be extended for new metrics. Sharding is a possible future deployment, not implemented in this single-node prototype.

The importer processes 1,000 rows per batch (configurable). Writes use journaled acknowledgement and upserts that retain existing values. Exact duplicates are counted; different values for the same key are rejected and recorded rather than silently overwritten. The audit reconciles source rows, inserts, duplicates and rejections with the stored count. Single operator / single importer at a time is assumed. The system stops on a failed batch; rerunning the same file safely reprocesses previously committed rows. This is not a multi-document atomic transaction: a failed batch may have partially written records, which the retry detects.

## How to use

Requirements: Docker with Docker Compose v2, Git to clone a published repository. Local Python is not required to run the containers. The Python application image uses `python:3.12.12-slim`; the database uses the selected `mongo:latest` image. Record the tested MongoDB version and pin it before final submission if needed for exact reproduction.

Open a terminal in the repository root. The supplied package already includes the original dataset. For a fresh clone, automatic download is attempted when the dataset is absent (see data/README.md for fallback).

```bash
docker compose build
docker compose up -d mongo
docker compose run --rm importer
```

Alternatively, `docker compose up --build` starts the database and automatically runs the importer; the importer exits when finished, while the database stays running. Use the first sequence to obtain the import command's exit status directly. Run only one import at a time. A zero exit status means the import and report reconciliation completed, not that every measurement is valid.

### Environmental analyst

Open `reports/latest_run.json`. Use reports only if its status is `completed` and `reports_ready` is `true`. Then open the indicated run folder. Review `daily_summary.csv` for per-device/date counts, averages, minima, maxima and quality counts; use `readings.csv` to examine individual readings and `quality_flags.csv` to identify specific records/intervals requiring investigation. `sampling_summary.csv` provides the estimated interval for each station. Reports include all readings in this prototype's database, not just the newest batch. Rejected input records are not included; consult the audit for their counts. Open CSVs in a spreadsheet, filter by device/date, and sort or plot the relevant metric. The reports are dated by measurement UTC time and are historical, not live.

Quality checks:

- Reject missing fields, invalid timestamps, invalid booleans, nonfinite values, negative gas readings, humidity outside 0–100% and temperatures below absolute zero. The replay date window is 2020-07-12 through 2020-07-20 inclusive (configurable through `SOURCE_START_DATE` and exclusive `SOURCE_END_DATE`). A timestamp within this window may still be wrong; external clock and calibration information would be needed to establish accuracy.
- Flag unusual numerical values outside each device's 1.5-IQR fences (when the IQR is nonzero); flag zero temperature for review even when not an outlier. These are exploratory statistical flags, not health or regulatory thresholds. Gas readings retain the source values; no calibration or safety interpretation is assumed.
- Estimate each device's typical interval by its median positive inter-reading interval. Flag gaps above five times the median, and dense intervals below one fifth. These are heuristic indicators, not confirmed missing measurements; no expected schedule was supplied.

Example MongoDB query (readings from one station on one UTC date):

```bash
docker compose exec mongo mongosh environmental_monitoring --quiet --eval 'db.readings.find({device:"b8:27:eb:bf:9d:51",timestamp:{$gte:ISODate("2020-07-12T00:00:00Z"),$lt:ISODate("2020-07-13T00:00:00Z")}}).sort({timestamp:1}).limit(5).toArray()'
```

### Municipal IT operator

Open the run's `import_audit.json` for source total, rows read, inserted, duplicate, rejected and stored counts, failed batch, pending/unread rows, and database connection status. The `rejected_rows.csv` includes source line, reason and original values. A failed or interrupted run must not be treated as a current report; `latest_run.json` marks readiness. A run left `running` after the importer exits indicates an abrupt stop; inspect logs and rerun. Partial writes can remain after a failed operation; the audit marks uncertain write outcomes and does not claim that pending rows were committed. The original data is retained for review and recovery.

```bash
docker compose ps -a
docker compose logs mongo
docker compose run --rm importer
```

On failure, inspect the audit and console logs, correct the issue (e.g. restart MongoDB or review disk space), then retry the unchanged source. A corrected input file can be imported, but conflicting readings are never overwritten automatically; investigate conflicts separately. If the report directory or disk itself is unavailable, rely on command failure/console logs; this prototype is not an independent monitoring service.

Shutdown: `docker compose down` preserves the named MongoDB volume and host reports. Do not use `down -v` unless you intend to delete the database. MongoDB has no exposed host port or credentials in this isolated local demonstration. Production use requires authentication, access control, encryption, backups, replication, monitoring and a suitable shard key.

## Testing and verification

Run automated tests that use a memory store (not a real database):

```bash
docker compose run --rm --no-deps importer python -m unittest tests.test_pipeline -v
```

Run the opt-in integration test against actual MongoDB; it uses and deletes only a randomly named test database:

```bash
docker compose up -d mongo
docker compose run --rm -e RUN_MONGO_TESTS=1 importer python -m unittest tests.test_mongo -v
```

On a fresh project volume, the full file is expected to produce 405,171 inserted readings, 13 duplicates and zero hard-validation rejections. Re-importing the same file should add zero new readings. Check:

```bash
docker compose exec mongo mongosh environmental_monitoring --quiet --eval 'db.readings.countDocuments({})'
```

Verify persistence: `docker compose down`, then `docker compose up -d mongo` and run the count command again. To test controlled interruption on the real database, use a new isolated Compose project name (`docker compose -p sensor-recovery up -d mongo`), then `docker compose -p sensor-recovery run --rm importer python -m app.main --fail-after-batches 1 --output /app/reports/recovery-test`. Expect a failed run after one successful batch; rerun without the interruption flag using the same project and output directory. Verify reconciled counts and no duplicates. To test a genuine outage, stop the isolated MongoDB during an import from a second terminal, inspect the failed audit and restore the service; retry. Do not use the main database for destructive tests.

The checked-in `evidence/` records actual local Python memory-store test results. **The Docker engine, PyMongo and MongoDB server were unavailable in the preparation environment.** The real integration and outage checks must be run locally before submission. No database benchmarks or MongoDB runtime success are claimed.

## Repository structure

- `app/config.py`: settings; `app/database.py`: MongoDB connection, indexes and batch writes.
- `app/validation.py`: source validation; `app/importer.py`: batch workflow and audit.
- `app/report.py`: analyst CSV outputs; `app/main.py`: command-line entry point.
- `app/source.py`: verified optional dataset retrieval.
- `tests/`: unit and integration tests.
- `Dockerfile`, `docker-compose.yml`, `requirements.txt`: reproducible setup.
- `data/`: original input and attribution; `reports/`: generated run folders (ignored by Git).
- `evidence/`: application-level verification results; not a live database test.

## Publishing to GitHub

Create a new empty public repository under your GitHub account, for example `Environmental-Sensor-Batch-Monitoring`. Do not overwrite the earlier streaming project. From the extracted project directory run:

```bash
git init
git add .
git commit -m "Implement environmental sensor batch monitoring"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/Environmental-Sensor-Batch-Monitoring.git
git push -u origin main
```

Replace `YOUR_USERNAME` with the actual account. The full source CSV is intentionally ignored until redistribution terms are verified; the automatic download path is provided for fresh clones. Test the fresh clone, including data retrieval, or document the manual download prerequisite if Kaggle prevents anonymous retrieval. After publishing, insert the actual repository link in the Phase 2 Word document and update the testing paragraph with the verified MongoDB results before exporting it as PDF.
