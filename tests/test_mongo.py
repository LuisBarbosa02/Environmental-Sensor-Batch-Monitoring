"""
Test MongoDB instance.
"""
import csv
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from uuid import uuid4
from app.database import MongoStore
from app.config import MONGO_URI
from app.importer import run_import
from tests.support import row
from tests.test_daily import samples


@unittest.skipUnless(os.getenv('RUN_MONGO_TESTS') == '1', 'requires real MongoDB; opt in with RUN_MONGO_TESTS=1')
class MongoIntegration(unittest.TestCase):
    def test_full_workflow(self):
        db = 'integration_test_' + uuid4().hex
        store = MongoStore(MONGO_URI, db)
        try:
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                source = root / 'fixture.csv'
                records = [row(str(1594512000 + 5 * i)) for i in range(5)]
                records.extend([records[0], row('1594512025', temp='bad'), row(temp='99', ts='1594512000')])
                with source.open('w', newline='') as f:
                    writer = csv.DictWriter(f, fieldnames=list(row()))
                    writer.writeheader()
                    writer.writerows(records)
                a, _ = run_import(store, source, root / 'reports', 2, fail_after_batches=1)
                self.assertEqual((a['status'], store.count()), ('failed', 2))
                b, folder = run_import(store, source, root / 'reports', 2)
                self.assertEqual((b['status'], b['inserted'], b['duplicates'], b['rejected'], store.count()),
                                 ('completed', 3, 3, 2, 5))
                self.assertTrue(b['reconciled'])
                self.assertFalse(b['reports_ready'])
                self.assertEqual(store.collection.find_one()['measurements'].keys(), {'temp'})
                c, _ = run_import(store, source, root / 'reports', 2)
                self.assertEqual((c['inserted'], store.count()), (0, 5))
                with (folder / 'readings.csv').open() as f:
                    self.assertEqual(len(list(csv.DictReader(f))), 5)
                # The database preserves precise integer timestamps and uses the unique index.
                self.assertEqual(store.collection.index_information()['device_1_timestamp_us_1']['unique'], True)
                # Reconnect to verify data is independent of the client session.
                second = MongoStore(MONGO_URI, db)
                try:
                    self.assertEqual(second.count(), 5)
                finally:
                    second.close()
        finally:
            # This test only removes its own randomly named database.
            try:
                store.client.drop_database(db)
            finally:
                store.close()

    def test_daily_hold_and_correction_after_reconnect(self):
        db = 'integration_test_' + uuid4().hex
        store = MongoStore(MONGO_URI, db)
        try:
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                day = date(2020, 7, 16)

                def send(data, expected=None, corrected=False, replace_day=False):
                    path = root / 'day.csv'
                    with path.open('w', newline='') as stream:
                        writer = csv.writer(stream)
                        writer.writerow(['device', 'ts', 'temp'])
                        writer.writerows(data)
                    return run_import(store, path, root, expected_date=expected,
                                      corrected=corrected, replace_day=replace_day)[0]

                send(samples(13) + samples(14) + samples(15))
                data = samples(16, 21)
                updated = (*data[0][:2], 28)
                self.assertEqual(send(data + [updated], day)['conflicts'], 1)
                store.close()
                store = MongoStore(MONGO_URI, db)
                self.assertIn(day, store.held_dates())
                repaired = [updated] + data[1:]
                self.assertFalse(send(repaired, day)['reports_ready'])
                result = send(repaired, day, corrected=True)
                self.assertEqual((result['corrected'], result['reports_ready']), (1, True))
                self.assertNotIn(day, store.held_dates())
                self.assertEqual(send(repaired, day)['duplicates'], 300)
                self.assertEqual(store.count(), 1200)
                device, stamp, _ = updated
                extra = [(device, stamp + i, 23) for i in range(1, 12)]
                self.assertFalse(send(repaired + extra, day)['reports_ready'])
                result = send(repaired, day, replace_day=True)
                self.assertTrue(result['reports_ready'] and result['reconciled'])
                self.assertEqual((result['removed'], store.count()), (11, 1200))
                self.assertEqual(send(repaired, day, replace_day=True)['removed'], 0)
        finally:
            try:
                store.client.drop_database(db)
            finally:
                store.close()
