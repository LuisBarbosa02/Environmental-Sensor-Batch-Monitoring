"""Coordinate the validated import, audit and reporting stages."""
import csv
import logging
from itertools import batched
from pathlib import Path

from . import audit as audit_log
from .batch import write_batch
from .config import END, START, STATIONS
from .coverage import Delivery
from .preprocess import METRICS, records
from .report import generate_reports
from .source import inspect_source

LOG = logging.getLogger(__name__)


def load_batches(store, rows, folder, audit, batch_size, fail_after, delivery):
    with (folder / 'rejected_rows.csv').open('w', encoding='utf-8', newline='') as output:
        rejects = csv.writer(output)
        rejects.writerow(['source_row', 'reason', 'selected_fields_json'])
        for number, batch in enumerate(batched(rows, batch_size), 1):
            audit['source_rows'] += len(batch)
            audit['pending_rows'] = len(batch)
            audit['failed_batch'] = number
            if fail_after is not None and audit['completed_batches'] >= fail_after:
                raise RuntimeError('controlled interruption for testing')
            write_batch(store, batch, rejects, audit, delivery)
            output.flush()
            audit.update(completed_batches=number, pending_rows=0, failed_batch=None)
            audit_log.save(folder, audit)


def run_import(store, path, output, batch_size=1000, fail_after_batches=None,
               expected_date=None, metrics=METRICS):
    path = Path(path)
    audit, folder = audit_log.start(output, path, metrics, expected_date)
    try:
        if not 1 <= batch_size <= 1000:
            raise ValueError('batch size must be between 1 and 1000')
        if expected_date is not None and not START <= expected_date < END:
            raise ValueError('expected date outside the configured period')
        audit.update(inspect_source(path))
        store.setup()
        audit.update(database_connected=True, stored_before=store.count())
        audit_log.save(folder, audit)
        delivery = Delivery(expected_date)
        rows = records(path, expected_date, metrics, stations=STATIONS)
        try:
            load_batches(store, rows, folder, audit, batch_size, fail_after_batches, delivery)
        finally:
            rows.close()
        audit_log.reconcile(audit, store.count())
        audit.update(generate_reports(store, folder, delivery, metrics))
        if audit['reported_records'] + audit['later_records_excluded'] != audit['stored_after']:
            raise RuntimeError('report count does not match database')
        store.ping()
        # An archive can contain held dates. A single delivery requires all its stations.
        ready = not audit['rejected'] and not audit['delivery_held']
        audit.update(status='completed', reports_ready=ready, database_status_at_end='reachable')
    except (Exception, KeyboardInterrupt) as exc:
        audit_log.fail(audit, exc, store)
        LOG.error('Import failed: %s', exc)
    finally:
        audit_log.finish(folder, audit)
    return audit, folder
