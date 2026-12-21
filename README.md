# Environmental Sensor Batch Monitoring

## Context

City planners need to decide where persistent temperature increases deserve investigation. This prototype prepares daily CSV reports for an environmental analyst and import diagnostics for an IT operator. A municipal dashboard could display the reviewed comparisons by location once the city verifies station locations, calibration, sampling schedules and local seasonal averages.

The original [sensor dataset](data/README.md) is included. Python selects the device ID, timestamp and temperature, validates each row and loads up to 1,000 readings per batch into MongoDB. A unique device and timestamp index makes retries safe.

## Run with Docker Compose

From the repository directory, use Bash with Docker and Compose. The first two commands let the current Linux user manage generated reports.

```bash
mkdir -p reports
export HOST_UID="$(id -u)" HOST_GID="$(id -g)"
docker compose build
docker compose up -d mongo
docker compose run --rm importer
cat reports/latest_run.json
docker compose exec mongo mongosh temperature_monitoring --quiet --eval 'db.readings.countDocuments({})'
```

The importer processes the original CSV automatically. In an empty database, expect 405,184 rows, 405,171 inserts, 13 duplicates and zero rejections. Repeating the import adds no readings. The database `temperature_monitoring` keeps this pilot separate from the previous database.

## Daily use

**IT operator** — Open the folder named by `run_id` in `reports/latest_run.json`. Check `import_audit.json` for errors, rejections and held dates. Require `completed` and `reports_ready: true`. A historical import may include held dates. Exclude those dates from analysis. If the connection fails, restore it and retry. For missing data, request a complete replacement file.

To check a daily delivery, supply its expected UTC date. The first command below simulates the file for 19 July after the full sample has loaded. For a real delivery, use the received CSV directly.

```bash
docker compose run --rm --no-deps importer python -m app.preprocess --day 2020-07-19 --output reports/day19.csv
docker compose run --rm importer python -m app.main --csv reports/day19.csv --expected-date 2020-07-19
```

**Environmental analyst** — Open `temperature_review.csv` in a spreadsheet. Compare each station’s daily mean with its average for 13–15 July. Three consecutive valid days above that reference trigger `review readings`. Check `quality_flags.csv` and nearby observations in `readings.csv` before recommending a visit. The pilot uses historical data to test a decision rule. It cannot establish the local seasonal norm or diagnose the cause of a change.

## Tests and shutdown

```bash
docker compose run --rm --no-deps importer python -m unittest tests.test_pipeline tests.test_preprocess tests.test_daily -v
docker compose run --rm --no-deps importer python -m tests.replay
docker compose run --rm -e RUN_MONGO_TESTS=1 importer python -m unittest tests.test_mongo -v
docker compose down
```

The first command runs 24 unit tests. The second simulates a missing station and retries using the sample. The third checks a live MongoDB instance in an isolated test database. Shutdown preserves the named volume.

See [Testing and recovery](TESTING.md) for expected results and [Data preparation](data/README.md) for optional measurements and input formats.
