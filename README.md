
# Environmental Sensor Batch Monitoring

## Table of Contents
1. [Context](#context)
2. [How to Use](#how-to-use)

## Context
This project implements batch processing for municipal environmental monitoring, based on the Kaggle dataset [Environmental Sensor Telemetry Data](https://www.kaggle.com/datasets/garystafford/environmental-sensor-data-132k).

Python validates sensor readings and stores them in MongoDB, preventing duplicates and allowing failed imports to be retried.

Environmental analysts use CSV reports to examine historical measurements, unusual values and possible data gaps. IT operators use import audits to identify errors and recover failed imports. The system provides a data-processing layer for a future municipal monitoring application.

## How to Use

### Installation
This project requires Docker and Docker Compose. Python 3.12.12 runs inside the application container.

Clone and change to the repository:

```bash
git clone https://github.com/LuisBarbosa02/Environmental-Sensor-Batch-Monitoring.git
cd Environmental-Sensor-Batch-Monitoring
```

The original dataset is included in the repository under `data/` and is distributed under the [CC0 1.0 license](https://creativecommons.org/publicdomain/zero/1.0/).

### Running Project
Build and run the Docker containers:

```bash
docker compose build
docker compose up -d mongo
docker compose run --rm importer
```

Verify the number of stored readings:

```bash
docker compose exec mongo mongosh environmental_monitoring --quiet --eval 'db.readings.countDocuments({})'
```

The original dataset should produce 405,171 unique readings in an initially empty database.

### Using the Reports
Open `reports/latest_run.json` to locate the latest run:

```bash
cat reports/latest_run.json
```

Analyst reports should only be used when the status is `completed` and `reports_ready` is `true`.

**Environmental analyst:**

- `readings.csv`: historical measurements.
- `daily_summary.csv`: daily statistics by device.
- `quality_flags.csv`: unusual readings and suspected sampling problems.
- `sampling_summary.csv`: estimated sampling intervals.

Open the CSV reports in a spreadsheet to examine measurements by device and date. Quality flags indicate possible issues rather than confirmed sensor failures.

**IT operator:**

- `import_audit.json`: import results and system failures.
- `rejected_rows.csv`: rejected records and their reasons.

Check the system status and database logs:

```bash
docker compose ps -a
docker compose logs mongo
```

If an import fails, investigate the error, resolve its cause and rerun the importer using the same input.

### Testing

#### Unit Tests
Test data validation, duplicate detection, failure handling, recovery and report accuracy using an in-memory storage implementation:

```bash
docker compose run --rm --no-deps importer python -m unittest tests.test_pipeline -v
```

Expected result: 8 tests passed.

#### MongoDB Integration Test
Test database operations, validation, duplicate prevention, recovery and report generation using MongoDB:

```bash
docker compose run --rm -e RUN_MONGO_TESTS=1 importer python -m unittest tests.test_mongo -v
```

Expected result: 1 test passed.


#### Data Validation
Import the test dataset into a separate, initially empty database:

```bash
docker compose -p sensor-validation up -d mongo
docker compose -p sensor-validation run --rm importer python -m app.main --csv /app/data/test_validation.csv --output /app/reports/validation-test
```

Expected results:

- 8 source records.
- 5 inserted readings.
- 1 duplicate.
- 2 rejected records.
- 1 suspected sampling gap of 85 seconds.

Inspect `import_audit.json`, `rejected_rows.csv` and `quality_flags.csv` in the generated run folder inside `reports/validation-test/`.

Shut down the test environment:

```bash
docker compose -p sensor-validation down
```

#### Duplicate Prevention
Repeat the original import:

```bash
docker compose run --rm importer
```

The import audit should report zero new records, and the database should still contain 405,171 readings.

#### Failure and Recovery
Start a separate Docker Compose project with an initially empty database:

```bash
docker compose -p sensor-verification up -d mongo
```

Simulate an interruption after one completed batch:

```bash
docker compose -p sensor-verification run --rm importer python -m app.main --fail-after-batches 1 --output /app/reports/verification
```

The import should fail after storing 1,000 readings.

Retry the import:

```bash
docker compose -p sensor-verification run --rm importer python -m app.main --output /app/reports/verification
```

The import should complete with 405,171 stored readings and no additional duplicate records.

Simulate database unavailability:

```bash
docker compose -p sensor-verification stop mongo
docker compose -p sensor-verification run --rm --no-deps importer python -m app.main --output /app/reports/verification
```

The import should fail and report that the database is unreachable.

Inspect the import audits inside `reports/verification/` to verify the results of each execution.

#### Persistent Storage
Recreate the test database container:

```bash
docker compose -p sensor-verification down
docker compose -p sensor-verification up -d mongo
```

Once MongoDB is healthy, verify that the readings remain stored:

```bash
docker compose -p sensor-verification exec mongo mongosh environmental_monitoring --quiet --eval 'db.readings.countDocuments({})'
```

Expected result: 405,171 readings.

Retry the import to confirm recovery after database unavailability:

```bash
docker compose -p sensor-verification run --rm importer python -m app.main --output /app/reports/verification
```

The import should complete without inserting additional readings.

Shut down the test environment:

```bash
docker compose -p sensor-verification down
```

### Shutdown
Shut down the main Docker containers while preserving stored data:

```bash
docker compose down
```