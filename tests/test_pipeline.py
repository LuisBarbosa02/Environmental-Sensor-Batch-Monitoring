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
from app.validation import parse_row, key
from app.importer import run_import
from tests.support import MemoryStore, row


class ValidationTests(unittest.TestCase):
    def test_timestamp_and_types(self):
        d = parse_row(row())
        self.assertEqual(d['timestamp_us'], 1594512000123456)
        self.assertEqual(d['timestamp'].tzinfo, timezone.utc)
        self.assertEqual(d["measurements"], {"temp": 22.0})
        self.assertIs(parse_row(row(), ("temp", "light"))["measurements"]["light"], False)

    def test_invalid_records(self):
        for changed in [dict(ts='bad'), dict(ts='NaN'), dict(ts='0'), dict(ts='1694512000'), dict(humidity='101'),
                        dict(temp='-300'), dict(co='-1'), dict(smoke='inf'),
                        dict(light='perhaps'), dict(device=''), dict(lpg='')]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                parse_row(row() | changed, ("temp", "humidity", "co", "smoke", "lpg", "light", "motion"))

    def test_different_devices_and_microseconds(self):
        self.assertNotEqual(key(parse_row(row())), key(parse_row(row(device='station-2'))))
        self.assertNotEqual(key(parse_row(row())), key(parse_row(row('1594512000.123457'))))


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
        self.write([row(), row(), row(temp='99'), row('1594512005', temp='-300'), row('1594512010')])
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

    def test_report_accuracy_and_gaps(self):
        self.write([row(str(1594512000 + i), temp=str(20 + n)) for n, i in enumerate([0, 5, 10, 15, 100])])
        a, folder = self.run_batch()
        with (folder / 'daily_summary.csv').open() as f:
            summary = list(csv.DictReader(f))
        self.assertEqual(a['reported_records'], 5)
        self.assertEqual(float(summary[0]['temp_mean']), 22)
        self.assertEqual(int(summary[0]['suspected_gaps']), 1)
        with (folder / 'quality_flags.csv').open() as f:
            self.assertTrue(any(x['type'] == 'suspected_gap' for x in csv.DictReader(f)))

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
