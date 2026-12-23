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
from unittest.mock import Mock
from app.database import MongoStore
from app.config import MONGO_URI, STATIONS
from app.importer import run_import
from tests.support import row
from tests.test_daily import samples


class MongoQueries(unittest.TestCase):
    def test_replacement_marker_survives_hold_until_approval(self):
        store = object.__new__(MongoStore)
        store.deliveries = Mock()
        day = date(2020, 7, 16)
        fields = {}
        for status, protect, pending in [('hold', True, True), ('hold', False, True),
                                         ('approved', False, False)]:
            store.set_status(day, status, protect=protect)
            key, update = store.deliveries.update_one.call_args.args
            self.assertEqual(key, {'_id': day.isoformat()})
            fields.update(update['$set'])
            for name in update.get('$unset', {}):
                fields.pop(name, None)
            self.assertEqual(fields['status'], status)
            self.assertTrue(fields['replaced'])
            self.assertEqual(fields.get('replacement_pending', False), pending)

    def test_utc_filter_includes_last_microsecond_only(self):
        store = object.__new__(MongoStore)
        store.collection = Mock()
        day = date(2020, 7, 16)
        start, stop = 1594857600000000, 1594944000000000
        devices = {'$in': list(STATIONS)}
        store.readings(start=day, end=day)
        store.collection.find.assert_called_with(
            {'device': devices, 'timestamp_us': {'$gte': start, '$lt': stop}}, {'_id': 0})
        store.readings(end=day)
        store.collection.find.assert_called_with(
            {'device': devices, 'timestamp_us': {'$lt': stop}}, {'_id': 0})
        store.count_day(STATIONS[0], day)
        store.collection.count_documents.assert_called_with(
            {'device': STATIONS[0], 'timestamp_us': {'$gte': start, '$lt': stop}})
        store.count_after(day)
        store.collection.count_documents.assert_called_with(
            {'device': devices, 'timestamp_us': {'$gte': stop}})
        store.readings()
        store.collection.find.assert_called_with({}, {'_id': 0})

    def test_only_plain_legacy_index_is_removed(self):
        store = object.__new__(MongoStore)
        store.client = Mock()
        store.summaries = Mock()
        store.collection = Mock()
        old = {'key': [('device', 1), ('timestamp', 1)], 'v': 2}
        name = 'device_1_timestamp_1'
        store.collection.index_information.return_value = {name: old | {'unique': True}}
        store.setup()
        store.collection.drop_index.assert_not_called()
        store.collection.index_information.return_value = {name: old}
        store.setup()
        store.collection.drop_index.assert_called_once_with(name)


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
                store.collection.create_index([('device', 1), ('timestamp', 1)])
                a, _ = run_import(store, source, root / 'reports', 2, fail_after_batches=1)
                self.assertNotIn('device_1_timestamp_1', store.collection.index_information())
                self.assertIn(date(2020, 7, 12), store.held_dates())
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

                def send(data, expected=None, corrected=False, replace_day=False, **options):
                    path = root / 'day.csv'
                    with path.open('w', newline='') as stream:
                        writer = csv.writer(stream)
                        writer.writerow(['device', 'ts', 'temp'])
                        writer.writerows(data)
                    return run_import(store, path, root, expected_date=expected,
                                      corrected=corrected, replace_day=replace_day, **options)[0]

                send(samples(13) + samples(14) + samples(15))
                data = samples(16, 21)
                updated = (*data[0][:2], 28)
                self.assertEqual(send(data + [updated], day)['conflicts'], 1)
                store.close()
                store = MongoStore(MONGO_URI, db)
                self.assertIn(day, store.held_dates())
                previous = list(store.earlier_summaries(day))
                self.assertEqual(len(previous), 9)
                self.assertTrue(all('blocks' not in info for info in previous))
                repaired = [updated] + data[1:]
                self.assertFalse(send(repaired, day)['reports_ready'])
                result = send(repaired, day, corrected=True)
                self.assertEqual((result['corrected'], result['reports_ready']), (1, True))
                self.assertNotIn(day, store.held_dates())
                key = f'{day}|{updated[0]}'
                summary = store.summaries.find_one({'_id': key})
                self.assertAlmostEqual(summary['row']['temp_mean'], 21.07)
                block = summary['ranges']['temp'][0][-1]
                self.assertEqual(store.read_blocks(key, [block])[block][-1], 28)
                self.assertEqual(send(repaired, day)['duplicates'], 300)
                self.assertEqual(store.count(), 1200)
                device, stamp, _ = updated
                extra = [(device, stamp + i, 23) for i in range(1, 12)]
                self.assertFalse(send(repaired + extra, day)['reports_ready'])
                failed = send(repaired, day, replace_day=True, batch_size=100, fail_after_batches=1)
                self.assertEqual((failed['status'], failed['removed']), ('failed', 0))
                store.close()
                store = MongoStore(MONGO_URI, db)
                self.assertTrue(store.day_state(day)['replacement_pending'])
                self.assertIn('--replace-day', send(repaired + extra, day)['error'])
                result = send(repaired, day, replace_day=True)
                self.assertFalse(store.day_state(day).get('replacement_pending'))
                self.assertTrue(result['reports_ready'] and result['reconciled'])
                self.assertEqual((result['removed'], store.count()), (11, 1200))
                self.assertEqual(send(repaired, day, replace_day=True)['removed'], 0)
                store.close()
                store = MongoStore(MONGO_URI, db)
                stale = send(repaired + extra, day)
                self.assertEqual((stale['rejected'], stale['inserted']), (11, 0))
                self.assertTrue(send(repaired, day)['reports_ready'])
                self.assertEqual(len(list(store.readings(start=day, end=day))), 300)
                self.assertEqual(store.count_day(device, day), 100)
                self.assertEqual(store.count_after(date(2020, 7, 15)), 300)
        finally:
            try:
                store.client.drop_database(db)
            finally:
                store.close()
