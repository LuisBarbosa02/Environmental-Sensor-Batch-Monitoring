"""Check the required CSV fields and the prepared reading without changing either."""
import math

from .config import END, START


def validate_fields(row):
    for field in ('device', 'ts', 'temp'):
        if not (row.get(field) or '').strip():
            raise ValueError(f'missing {field}')


def validate_reading(doc, expected_date=None, stations=None):
    device = doc['device']
    if len(device) > 128:
        raise ValueError('device identifier too long')
    if stations is not None and device not in stations:
        raise ValueError('unregistered station')

    day = doc['timestamp'].date()
    if not START <= day < END:
        raise ValueError('timestamp outside configured period')
    if expected_date is not None and day != expected_date:
        raise ValueError('wrong UTC date for this delivery')

    temp = doc['measurements']['temp']
    if not math.isfinite(temp) or temp < -273.15:
        raise ValueError('invalid or out-of-range temp')


def key(doc):
    """Identify a reading by station and time to the nearest microsecond."""
    return doc['device'], doc['timestamp_us']
