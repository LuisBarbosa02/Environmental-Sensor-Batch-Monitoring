"""Check delivered station coverage independently of any data already stored."""
from collections import defaultdict
from datetime import timedelta

from .config import COUNT_TOLERANCE


class Delivery:
    def __init__(self, expected_date=None):
        self.expected_date = expected_date
        self.timestamps = defaultdict(set)

    def add(self, doc):
        day = doc['timestamp'].date()
        self.timestamps[doc['device'], day].add(doc['timestamp_us'])

    def summarize(self):
        result = {}
        for key, timestamps in self.timestamps.items():
            hours = {us // 3_600_000_000 % 24 for us in timestamps}
            result[key] = {'records': len(timestamps), 'hours_covered': len(hours)}
        self.timestamps.clear()
        return result


def dates_between(start, end):
    for offset in range((end - start).days + 1):
        yield start + timedelta(days=offset)


def problems(row, typical=None):
    if not row:
        return ['missing station']
    reasons = []
    if row['hours_covered'] != 24:
        reasons.append('missing hours')
    if typical is not None and abs(row['records'] - typical) > typical * COUNT_TOLERANCE:
        reasons.append('unusual count')
    return reasons
