"""Maintain reusable station-day facts. Eligibility and alerts are recalculated each run."""
from datetime import date, timedelta
from itertools import groupby, pairwise
from statistics import fmean

from .distribution import partition


def station_day(doc):
    return doc['device'], doc['timestamp'].date()


def summarize(store, docs, metrics, cache):
    """Hold at most one station-day of values and write details only when requested."""
    for (device, day), group in groupby(docs, key=station_day):
        values = {m: [] for m in metrics}
        hours, times = set(), []
        for doc in group:
            hours.add(doc['timestamp'].hour)
            if not times:
                first_temp = doc['measurements'].get('temp')
            times.append(doc['timestamp_us'])
            measurements = doc['measurements']
            if cache is not None:
                cache.writerow([device, times[-1], *(measurements.get(m) for m in metrics)])
            for field in metrics:
                if field in measurements:
                    values[field].append(measurements[field])
        row = dict(device=device, date_utc=day.isoformat(), records=len(times), hours_covered=len(hours))
        blocks = {}
        ranges = {'interval': partition(((b - a) / 1e6 for a, b in pairwise(times)), blocks)}
        for field, series in values.items():
            row[field + '_count'] = len(series)
            for name, operation in [('min', min), ('mean', fmean), ('max', max)]:
                row[field + '_' + name] = operation(series) if series else None
            ranges[field] = partition(series, blocks)
        info = dict(_id=f'{day}|{device}', row=row, ranges=ranges,
                    first_us=times[0], last_us=times[-1],
                    first_temp=first_temp, last_temp=measurements.get('temp'))
        store.save_summary(info, blocks)
        yield (device, day), info


def collect(store, metrics, cache, target, expected_count, full_history=False):
    """Rebuild older summaries once after an upgrade or an interrupted change."""
    if target is None or full_history:
        return dict(summarize(store, store.readings(end=target), metrics, cache))
    today = store.readings(start=target, end=target)
    history = dict(summarize(store, today, metrics, cache))
    for info in store.earlier_summaries(target):
        row = info['row']
        history[row['device'], date.fromisoformat(row['date_utc'])] = info
    if target > date.min and sum(info['row']['records'] for info in history.values()) != expected_count:
        previous = target - timedelta(days=1)
        history = {key: info for key, info in history.items() if key[1] == target}
        history.update(summarize(store, store.readings(end=previous), metrics, None))
    return dict(sorted(history.items()))
