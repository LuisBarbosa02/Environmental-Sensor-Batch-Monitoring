"""Write detailed readings and station summaries from the stored documents."""
import csv
from collections import defaultdict
from contextlib import contextmanager
from datetime import timedelta
from itertools import groupby
from statistics import fmean

from . import quality, temperature
from .coverage import delivery_holds, missing_delivery_periods
from .preprocess import EPOCH


@contextmanager
def writer(path, fields):
    with path.open('w', encoding='utf-8', newline='') as stream:
        table = csv.DictWriter(stream, fieldnames=fields)
        table.writeheader()
        yield table


def station_summary(device, docs, metrics, readings, flags, held_dates):
    # Keep diagnostic rows visible, but exclude unresolved days from quality thresholds.
    eligible = [d for d in docs if d['timestamp'].date() not in held_dates] if held_dates else docs
    rates = quality.sampling(device, eligible)
    limits = quality.limits_for(eligible, metrics)
    daily = {}
    previous = None
    n_flags = 0
    for doc in docs:
        # The BSON date alone has millisecond precision. Use the original microsecond key.
        stamp = EPOCH + timedelta(microseconds=doc['timestamp_us'])
        iso = stamp.isoformat(timespec='microseconds')
        day = stamp.date()
        if day not in daily:
            daily[day] = dict(device=device, date_utc=day.isoformat(), records=0, hours=set(),
                              flagged_readings=0, suspected_gaps=0, dense_intervals=0,
                              values=defaultdict(list))
        group = daily[day]
        group['records'] += 1
        group['hours'].add(stamp.hour)
        for field in metrics:
            if field in doc['measurements']:
                group['values'][field].append(doc['measurements'][field])
        found = list(quality.flags_for(doc, metrics, limits, previous, rates))
        for kind, metric, value, detail in found:
            flags.writerow(dict(device=device, timestamp_utc=iso, type=kind, metric=metric,
                                value=value, detail=detail))
            group['suspected_gaps'] += kind == 'suspected_gap'
            group['dense_intervals'] += kind == 'dense_interval'
        group['flagged_readings'] += bool(found)
        n_flags += len(found)
        previous = doc['timestamp_us']
        readings.writerow(dict(device=device, timestamp_utc=iso, needs_review=bool(found),
                               **{m: doc['measurements'].get(m, '') for m in metrics}))
    for row in daily.values():
        row['hours_covered'] = len(row.pop('hours'))
        values = row.pop('values')
        for field in metrics:
            series = values[field]
            row[field + '_count'] = len(series)
            for name, operation in [('min', min), ('mean', fmean), ('max', max)]:
                row[field + '_' + name] = operation(series) if series else None
    return daily, rates, n_flags


def generate_reports(store, folder, delivery, metrics, held_dates):
    target = delivery.expected_date
    later_records = 0
    supplied = delivery.summarize()
    summary, sampling = {}, []
    n_flags = 0
    fields = ('device', 'timestamp_utc', *metrics, 'needs_review')
    flag_fields = ('device', 'timestamp_utc', 'type', 'metric', 'value', 'detail')
    with writer(folder / 'readings.csv', fields) as readings, writer(folder / 'quality_flags.csv', flag_fields) as flags:
        # MongoStore returns device/time order. Process one station at a time.
        for device, group in groupby(store.readings(), key=lambda d: d['device']):
            # A replay must not use later readings to compute quality thresholds.
            docs = []
            for doc in group:
                if target and doc['timestamp'].date() > target:
                    later_records += 1
                else:
                    docs.append(doc)
            if not docs:
                continue
            daily, rates, count = station_summary(device, docs, metrics, readings, flags, held_dates)
            sampling.append(rates)
            summary.update({(device, day): row for day, row in daily.items()})
            n_flags += count
    daily_fields = ['device', 'date_utc', 'records', 'hours_covered', 'flagged_readings',
                    'suspected_gaps', 'dense_intervals']
    daily_fields.extend(f'{m}_{s}' for m in metrics for s in ('count', 'min', 'mean', 'max'))
    with writer(folder / 'daily_summary.csv', daily_fields) as table:
        table.writerows(summary.values())
    with writer(folder / 'sampling_summary.csv', quality.SAMPLING_FIELDS) as table:
        table.writerows(sampling)
    decisions = temperature.review(summary, supplied, target, held_dates)
    if target is None:
        # Do not let old data conceal incomplete station coverage in the new archive.
        affected = temperature.archive_coverage_holds(decisions, supplied) - held_dates
        for day in affected:
            store.set_status(day, 'hold')
        if affected:
            decisions = temperature.review(summary, supplied, target, held_dates | affected)
    with writer(folder / 'temperature_review.csv', temperature.COLUMNS) as table:
        table.writerows(decisions)
    holds, held = delivery_holds(decisions, supplied, target)
    return dict(reported_records=sum(r['records'] for r in summary.values()),
                later_records_excluded=later_records, device_days=len(summary),
                devices=len(sampling), quality_flags=n_flags,
                holds=holds, delivery_held=held,
                missing_delivery_periods=missing_delivery_periods(summary, target),
                review_candidates=sum(row['decision'] == 'review readings' for row in decisions))
