"""Select and validate sensor fields for the importer or an optional CSV export."""
import argparse
import csv
import tempfile
from datetime import date
from pathlib import Path

from .config import CSV_PATH, METRICS, REPORT_DIR, SOURCE_COLUMNS
from .validation import key, parse_row


def columns(headers, metrics=METRICS, mapping=SOURCE_COLUMNS):
    if not headers or len(set(headers)) != len(headers):
        raise ValueError('missing or duplicate CSV headers')
    selected = {}
    for name in ('device', 'ts', *metrics):
        source = mapping.get(name, name)
        if source not in headers and name in headers:
            source = name  # A prepared export already uses the standard names.
        if source not in headers:
            raise ValueError(f'missing column {source}')
        if source in selected.values():
            raise ValueError(f'duplicate mapping for {source}')
        selected[name] = source
    return selected


def records(path, expected_date=None, metrics=METRICS, mapping=SOURCE_COLUMNS, stations=None):
    """Yield the source line, selected fields, typed reading and any rejection reason."""
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream, strict=True)
        names = columns(reader.fieldnames, metrics, mapping)
        for raw in reader:
            row = {field: raw.get(source) for field, source in names.items()}
            try:
                if None in raw:
                    raise ValueError('unexpected extra CSV cell')
                doc = parse_row(row, metrics, expected_date)
                if stations is not None and doc['device'] not in stations:
                    raise ValueError('unregistered station')
            except ValueError as exc:
                yield reader.line_num, row, None, str(exc)
            else:
                yield reader.line_num, row, doc, None


def prepare(source, output, day=None, metrics=METRICS, mapping=SOURCE_COLUMNS):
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
            writer = csv.DictWriter(stream, fieldnames=('device', 'ts', *metrics))
            writer.writeheader()
            for line, row, doc, error in records(source, metrics=metrics, mapping=mapping):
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
                writer.writerow(row)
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
