"""Compare station days with the pilot reference and identify runs for human review."""
from statistics import fmean, median

from .config import REFERENCE, REVIEW_DAYS, STATIONS
from .coverage import dates_between, problems

COLUMNS = ('device', 'date_utc', 'records', 'hours_covered', 'reference_count',
           'mean_c', 'reference_c', 'difference_c', 'consecutive_days', 'decision')


def reference(rows):
    """Weight each reference day equally, even if sampling frequencies differ."""
    days = [rows.get(day) for day in REFERENCE]
    if not all(days):
        return None, None
    count = median(row['records'] for row in days)
    if any(problems(row, count) or row['temp_count'] != row['records'] for row in days):
        return count, None
    return count, fmean(row['temp_mean'] for row in days)


def assess_station(device, rows, dates, supplied, delivery_dates):
    typical, baseline = reference(rows)
    streak = 0
    for day in dates:
        row = rows.get(day)
        temp = row['temp_mean'] if row and row['temp_count'] else None
        errors = problems(row, typical)
        if row and row['temp_count'] != row['records']:
            errors.append('missing temperature')
        if day in delivery_dates:
            for reason in problems(supplied.get((device, day)), typical):
                if reason not in errors:
                    errors.append('delivery ' + reason)
        delta = None
        if errors:
            decision = 'hold - ' + ', '.join(errors)
        elif day < REFERENCE[0]:
            decision = 'before reference'
        elif day in REFERENCE:
            decision = 'reference'
        elif baseline is None:
            decision = 'hold - incomplete reference'
        else:
            delta = temp - baseline
            streak = streak + 1 if delta > 0 else 0
            decision = 'review readings' if streak >= REVIEW_DAYS else 'monitor'
        if delta is None:
            streak = 0
        yield dict(device=device, date_utc=day.isoformat(),
                   records=row['records'] if row else 0, hours_covered=row['hours_covered'] if row else 0,
                   reference_count=typical if day >= REFERENCE[-1] else None,
                   mean_c=round(temp, 4) if temp is not None else None,
                   reference_c=round(baseline, 4) if baseline is not None and day >= REFERENCE[-1] else None,
                   difference_c=round(delta, 4) if delta is not None else None,
                   consecutive_days=streak, decision=decision)


def review(summary, supplied, expected):
    """Use the roster to detect an entirely absent station, including on a retry."""
    delivery_dates = {d for _, d in supplied}
    if expected:
        delivery_dates = {expected}
    elif delivery_dates:
        delivery_dates = set(dates_between(min(delivery_dates), max(delivery_dates)))
    available = {d for _, d in summary} | delivery_dates
    if not available:
        return []
    end = expected or max(available)
    start = min(min(available), REFERENCE[0], end)
    dates = list(dates_between(start, end))
    reports = []
    for device in STATIONS:
        days = {d: summary[device, d] for d in dates if (device, d) in summary}
        reports.extend(assess_station(device, days, dates, supplied, delivery_dates))
    return reports
