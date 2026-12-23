"""Run from the repository root with python run_tests.py. Requires Docker Compose v2."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
from collections import Counter

ROOT = Path(__file__).resolve().parent
PROJECT = "sensorcheck-" + uuid.uuid4().hex[:12]
OUT = Path("reports") / PROJECT
DB = "temperature_monitoring"
DAILY_READINGS = 51194
DAILY_FLAGS = 47
ENV = dict(os.environ, COMPOSE_PROJECT_NAME=PROJECT,
           HOST_UID=str(getattr(os, "getuid", lambda: 0)()),
           HOST_GID=str(getattr(os, "getgid", lambda: 0)()))


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def compose(*args, expected=0):
    if args[0] == "run":
        # Keep the sample tests reproducible after changing the study dates.
        args = ("run", "-e", "REFERENCE_START=2020-07-13", "-e", "REFERENCE_END=2020-07-15", *args[1:])
    command = ["docker", "compose", "-f", "docker-compose.yml", "-p", PROJECT, *args]
    result = subprocess.run(command, cwd=ROOT, env=ENV)
    check(result.returncode == expected,
          f"Expected exit {expected}, received {result.returncode}: {' '.join(command)}")


def run_case(name, *args, database=DB, exit_code=0, **counts):
    """Use a separate report directory and verify both the exit code and the audit."""
    print(f"\n{name} (expected exit {exit_code})", flush=True)
    directory = OUT / name
    if not args and database == DB:
        # Exercise the image's default CMD on the first import and its retry.
        compose("run", "--rm", "-T", "--no-deps", "-e", f"REPORT_DIR=/app/{directory.as_posix()}",
                "importer", expected=exit_code)
    else:
        command = ["python", "-m", "app.main", "--database", database, "--output", directory.as_posix(), *args]
        compose("run", "--rm", "-T", "--no-deps", "importer", *command, expected=exit_code)
    base = ROOT / directory
    pointer = json.loads((base / "latest_run.json").read_text(encoding="utf-8"))
    folder = base / pointer["run_id"]
    audit = json.loads((folder / "import_audit.json").read_text(encoding="utf-8"))
    counts.update(status="failed" if exit_code == 1 else "completed", reports_ready=exit_code == 0)
    if exit_code != 1:
        counts.update(reconciled=True)
    for field, target in counts.items():
        check(audit.get(field) == target, f"{name}: {field} expected {target}, got {audit.get(field)}")
    return folder


def verify_database():
    compose("exec", "-T", "mongo", "mongosh", DB, "--quiet", "--eval", """
        const n = db.readings.countDocuments({});
        const indexed = db.readings.getIndexes().some(i => i.unique &&
            i.key.device === 1 && i.key.timestamp_us === 1 && Object.keys(i.key).length === 2);
        print("Stored readings: " + n + ", unique index: " + indexed);
        if (n !== 405171 || !indexed || db.readings.distinct("device").length !== 3) quit(1);
    """)


def verify_daily_reports(folder):
    """Check the exported CSV rows independently of the import audit."""
    readings = Counter()
    for filename, expected in (("readings.csv", DAILY_READINGS), ("quality_flags.csv", DAILY_FLAGS)):
        count = 0
        with (folder / filename).open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                check(row["timestamp_utc"].startswith("2020-07-19T"), f"Unexpected date in {filename}")
                if filename == "readings.csv":
                    readings[row["device"]] += 1
                count += 1
        check(count == expected, f"{filename}: expected {expected} rows, got {count}")

    with (folder / "daily_summary.csv").open(encoding="utf-8", newline="") as f:
        summary = list(csv.DictReader(f))
    check(len(summary) == 3, f"daily_summary.csv: expected 3 rows, got {len(summary)}")
    check(all(row["date_utc"] == "2020-07-19" for row in summary), "Unexpected date in daily_summary.csv")
    totals = {row["device"]: int(row["records"]) for row in summary}
    check(len(totals) == 3 and totals == readings, "Daily station counts do not match readings.csv")


def verify_analyst(folder, history):
    verify_daily_reports(folder)
    with (folder / "temperature_review.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    alerts = [r for r in rows if r["scope"] == "current" and r["decision"] == "review readings"]
    check(len(alerts) == 1, "Expected exactly one review")
    row = alerts[0]
    check((row["device"], row["date_utc"], row["consecutive_days"], float(row["difference_c"]))
          == ("00:0f:00:70:91:0a", "2020-07-19", "3", 0.023), "Unexpected review result")
    check(all(r["date_utc"] <= "2020-07-19" for r in rows), "Future date in daily report")
    with (history / "quality_flags.csv").open(encoding="utf-8") as f:
        check(any(r["device"] == row["device"] and r["metric"] == "temp"
                  and r["timestamp_utc"].startswith("2020-07-15T15:50:46")
                  and float(r["value"]) == 0 for r in csv.DictReader(f)), "Missing sensor warning")
    print("Review 00:0f:00:70:91:0a on 19 July (+0.023 C). Check sensor accuracy.")


def run_tests():
    print("[1/7] Build the importer and start MongoDB", flush=True)
    compose("build", "importer")
    compose("up", "-d", "--wait", "mongo")

    print("[2/7] Unit tests, live MongoDB test and missing-station recovery", flush=True)
    compose("run", "--rm", "-T", "--no-deps", "-e", "RUN_MONGO_TESTS=1", "importer",
            "python", "-m", "unittest", "-v", "tests.test_pipeline", "tests.test_preprocess",
            "tests.test_daily", "tests.test_mongo", "tests.replay")

    print("[3/7] Full import, unique index and safe retry", flush=True)
    run_case("archive", inserted=405171, duplicates=13, rejected=0, completed_batches=406)
    verify_database()
    run_case("repeat", inserted=0, duplicates=405184, stored_after=405171)

    print("[4/7] Preprocessing, IT operator and environmental analyst", flush=True)
    day = (OUT / "day19.csv").as_posix()
    compose("run", "--rm", "-T", "--no-deps", "importer", "python", "-m", "app.preprocess",
            "--day", "2020-07-19", "--output", day)
    with (ROOT / day).open(encoding="utf-8") as f:
        reader = csv.reader(f)
        check(next(reader, []) == ["device", "ts", "temp"], "Unexpected selected fields")
        check(sum(1 for _ in reader) == DAILY_READINGS, "Incorrect daily count")
    daily = ("--csv", day, "--expected-date", "2020-07-19")
    folder = run_case("daily", *daily, inserted=0, duplicates=DAILY_READINGS, holds=[],
                      later_records_excluded=128, earlier_records_excluded=353849,
                      reported_records=DAILY_READINGS, quality_flags=DAILY_FLAGS,
                      review_candidates=1, historical_review_candidates=0)
    compose("run", "--rm", "-T", "--no-deps", "importer", "python", "-m", "app.main",
            "--full-history", "--expected-date", "2020-07-19", "--output", OUT.as_posix())
    history = ROOT / OUT / "history"
    pointer = json.loads((history / "latest_run.json").read_text(encoding="utf-8"))
    export = history / pointer["run_id"]
    audit = json.loads((export / "import_audit.json").read_text(encoding="utf-8"))
    check(audit["reported_records"] == 405043 and audit["quality_flags"] == 1867,
          "Unexpected history export counts")
    verify_analyst(folder, export)

    print("[5/7] Invalid deliveries and interrupted import (intentional failures)", flush=True)
    run_case("wrong_date", "--csv", day, "--expected-date", "2020-07-18",
             database="wrong_day", exit_code=2, inserted=0, rejected=DAILY_READINGS)
    source = (ROOT / "data/test_validation.csv").read_text(encoding="utf-8")
    if "station-1" in source:
        run_case("original", "--csv", "data/test_validation.csv", database="original_fixture",
                 exit_code=2, rejected=8, inserted=0)
    sample = OUT / "registered.csv"
    (ROOT / sample).write_text(source.replace("station-1", "00:0f:00:70:91:0a"), encoding="utf-8")
    run_case("registered", "--csv", sample.as_posix(), database="registered_fixture",
             exit_code=2, inserted=5, duplicates=1, rejected=2, conflicts=1)
    run_case("interrupted", "--fail-after-batches", "1", database="retry_test",
             exit_code=1, inserted=1000, failed_batch=2)
    run_case("resumed", database="retry_test", inserted=404171, stored_after=405171)

    print("[6/7] Database outage and reconnection (intentional failure)", flush=True)
    compose("stop", "mongo")
    run_case("offline", *daily, exit_code=1, database_status_at_end="unreachable")
    compose("up", "-d", "--wait", "mongo")
    run_case("reconnected", *daily, inserted=0, duplicates=DAILY_READINGS, holds=[])

    print("[7/7] Recreate the containers and check persistence", flush=True)
    compose("down")
    compose("up", "-d", "--wait", "mongo")
    verify_database()
    return folder


def main():
    check((ROOT / "docker-compose.yml").is_file(), "Place run_tests.py beside docker-compose.yml")
    check((ROOT / "data/iot_telemetry_data.csv").is_file(), "Missing original sensor CSV")
    compose("config", "-q")
    (ROOT / OUT).mkdir(parents=True)
    print("Test reports:", ROOT / OUT, flush=True)
    try:
        folder = run_tests()
    finally:
        # Only this run's isolated containers, volume and local image are removed.
        compose("down", "--volumes", "--rmi", "local")
    print("PASS - All 7 stages completed. Daily reports:", folder)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        sys.exit(f"FAILED - {exc}")
