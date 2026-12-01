"""
Validate the data before MongoDB.
"""
import math
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN

METRICS = ('temp', 'humidity', 'co', 'lpg', 'smoke')
FIELDS = {'ts', 'device', 'light', 'motion', *METRICS}
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def parse_row(row, start_year=2000, end_year=2100):
    """
    Return document; reject missing, malformed or physically invalid data.
    """
    if None in row or any(row.get(k) is None or not row[k].strip() for k in FIELDS):
        raise ValueError('missing field or unexpected column')
    device = row['device'].strip().lower()
    if len(device) > 128:
        raise ValueError('device identifier too long')
    try:
        seconds = Decimal(row['ts'])
        if not seconds.is_finite():
            raise ValueError('non-finite timestamp')
        microseconds = int((seconds * 1_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))
        timestamp = EPOCH + timedelta(microseconds=microseconds)
    except (InvalidOperation, ValueError, OverflowError, OSError) as exc:
        raise ValueError('invalid Unix timestamp') from exc
    if not start_year <= timestamp.year < end_year:
        raise ValueError('timestamp outside configured plausible years')
    start = os.getenv("SOURCE_START_DATE", "2020-07-12")
    end = os.getenv("SOURCE_END_DATE", "2020-07-21")
    if not start <= timestamp.date().isoformat() < end:
        raise ValueError("timestamp outside configured historical period")
    values = {}
    for field in METRICS:
        try:
            value = float(row[field])
        except (ValueError, OverflowError) as exc:
            raise ValueError(f'invalid {field}') from exc
        if not math.isfinite(value):
            raise ValueError(f'non-finite {field}')
        if field == 'humidity' and not 0 <= value <= 100:
            raise ValueError('humidity outside 0–100 percent')
        if field == 'temp' and value < -273.15:
            raise ValueError('temperature below absolute zero')
        if field in ('co', 'lpg', 'smoke') and value < 0:
            raise ValueError(f'negative {field}')
        values[field] = value
    for field in ('light', 'motion'):
        value = row[field].strip().lower()
        if value not in ('true', 'false'):
            raise ValueError(f'invalid boolean {field}')
        values[field] = value == 'true'
    return {'device': device, 'timestamp_us': microseconds, 'timestamp': timestamp,
            'measurements': values}


def key(doc):
    return doc['device'], doc['timestamp_us']