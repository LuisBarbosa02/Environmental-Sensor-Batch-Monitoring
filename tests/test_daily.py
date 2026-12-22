"""Replay complete and faulty daily deliveries through the real importer."""
import csv
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.config import STATIONS, reference_dates
from app.importer import run_import
from tests.support import MemoryStore


def samples(day, value=20, count=100):
    start = int(datetime(2020, 7, day, tzinfo=timezone.utc).timestamp())
    return [(device, start + i * 86400 // count, value) for device in STATIONS for i in range(count)]


class DailyWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = MemoryStore()
        self.send(samples(13, 19, 92) + samples(14, 20) + samples(15, 21, 109))

    def send(self, data, day=None, **options):
        path = self.root / 'delivery.csv'
        with path.open('w', newline='') as stream:
            table = csv.writer(stream)
            table.writerow(['device', 'ts', 'temp'])
            table.writerows(data)
        expected = date(2020, 7, day) if isinstance(day, int) else day
        audit, folder = run_import(self.store, path, self.root, expected_date=expected, **options)
        if audit['status'] == 'failed':
            return audit
        with (folder / 'temperature_review.csv').open() as stream:
            self.decisions = {(r['device'], r['date_utc']): r for r in csv.DictReader(stream)}
        return audit

    def decision(self, day):
        return self.decisions[STATIONS[0], f'2020-07-{day}']

    def test_reference_and_three_valid_days(self):
        for day in [16, 17, 18]:
            audit = self.send(samples(day, 21), day)
            self.assertTrue(audit['reports_ready'])
        result = self.decision(18)
        self.assertEqual(float(result['reference_c']), 20)
        self.assertEqual(int(result['reference_count']), 100)
        self.assertEqual(self.decision(17)['decision'], 'monitor')
        self.assertEqual(result['decision'], 'review readings')

    def test_missing_station_recovery_and_repeat(self):
        partial = samples(16)[100:]
        audit = self.send(partial, 16)
        self.assertEqual(audit['status'], 'completed')
        self.assertFalse(audit['reports_ready'])
        self.assertIn('missing station', self.decision(16)['decision'])
        fixed = self.send(samples(16), 16)
        self.assertEqual((fixed['inserted'], fixed['reports_ready']), (100, True))
        self.assertEqual(self.send(samples(16), 16)['inserted'], 0)
        self.assertFalse(self.send(partial, 16)['reports_ready'])

    def test_wrong_day(self):
        audit = self.send(samples(17), 16)
        self.assertFalse(audit['reports_ready'])
        self.assertEqual(audit['rejection_reasons']['wrong UTC date for this delivery'], 300)
        self.assertEqual(audit['inserted'], 0)
        audit, _ = run_import(self.store, self.root / 'delivery.csv', self.root,
                              expected_date=date(2024, 7, 16))
        self.assertEqual(audit['status'], 'completed')
        self.assertEqual(audit['rejection_reasons'], {'wrong UTC date for this delivery': 300})
        self.assertFalse(audit['reports_ready'])

    def test_missing_hour_with_acceptable_count(self):
        audit = self.send(samples(16)[5:], 16)
        self.assertFalse(audit['reports_ready'])
        self.assertEqual(self.decision(16)['decision'], 'hold - missing hours')
        self.assertEqual(audit['holds'][0]['missing_hours_utc'], [0])
        self.assertEqual(audit['holds'][0]['received_records'], 95)

    def test_unregistered_device_is_rejected(self):
        delivery = samples(16)
        audit = self.send(delivery + [('unknown', delivery[0][1], 25)], 16)
        self.assertEqual(audit['rejection_reasons'], {'unregistered station': 1})
        self.assertFalse(audit['reports_ready'])
        self.assertEqual(audit['inserted'], 300)
        self.assertTrue(self.send(delivery, 16)['reports_ready'])

    def test_daily_replay_excludes_later_observations(self):
        baseline = self.send(samples(16, 22), 16)
        self.send(samples(17, 40), 17)
        replay = self.send(samples(16, 22), 16)
        self.assertTrue(replay['reports_ready'])
        self.assertEqual(replay['later_records_excluded'], 300)
        self.assertEqual(replay['reported_records'], baseline['reported_records'])
        self.assertEqual(self.store.count(), baseline['reported_records'] + 300)
        for name in ('readings', 'daily_summary', 'sampling_summary', 'quality_flags', 'temperature_review'):
            before = self.root / baseline['run_id'] / (name + '.csv')
            after = self.root / replay['run_id'] / (name + '.csv')
            self.assertEqual(before.read_bytes(), after.read_bytes(), name)

    def test_delivery_diagnostics_exclude_stored_and_repeated_rows(self):
        complete = samples(16)
        self.send(complete, 16)
        audit = self.send(complete[5:] + complete[5:10], 16)
        self.assertFalse(audit['reports_ready'])
        hold, = audit['holds']
        self.assertEqual(hold['received_records'], 95)
        self.assertEqual(hold['missing_hours_utc'], [0])
        self.assertEqual(hold['reference_count'], 100)

    def test_sparse_dense_and_inclusive_limits(self):
        for day, count in [(16, 90), (17, 110), (18, 24), (19, 111)]:
            audit = self.send(samples(day, count=count), day)
            self.assertEqual(audit['reports_ready'], 90 <= count <= 110)
            self.assertEqual(self.decision(day)['hours_covered'], '24')

    def test_missing_calendar_day_breaks_streak(self):
        self.send(samples(16, 22) + samples(18, 22) + samples(19, 22))
        self.assertEqual(self.decision(19)['consecutive_days'], '2')

    def test_equal_temperature_breaks_streak(self):
        self.send(samples(16, 21) + samples(17, 20) + samples(18, 21))
        self.assertEqual(self.decision(18)['consecutive_days'], '1')

    def test_reference_requires_all_three_days(self):
        self.store = MemoryStore()
        self.send(samples(13) + samples(14) + samples(16, 25))
        self.assertEqual(self.decision(16)['decision'], 'hold - incomplete reference')

    def test_failed_day_breaks_streak_until_confirmed_correction(self):
        data = samples(16, 21)
        changed = (*data[0][:2], 28)
        replacement = [changed] + data[1:]
        bad = self.send(data + [changed], 16)
        self.assertEqual((bad['conflicts'], bad['reports_ready']), (1, False))
        self.assertFalse(self.send(replacement, 16)['reports_ready'])
        self.assertFalse(self.send(data[1:], 16)['reports_ready'])
        self.send(samples(17, 21), 17)
        self.send(samples(18, 21), 18)
        self.assertIn('unresolved delivery', self.decision(16)['decision'])
        self.assertEqual(self.decision(18)['consecutive_days'], '2')
        self.assertEqual(self.decision(18)['decision'], 'monitor')
        fixed = self.send(replacement + [changed], 16, corrected=True, batch_size=25)
        self.assertEqual((fixed['corrected'], fixed['duplicates'], fixed['inserted']), (1, 300, 0))
        self.assertTrue(fixed['reconciled'] and fixed['reports_ready'])
        self.assertEqual(self.store.statuses[date(2020, 7, 16)], 'approved')
        self.assertEqual(self.send(replacement, 16, corrected=True)['corrected'], 0)
        self.send(samples(18, 21), 18)
        self.assertEqual(self.decision(18)['decision'], 'review readings')

    def test_bad_correction_never_overwrites_readings(self):
        data = samples(16)
        self.send(data, 16)
        replacement = [(*data[0][:2], 28)] + data[1:]
        for invalid in [replacement[:-1], replacement + [data[0]], replacement + [('bad', 0, 0)],
                        replacement + [(STATIONS[0], data[0][1], 'nan')], samples(17)]:
            audit = self.send(invalid, 16, corrected=True, batch_size=1)
            self.assertEqual(audit['status'], 'failed')
            self.assertFalse(audit['reports_ready'])
            self.assertEqual(self.store.docs[STATIONS[0], data[0][1] * 1_000_000]['measurements']['temp'], 20)
        self.assertIn(date(2020, 7, 16), self.store.held_dates())
        self.assertEqual(self.send(replacement, corrected=True)['status'], 'failed')

    def test_held_reference_day_disables_comparison(self):
        bad = samples(13, 19, 92)
        self.send(bad + [(*bad[0][:2], 22)], 13)
        self.send(samples(16, 25), 16)
        self.assertEqual(self.decision(16)['decision'], 'hold - incomplete reference')
        self.assertEqual(self.decision(16)['reference_c'], '')
        self.assertTrue(self.send(bad, 13)['reports_ready'])
        self.assertTrue(self.send(samples(16, 25), 16)['reports_ready'])

    def test_interrupted_correction_can_resume(self):
        self.send(samples(16), 16)
        failed = self.send(samples(16, 25), 16, corrected=True, fail_after_batches=1, batch_size=100)
        self.assertEqual(failed['status'], 'failed')
        self.assertIn(date(2020, 7, 16), self.store.held_dates())
        self.send(samples(17, 24), 17)
        self.assertEqual(self.decision(17)['consecutive_days'], '1')
        fixed = self.send(samples(16, 25), 16, corrected=True)
        self.assertEqual((fixed['corrected'], fixed['duplicates'], fixed['reports_ready']), (200, 100, True))

    def test_other_years_and_gaps(self):
        for day in [date(1968, 2, 29), date(2026, 8, 1), date(2035, 1, 1)]:
            midnight = int(datetime.combine(day, datetime.min.time(), timezone.utc).timestamp())
            data = [(d, midnight + i * 864, 21) for d in STATIONS for i in range(100)]
            audit = self.send(data, day)
            self.assertEqual((audit['inserted'], audit['rejected']), (300, 0))
            self.assertTrue(audit['reports_ready'])
            self.assertLessEqual(len(self.decisions), 18)
        self.assertEqual(self.decisions[STATIONS[0], '2035-01-01']['consecutive_days'], '1')

    def test_four_day_reference_keeps_three_day_review(self):
        period = reference_dates(date(2020, 7, 13), date(2020, 7, 16))
        self.assertEqual(len(period), 4)
        with patch('app.temperature.REFERENCE', period), patch('app.correction.REFERENCE', period):
            self.send(samples(16, 24), 16)
            self.assertEqual(self.decision(16)['decision'], 'reference')
            self.assertEqual(float(self.decision(16)['reference_c']), 21)
            for day in (17, 18, 19):
                self.send(samples(day, 22), day)
            self.assertEqual(self.decision(19)['decision'], 'review readings')
        with self.assertRaises(ValueError):
            reference_dates(period[-1], period[0])

    def test_wrong_date_retry_and_identity_protection(self):
        self.assertEqual(self.send(samples(15), 16)['inserted'], 0)
        data = samples(16, 21)
        self.assertTrue(self.send(data, 16)['reports_ready'])
        device, stamp, value = data[0]
        for new_id, new_time in [(device, stamp + 1), (STATIONS[1], stamp + 1)]:
            changed = [(new_id, new_time, value)] + data[1:]
            result = self.send(changed, 16, corrected=True)
            self.assertIn('omits a stored reading', result['error'])
            self.assertNotIn((new_id, new_time * 1_000_000), self.store.docs)
            self.assertIn((device, stamp * 1_000_000), self.store.docs)
