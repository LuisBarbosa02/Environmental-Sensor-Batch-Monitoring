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

Python selects the device ID, timestamp and temperature from the included CSV. MongoDB stores up to 1,000 readings per batch. A unique index on device ID and UTC timestamp in microseconds prevents duplicates and supports date searches.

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

Set `REFERENCE_START` and `REFERENCE_END` in [config.py](app/config.py) once per study. Both dates count. Compose reads the file on each run. Import the full reference period before assessing later dates. The three-day review rule stays the same.

The default database is `temperature_monitoring`. For a separate test, append `--database experiment` to each import, including the reference data and retries. Test reports go to `reports/experiment/`. No `.env` file is required.

Each morning, import the previous day’s file using its expected UTC date. To simulate 19 July after setup, run both commands. For an incoming file, use only the second command with its path and date.

```bash
docker compose run --rm --no-deps importer python -m app.preprocess --day 2020-07-19 --output reports/day19.csv
docker compose run --rm importer python -m app.main --csv reports/day19.csv --expected-date 2020-07-19
```

Expect 51,194 readings, zero new inserts, no holds and one current review. Each station must cover all 24 UTC hours and stay within 10% of its median daily count for 13–15 July.

Run one import at a time. After an interruption, repeat the same command with the same file. Unfinished archive dates stay pending until a successful retry or a confirmed daily import.

Find the latest `run_id` in `reports/latest_run.json`. Open `reports/<run_id>/import_audit.json`. For daily imports, `missing_delivery_periods` lists gaps in stored history through the expected date. For archives, it lists gaps between dates in the submitted file. Request any missing files, import each with its expected date and rerun the latest day to refresh reports. Skip dates already approved.

The audit lists the stations that failed. A daily hold suspends all stations for that date and preserves earlier results. An archive needs at least one eligible day in the file and no rejected rows. Release only eligible days.

| Exit code | Action |
|---|---|
| 0 | Check that both JSON files show `completed` and `reports_ready: true`. Release only valid results. |
| 2 | Check `holds` and `rejected_rows.csv`. Request corrected data and retry. |
| 1 | Check the error, database connection and disk space. Fix the problem and retry. |

### Correct a delivery

Use `--expected-date` for the scheduled UTC day. A file containing only the wrong day would otherwise pass the date check. Failed deliveries stay on hold and cannot contribute to the reference or three-day count. Omit the option for multi-day archives. An archive rejection with a readable timestamp puts that date on hold. Resolve the hold by importing the confirmed daily file with `--expected-date`.

If an archive row has a missing or unreadable timestamp, the audit lists `undated_rejections` and `pending_dates`. Request a confirmed daily file for each pending date. Import each file with `--expected-date`, starting with the earliest date. Retrying the same invalid archive leaves those dates pending.

Retry normally for missing or rejected rows, including wrong dates. To replace a stored measurement, keep the original CSV and use the provider’s complete, confirmed file for that day.

```bash
docker compose run --rm importer python -m app.main --csv data/2020-07-19_corrected.csv --expected-date 2020-07-19 --corrected
```

Use `--corrected` when every stored device and timestamp pair is present. Use `--replace-day` instead only when the provider confirms that the full file supersedes the day, including removal of extra or mistimed readings.

```bash
docker compose run --rm importer python -m app.main --csv data/2020-07-19_corrected.csv --expected-date 2020-07-19 --replace-day
```

If a replacement stops before approval, rerun the confirmed file with the same date and `--replace-day`. Ordinary imports and `--corrected` cannot release that hold.

Both modes check the complete file against the selected UTC day and reference counts. A replacement saves omitted readings in `planned_removals.json` before deleting them. Ordinary imports cannot add new timestamps to a replaced day. Use a confirmed correction to add them. Check `removed`, `corrected` and `reports_ready` in the audit.

When upgrading, rebuild the importer. Setup removes the old plain `device_1_timestamp_1` index. To protect days replaced with a previous version, rerun `--replace-day` with the latest confirmed file for each such day.

## Environmental analyst

Daily runs export only the requested UTC day in `readings.csv`, `quality_flags.csv` and `daily_summary.csv`. MongoDB reuses earlier station summaries for temperature comparisons and quality checks. The first run after an upgrade may rebuild missing summaries. Archive imports still report all stored dates.

1. Open `temperature_review.csv` in the approved run folder. Filter for `decision = review readings`. Use `scope = current` for the submitted dates. In a `--full-history` export, all rows have `scope = historical`. A review requires three consecutive valid days above the station’s reference temperature.
2. Check `quality_flags.csv` and nearby readings in `readings.csv` for sensor errors before recommending a visit.

The audit counts current reviews in `review_candidates` and earlier reviews in `historical_review_candidates`. In `readings.csv`, `quality_status` shows `passed`, `review` or `not_assessed` for held days. When the interquartile range is zero, the system flags an isolated change if both neighbours match the common temperature. Flagged readings remain in the daily mean.

On 19 July, station `00:0f:00:70:91:0a` triggered a review at just **0.023 °C above its reference**. Check sensor precision before acting. Real assessments require local seasonal averages.

To inspect earlier readings, export history through 19 July. Omit `--expected-date` for all dates. The export refreshes summaries in MongoDB and writes to `reports/history/` without changing readings, holds or the latest import audit.

```bash
docker compose run --rm importer python -m app.main --full-history --expected-date 2020-07-19
```

## Tests and shutdown

Run `python run_tests.py` for the July 2020 sample. The individual commands below assume the original reference dates.

```bash
docker compose run --rm --no-deps importer python -m unittest tests.test_pipeline tests.test_preprocess tests.test_daily -v
docker compose run --rm --no-deps importer python -m tests.replay
docker compose run --rm -e RUN_MONGO_TESTS=1 importer python -m unittest tests.test_mongo -v
docker compose down
```

Each test command should end with `OK`. The simulation should recover 23,429 missing readings and add zero on retry. Shutdown preserves the database volume.
