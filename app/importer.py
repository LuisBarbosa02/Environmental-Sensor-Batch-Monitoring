"""Coordinate the validated import, audit and reporting stages."""
import csv
import logging
from itertools import batched
from pathlib import Path

from . import audit as audit_log
from .batch import write_batch
from .config import REFERENCE, STATIONS
from .correction import checked_correction, remove_superseded
from .coverage import Delivery
from .preprocess import METRICS, records
from .recovery import Recovery
from .report import generate_reports
from .source import inspect_source

LOG = logging.getLogger(__name__)


def load_batches(store, rows, folder, audit, batch_size, fail_after, delivery, recovery):
    with (folder / 'rejected_rows.csv').open('w', encoding='utf-8', newline='') as output:
        rejects = csv.writer(output)
        rejects.writerow(['source_row', 'reason', 'selected_fields_json'])
        for number, batch in enumerate(batched(rows, batch_size), 1):
            audit['source_rows'] += len(batch)
            audit['pending_rows'] = len(batch)
            audit['failed_batch'] = number
            if fail_after is not None and audit['completed_batches'] >= fail_after:
                raise RuntimeError('controlled interruption for testing')
            write_batch(store, batch, rejects, audit, delivery, recovery)
            output.flush()
            audit.update(completed_batches=number, pending_rows=0, failed_batch=None)
            audit_log.save(folder, audit)


def run_import(store, path, output, batch_size=1000, fail_after_batches=None,
               expected_date=None, corrected=False, replace_day=False):
    path = Path(path)
    audit, folder = audit_log.start(output, path, METRICS, expected_date)
    audit.update(correction_mode=corrected or replace_day, replace_day=replace_day)
    try:
        if audit['correction_mode'] and expected_date is None:
            raise ValueError('a correction requires an expected UTC date')
        if not 1 <= batch_size <= 1000:
            raise ValueError('batch size must be between 1 and 1000')
        store.setup()
        audit.update(database_connected=True, stored_before=store.count())
        if expected_date is not None:
            if not replace_day and store.day_state(expected_date).get('replacement_pending'):
                raise ValueError(f'{expected_date} has an unfinished replacement. '
                                 'Retry the confirmed daily file with --replace-day.')
            # A rejected proposal must not disable an approved reference day.
            # A valid replacement acquires its protected hold after validation below.
            if not (replace_day and expected_date in REFERENCE):
                store.set_status(expected_date, 'hold')
            if not path.is_file() or not path.stat().st_size:
                audit['missing_delivery_periods'] = [
                    dict(start=expected_date.isoformat(), end=expected_date.isoformat(), days=1)]
                raise ValueError(f'Missing or empty delivery for {expected_date} UTC. '
                                 'Check the path and request the file from the provider.')
        audit.update(inspect_source(path))
        audit_log.save(folder, audit)
        delivery = Delivery(expected_date)
        recovery = Recovery(store, audit)
        rows = records(path, expected_date, stations=STATIONS)
        try:
            source, removals = rows, []
            if audit['correction_mode']:
                source, removals = checked_correction(store, rows, expected_date, replace_day)
                if replace_day:
                    store.set_status(expected_date, 'hold', protect=True)
                # A correction can change values without changing the record count.
                store.invalidate_day(expected_date)
            load_batches(store, source, folder, audit, batch_size, fail_after_batches, delivery, recovery)
        finally:
            rows.close()
        if removals:
            if audit['rejected'] or audit['source_rows'] != audit['source_total']:
                raise RuntimeError('incomplete replacement, no readings removed')
            remove_superseded(store, removals, folder, audit, batch_size)
        audit_log.reconcile(audit, store.count())
        if recovery.undated_rejections:
            audit.update(undated_rejections=recovery.undated_rejections,
                         pending_dates=[day.isoformat() for day in sorted(recovery.pending)])
        held = store.held_dates(end=expected_date) - recovery.releasable
        if expected_date and not audit['rejected']:
            held.discard(expected_date)  # Assess this retry on its own merits.
        audit.update(generate_reports(store, folder, delivery, METRICS, held, audit['stored_after']))
        store.ping()
        # An archive can contain held dates. A single delivery requires all its stations.
        ready = not audit['rejected'] and not audit['delivery_held']
        audit.update(status='completed', reports_ready=ready, database_status_at_end='reachable')
        recovery.release(expected_date, ready, folder, audit)
    except (Exception, KeyboardInterrupt) as exc:
        audit_log.fail(audit, exc, store)
        LOG.error('Import failed: %s', exc)
        try:
            audit_log.finish(folder, audit)
            audit_log.publish(folder, audit)
        except OSError as error:
            LOG.error('Could not save the failure audit: %s', error)
    return audit, folder
