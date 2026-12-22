"""Reproduce the July delivery and recovery exercise with the original CSV, without MongoDB."""
import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path

from app.config import CSV_PATH, STATIONS
from app.importer import run_import
from app.preprocess import parse_time
from tests.support import MemoryStore


def split_sample(folder):
    """Create temporary input deliveries. Leave all nine original columns intact."""
    files = [folder / name for name in ('prior.csv', 'partial.csv', 'full.csv', 'last.csv')]
    with CSV_PATH.open(encoding='utf-8-sig', newline='') as source, \
         files[0].open('w', newline='') as prior, files[1].open('w', newline='') as partial, \
         files[2].open('w', newline='') as full, files[3].open('w', newline='') as last:
        reader = csv.DictReader(source)
        writers = [csv.DictWriter(f, fieldnames=reader.fieldnames) for f in (prior, partial, full, last)]
        for writer in writers:
            writer.writeheader()
        for row in reader:
            day = parse_time(row['ts'])[1].day
            if 13 <= day <= 18:
                writers[0].writerow(row)
            elif day == 19:
                writers[2].writerow(row)
                if row['device'] != STATIONS[2]:
                    writers[1].writerow(row)
            elif day == 20:
                writers[3].writerow(row)
    return files


class Replay(unittest.TestCase):
    def test_july_deliveries(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            prior, partial, full, last = split_sample(root)
            store = MemoryStore()
            for path, day, inserted, ready in [
                (prior, None, 303388, True), (partial, 19, 27765, False),
                (full, 19, 23429, True), (full, 19, 0, True),
                (partial, 19, 0, False), (last, 20, 128, False)
            ]:
                expected = date(2020, 7, day) if day else None
                audit, folder = run_import(store, path, root, expected_date=expected)
                print(path.name, audit['status'], audit['inserted'], 'ready' if audit['reports_ready'] else 'hold')
                self.assertEqual((audit['status'], audit['inserted'], audit['reports_ready']),
                                 ('completed', inserted, ready))
                if path == partial:
                    self.assertIn('missing station', audit['holds'][0]['decision'])
                if path == full:
                    with (folder / 'temperature_review.csv').open() as f:
                        reviews = [r for r in csv.DictReader(f) if r['decision'] == 'review readings']
                    self.assertEqual(len(reviews), 1)
                    self.assertEqual(reviews[0]['device'], STATIONS[0])
                    self.assertEqual(reviews[0]['date_utc'], '2020-07-19')
                    self.assertAlmostEqual(float(reviews[0]['difference_c']), 0.023, places=4)
                if path == last:
                    # The unresolved 19 July delivery remains held on 20 July.
                    for day_name in ('2020-07-19', '2020-07-20'):
                        self.assertEqual(sum(h['date_utc'] == day_name for h in audit['holds']), 3)
                    self.assertEqual(audit['review_candidates'], 0)


if __name__ == '__main__':
    unittest.main()
