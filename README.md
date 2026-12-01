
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

The dataset is downloaded automatically if missing. See the [dataset instructions](data/README.md) if the download fails.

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

The original dataset should produce 405,171 unique readings.

### Using the Reports
Open `reports/latest_run.json` to locate the latest run. Analyst reports should only be used when the status is `completed` and `reports_ready` is `true`.

**Environmental analyst:**

- `readings.csv`: historical measurements.
- `daily_summary.csv`: daily statistics by device.
- `quality_flags.csv`: unusual readings and suspected sampling problems.
- `sampling_summary.csv`: estimated sampling intervals.

**IT operator:**

- `import_audit.json`: import results and system failures.
- `rejected_rows.csv`: rejected records and their reasons.

If an import fails, investigate the error and rerun the importer using the same input.

### Testing
Run the unit tests:

```bash
docker compose run --rm --no-deps importer python -m unittest tests.test_pipeline -v
```

Run the MongoDB integration test:

```bash
docker compose run --rm -e RUN_MONGO_TESTS=1 importer python -m unittest tests.test_mongo -v
```

### Shutdown
Shut down the Docker containers while preserving stored data:

```bash
docker compose down
```