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

# Testing and recovery

Run the commands in the [README](README.md) first. The checks below use Bash from the same directory.

## Verify the reports

Open the folder named in `reports/latest_run.json`. The reports describe all stored readings. In daily mode, the importer also checks the current delivery against the station list, even when older records already cover the same date.

| Output | What to check |
|---|---|
| `import_audit.json` | Source, selected fields, counts, database status, failed batch, rejections and holds |
| `rejected_rows.csv` | Line and reason for each rejected record |
| `temperature_review.csv` | Reference, difference, consecutive days and decision for each station and date |
| `daily_summary.csv` | Counts, hours covered, minimum, maximum and mean by station |
| `quality_flags.csv` | Unusual measurements and sampling intervals for investigation |
| `sampling_summary.csv` | Typical intervals and the thresholds used to flag gaps and dense readings |
| `readings.csv` | Individual readings in time order within each station |

**Coverage.** The recording starts on 12 July. All three devices reported in every UTC hour on 13–15 July. For each station, use the median of those three daily counts to check volume. Hold a date if any hour is missing or if the count differs by more than 10%. Check all three expected devices. A missing calendar date interrupts a run.

**Temperature.** Average the three reference daily means with equal weights. Compare the unrounded values on later valid days. The July data are a simulation. The 10% tolerance and three-day rule are choices for this exercise.

| Station suffix | Median readings per day | Reference mean |
|---|---:|---:|
| 91:0a | 13,781 | 19.3591 °C |
| ec:4d | 13,293 | 25.3926 °C |
| 9d:51 | 23,425 | 22.4426 °C |

On 17–19 July, the first station recorded means of 19.5013, 19.4727 and 19.3821 °C. The third day was only 0.023 °C above its reference. Check the instrument’s precision and readings before considering a visit. On 15 July the same device briefly recorded 0 °C between readings of 19.2 °C. Statistical flags identify candidates for review and do not remove observations. On 20 July, all three stations are held because only the first four minutes are represented.

## Simulate a missing station

```bash
docker compose run --rm --no-deps importer python -m tests.replay
```

The test uses temporary files and an in-memory store. It imports 13–18 July, then omits the station ending in 9d:51 from 19 July. The 27,765 remaining unique readings can all be stored, yet the delivery is held. The complete file adds 23,429 readings. The next retry adds zero. A second incomplete file is still held, even with the whole day in storage.

## Check failures with MongoDB

Use fresh database names for each exercise. Exit code 1 indicates a failed import. Exit code 2 indicates that the import completed but the delivery requires review.

```bash
docker compose run --rm -e MONGO_DATABASE=sensor_validation importer python -m app.main --csv data/test_validation.csv --output reports/validation
```

Expect exit code 2, eight rows, five inserts, one duplicate, two rejections and an 85-second interval. Inspect the rejection reasons for an invalid temperature and a conflicting reading.

```bash
docker compose run --rm -e MONGO_DATABASE=sensor_retry importer python -m app.main --fail-after-batches 1 --output reports/retry
docker compose run --rm -e MONGO_DATABASE=sensor_retry importer python -m app.main --output reports/retry
```

The first command intentionally exits with code 1 after 1,000 inserts. The second adds 404,171 readings, bringing the total to 405,171. A further run adds none.

For an outage, use an isolated Compose project to protect the running prototype.

```bash
docker compose -p sensor-outage build
docker compose -p sensor-outage up -d mongo
docker compose -p sensor-outage stop mongo
docker compose -p sensor-outage run --rm --no-deps importer python -m app.main --output reports/outage
docker compose -p sensor-outage run --rm importer python -m app.main --output reports/outage
docker compose -p sensor-outage down
```

The first import should fail and report an unreachable database. The second starts MongoDB again and retries.

To check persistence in the main project, recreate the containers with the same named volume.

```bash
docker compose down
docker compose up -d --wait mongo
docker compose exec mongo mongosh temperature_monitoring --quiet --eval 'db.readings.countDocuments({})'
```

Expect 405,171 readings. For a write failure, check the output directory, disk space and database logs. Retry after correcting the cause. If a run is still marked running after an interruption, inspect the container status before restarting it.