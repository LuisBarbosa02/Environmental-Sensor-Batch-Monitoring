"""Prepare sensor readings for the importer or a separate CSV export."""
import argparse
import csv
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from pathlib import Path

from .config import CSV_PATH, REPORT_DIR
from .validation import key, validate_fields, validate_reading

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
METRICS = ('temp',)
COLUMN_NAMES = {}  # Standard field name to source CSV header.


def parse_time(value):
    try:
        seconds = Decimal(value)
        if not seconds.is_finite() or seconds.copy_abs() >= 253402300800:
            raise ValueError('invalid timestamp')
        us = int((seconds * 1_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))
        stamp = EPOCH + timedelta(microseconds=us)
    except (InvalidOperation, ValueError, OverflowError) as exc:
        raise ValueError('invalid Unix timestamp') from exc
    return us, stamp


def normalize_device(row):
    row['device'] = row['device'].strip().lower()


def convert_timestamp(row):
    row['timestamp_us'], row['timestamp'] = parse_time(row['ts'])


def convert_temperature(row):
    try:
        row['temp'] = float(row['temp'])
    except (ValueError, OverflowError) as exc:
        raise ValueError('invalid temp') from exc


PROCESSING_STEPS = [normalize_device, convert_timestamp, convert_temperature]


def parse_row(row, expected_date=None, stations=None):
    """Prepare a copy so the original values remain available for the rejection log."""
    validate_fields(row)
    prepared = row.copy()
    for step in PROCESSING_STEPS:
        step(prepared)
    doc = {'device': prepared['device'], 'timestamp_us': prepared['timestamp_us'],
           'timestamp': prepared['timestamp'], 'measurements': {'temp': prepared['temp']}}
    validate_reading(doc, expected_date, stations)
    return doc


def columns(headers, mapping=COLUMN_NAMES):
    if not headers or len(set(headers)) != len(headers):
        raise ValueError('missing or duplicate CSV headers')
    selected = {}
    for name in ('device', 'ts', *METRICS):
        source = mapping.get(name, name)
        if source not in headers and name in headers:
            source = name  # A prepared export already uses the standard names.
        if source not in headers:
            raise ValueError(f'missing column {source}')
        if source in selected.values():
            raise ValueError(f'duplicate mapping for {source}')
        selected[name] = source
    return selected


def records(path, expected_date=None, mapping=COLUMN_NAMES, stations=None):
    """Yield the source line, selected fields, typed reading and any rejection reason."""
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream, strict=True)
        names = columns(reader.fieldnames, mapping)
        for raw in reader:
            row = {field: raw.get(source) for field, source in names.items()}
            try:
                if None in raw:
                    raise ValueError('unexpected extra CSV cell')
                doc = parse_row(row, expected_date, stations)
            except ValueError as exc:
                yield reader.line_num, row, None, str(exc)
            else:
                yield reader.line_num, row, doc, None


def prepare(source, output, day=None, mapping=COLUMN_NAMES):
    """Export unique readings. Keep the original and any previous export safe on failure."""
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve():
        raise ValueError('choose a separate output path')
    output.parent.mkdir(parents=True, exist_ok=True)
    seen = {}
    duplicates = 0
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        result = Path(tmp) / 'selected.csv'
        with result.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=('device', 'ts', *METRICS))
            writer.writeheader()
            for line, row, doc, error in records(source, mapping=mapping):
                if error:
                    raise ValueError(f'line {line}: {error}')
                if day is not None and doc['timestamp'].date() != day:
                    continue
                identity = key(doc)
                values = tuple(doc['measurements'].values())
                if identity in seen:
                    if seen[identity] != values:
                        raise ValueError(f'line {line}: conflicting reading')
                    duplicates += 1
                    continue
                seen[identity] = values
                # Keep Unix seconds in CSV so the importer can read the export directly.
                writer.writerow({'device': doc['device'], 'ts': Decimal(doc['timestamp_us']) / 1_000_000,
                                 **doc['measurements']})
        if not seen:
            raise ValueError('no readings selected')
        result.replace(output)
    return len(seen), duplicates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv', type=Path, default=CSV_PATH)
    parser.add_argument('--output', type=Path, default=REPORT_DIR / 'prepared.csv')
    parser.add_argument('--day', type=date.fromisoformat, help='Export one UTC date, YYYY-MM-DD')
    args = parser.parse_args()
    count, duplicates = prepare(args.csv, args.output, args.day)
    print(f'{count} readings written to {args.output}. {duplicates} duplicates removed.')


if __name__ == '__main__':
    main()
