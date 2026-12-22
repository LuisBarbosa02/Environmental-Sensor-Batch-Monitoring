"""Prove the export and importer use the same configurable selection."""
import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path

from app.config import STATIONS, selected_metrics
from app.importer import run_import
from app.preprocess import prepare, records
from tests.support import MemoryStore


class PreprocessingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'source.csv'
        self.result = self.root / 'prepared.csv'

    def test_select_deduplicate_and_preserve_source(self):
        original = ('ts,device,temp,humidity\n1594512000,A,20,82\n'
                    '1594512000,A,20,invalid\n1594598400,A,22,84\n')
        self.source.write_text(original)
        self.assertEqual(prepare(self.source, self.result, date(2020, 7, 12)), (1, 1))
        self.assertEqual(self.result.read_text(), 'device,ts,temp\nA,1594512000,20\n')
        self.assertEqual(self.source.read_text(), original)
        with self.assertRaises(ValueError):
            prepare(self.source, self.source)

    def test_bad_or_conflicting_input_preserves_last_export(self):
        self.result.write_text('previous')
        for data in ('A,1594512000,23', 'A,1594512000,bad'):
            self.source.write_text('device,ts,temp\nA,1594512000,22\n' + data + '\n')
            with self.assertRaises(ValueError):
                prepare(self.source, self.result)
            self.assertEqual(self.result.read_text(), 'previous')

    def test_renamed_columns(self):
        self.source.write_text('id,time,air\nA,1594512000,21.5\n')
        mapping = {'device': 'id', 'temp': 'air', 'ts': 'time'}
        result = list(records(self.source, mapping=mapping))
        self.assertEqual(result[0][2]['measurements'], {'temp': 21.5})
        prepare(self.source, self.result, mapping=mapping)
        self.assertEqual(list(records(self.result, mapping=mapping)), result)

    def test_enabled_fields_reach_storage_and_reports(self):
        self.source.write_text(f'device,ts,temp,humidity,light,co\n{STATIONS[0]},1594512000,21.5,71,True,bad\n')
        store = MemoryStore()
        metrics = selected_metrics('humidity, light')
        audit, folder = run_import(store, self.source, self.root, metrics=metrics)
        self.assertEqual(audit['inserted'], 1)
        self.assertEqual(next(store.readings())['measurements'], {'temp': 21.5, 'humidity': 71, 'light': True})
        with (folder / 'readings.csv').open() as stream:
            header = next(csv.reader(stream))
        self.assertEqual(header, ['device', 'timestamp_utc', 'temp', 'humidity', 'light', 'needs_review'])
        with self.assertRaises(ValueError):
            selected_metrics('unknown')

    def test_invalid_headers_or_no_rows(self):
        for data in ('device,ts,temp,temp\nA,1594512000,22,23\n', 'ts,temp\n1,20\n', 'ts,temp,device\n'):
            self.source.write_text(data)
            audit, _ = run_import(MemoryStore(), self.source, self.root)
            self.assertEqual(audit['status'], 'failed')
            self.assertFalse(audit['reports_ready'])

    def test_rejected_rows_exclude_unused_fields(self):
        self.source.write_text('device,ts,temp,humidity\nA,1594512000,bad,60\n')
        audit, folder = run_import(MemoryStore(), self.source, self.root)
        self.assertEqual(audit['rejected'], 1)
        self.assertNotIn('humidity', (folder / 'rejected_rows.csv').read_text())
        self.assertFalse(audit['reports_ready'])
