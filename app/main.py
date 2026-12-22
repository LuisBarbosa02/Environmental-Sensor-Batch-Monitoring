"""Run the full sample or check one incoming UTC delivery."""
import argparse
import logging
import re
from datetime import date
from pathlib import Path

from .config import MONGO_URI, DATABASE, CSV_PATH, REPORT_DIR, BATCH_SIZE
from .database import MongoStore
from .importer import run_import


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv', type=Path)
    parser.add_argument('--database', default=DATABASE, help='MongoDB database for this run')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--batch-size', type=int, default=BATCH_SIZE)
    parser.add_argument('--expected-date', type=date.fromisoformat, help='Require one UTC date (YYYY-MM-DD)')
    parser.add_argument('--fail-after-batches', type=int, help='Controlled interruption for tests')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--corrected', action='store_true', help='Correct measurements without removing readings')
    mode.add_argument('--replace-day', action='store_true',
                      help='Use the confirmed full UTC day, removing stored readings absent from this file')
    args = parser.parse_args()
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,63}', args.database):
        parser.error('use 1 to 63 letters, numbers, underscores or hyphens for --database')
    if (args.corrected or args.replace_day) and (args.expected_date is None or args.csv is None):
        parser.error('a correction or replacement requires --csv and --expected-date')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)s | %(message)s')
    output = args.output or (REPORT_DIR if args.database == DATABASE else REPORT_DIR / args.database)
    store = MongoStore(MONGO_URI, args.database)
    try:
        audit, folder = run_import(store, args.csv or CSV_PATH, output, args.batch_size,
                                   args.fail_after_batches, args.expected_date, corrected=args.corrected,
                                   replace_day=args.replace_day)
        print(f"{args.database} {audit['status']}: {folder / 'import_audit.json'}")
        if audit['status'] != 'completed':
            return 1
        print(f"Inserted {audit['inserted']}, duplicates {audit['duplicates']}, rejected {audit['rejected']}.")
        if args.corrected or args.replace_day:
            print(f"Corrected {audit['corrected']} readings, removed {audit['removed']}.")
        for gap in audit.get('missing_delivery_periods', []):
            print(f"Missing UTC deliveries from {gap['start']} through {gap['end']}. Request the missing files.")
        if not audit['reports_ready']:
            print('Hold this delivery. Check holds and rejection_reasons in import_audit.json.')
            return 2
        print(f"Held station-days: {len(audit['holds'])}. Review candidates: {audit['review_candidates']}.")
        return 0
    finally:
        store.close()


if __name__ == '__main__':
    raise SystemExit(main())
