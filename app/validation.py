"""Check the selected fields and convert them to typed MongoDB values."""
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN

from .config import BOOLEAN_FIELDS, BOUNDS, END, METRICS, START

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def parse_time(value):
    try:
        seconds = Decimal(value)
        if not seconds.is_finite() or abs(seconds) > 253402300799:
            raise ValueError('invalid timestamp')
        us = int((seconds * 1_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))
        stamp = EPOCH + timedelta(microseconds=us)
    except (InvalidOperation, ValueError, OverflowError) as exc:
        raise ValueError('invalid Unix timestamp') from exc
    if not START <= stamp.date() < END:
        raise ValueError('timestamp outside configured period')
    return us, stamp


def parse_measurement(field, raw):
    if field in BOOLEAN_FIELDS:
        if raw.lower() not in ('true', 'false'):
            raise ValueError(f'invalid boolean {field}')
        return raw.lower() == 'true'
    try:
        value = float(raw)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f'invalid {field}') from exc
    low, high = BOUNDS[field]
    if not math.isfinite(value) or (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f'invalid or out-of-range {field}')
    return value


def parse_row(row, metrics=METRICS, expected_date=None):
    if None in row or any(not (row.get(k) or '').strip() for k in ('device', 'ts', *metrics)):
        raise ValueError('missing selected field or extra CSV cell')
    device = row['device'].strip().lower()
    if len(device) > 128:
        raise ValueError('device identifier too long')
    us, stamp = parse_time(row['ts'])
    if expected_date is not None and stamp.date() != expected_date:
        raise ValueError('wrong UTC date for this delivery')
    values = {field: parse_measurement(field, row[field].strip()) for field in metrics}
    return {'device': device, 'timestamp_us': us, 'timestamp': stamp, 'measurements': values}


def key(doc):
    return doc['device'], doc['timestamp_us']
