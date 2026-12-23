"""Write detailed readings and station summaries from the stored documents."""
import csv
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from itertools import groupby
from statistics import fmean
from tempfile import TemporaryFile

from . import quality, temperature
from .coverage import delivery_holds, missing_delivery_periods
from .preprocess import EPOCH


@contextmanager
def writer(path, fields):
    with path.open('w', encoding='utf-8', newline='') as stream:
        table = csv.DictWriter(stream, fieldnames=fields)
        table.writeheader()
        yield table


def summarize(docs, metrics, buffer):
    """Read MongoDB once. Save the selected values temporarily until coverage is known."""
    summary = {}
    cache = csv.writer(buffer)
    for (device, day), group in groupby(docs, key=lambda d: (d['device'], d['timestamp'].date())):
        values = {field: [] for field in metrics}
        hours = set()
        count = 0
        for doc in group:
            count += 1
            hours.add(doc['timestamp'].hour)
            measurements = doc['measurements']
            cache.writerow([device, doc['timestamp_us'], *(measurements.get(m) for m in metrics)])
            for field in metrics:
                if field in measurements:
                    values[field].append(measurements[field])
        row = dict(device=device, date_utc=day.isoformat(), records=count, hours_covered=len(hours),
                   flagged_readings=0, suspected_gaps=0, dense_intervals=0)
        for field, series in values.items():
            row[field + '_count'] = len(series)
            for name, operation in [('min', min), ('mean', fmean), ('max', max)]:
                row[field + '_' + name] = operation(series) if series else None
        summary[device, day] = row
    return summary


def buffered_readings(buffer, metrics):
    buffer.seek(0)
    for device, timestamp, *values in csv.reader(buffer):
        us = int(timestamp)
        yield dict(device=device, timestamp_us=us, timestamp=EPOCH + timedelta(microseconds=us),
                   measurements={m: float(v) for m, v in zip(metrics, values) if v})


def coverage_review(store, summary, supplied, target, held_dates):
    """Finalize coverage before deriving any station's sampling or temperature limits."""
    decisions = temperature.review(summary, supplied, target, held_dates)
    if target is None:
        affected = temperature.archive_coverage_holds(decisions, supplied) - held_dates
        for day in affected:
            store.set_status(day, 'hold')
        if affected:
            decisions = temperature.review(summary, supplied, target, held_dates | affected)
    holds, held = delivery_holds(decisions, supplied, target)
    if target is not None and held:
        temperature.withhold_day(decisions, target)
    return decisions, holds, held


def write_quality(folder, buffer, metrics, summary, excluded):
    fields = ('device', 'timestamp_utc', *metrics, 'needs_review')
    flag_fields = ('device', 'timestamp_utc', 'type', 'metric', 'value', 'detail')
    sampling = []
    n_flags = 0
    with writer(folder / 'readings.csv', fields) as readings, writer(folder / 'quality_flags.csv', flag_fields) as flags:
        for device, group in groupby(buffered_readings(buffer, metrics), key=lambda d: d['device']):
            docs = list(group)
            rates, limits = quality.thresholds(device, docs, metrics, excluded)
            sampling.append(rates)
            for doc, found in quality.checks(docs, metrics, excluded, rates, limits):
                stamp = doc['timestamp']
                iso = stamp.isoformat(timespec='microseconds')
                row = summary[device, stamp.date()]
                for kind, metric, value, detail in found:
                    flags.writerow(dict(device=device, timestamp_utc=iso, type=kind, metric=metric,
                                        value=value, detail=detail))
                    row['suspected_gaps'] += kind == 'suspected_gap'
                    row['dense_intervals'] += kind == 'dense_interval'
                row['flagged_readings'] += bool(found)
                n_flags += len(found)
                readings.writerow(dict(device=device, timestamp_utc=iso, needs_review=bool(found),
                                       **{m: doc['measurements'].get(m, '') for m in metrics}))
    return sampling, n_flags


def generate_reports(store, folder, delivery, metrics, held_dates):
    target = delivery.expected_date
    later_records = store.count_after(target) if target else 0
    supplied = delivery.summarize()
    with TemporaryFile(mode='w+', dir=folder, encoding='utf-8', newline='') as buffer:
        summary = summarize(store.readings(end=target), metrics, buffer)
        decisions, holds, held = coverage_review(store, summary, supplied, target, held_dates)
        excluded = held_dates | {date.fromisoformat(row['date_utc']) for row in holds}
        sampling, n_flags = write_quality(folder, buffer, metrics, summary, excluded)
    daily_fields = ['device', 'date_utc', 'records', 'hours_covered', 'flagged_readings',
                    'suspected_gaps', 'dense_intervals']
    daily_fields.extend(f'{m}_{s}' for m in metrics for s in ('count', 'min', 'mean', 'max'))
    with writer(folder / 'daily_summary.csv', daily_fields) as table:
        table.writerows(summary.values())
    with writer(folder / 'sampling_summary.csv', quality.SAMPLING_FIELDS) as table:
        table.writerows(sampling)
    with writer(folder / 'temperature_review.csv', temperature.COLUMNS) as table:
        for row in decisions:
            # Keep small differences in plain decimal notation in the CSV.
            if row['difference_c'] is not None:
                row = dict(row, difference_c=format(Decimal(str(row['difference_c'])), 'f'))
            table.writerow(row)
    gap_source = supplied if target is None else summary
    return dict(reported_records=sum(r['records'] for r in summary.values()),
                later_records_excluded=later_records, device_days=len(summary),
                devices=len(sampling), quality_flags=n_flags,
                holds=holds, delivery_held=held,
                missing_delivery_periods=missing_delivery_periods(gap_source, target),
                review_candidates=sum(row['decision'] == 'review readings' for row in decisions))
