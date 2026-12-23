"""Compare station days with the pilot reference and identify runs for human review."""
from datetime import date
from statistics import fmean, median

from .config import REFERENCE, REVIEW_DAYS, STATIONS
from .coverage import problems

# Ignore arithmetic noise in daily averages. This is independent of sensor accuracy.
ROUNDING_TOLERANCE_C = 1e-12
EXTRA_PLACES = 12
DISPLAY_PLACES = 4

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


def assess_station(device, rows, dates, supplied, delivery_dates, held_dates):
    typical, baseline = reference({day: row for day, row in rows.items() if day not in held_dates})
    previous = None
    streak = 0
    for day in dates:
        if previous is not None and (day - previous).days != 1:
            streak = 0
        previous = day
        row = rows.get(day)
        temp = row['temp_mean'] if row and row['temp_count'] else None
        errors = problems(row, typical)
        if day in held_dates:
            errors.append('unresolved delivery')
            temp = None
        if row and row['temp_count'] != row['records']:
            errors.append('missing temperature')
        if day in delivery_dates:
            incoming = supplied.get((device, day))
            for reason in problems(incoming, typical):
                if reason not in errors:
                    errors.append('delivery ' + reason)
            if row and incoming and incoming['records'] < row['records'] and not errors:
                errors.append('delivery omits stored readings')
        delta = None
        places = DISPLAY_PLACES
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
            if abs(delta) <= ROUNDING_TOLERANCE_C:
                delta = 0.0
                temp = baseline  # Keep tied values identical in the review, even at rounding boundaries.
            elif round(delta, places) == 0 or round(temp, places) == round(baseline, places):
                places = EXTRA_PLACES
            streak = streak + 1 if delta > 0 else 0
            decision = 'review readings' if streak >= REVIEW_DAYS else 'monitor'
        if delta is None:
            streak = 0
        yield dict(device=device, date_utc=day.isoformat(),
                   records=row['records'] if row else 0, hours_covered=row['hours_covered'] if row else 0,
                   reference_count=typical if day >= REFERENCE[-1] else None,
                   mean_c=round(temp, places) if temp is not None else None,
                   reference_c=round(baseline, places) if baseline is not None and day >= REFERENCE[-1] else None,
                   difference_c=round(delta, places) if delta is not None else None,
                   consecutive_days=streak, decision=decision)


def withhold_day(decisions, target):
    """Suppress comparisons for every station on a held day, retaining specific errors."""
    iso_day = target.isoformat()
    for row in decisions:
        if row['date_utc'] != iso_day:
            continue
        if not row['decision'].startswith('hold'):
            row['decision'] = 'hold - daily delivery'
        row.update(mean_c=None, difference_c=None, consecutive_days=0)


def archive_coverage_holds(decisions, supplied):
    """Persist missing coverage for supplied days, not later days waiting on a reference."""
    days = {day for _, day in supplied}
    return {date.fromisoformat(row['date_utc']) for row in decisions
            if row['decision'].startswith('hold - ') and row['decision'] != 'hold - incomplete reference'
            and date.fromisoformat(row['date_utc']) in days}


def review(summary, supplied, expected, held_dates):
    """Use the roster to detect an entirely absent station, including on a retry."""
    delivery_dates = {d for _, d in supplied}
    if expected:
        delivery_dates = {expected}
    # Only visit observed or explicitly tracked dates, even for archives years apart.
    dates = sorted({d for _, d in summary} | delivery_dates |
                   {day for day in held_dates if expected is None or day <= expected})
    reports = []
    for device in STATIONS:
        days = {d: summary[device, d] for d in dates if (device, d) in summary}
        reports.extend(assess_station(device, days, dates, supplied, delivery_dates, held_dates))
    return reports
