"""Check delivered station coverage independently of any data already stored."""
from collections import defaultdict
from datetime import date, timedelta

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
            result[key] = {'records': len(timestamps), 'hours_covered': len(hours),
                           'missing_hours_utc': sorted(set(range(24)) - hours)}
        self.timestamps.clear()
        return result


def missing_delivery_periods(summary, expected_date):
    """Find internal gaps in an archive or in stored history through a daily delivery."""
    observed = {day for _, day in summary}
    if expected_date is not None:
        observed.add(expected_date)
    days = sorted(observed)
    gaps = []
    for previous, current in zip(days, days[1:]):
        if (current - previous).days > 1:
            gaps.append({'start': (previous + timedelta(days=1)).isoformat(),
                         'end': (current - timedelta(days=1)).isoformat(),
                         'days': (current - previous).days - 1})
    return gaps


def unusual_count(count, typical):
    return abs(count - typical) > typical * COUNT_TOLERANCE


def problems(row, typical=None):
    if not row:
        return ['missing station']
    reasons = []
    if row['hours_covered'] != 24:
        reasons.append('missing hours')
    if typical is not None and unusual_count(row['records'], typical):
        reasons.append('unusual count')
    return reasons


def delivery_holds(decisions, supplied, target):
    """Distinguish the current delivery from older days in the stored history."""
    holds = []
    input_dates = {day for _, day in supplied}
    for row in decisions:
        if not row['decision'].startswith('hold'):
            continue
        hold = {k: row[k] for k in ('device', 'date_utc', 'decision', 'reference_count')}
        day = date.fromisoformat(row['date_utc'])
        if day == target or day in input_dates:
            incoming = supplied.get((row['device'], day), {})
            hold['received_records'] = incoming.get('records', 0)
            hold['missing_hours_utc'] = incoming.get('missing_hours_utc', list(range(24)))
        holds.append(hold)
    # Only a fully eligible day in this delivery can make reports available.
    delivered = {target} if target is not None else input_dates
    held_dates = {date.fromisoformat(row['date_utc']) for row in holds}
    return holds, not (delivered - held_dates)
