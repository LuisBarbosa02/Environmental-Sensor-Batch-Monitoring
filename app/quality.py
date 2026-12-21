"""Flag unusual measurements and sampling intervals without deleting valid observations."""
from statistics import median, quantiles

from .config import BOOLEAN_FIELDS


SAMPLING_FIELDS = ('device', 'records', 'observed_median_interval_s',
                   'suspected_gap_threshold_s', 'dense_threshold_s')


def sampling(device, readings):
    intervals = [(b['timestamp_us'] - a['timestamp_us']) / 1e6
                 for a, b in zip(readings, readings[1:])]
    typical = median(intervals) if intervals else None
    return dict(device=device, records=len(readings), observed_median_interval_s=typical,
                suspected_gap_threshold_s=typical * 5 if typical else None,
                dense_threshold_s=typical / 5 if typical else None)


def limits_for(readings, metrics):
    limits = {}
    for field in metrics:
        if field in BOOLEAN_FIELDS:
            continue
        values = [d['measurements'][field] for d in readings if field in d['measurements']]
        if len(values) >= 4:
            q1, _, q3 = quantiles(values, n=4, method='inclusive')
            width = q3 - q1
            if width > 0:
                limits[field] = (q1 - 1.5 * width, q3 + 1.5 * width)
    return limits


def flags_for(doc, metrics, limits, previous_us, rates):
    for field in metrics:
        value = doc['measurements'].get(field)
        if value is None:
            yield 'missing_metric', field, '', 'Check the source file'
        elif field in limits and not limits[field][0] <= value <= limits[field][1]:
            yield 'statistical_outlier', field, value, 'Outside device-wide 1.5 IQR limits'
        elif field == 'temp' and value == 0:
            yield 'review_zero_temperature', field, value, 'Compare with nearby readings'
    if previous_us is not None and rates['observed_median_interval_s']:
        delta = (doc['timestamp_us'] - previous_us) / 1e6
        if delta > rates['suspected_gap_threshold_s']:
            yield 'suspected_gap', 'interval_s', delta, 'Longer than five median intervals'
        elif delta < rates['dense_threshold_s']:
            yield 'dense_interval', 'interval_s', delta, 'Shorter than one fifth of the median'
