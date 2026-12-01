"""
Generate reports for analysts from stored readings.
"""
import csv
from collections import defaultdict
from datetime import timedelta
from statistics import median, quantiles
from .validation import METRICS, EPOCH


def write_csv(path, fields, rows):
    with path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def stamp(us):
    return (EPOCH + timedelta(microseconds=us)).isoformat(timespec='microseconds')


def generate_reports(store, folder):
    devices = defaultdict(list)
    for doc in store.readings():
        devices[doc['device']].append(doc)
    summary, flags, sampling = [], [], []
    reading_rows = []
    for device, readings in devices.items():
        readings.sort(key=lambda d: d['timestamp_us'])
        intervals = [(b['timestamp_us'] - a['timestamp_us']) / 1e6
                     for a, b in zip(readings, readings[1:])]
        typical = median(intervals) if intervals else None
        limits = {}
        for field in METRICS:
            values = [d['measurements'][field] for d in readings if field in d['measurements']]
            if len(values) >= 4:
                q1, _, q3 = quantiles(values, n=4, method='inclusive')
                width = q3 - q1
                if width > 0:
                    limits[field] = (q1 - 1.5 * width, q3 + 1.5 * width)
        sampling.append({'device': device, 'records': len(readings),
                         'observed_median_interval_s': typical,
                         'suspected_gap_threshold_s': typical * 5 if typical else '',
                         'dense_threshold_s': typical / 5 if typical else ''})
        daily = {}
        previous = None
        for doc in readings:
            us = doc['timestamp_us']
            iso = stamp(us)
            date = iso[:10]
            group = daily.setdefault(date, {'records': 0, 'flagged_readings': 0,
                                             'suspected_gaps': 0, 'dense_intervals': 0,
                                             'metrics': defaultdict(list)})
            group['records'] += 1
            flagged = False
            def flag(kind, metric='', value='', detail=''):
                flags.append({'device': device, 'timestamp_utc': iso, 'type': kind,
                              'metric': metric, 'value': value, 'detail': detail})
            for field in METRICS:
                if field not in doc['measurements']:
                    flag('missing_metric', field)
                    flagged = True
                    continue
                value = doc['measurements'][field]
                group['metrics'][field].append(value)
                if field in limits and not limits[field][0] <= value <= limits[field][1]:
                    flag('statistical_outlier', field, value, 'Outside device-wide 1.5 IQR fences')
                    flagged = True
                elif field == 'temp' and value == 0:
                    flag('review_zero_temperature', field, value, 'Not necessarily invalid')
                    flagged = True
            if previous is not None and typical:
                delta = (us - previous) / 1e6
                if delta > 5 * typical:
                    flag('suspected_gap', 'interval_s', round(delta, 6), f'Previous: {stamp(previous)}')
                    group['suspected_gaps'] += 1
                    flagged = True
                elif delta < typical / 5:
                    flag('dense_interval', 'interval_s', round(delta, 6), f'Previous: {stamp(previous)}')
                    group['dense_intervals'] += 1
                    flagged = True
            previous = us
            group['flagged_readings'] += int(flagged)
            reading_rows.append({'device': device, 'timestamp_utc': iso,
                                 **{k: doc['measurements'].get(k, '') for k in (*METRICS, 'light', 'motion')},
                                 'needs_review': flagged})
        for date, group in daily.items():
            row = {'device': device, 'date_utc': date, **{k: v for k, v in group.items() if k != 'metrics'}}
            for field in METRICS:
                values = group['metrics'][field]
                for name, value in [('count', len(values)), ('min', min(values) if values else ''),
                                    ('mean', sum(values) / len(values) if values else ''),
                                    ('max', max(values) if values else '')]:
                    row[f'{field}_{name}'] = value
            summary.append(row)
    fields = ['device', 'date_utc', 'records', 'flagged_readings', 'suspected_gaps', 'dense_intervals']
    fields += [f'{m}_{stat}' for m in METRICS for stat in ('count', 'min', 'mean', 'max')]
    write_csv(folder / 'readings.csv', ['device', 'timestamp_utc', *METRICS, 'light', 'motion', 'needs_review'], reading_rows)
    write_csv(folder / 'daily_summary.csv', fields, summary)
    write_csv(folder / 'quality_flags.csv', ['device', 'timestamp_utc', 'type', 'metric', 'value', 'detail'], flags)
    write_csv(folder / 'sampling_summary.csv', ['device', 'records', 'observed_median_interval_s',
              'suspected_gap_threshold_s', 'dense_threshold_s'], sampling)
    return {'reported_records': sum(r['records'] for r in summary),
            'device_days': len(summary), 'quality_flags': len(flags), 'devices': len(devices)}