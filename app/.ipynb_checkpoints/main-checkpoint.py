"""
Run one import.
"""
import argparse
import logging
from pathlib import Path
from .config import MONGO_URI, DATABASE, CSV_PATH, REPORT_DIR, BATCH_SIZE
from .database import MongoStore
from .importer import run_import


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv', type=Path, default=CSV_PATH)
    parser.add_argument('--output', type=Path, default=REPORT_DIR)
    parser.add_argument('--batch-size', type=int, default=BATCH_SIZE)
    parser.add_argument('--fail-after-batches', type=int, help='Controlled test interruption only')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)s | %(message)s')
    store = MongoStore(MONGO_URI, DATABASE)
    try:
        audit, folder = run_import(store, args.csv, args.output, args.batch_size, args.fail_after_batches)
        print(f"{audit['status']}: {folder / 'import_audit.json'}")
        return 0 if audit['status'] == 'completed' else 1
    finally:
        store.close()


if __name__ == '__main__':
    raise SystemExit(main())