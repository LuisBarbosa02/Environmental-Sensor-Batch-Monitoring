"""Record progress and the outcome of one delivery for the IT operator."""
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .config import COUNT_TOLERANCE, REFERENCE, REVIEW_DAYS, TEMP_MIN_C, TEMP_MAX_C


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2), encoding='utf-8')
    temporary.replace(path)


def start(output, path, metrics, expected_date):
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid4().hex[:8]
    folder = Path(output) / run_id
    folder.mkdir(parents=True)
    audit = dict(run_id=run_id, source=str(path), started_at=now(), status='running',
                 expected_date=expected_date.isoformat() if expected_date else None,
                 reference_start=REFERENCE[0].isoformat(), reference_end=REFERENCE[-1].isoformat(),
                 count_tolerance=COUNT_TOLERANCE, review_days=REVIEW_DAYS,
                 temperature_range_c=[TEMP_MIN_C, TEMP_MAX_C], reference_ready=False,
                 fields=['device', 'ts', *metrics], rejection_reasons={}, source_rows=0, inserted=0, duplicates=0,
                 rejected=0, conflicts=0, corrected=0, removed=0, completed_batches=0, failed_batch=None,
                 pending_rows=0, database_connected=False, database_status_at_end='unknown',
                 reports_ready=False, write_outcome_uncertain=False, holds=[])
    save(folder, audit)
    return audit, folder


def save(folder, audit):
    atomic_json(folder / 'import_audit.json', audit)
    publish(folder, audit)


def publish(folder, audit):
    pointer = {k: audit[k] for k in ('run_id', 'status', 'reports_ready')}
    pointer['held_station_days'] = len(audit['holds'])
    atomic_json(folder.parent / 'latest_run.json', pointer)


def reconcile(audit, stored):
    audit['stored_after'] = stored
    audit['reconciled'] = (
        audit['source_total'] == audit['source_rows']
        == audit['inserted'] + audit['duplicates'] + audit['rejected'] + audit['corrected']
        and stored == audit['stored_before'] + audit['inserted'] - audit['removed']
    )
    if not audit['reconciled']:
        raise RuntimeError('record counts do not reconcile')


def fail(audit, exc, store):
    audit.update(status='failed', reports_ready=False, error=str(exc), error_type=type(exc).__name__)
    try:
        store.ping()
    except Exception:
        audit['database_status_at_end'] = 'unreachable'
    else:
        audit['database_status_at_end'] = 'reachable'


def finish(folder, audit):
    if 'source_total' in audit:
        audit['unread_rows'] = audit['source_total'] - audit['source_rows']
    audit['finished_at'] = now()
    atomic_json(folder / 'import_audit.json', audit)
