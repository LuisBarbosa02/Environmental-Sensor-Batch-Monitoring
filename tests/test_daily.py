"""Replay complete and faulty daily deliveries through the real importer."""
import csv
import json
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
        self.assertEqual(self.store.count(), baseline['reported_records'] + baseline['earlier_records_excluded'] + 300)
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

    def test_decimal_reference_tie_cannot_trigger_review(self):
        self.store = MemoryStore()
        data = samples(13, 18.5) + samples(14, 18.6) + samples(15, 18.7)
        audit = self.send(data + samples(16, 18.6) + samples(17, 18.6) + samples(18, 18.6))
        self.assertEqual(audit['review_candidates'], 0)
        for day in (16, 17, 18):
            row = self.decision(day)
            self.assertEqual(row['decision'], 'monitor')
            self.assertEqual(row['consecutive_days'], '0')
            self.assertEqual(float(row['difference_c']), 0.0)
            self.assertEqual(row['mean_c'], row['reference_c'])

    def test_small_temperature_differences_remain_visible(self):
        self.send(samples(16, 20.00001) + samples(17, 20.00001) +
                  samples(18, 20.00001) + samples(19, 19.99999))
        warm, cool = self.decision(18), self.decision(19)
        self.assertEqual((warm['decision'], warm['consecutive_days']), ('review readings', '3'))
        self.assertEqual((cool['decision'], cool['consecutive_days']), ('monitor', '0'))
        self.assertEqual(warm['difference_c'], '0.00001')
        self.assertEqual(cool['difference_c'], '-0.00001')
        self.assertGreater(float(warm['mean_c']), float(warm['reference_c']))
        self.assertLess(float(cool['mean_c']), float(cool['reference_c']))

    def test_rounded_means_do_not_hide_a_nonzero_difference(self):
        self.store = MemoryStore()
        self.send(samples(13, 20.00001) + samples(14, 20.00001) +
                  samples(15, 20.00001) + samples(16, 19.999951))
        result = self.decision(16)
        self.assertLess(float(result['mean_c']), float(result['reference_c']))
        self.assertEqual(float(result['difference_c']), -0.000059)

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

    def test_replace_111_with_100_and_repeat(self):
        clean = samples(16, 21)
        device, ts, _ = clean[0]
        extras = [(device, ts + i, 29) for i in range(1, 12)]
        self.assertFalse(self.send(clean + extras, 16)['reports_ready'])
        self.assertFalse(self.send(clean, 16)['reports_ready'])
        self.assertEqual(self.send(clean, 16, corrected=True)['status'], 'failed')
        before = self.store.count()
        result = self.send(clean, 16, replace_day=True)
        self.assertTrue(result['reports_ready'] and result['reconciled'])
        self.assertEqual((result['removed'], self.store.count()), (11, before - 11))
        backup = self.root / result['run_id'] / 'planned_removals.json'
        self.assertEqual({r['timestamp_us'] for r in json.loads(backup.read_text())},
                         {t * 1_000_000 for _, t, _ in extras})
        self.assertEqual(self.decision(16)['records'], '100')
        again = self.send(clean, 16, replace_day=True)
        self.assertEqual((again['inserted'], again['corrected'], again['removed']), (0, 0, 0))

    def test_replacement_checks_first_and_only_changes_one_day(self):
        clean = samples(16, 21)
        self.send(clean, 16)
        self.send(samples(17), 17)
        before = dict(self.store.docs)
        for bad in (clean[100:], clean[11:], samples(17), clean + [(*clean[0][:2], 28)]):
            self.assertEqual(self.send(bad, 16, replace_day=True)['status'], 'failed')
            self.assertEqual(before, self.store.docs)
        self.assertEqual(self.send(clean, replace_day=True)['status'], 'failed')
        device, stamp, _ = clean[0]
        fixed = [(device, stamp + 1, 22), (*clean[1][:2], 23)] + clean[2:]
        result = self.send(fixed, 16, replace_day=True)
        self.assertEqual((result['removed'], result['inserted'], result['corrected']), (1, 1, 1))
        self.assertNotIn((device, stamp * 1_000_000), self.store.docs)
        self.assertEqual(self.store.docs[device, (stamp + 1) * 1_000_000]['measurements']['temp'], 22)
        self.assertEqual(self.store.count(), len(before))

    def test_interrupted_removal_keeps_hold_and_can_resume(self):
        clean = samples(16)
        device, stamp, _ = clean[0]
        self.send(clean + [(device, stamp + i, 21) for i in range(1, 12)], 16)
        remove = self.store.remove_unchanged

        def interrupt(batch):
            remove(batch[:2])
            raise ConnectionError('interrupted after two removals')

        with patch.object(self.store, 'remove_unchanged', interrupt):
            failed = self.send(clean, 16, replace_day=True)
        self.assertEqual(failed['status'], 'failed')
        self.assertTrue(failed['write_outcome_uncertain'])
        self.assertIn(date(2020, 7, 16), self.store.held_dates())
        retry = self.send(clean, 16, replace_day=True)
        self.assertEqual((retry['removed'], retry['reports_ready']), (9, True))

    def test_undated_rejection_blocks_history_until_daily_confirmation(self):
        from app.main import export_history
        self.store = MemoryStore()
        days = {d: samples(d, 20 if d <= 15 else 21) for d in range(13, 19)}
        archive = [row for rows in days.values() for row in rows]
        archive.append((STATIONS[0], 'unreadable', 20))
        result = self.send(archive)
        self.assertFalse(result['reports_ready'])
        self.assertEqual((result['inserted'], result['rejected']), (1800, 1))
        self.assertEqual(result['review_candidates'], 0)
        self.assertEqual(result['pending_dates'], [f'2020-07-{d}' for d in days])
        self.assertEqual(result['undated_rejections'], 1)
        self.assertEqual(self.send(archive)['inserted'], 0)
        self.assertTrue(all(self.store.day_state(date(2020, 7, d))['status'] == 'pending' for d in days))
        history, _ = export_history(self.store, self.root, None)
        self.assertFalse(history['reports_ready'])
        self.assertEqual((history['assessed_records'], history['historical_review_candidates']), (0, 0))

        for day, rows in days.items():
            confirmed = self.send(rows, day)
            self.assertTrue(confirmed['reports_ready'])
            self.assertEqual((confirmed['inserted'], confirmed['duplicates']), (0, 300))
        self.assertEqual(confirmed['review_candidates'], 3)
        self.assertFalse(self.store.held_dates())
        self.assertEqual(self.store.count(), 1800)
        self.assertEqual(self.decision(18)['scope'], 'current')
        history, folder = export_history(self.store, self.root, None)
        self.assertEqual(history['historical_review_candidates'], 3)
        with (folder / 'temperature_review.csv').open() as stream:
            self.assertEqual({r['scope'] for r in csv.DictReader(stream)}, {'historical'})

    def test_undated_row_before_new_days_preserves_approved_history(self):
        from app.main import export_history
        data = [(STATIONS[0], '', 21)] + samples(16, 21) + samples(17, 21)
        result = self.send(data, batch_size=100)
        self.assertEqual(result['pending_dates'], ['2020-07-16', '2020-07-17'])
        history, _ = export_history(self.store, self.root, None)
        self.assertEqual(history['assessed_records'], 903)
        self.assertEqual(self.send(samples(18, 21), 18)['review_candidates'], 0)
        self.assertEqual(self.decision(18)['consecutive_days'], '1')
        self.assertTrue(self.send(samples(16, 21), 16)['reports_ready'])
        self.assertEqual(self.store.held_dates(), {date(2020, 7, 17)})

    def test_archive_conflict_cannot_trigger_later_review(self):
        first = samples(16, 22)
        archive = first + [(*first[0][:2], 28)] + samples(17, 22)
        self.assertEqual(self.send(archive)['conflicts'], 1)
        self.assertEqual(self.store.held_dates(), {date(2020, 7, 16)})
        later = self.send(samples(18, 22), 18)
        self.assertIn('unresolved delivery', self.decision(16)['decision'])
        self.assertEqual((later['review_candidates'], self.decision(18)['consecutive_days']), (0, '2'))
        self.assertTrue(self.send(first, 16)['reports_ready'])
        self.send(samples(18, 22), 18)
        self.assertEqual(self.decision(18)['decision'], 'review readings')

    def test_archive_invalid_reference_and_incomplete_coverage(self):
        ref = samples(13, 19, 92)
        bad = (*ref[0][:2], 'invalid')
        self.send(ref + [bad] + samples(16)[100:] + samples(17))
        self.assertIn(date(2020, 7, 13), self.store.held_dates())
        self.assertIn(date(2020, 7, 16), self.store.held_dates())
        self.send(samples(18, 22), 18)
        self.assertEqual(self.decision(18)['reference_c'], '')

    def test_missing_delivery_diagnostic_and_backfill(self):
        self.send(samples(16, 21), 16)
        daily = self.send(samples(18, 21), 18)
        self.assertEqual(daily['missing_delivery_periods'],
                         [{'start': '2020-07-17', 'end': '2020-07-17', 'days': 1}])
        self.assertEqual(self.decision(18)['consecutive_days'], '1')
        self.send(samples(17, 21), 17)
        self.assertEqual(self.send(samples(18, 21), 18)['missing_delivery_periods'], [])
        self.assertEqual(self.decision(18)['consecutive_days'], '3')

    def test_replaced_day_rejects_old_daily_and_archive_files(self):
        clean = samples(16)
        device, stamp, _ = clean[0]
        old = clean + [(device, stamp + 1, 25)]
        self.send(old, 16)
        self.assertEqual(self.send(clean, 16, replace_day=True)['removed'], 1)
        for expected in (16, None):
            result = self.send(old, expected)
            self.assertEqual((result['inserted'], result['rejected'], result['reports_ready']),
                             (0, 1, False))
            self.assertNotIn((device, (stamp + 1) * 1_000_000), self.store.docs)
            self.assertTrue(self.send(clean, 16)['reports_ready'])
        self.send(samples(17, 21), 17)
        self.assertEqual(self.send(samples(18, 21), 18)['review_candidates'], 0)
        # A later confirmed file can still add a reading.
        self.assertEqual(self.send(old, 16, corrected=True)['inserted'], 1)

    def test_partial_archive_cannot_start_streak(self):
        first = samples(16, 20.1)
        late = [(d, first[0][1] + i * 3600 + 1, 15) for d in STATIONS for i in range(1, 6)]
        archive = first + late + samples(17, 21)
        day = date(2020, 7, 16)
        failed = self.send(archive, batch_size=300, fail_after_batches=1)
        self.assertEqual((failed['status'], failed['inserted']), ('failed', 300))
        self.assertIn(day, self.store.held_dates())
        self.assertFalse(self.send(first)['reports_ready'])  # Different file cannot clear pending.
        self.send(samples(17, 21), 17)
        self.assertEqual(self.send(samples(18, 21), 18)['review_candidates'], 0)
        self.assertIn('unresolved delivery', self.decision(16)['decision'])
        retry = self.send(archive)
        self.assertEqual((retry['inserted'], retry['review_candidates']), (15, 0))
        self.assertNotIn(day, self.store.held_dates())

    def test_archive_retry_after_final_audit_failure(self):
        archive = samples(16, 21) + samples(17, 21)
        with patch('app.audit.finish', side_effect=OSError('disk full')):
            failed = self.send(archive)
        self.assertEqual((failed['status'], failed['reports_ready']), ('failed', False))
        self.assertEqual(self.store.held_dates(), {date(2020, 7, d) for d in (16, 17)})
        self.assertFalse(json.loads((self.root / 'latest_run.json').read_text())['reports_ready'])
        retry = self.send(archive)
        self.assertEqual((retry['inserted'], retry['reports_ready']), (0, True))
        self.assertFalse(self.store.held_dates())

    def test_daily_audit_and_publication_failures(self):
        from app import audit
        publish = audit.publish

        def fail_ready(folder, record):
            if record['reports_ready']:
                raise OSError('cannot publish')
            publish(folder, record)

        for name, error in [('finish', OSError('disk full')), ('publish', fail_ready)]:
            with self.subTest(name=name), patch('app.audit.' + name, side_effect=error):
                failure = self.send(samples(16), 16)
                self.assertEqual((failure['status'], failure['reports_ready']), ('failed', False))
                self.assertIn(date(2020, 7, 16), self.store.held_dates())
                self.assertFalse(json.loads((self.root / 'latest_run.json').read_text())['reports_ready'])
            self.assertTrue(self.send(samples(16), 16)['reports_ready'])

    def test_correction_and_report_read_only_requested_date(self):
        from unittest.mock import call
        day = date(2020, 7, 16)
        self.send(samples(16), 16)
        self.send(samples(17), 17)
        with patch.object(self.store, 'readings', wraps=self.store.readings) as reads, \
             patch.object(self.store, 'count_day', wraps=self.store.count_day) as counts:
            result = self.send(samples(16, 22), 16, corrected=True)
        self.assertEqual((result['corrected'], result['later_records_excluded']), (300, 300))
        self.assertEqual(reads.call_args_list, [call(start=day, end=day)] * 2)
        self.assertEqual(counts.call_args_list, [call(device, date(2020, 7, d))
                                                 for device in STATIONS for d in (13, 14, 15)])

    def test_approval_failure_leaves_daily_report_unpublished(self):
        save = self.store.set_status

        def fail_approval(day, status, **kwargs):
            if status == 'approved':
                raise ConnectionError('approval failed')
            save(day, status, **kwargs)

        with patch.object(self.store, 'set_status', side_effect=fail_approval):
            result = self.send(samples(16), 16)
        self.assertEqual(result['status'], 'failed')
        self.assertIn(date(2020, 7, 16), self.store.held_dates())
        for path in (self.root / 'latest_run.json', self.root / result['run_id'] / 'import_audit.json'):
            self.assertFalse(json.loads(path.read_text())['reports_ready'])

    def test_clean_archive_cannot_clear_a_conflict(self):
        data = samples(16)
        self.send(data + [(*data[0][:2], 25)])
        self.assertFalse(self.send(data)['reports_ready'])
        self.assertIn(date(2020, 7, 16), self.store.held_dates())
        self.assertTrue(self.send(data, 16)['reports_ready'])

    def test_interrupted_replacement_cannot_be_approved_by_old_file(self):
        self.store = MemoryStore()
        self.send(samples(13, 19, 400) + samples(14, 20, 400) + samples(15, 21, 400))
        clean = samples(16, 20, 400)
        device, stamp, _ = clean[0]
        old = clean + [(device, stamp + 1, 25)]
        self.assertTrue(self.send(old, 16)['reports_ready'])
        interrupted = self.send(clean, 16, replace_day=True, fail_after_batches=1)
        self.assertEqual((interrupted['status'], interrupted['completed_batches'],
                          interrupted['removed']), ('failed', 1, 0))

        day = date(2020, 7, 16)
        self.assertFalse(self.send(old)['reports_ready'])
        self.assertFalse(self.send(clean[:10], 16, replace_day=True)['reports_ready'])
        for corrected in (False, True):
            blocked = self.send(old, 16, corrected=corrected)
            self.assertFalse(blocked['reports_ready'])
            self.assertIn('--replace-day', blocked['error'])
            self.assertIn(day, self.store.held_dates())

        self.send(samples(17, 21, 400), 17)
        self.assertEqual(self.send(samples(18, 21, 400), 18)['review_candidates'], 0)
        fixed = self.send(clean, 16, replace_day=True)
        self.assertEqual((fixed['removed'], fixed['reports_ready']), (1, True))
        self.assertTrue(self.send(clean, 16)['reports_ready'])
        self.assertEqual(self.send(samples(18, 21, 400), 18)['review_candidates'], 0)
        self.assertEqual(float(self.decision(16)['mean_c']), 20)

    def test_failed_replacement_publication_keeps_lock(self):
        from app import audit
        publish = audit.publish

        def fail_ready(folder, record):
            if record['reports_ready']:
                raise OSError('cannot publish replacement')
            publish(folder, record)

        clean = samples(16)
        self.send(clean, 16)
        with patch('app.audit.publish', side_effect=fail_ready):
            self.assertEqual(self.send(clean, 16, replace_day=True)['status'], 'failed')
        self.assertFalse(self.send(clean, 16)['reports_ready'])
        self.assertTrue(self.send(clean, 16, replace_day=True)['reports_ready'])

    def test_archive_needs_an_eligible_day_from_the_file(self):
        # Valid reference days already in storage must not release a bad archive.
        audit = self.send(samples(16, count=24) + samples(17, count=24))
        self.assertEqual(len(audit['holds']), 6)
        self.assertTrue(audit['delivery_held'])
        self.assertFalse(audit['reports_ready'])
        pointer = json.loads((self.root / 'latest_run.json').read_text())
        self.assertFalse(pointer['reports_ready'])

    def test_archive_without_reference_has_no_eligible_day(self):
        self.store = MemoryStore()
        audit = self.send(samples(16) + samples(17))
        self.assertFalse(audit['reports_ready'])
        self.assertTrue(audit['delivery_held'])
        self.assertEqual(self.decision(16)['decision'], 'hold - incomplete reference')

    def test_mixed_archive_releases_only_valid_days(self):
        audit = self.send(samples(16) + samples(17)[100:])
        self.assertTrue(audit['reports_ready'])
        self.assertFalse(audit['delivery_held'])
        self.assertEqual(self.decision(16)['decision'], 'monitor')
        self.assertTrue(self.decision(17)['decision'].startswith('hold'))

    def test_archive_gaps_use_the_file_even_when_history_is_complete(self):
        self.send(samples(17, 21), 17)
        gap = self.send(samples(16, 21) + samples(18, 21))
        self.assertEqual(gap['missing_delivery_periods'],
                         [{'start': '2020-07-17', 'end': '2020-07-17', 'days': 1}])
        self.assertTrue(gap['reports_ready'])
        complete = self.send(samples(16, 21) + samples(17, 21) + samples(18, 21))
        self.assertEqual(complete['missing_delivery_periods'], [])

    def test_held_third_day_cannot_trigger_review(self):
        self.send(samples(16, 21) + samples(17, 21))
        audit = self.send(samples(18, 21)[100:], 18)
        self.assertFalse(audit['reports_ready'])
        self.assertEqual(audit['review_candidates'], 0)
        self.assertIn('missing station', audit['holds'][0]['decision'])
        for device in STATIONS:
            result = self.decisions[device, '2020-07-18']
            self.assertTrue(result['decision'].startswith('hold'))
            self.assertEqual((result['difference_c'], result['consecutive_days']), ('', '0'))
        fixed = self.send(samples(18, 21), 18)
        self.assertTrue(fixed['reports_ready'])
        self.assertEqual(fixed['review_candidates'], 3)

    def test_held_day_keeps_previous_review_candidates(self):
        self.send(samples(16, 21) + samples(17, 21) + samples(18, 21))
        audit = self.send(samples(19, 21)[100:], 19)
        self.assertFalse(audit['reports_ready'])
        self.assertEqual(audit['review_candidates'], 0)
        self.assertEqual(audit['historical_review_candidates'], 3)
        self.assertEqual(self.decision(18)['decision'], 'review readings')
        self.assertEqual(self.decision(18)['consecutive_days'], '3')

    def test_held_archive_day_cannot_change_quality_limits_on_retry(self):
        self.store = MemoryStore()
        archive = samples(13) + samples(14) + samples(15) + samples(16, 80, 600)
        first = self.send(archive)
        retry = self.send(archive)
        self.assertTrue(first['reports_ready'] and retry['reports_ready'])
        for name in ('sampling_summary', 'quality_flags', 'readings', 'daily_summary'):
            before = self.root / first['run_id'] / (name + '.csv')
            after = self.root / retry['run_id'] / (name + '.csv')
            self.assertEqual(before.read_bytes(), after.read_bytes(), name)
        with (self.root / first['run_id'] / 'sampling_summary.csv').open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 3)
        for station in rows:
            self.assertEqual(int(station['records']), 300)
            self.assertEqual(float(station['observed_median_interval_s']), 864)
        with (self.root / first['run_id'] / 'quality_flags.csv').open() as stream:
            self.assertFalse(any(r['timestamp_utc'][:10] <= '2020-07-15' for r in csv.DictReader(stream)))

    def test_held_daily_file_does_not_affect_other_stations(self):
        bad = samples(16, 80, 600)[600:]
        result = self.send(bad, 16)
        self.assertFalse(result['reports_ready'])
        with (self.root / result['run_id'] / 'sampling_summary.csv').open() as stream:
            self.assertEqual([int(r['records']) for r in csv.DictReader(stream)], [301] * 3)

    def test_flat_temperature_spike_is_flagged_and_preserved(self):
        self.store = MemoryStore()
        data = samples(13) + samples(14) + samples(15)
        device, stamp, _ = data[50]
        data[50] = (device, stamp, 80)
        result = self.send(data)
        self.assertTrue(result['reports_ready'])
        self.assertEqual(self.store.docs[device, stamp * 1_000_000]['measurements']['temp'], 80)
        self.assertEqual(float(self.decision(13)['mean_c']), 20.6)
        folder = self.root / result['run_id']
        with (folder / 'quality_flags.csv').open() as stream:
            warnings = list(csv.DictReader(stream))
        self.assertEqual([(w['device'], w['type'], float(w['value'])) for w in warnings],
                         [(device, 'isolated_temperature_change', 80)])
        with (folder / 'readings.csv').open() as stream:
            marked = [r for r in csv.DictReader(stream) if r['quality_status'] == 'review']
        self.assertEqual([r['timestamp_utc'] for r in marked], [warnings[0]['timestamp_utc']])

    def test_flat_temperature_fallback_distinguishes_dip_and_sustained_change(self):
        self.store = MemoryStore()
        data = samples(13) + samples(14) + samples(15)
        for i in (20, 40, 41, 42):
            data[i] = (*data[i][:2], 10)
        result = self.send(data)
        with (self.root / result['run_id'] / 'quality_flags.csv').open() as stream:
            warnings = list(csv.DictReader(stream))
        self.assertEqual([w['type'] for w in warnings], ['isolated_temperature_change'])

    def test_normal_day_separates_old_alerts_and_exports_only_today(self):
        self.send(samples(16, 21) + samples(17, 21) + samples(18, 21))
        daily = self.send(samples(19, 20), 19)
        self.assertEqual((daily['review_candidates'], daily['historical_review_candidates']), (0, 3))
        self.assertEqual((self.decision(18)['scope'], self.decision(19)['scope']), ('historical', 'current'))
        self.assertEqual((daily['reported_records'], daily['earlier_records_excluded']), (300, 1803))
        with (self.root / daily['run_id'] / 'readings.csv').open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 300)
        self.assertTrue(all(r['timestamp_utc'].startswith('2020-07-19') for r in rows))
        self.assertEqual({r['quality_status'] for r in rows}, {'passed'})

    def test_history_export_does_not_release_held_data_or_change_latest_import(self):
        from app.main import export_history
        self.send(samples(16)[100:], 16)
        pointer = self.root / 'latest_run.json'
        original = pointer.read_bytes()
        status = self.store.statuses.copy()
        audit, folder = export_history(self.store, self.root, None)
        self.assertTrue(audit['reports_ready'])
        self.assertEqual(pointer.read_bytes(), original)
        self.assertEqual(status, self.store.statuses)
        with (folder / 'readings.csv').open() as stream:
            rows = [r for r in csv.DictReader(stream) if r['timestamp_utc'].startswith('2020-07-16')]
        self.assertEqual(len(rows), 200)
        self.assertEqual({r['quality_status'] for r in rows}, {'not_assessed'})
        self.assertEqual(audit['assessed_records'], 903)

    def test_rejected_reference_replacements_preserve_the_baseline(self):
        from copy import deepcopy
        before = deepcopy(self.store.docs)
        for day in (13, 14, 15):
            with self.subTest(day=day):
                result = self.send(samples(day, 22, 25), day, replace_day=True)
                self.assertEqual(result['status'], 'failed')
                self.assertIn('unusual count', result['error'])
                self.assertFalse(result['reports_ready'])
                self.assertEqual((result['inserted'], result['removed'], result['corrected']), (0, 0, 0))
                self.assertEqual(before, self.store.docs)
                self.assertFalse(self.store.held_dates())
        self.assertTrue(self.send(samples(16, 21), 16)['reports_ready'])
        self.assertEqual(float(self.decision(16)['reference_c']), 20)

    def test_changed_median_must_keep_every_reference_day_valid(self):
        # 92, 103 and 109 have median 103. The first day is now below 90%.
        result = self.send(samples(14, 20, 103), 14, replace_day=True)
        self.assertIn('invalidates another reference day', result['error'])
        self.assertEqual(self.store.count(), 903)
        self.assertTrue(self.send(samples(14, 20, 101), 14, replace_day=True)['reports_ready'])

    def test_reference_replacement_waits_for_other_reference_days(self):
        self.store = MemoryStore()
        self.send(samples(13) + samples(14))
        self.assertFalse(self.send(samples(13, 21, 99), 13, replace_day=True)['reports_ready'])
        self.assertEqual(self.store.count(), 600)
        self.send(samples(15), 15)
        self.store.set_status(date(2020, 7, 15), 'hold')
        self.assertFalse(self.send(samples(13, 21, 99), 13, replace_day=True)['reports_ready'])
        self.assertEqual(self.store.count(), 900)
        self.send(samples(15), 15)
        self.assertTrue(self.send(samples(13, 21, 99), 13, replace_day=True)['reports_ready'])

    def test_sustained_impossible_temperature_never_triggers_a_review(self):
        for day in (16, 17, 18):
            result = self.send(samples(day, 999), day)
            self.assertFalse(result['reports_ready'])
            self.assertEqual((result['inserted'], result['rejected'], result['review_candidates']), (0, 300, 0))
            self.assertIn('sensor range', next(iter(result['rejection_reasons'])))
        self.assertEqual(self.store.count(), 903)
        for day in (16, 17, 18):
            recovered = self.send(samples(day, 21), day)
        self.assertEqual(recovered['review_candidates'], 3)

    def test_reference_readiness_is_separate_from_delivery_success(self):
        self.store = MemoryStore()
        partial = self.send(samples(13) + samples(15))
        self.assertTrue(partial['reports_ready'])
        self.assertFalse(partial['reference_ready'])
        self.assertEqual((partial['reference_start'], partial['reference_end']), ('2020-07-13', '2020-07-15'))
        self.assertEqual((partial['count_tolerance'], partial['review_days']), (0.1, 3))
        self.assertEqual(partial['temperature_range_c'], [-40, 80])
        self.send(samples(14), 14)
        self.assertTrue(self.send(samples(16), 16)['reference_ready'])
        self.assertFalse(self.send(samples(15)[100:], 15)['reference_ready'])

    def test_missing_or_empty_daily_file_has_a_fresh_failure_audit(self):
        # Even a file named like the bundled archive must not trigger a download.
        path = self.root / 'iot_telemetry_data.csv'
        day = date(2020, 7, 16)
        with patch.dict('os.environ', DOWNLOAD_DATA_IF_MISSING='1'), patch('app.source.download_source') as get:
            for content in (None, ''):
                if content is not None:
                    path.write_text(content)
                audit, _ = run_import(self.store, path, self.root, expected_date=day)
                pointer = json.loads((self.root / 'latest_run.json').read_text())
                self.assertEqual(pointer['run_id'], audit['run_id'])
                self.assertEqual(pointer['status'], 'failed')
                self.assertFalse(pointer['reports_ready'])
                self.assertIn('request the file', audit['error'])
                self.assertEqual(audit['missing_delivery_periods'][0]['start'], day.isoformat())
            get.assert_not_called()
        self.assertTrue(self.send(samples(16), 16)['reports_ready'])

    def test_reference_correction_changes_an_existing_streak(self):
        self.send(samples(16, 21) + samples(17, 21) + samples(18, 21))
        self.assertEqual(self.decision(18)['decision'], 'review readings')
        updated = self.send(samples(14, 26), 14, corrected=True)
        self.assertEqual(updated['corrected'], 300)
        self.send(samples(18, 21), 18)
        self.assertEqual(float(self.decision(18)['reference_c']), 22)
        self.assertEqual(self.decision(18)['consecutive_days'], '0')

    def test_replaced_reference_resets_all_stations_on_a_historical_hold(self):
        from app.main import export_history
        # Only the first station is at the lower limit of 90 readings.
        self.send(samples(16, 21, 90)[:90] + samples(16, 21)[100:], 16)
        self.send(samples(17, 21), 17)
        self.assertEqual(self.send(samples(18, 21), 18)['review_candidates'], 3)

        # The median rises from 100 to 101. Now 90 readings fail the 10% rule.
        self.assertTrue(self.send(samples(14, 20, 101), 14, replace_day=True)['reports_ready'])
        daily = self.send(samples(18, 21), 18)
        self.assertTrue(daily['reports_ready'])
        self.assertEqual(daily['review_candidates'], 0)
        self.assertIn('unusual count', self.decision(16)['decision'])
        for device in STATIONS:
            self.assertTrue(self.decisions[device, '2020-07-16']['decision'].startswith('hold'))
            self.assertEqual(self.decisions[device, '2020-07-18']['consecutive_days'], '2')

        archive = self.send(samples(18, 21))
        self.assertEqual(archive['review_candidates'], 0)
        history, folder = export_history(self.store, self.root, None)
        self.assertEqual(history['historical_review_candidates'], 0)
        with (folder / 'readings.csv').open() as stream:
            statuses = [r['quality_status'] for r in csv.DictReader(stream)
                        if r['timestamp_utc'].startswith('2020-07-16')]
        self.assertEqual(statuses, ['not_assessed'] * 290)

        # A recalculated hold must clear when the original reference is restored.
        self.assertTrue(self.send(samples(14, 20), 14, replace_day=True)['reports_ready'])
        self.assertEqual(self.send(samples(18, 21), 18)['review_candidates'], 3)

    def test_old_database_builds_summaries_once(self):
        from unittest.mock import call
        self.store.summaries.clear()
        day = date(2020, 7, 16)
        with patch.object(self.store, 'readings', wraps=self.store.readings) as reads:
            first = self.send(samples(16, 21), 16)
            retry = self.send(samples(16, 21), 16)
        self.assertEqual(reads.call_args_list, [call(start=day, end=day), call(end=date(2020, 7, 15)),
                                                call(start=day, end=day)])
        self.assertEqual(first['reported_records'], 300)
        self.assertEqual(first['earlier_records_excluded'], 903)
        self.assertEqual(retry['inserted'], 0)

    def test_midnight_neighbours_match_full_history(self):
        from app.main import export_history
        self.store = MemoryStore()
        self.send(samples(13) + samples(14) + samples(15))
        data = samples(16)
        data[0] = (*data[0][:2], 50)
        daily = self.send(data, 16)
        self.send(samples(17), 17)
        history, folder = export_history(self.store, self.root, date(2020, 7, 16))
        self.assertEqual((history['reported_records'], history['later_records_excluded']), (1200, 300))
        with (self.root / daily['run_id'] / 'quality_flags.csv').open() as stream:
            flags = list(csv.DictReader(stream))
        self.assertEqual([r['type'] for r in flags], ['isolated_temperature_change'])
        with (folder / 'quality_flags.csv').open() as stream:
            self.assertEqual(flags, list(csv.DictReader(stream)))


class DailyDistributions(unittest.TestCase):
    def test_exact_quartiles_match_raw_data_across_days(self):
        from random import Random
        from statistics import quantiles
        from app.distribution import partition, percentiles
        rng = Random(42)
        groups = [[], [20] * 800, [rng.randint(0, 30) for _ in range(1500)],
                  [rng.random() * 40 for _ in range(2200)]]
        blocks = [{} for _ in groups]
        parts = [(i, partition(day, blocks[i])) for i, day in enumerate(groups)]
        actual = percentiles(parts, (1, 2, 3), lambda i, keys: {k: blocks[i][k] for k in keys})
        self.assertEqual(actual, quantiles([v for day in groups for v in day], method='inclusive'))
