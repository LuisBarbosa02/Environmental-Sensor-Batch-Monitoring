"""Write detailed readings and station summaries from the stored documents."""
import csv
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from itertools import groupby
from tempfile import TemporaryFile

from . import quality, temperature
from .coverage import delivery_holds, missing_delivery_periods
from .history import collect, station_day
from .preprocess import EPOCH


@contextmanager
def writer(path, fields):
    with path.open('w', encoding='utf-8', newline='') as stream:
        table = csv.DictWriter(stream, fieldnames=fields)
        table.writeheader()
        yield table


def buffered_readings(buffer, metrics):
    buffer.seek(0)
    for device, timestamp, *values in csv.reader(buffer):
        us = int(timestamp)
        yield dict(device=device, timestamp_us=us, timestamp=EPOCH + timedelta(microseconds=us),
                   measurements={m: float(v) for m, v in zip(metrics, values) if v})


def coverage_review(store, summary, supplied, target, held_dates):
    """Finalize coverage before deriving any station's sampling or temperature limits."""
    decisions = temperature.review(summary, supplied, target, held_dates)
    # A revised reference can disqualify an older day for every station.
    # The current daily delivery is handled below to retain its specific errors.
    affected = temperature.coverage_failures(decisions) - held_dates - {target}
    if target is None:
        # Only persist failures from this archive. Historical checks are reversible.
        for day in affected & {day for _, day in supplied}:
            store.set_status(day, 'hold')
    if affected:
        decisions = temperature.review(summary, supplied, target, held_dates | affected)
    holds, held = delivery_holds(decisions, supplied, target)
    if target is not None and held:
        temperature.withhold_day(decisions, target)
    return decisions, holds, held


def write_quality(folder, buffer, metrics, history, daily, excluded, fetch):
    fields = ('device', 'timestamp_utc', *metrics, 'quality_status')
    flag_fields = ('device', 'timestamp_utc', 'type', 'metric', 'value', 'detail')
    eligible = {key: info for key, info in history.items() if key[1] not in excluded}
    sampling = []
    n_flags = 0
    with writer(folder / 'readings.csv', fields) as readings, writer(folder / 'quality_flags.csv', flag_fields) as flags:
        thresholds = {}
        for device, group in groupby(history, key=lambda key: key[0]):
            days = [eligible[key] for key in group if key in eligible]
            thresholds[device] = quality.thresholds(device, days, metrics, fetch)
            sampling.append(thresholds[device][0])
        for key, group in groupby(buffered_readings(buffer, metrics), key=station_day):
            device, day = key
            row = daily[key]
            row.update(flagged_readings=0, suspected_gaps=0, dense_intervals=0)
            if day in excluded:
                checked = ((doc, []) for doc in group)
            else:
                previous = eligible.get((device, day - timedelta(days=1))) if day > date.min else None
                following = eligible.get((device, day + timedelta(days=1))) if day < date.max else None
                checked = quality.checks(list(group), metrics, *thresholds[device], previous, following)
            for doc, found in checked:
                iso = doc['timestamp'].isoformat(timespec='microseconds')
                for kind, metric, value, detail in found:
                    flags.writerow(dict(device=device, timestamp_utc=iso, type=kind, metric=metric,
                                        value=value, detail=detail))
                    row['suspected_gaps'] += kind == 'suspected_gap'
                    row['dense_intervals'] += kind == 'dense_interval'
                row['flagged_readings'] += bool(found)
                n_flags += len(found)
                status = 'review' if found else 'passed'
                if day in excluded:
                    status = 'not_assessed'
                readings.writerow(dict(device=device, timestamp_utc=iso, quality_status=status,
                                       **{m: doc['measurements'].get(m, '') for m in metrics}))
    return sampling, n_flags


def generate_reports(store, folder, delivery, metrics, held_dates, stored, *, through=None):
    """A standalone history export never approves a delivery or changes a hold."""
    export = delivery is None
    target = None if export else delivery.expected_date
    end = through if export else target
    later_records = store.count_after(end) if end else 0
    supplied = {} if export else delivery.summarize()
    current = {target} if target else {day for _, day in supplied}
    with TemporaryFile(mode='w+', dir=folder, encoding='utf-8', newline='') as buffer:
        history = collect(store, metrics, csv.writer(buffer), end, stored - later_records, export)
        summary = {key: info['row'] for key, info in history.items()}
        decisions, holds, held = coverage_review(store, summary, supplied, target, held_dates)
        excluded = held_dates | {date.fromisoformat(row['date_utc']) for row in holds}
        daily = {key: row.copy() for key, row in summary.items() if target is None or key[1] == target}
        sampling, n_flags = write_quality(folder, buffer, metrics, history, daily, excluded, store.read_blocks)
    daily_fields = ['device', 'date_utc', 'records', 'hours_covered', 'flagged_readings',
                    'suspected_gaps', 'dense_intervals']
    daily_fields.extend(f'{m}_{s}' for m in metrics for s in ('count', 'min', 'mean', 'max'))
    with writer(folder / 'daily_summary.csv', daily_fields) as table:
        table.writerows(daily.values())
    with writer(folder / 'sampling_summary.csv', quality.SAMPLING_FIELDS) as table:
        table.writerows(sampling)
    alerts = {'current': 0, 'historical': 0}
    with writer(folder / 'temperature_review.csv', (*temperature.COLUMNS, 'scope')) as table:
        for row in decisions:
            scope = 'current' if date.fromisoformat(row['date_utc']) in current else 'historical'
            if row['decision'] == 'review readings':
                alerts[scope] += 1
            if row['difference_c'] is not None:
                row = dict(row, difference_c=format(Decimal(str(row['difference_c'])), 'f'))
            table.writerow(dict(row, scope=scope))
    gap_source = summary if target or export else supplied
    reported = sum(r['records'] for r in daily.values())
    earlier = sum(r['records'] for r in summary.values()) - reported
    if reported + earlier + later_records != stored:
        raise RuntimeError('report count does not match database')
    # A mixed archive can contain eligible dates without a complete baseline.
    reference_end = temperature.REFERENCE[-1].isoformat()
    ready_stations = {row['device'] for row in decisions
                      if row['date_utc'] == reference_end and row['reference_c'] is not None}
    reference_ready = excluded.isdisjoint(temperature.REFERENCE) and ready_stations == set(temperature.STATIONS)
    return dict(reference_ready=reference_ready, reported_records=reported, earlier_records_excluded=earlier,
                assessed_records=sum(row['records'] for (_, day), row in daily.items() if day not in excluded),
                later_records_excluded=later_records, device_days=len(daily),
                devices=len(sampling), quality_flags=n_flags,
                holds=holds, delivery_held=None if export else held,
                missing_delivery_periods=missing_delivery_periods(gap_source, target),
                review_candidates=alerts['current'], historical_review_candidates=alerts['historical'])
