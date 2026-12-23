# Environmental Sensor Batch Monitoring

The IT operator checks daily sensor deliveries. An environmental analyst investigates persistent heat and possible sensor errors before recommending site visits to city planners. A municipal dashboard could display these recommendations by location.

## Table of contents

- [Dataset](#dataset)
- [Setup](#setup)
- [IT operator](#it-operator)
- [Environmental analyst](#environmental-analyst)
- [Tests and shutdown](#tests-and-shutdown)

## Dataset

[Stafford’s Environmental Sensor Telemetry Data](https://www.kaggle.com/datasets/garystafford/environmental-sensor-data-132k) (2020, [CC0](https://creativecommons.org/publicdomain/zero/1.0/)) contains 405,184 readings from 12–20 July 2020. Three devices represent city stations. All three reported every UTC hour on 13–15 July, so these days provide a reference for 16–19 July.

Python validates device IDs, timestamps and temperatures from the [original CSV](data/iot_telemetry_data.csv) and imports up to 1,000 readings per batch. MongoDB prevents duplicates with a unique index on device ID and timestamp.

The pilot uses the [DHT22 measurement range](https://learn.adafruit.com/dht) of −40 to 80 °C, inclusive, as a simulation assumption. Verify the installed sensors and set `TEMP_MIN_C` and `TEMP_MAX_C` in [config.py](app/config.py) before deployment. Out-of-range readings are rejected. These limits do not define unusual heat.

<details>
<summary>Original CSV checksum (SHA-256)</summary>

`811ffbf210c8c454f328b95f7e8affc0ce031fdee927a8dfb76035b7e3334287`

</details>

## Setup

Use Bash, Git and Docker with Compose v2. The automated test runner also requires Python 3 on the host.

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

An empty database should receive **405,171 readings**, with 13 duplicates and zero rejections. Exclude 20 July because the file covers only its first four minutes.

## IT operator

Each morning, check that yesterday’s UTC file arrived. If it is missing or empty, withhold the report and request the file. No check runs automatically. Never release an older run as today's result.

Run both commands for the sample. For a real delivery, put the original CSV in `data/` and use only the second command with its path and scheduled UTC date. Filtering first could hide a wrong date.

```bash
docker compose run --rm --no-deps importer python -m app.preprocess --day 2020-07-19 --output reports/day19.csv
docker compose run --rm importer python -m app.main --csv reports/day19.csv --expected-date 2020-07-19
```

Expect 51,194 readings, zero new inserts, no holds and one current review. Each station must cover all 24 UTC hours and stay within 10% of its median daily count during the configured reference period. The 10% allowance accommodates daily variation while identifying unusually sparse or dense deliveries.

Import one file at a time. Match the terminal’s run ID to `reports/latest_run.json`. Check the source and date in `reports/<run_id>/import_audit.json`. Before interpreting heat, confirm `reference_ready: true` for the report period. Check `missing_delivery_periods` even after a successful import.

| Exit code | Action |
|---|---|
| 0 | Confirm `completed` and `reports_ready: true` in both files. Release only eligible days. |
| 1 | Check the input, error, connection and disk space. After an interruption, retry the same file and command. |
| 2 | Withhold the delivery. Check `holds` and `rejected_rows.csv`, then request corrected data. |

### Corrections

A daily hold covers all stations for that date. Retry with the provider’s complete, confirmed file and `--expected-date`.

| Problem | Action |
|---|---|
| Missing rows or incorrect date | Retry with the corrected file. |
| `missing_delivery_periods` | Import missing days in order, then rerun the latest day. |
| Incorrect stored temperature | Append `--corrected`. Include every stored device and timestamp pair. |
| Extra or mistimed readings | Use `--replace-day` only for a confirmed full replacement. The importer saves omitted readings in `planned_removals.json` before deletion. Retry with the same option. |

Before replacing a reference day, restore any missing or held reference days other than the target. The importer checks all proposed reference counts before changing readings. After a correction, rerun the latest delivery and share the updated report.

Omit `--expected-date` for multi-day archives. Confirm rejected dates individually. If the audit lists `undated_rejections`, confirm each date in `pending_dates`, earliest first.

For a separate study, set the reference dates in [config.py](app/config.py) and append `--database experiment` to imports and exports. Load the reference days first.

## Environmental analyst

Open `temperature_review.csv` in the approved run folder. Filter for `scope = current` and `decision = review readings`. A station qualifies after three consecutive valid days above the average of its daily means in the configured reference period. This pilot rule screens for persistence beyond a single warm day. A missing or held day breaks the sequence.

On 19 July, station `00:0f:00:70:91:0a` was just **0.023 °C above its reference**. Check `quality_flags.csv`, nearby values in `readings.csv` and sensor precision before recommending a visit. The `quality_status` column marks readings as `passed`, `review` or `not_assessed` (held). Real assessments require verified locations, sampling schedules, calibration records and local seasonal averages.

Daily exports contain detailed readings for one day. To check earlier readings through 19 July, run the following command.

```bash
docker compose run --rm importer python -m app.main --full-history --expected-date 2020-07-19
```

Open `reports/history/latest_run.json` to find the export. All review rows have `scope = historical`. Omit `--expected-date` to export all stored dates.

## Tests and shutdown

From the repository root, run all seven stages in an isolated Compose project.

```bash
python run_tests.py
```

Use `python3` if required. Simulated failures are intentional. Look for `PASS - All 7 stages completed` and the test report path.

Stop the main project and keep its database volume.

```bash
docker compose down
```
