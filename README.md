# Environmental Sensor Batch Monitoring

City planners use daily temperature reports to decide which locations need investigation. A future municipal dashboard could display the results by location once station locations, calibration and sampling schedules are verified.

## Table of Contents

- [Dataset](#dataset)
- [Setup](#setup)
- [IT operator](#it-operator)
- [Environmental analyst](#environmental-analyst)
- [Tests and shutdown](#tests-and-shutdown)

## Dataset

[Stafford’s dataset](https://www.kaggle.com/datasets/garystafford/environmental-sensor-data-132k) ([CC0](https://creativecommons.org/publicdomain/zero/1.0/)) contains 405,184 readings from 12–20 July 2020. Three devices represent monitoring stations. All three reported every UTC hour on 13–15 July, providing a reference for testing 16–19 July.

Python selects the device ID, timestamp and temperature from the included CSV. MongoDB stores up to 1,000 readings per batch. A unique index on device ID and timestamp prevents duplicates.

## Setup

Use Bash, Git and Docker with Compose v2.

```bash
git clone https://github.com/LuisBarbosa02/Environmental-Sensor-Batch-Monitoring.git
cd Environmental-Sensor-Batch-Monitoring
mkdir -p reports
export HOST_UID="$(id -u)" HOST_GID="$(id -g)"
docker compose build
docker compose up -d --wait mongo
docker compose run --rm importer
cat reports/latest_run.json
docker compose exec mongo mongosh temperature_monitoring --quiet --eval 'db.readings.countDocuments({})'
```

An empty database should receive **405,171 readings**, with 13 duplicates and zero rejections. Exclude 20 July from analysis because only the first four minutes were recorded.

## IT operator

Any valid Unix timestamp is accepted. For a separate experiment, set `MONGO_DATABASE` and `REFERENCE_START` in the project’s `.env` file before importing your own data. For example, `MONGO_DATABASE=experiment_2026` and `REFERENCE_START=2026-07-13` on separate lines use 13–15 July 2026 as the reference. Import those three complete days before assessing later dates. The three configured station IDs still apply.

Each morning, import the previous day’s file using its expected UTC date. To simulate 19 July after setup, run both commands. For an incoming file, use only the second command with its path and date.

```bash
docker compose run --rm --no-deps importer python -m app.preprocess --day 2020-07-19 --output reports/day19.csv
docker compose run --rm importer python -m app.main --csv reports/day19.csv --expected-date 2020-07-19
```

Expect 51,194 readings, zero new inserts and no holds. Each station must cover all 24 UTC hours and stay within 10% of its median daily count for 13–15 July.

Find the latest `run_id` in `reports/latest_run.json`. Open `reports/<run_id>/import_audit.json`.

| Exit code | Action |
|---|---|
| 0 | Confirm `reports_ready: true` and release only valid results. |
| 2 | Check `holds` and `rejected_rows.csv`. Request corrected data and retry. |
| 1 | Check the error, database connection and disk space. Fix the problem and retry. |

### Correct a delivery

For daily files, always supply `--expected-date`. MongoDB records each UTC date as `hold` until the import and checks succeed. A held day breaks the three-day count and cannot serve as a reference. Archive imports without this option preserve existing holds.

Ordinary retries fill gaps and preserve stored values. If the provider confirms a different temperature, keep the original CSV and use the full corrected file for that day.

```bash
docker compose run --rm importer python -m app.main --csv data/readings_2026-07-16_corrected.csv --expected-date 2026-07-16 --corrected
```

The file must cover every station and hour, include all previously stored readings for that day and contain no conflicting values. Only temperatures can be replaced. Check `corrected`, `error` and `reports_ready` in the audit. If interrupted, repeat the same correction. To refresh later reports, rerun the latest daily file.

## Environmental analyst

1. Open `temperature_review.csv` in the approved run folder. Filter for `review readings`. This flags three consecutive valid days above the station’s average daily temperature for 13–15 July.
2. Check `quality_flags.csv` and nearby readings in `readings.csv` for sensor errors before recommending a visit.

On 19 July, station `00:0f:00:70:91:0a` triggered a review at just **0.023 °C above its reference**. Check sensor precision before acting. Real assessments require local seasonal averages.

## Tests and shutdown

Run all checks with `python run_tests.py` or use the individual commands below.

```bash
docker compose run --rm --no-deps importer python -m unittest tests.test_pipeline tests.test_preprocess tests.test_daily -v
docker compose run --rm --no-deps importer python -m tests.replay
docker compose run --rm -e RUN_MONGO_TESTS=1 importer python -m unittest tests.test_mongo -v
docker compose down
```

Each test command should end with `OK`. The simulation should recover 23,429 missing readings and add zero on retry. Shutdown preserves the database volume.
