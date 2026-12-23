"""
Workflow tests using a memory store; no database server required.
"""
import csv
import json
import tempfile
import unittest
from pathlib import Path
from datetime import timezone
from unittest.mock import patch
from app.preprocess import parse_row
from app.validation import key, validate_reading
from app.importer import run_import
from app.main import main
from app.config import DATABASE, MONGO_URI, REPORT_DIR, STATIONS
from tests.support import MemoryStore, row


class ValidationTests(unittest.TestCase):
    def test_timestamp_and_types(self):
        d = parse_row(row())
        self.assertEqual(d['timestamp_us'], 1594512000123456)
        self.assertEqual(d['timestamp'].tzinfo, timezone.utc)
        self.assertEqual(d["measurements"], {"temp": 22.0})
        self.assertEqual(parse_row(row(temp='0'))['measurements']['temp'], 0.0)

    def test_sensor_limits_are_inclusive(self):
        for temp in (-40, 0, 80):
            self.assertEqual(parse_row(row(temp=str(temp)))['measurements']['temp'], temp)
        for temp in (-273.15, -40.01, 80.01, 999):
            with self.subTest(temp=temp), self.assertRaisesRegex(ValueError, 'sensor range'):
                parse_row(row(temp=str(temp)))

    def test_invalid_records(self):
        for changed in [dict(ts='bad'), dict(ts='NaN'), dict(ts='Infinity'), dict(ts='1e900'),
                        dict(ts=None), dict(temp=''), dict(temp='-273.16'), dict(temp='inf'),
                        dict(temp='NaN'), dict(temp='bad'), dict(device='  '), dict(device='a' * 129)]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                parse_row(row() | changed)

    def test_normalization_preserves_input_and_validation_preserves_reading(self):
        raw = row(device='  AbC  ', temp='21.50')
        before = raw.copy()
        doc = parse_row(raw, stations=('abc',))
        self.assertEqual(raw, before)
        self.assertEqual(doc['device'], 'abc')
        self.assertEqual(doc['measurements'], {'temp': 21.5})
        snapshot = dict(doc, measurements=doc['measurements'].copy())
        validate_reading(doc, stations=('abc',))
        self.assertEqual(doc, snapshot)

    def test_different_devices_and_microseconds(self):
        self.assertNotEqual(key(parse_row(row())), key(parse_row(row(device='station-2'))))
        self.assertNotEqual(key(parse_row(row())), key(parse_row(row('1594512000.123457'))))


class DatabaseSelectionTests(unittest.TestCase):
    def test_daily_import_must_name_its_file(self):
        with patch('sys.argv', ['app.main', '--expected-date', '2020-07-19']), \
                patch('sys.stderr'), patch('app.main.MongoStore') as store:
            with self.assertRaises(SystemExit) as exit_code:
                main()
            self.assertEqual(exit_code.exception.code, 2)
            store.assert_not_called()

    def test_default_and_separate_experiment(self):
        for args, name, folder in [([], DATABASE, REPORT_DIR),
                                   (['--database', 'experiment'], 'experiment', REPORT_DIR / 'experiment')]:
            with patch('sys.argv', ['app.main', *args]), patch('app.main.MongoStore') as store, \
                    patch('app.main.run_import') as run, patch('builtins.print'):
                run.return_value = ({'status': 'completed', 'inserted': 0, 'duplicates': 0, 'rejected': 0,
                                     'reports_ready': True, 'holds': [], 'review_candidates': 0,
                                     'historical_review_candidates': 0}, folder)
                self.assertEqual(main(), 0)
                store.assert_called_once_with(MONGO_URI, name)
                self.assertEqual(run.call_args.args[2], folder)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'source.csv'
        self.store = MemoryStore()

    def write(self, rows):
        with self.source.open('w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(row()))
            writer.writeheader()
            writer.writerows(rows)

    def run_batch(self, **kwargs):
        return run_import(self.store, self.source, self.root / 'reports', batch_size=2, **kwargs)

    def test_duplicate_conflict_invalid_and_retry(self):
        self.write([row(), row(), row(temp='29'), row('1594512005', temp='-300'), row('1594512010')])
        a, folder = self.run_batch()
        self.assertEqual((a['status'], a['source_rows'], a['inserted'], a['duplicates'], a['rejected'], a['conflicts']),
                         ('completed', 5, 2, 1, 2, 1))
        self.assertTrue(a['reconciled'])
        self.assertEqual(self.store.docs[key(parse_row(row()))]['measurements']['temp'], 22)
        self.assertTrue((folder / 'daily_summary.csv').exists())
        b, _ = self.run_batch()
        self.assertEqual((b['inserted'], b['duplicates'], b['rejected'], self.store.count()), (0, 3, 2, 2))

    def test_interruption_and_recovery(self):
        self.write([row(str(1594512000 + 5 * i)) for i in range(5)])
        a, _ = self.run_batch(fail_after_batches=1)
        self.assertEqual((a['status'], a['failed_batch'], a['pending_rows'], self.store.count()), ('failed', 2, 2, 2))
        self.assertFalse(a['reports_ready'])
        b, _ = self.run_batch()
        self.assertEqual((b['status'], b['inserted'], b['duplicates'], self.store.count()), ('completed', 3, 2, 5))

    def test_partial_write_recovery(self):
        self.write([row(str(1594512000 + 5 * i)) for i in range(5)])
        original = self.store.insert
        def partial(docs):
            original(docs[:1])
            raise ConnectionError('simulated connection loss after one write')
        self.store.insert = partial
        a, _ = self.run_batch()
        self.assertEqual(a['status'], 'failed')
        self.assertEqual(self.store.count(), 1)
        self.store.insert = original
        b, _ = self.run_batch()
        self.assertEqual((b['inserted'], b['duplicates'], self.store.count()), (4, 1, 5))

    def test_held_readings_are_preserved_without_setting_thresholds(self):
        self.write([row(str(1594512000 + i), temp=str(20 + n)) for n, i in enumerate([0, 5, 10, 15, 100])])
        a, folder = self.run_batch()
        with (folder / 'daily_summary.csv').open() as f:
            summary = list(csv.DictReader(f))
        self.assertEqual(a['reported_records'], 5)
        self.assertEqual(float(summary[0]['temp_mean']), 22)
        self.assertFalse(a['reports_ready'])
        self.assertEqual(int(summary[0]['suspected_gaps']), 0)
        with (folder / 'sampling_summary.csv').open() as f:
            station = next(csv.DictReader(f))
            self.assertEqual((station['records'], station['observed_median_interval_s']), ('0', ''))

    def test_report_accuracy_and_gaps(self):
        # One missing stretch, but every station still covers all 24 hours.
        self.write([row(str(1594512000 + 600 * i), device=device)
                    for device in STATIONS for i in range(144)
                    if device != STATIONS[0] or i not in range(1, 6)])
        audit, folder = run_import(self.store, self.source, self.root / 'reports')
        self.assertTrue(audit['reports_ready'])
        self.assertEqual(audit['reported_records'], 144 * len(STATIONS) - 5)
        with (folder / 'daily_summary.csv').open() as f:
            summary = list(csv.DictReader(f))
        self.assertEqual(float(summary[0]['temp_mean']), 22)
        self.assertEqual(int(summary[0]['suspected_gaps']), 1)
        with (folder / 'quality_flags.csv').open() as f:
            gap, = csv.DictReader(f)
        self.assertEqual((gap['type'], float(gap['value'])), ('suspected_gap', 3600))

    def test_report_failure_and_recovery(self):
        self.write([row()])
        with patch('app.importer.generate_reports', side_effect=OSError('report write failed')):
            audit, folder = self.run_batch()
        self.assertFalse(audit['reports_ready'])
        self.assertEqual(audit['status'], 'failed')
        self.assertEqual(audit['database_status_at_end'], 'reachable')
        self.assertEqual(json.loads((folder / 'import_audit.json').read_text())['error_type'], 'OSError')
        retry, _ = self.run_batch()
        self.assertEqual((retry['status'], retry['duplicates']), ('completed', 1))

    def test_batch_size_limit(self):
        self.write([row()])
        for size in (0, 1001):
            audit, _ = run_import(self.store, self.source, self.root / 'reports', batch_size=size)
            self.assertEqual(audit['status'], 'failed')
            self.assertEqual(self.store.count(), 0)

    def test_database_unavailable(self):
        self.write([row()])
        def unavailable():
            raise ConnectionError('database unavailable')
        self.store.ping = unavailable
        a, _ = self.run_batch()
        self.assertEqual(a['status'], 'failed')
        self.assertFalse(a['database_connected'])
        latest = json.loads((self.root / 'reports' / 'latest_run.json').read_text())
        self.assertFalse(latest['reports_ready'])


if __name__ == '__main__':
    unittest.main()
