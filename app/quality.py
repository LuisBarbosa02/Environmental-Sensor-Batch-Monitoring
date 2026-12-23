"""Flag unusual measurements and sampling intervals without deleting valid observations."""
from itertools import pairwise
from statistics import median, quantiles

DAY_US = 86_400_000_000
SAMPLING_FIELDS = ('device', 'records', 'observed_median_interval_s',
                   'suspected_gap_threshold_s', 'dense_threshold_s')


def sampling(device, readings):
    # Never count an interval spanning an excluded or missing calendar day.
    intervals = [(b['timestamp_us'] - a['timestamp_us']) / 1e6
                 for a, b in pairwise(readings)
                 if b['timestamp_us'] // DAY_US - a['timestamp_us'] // DAY_US <= 1]
    typical = median(intervals) if intervals else None
    return dict(device=device, records=len(readings), observed_median_interval_s=typical,
                suspected_gap_threshold_s=typical * 5 if typical else None,
                dense_threshold_s=typical / 5 if typical else None)


def limits_for(readings, metrics):
    limits = {}
    for field in metrics:
        values = [d['measurements'][field] for d in readings if field in d['measurements']]
        if len(values) >= 4:
            q1, _, q3 = quantiles(values, n=4, method='inclusive')
            width = q3 - q1
            limits[field] = (q1 - 1.5 * width, q3 + 1.5 * width)
    return limits


def flags_for(doc, metrics, limits, previous_us, rates, neighbors=(None, None)):
    for field in metrics:
        value = doc['measurements'].get(field)
        if value is None:
            yield 'missing_metric', field, '', 'Check the source file'
            continue
        if field in limits:
            low, high = limits[field]
            if low < high and not low <= value <= high:
                yield 'statistical_outlier', field, value, 'Outside device-wide 1.5 IQR limits'
                continue
            # With zero IQR, flag a one-reading departure followed by a return.
            if field == 'temp' and low == high and value not in (0, low) and neighbors == (low, low):
                yield 'isolated_temperature_change', field, value, 'Both adjacent readings match the common temperature'
                continue
        if field == 'temp' and value == 0:
            yield 'review_zero_temperature', field, value, 'Compare with nearby readings'
    if previous_us is not None and rates['observed_median_interval_s']:
        delta = (doc['timestamp_us'] - previous_us) / 1e6
        if delta > rates['suspected_gap_threshold_s']:
            yield 'suspected_gap', 'interval_s', delta, 'Longer than five median intervals'
        elif delta < rates['dense_threshold_s']:
            yield 'dense_interval', 'interval_s', delta, 'Shorter than one fifth of the median'


def thresholds(device, docs, metrics, excluded):
    """Use only days that passed the final coverage checks."""
    eligible = [doc for doc in docs if doc['timestamp'].date() not in excluded]
    return sampling(device, eligible), limits_for(eligible, metrics)


def checks(docs, metrics, excluded, rates, limits):
    """Keep held rows in the export without using them as neighboring readings."""
    previous = None
    for i, doc in enumerate(docs):
        day = doc['timestamp'].date()
        if day in excluded:
            previous = None
            yield doc, []
            continue
        if previous and (day - previous['timestamp'].date()).days > 1:
            previous = None
        previous_us = previous['timestamp_us'] if previous else None
        neighbors = (None, None)
        if previous and i + 1 < len(docs):
            following = docs[i + 1]
            next_day = following['timestamp'].date()
            if next_day not in excluded and (next_day - day).days <= 1:
                neighbors = (previous['measurements'].get('temp'), following['measurements'].get('temp'))
        yield doc, list(flags_for(doc, metrics, limits, previous_us, rates, neighbors))
        previous = doc
