"""Flag unusual measurements and sampling intervals without deleting valid observations."""
from itertools import pairwise
from .distribution import percentiles

DAY_US = 86_400_000_000
SAMPLING_FIELDS = ('device', 'records', 'observed_median_interval_s',
                   'suspected_gap_threshold_s', 'dense_threshold_s')


def thresholds(device, days, metrics, fetch):
    """Use eligible days only. Count inter-day intervals only across adjacent days."""
    intervals = [(d['_id'], d['ranges']['interval']) for d in days]
    boundaries = []
    for a, b in pairwise(days):
        if b['first_us'] // DAY_US - a['last_us'] // DAY_US == 1:
            gap = (b['first_us'] - a['last_us']) / 1e6
            boundaries.append((gap, gap, 1, None))
    intervals.append((None, boundaries))
    typical, = percentiles(intervals, (2,), fetch)
    rates = dict(device=device, records=sum(d['row']['records'] for d in days),
                 observed_median_interval_s=typical,
                 suspected_gap_threshold_s=typical * 5 if typical else None,
                 dense_threshold_s=typical / 5 if typical else None)
    limits = {}
    for field in metrics:
        if sum(d['row'][field + '_count'] for d in days) >= 4:
            parts = [(d['_id'], d['ranges'][field]) for d in days]
            q1, q3 = percentiles(parts, (1, 3), fetch)
            width = q3 - q1
            limits[field] = (q1 - 1.5 * width, q3 + 1.5 * width)
    return rates, limits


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


def checks(docs, metrics, rates, limits, previous, following):
    """Check a single eligible day, including its boundaries with eligible neighbours."""
    previous_us = previous['last_us'] if previous else None
    before = previous['last_temp'] if previous else None
    for i, doc in enumerate(docs):
        if i + 1 < len(docs):
            after = docs[i + 1]['measurements'].get('temp')
        else:
            after = following['first_temp'] if following else None
        yield doc, list(flags_for(doc, metrics, limits, previous_us, rates, (before, after)))
        previous_us = doc['timestamp_us']
        before = doc['measurements'].get('temp')
