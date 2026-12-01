"""
Import data in batches with with a security check for failure.
"""
import csv
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from .validation import FIELDS, key, parse_row
from .report import generate_reports

LOG = logging.getLogger(__name__)


def atomic_json(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, indent=2), encoding='utf-8')
    temp.replace(path)


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def run_import(store, path, output, batch_size=1000, fail_after_batches=None):
    if batch_size < 1:
        raise ValueError('batch size must be positive')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid4().hex[:8]
    folder = output / run_id
    folder.mkdir()
    audit = dict(run_id=run_id, source=str(path), started_at=now(), status='running',
                 source_rows=0, inserted=0, duplicates=0, rejected=0, conflicts=0,
                 completed_batches=0, failed_batch=None, pending_rows=0,
                 database_connected=False, database_status_at_end='unknown', reports_ready=False,
                 write_outcome_uncertain=False)

    def save():
        atomic_json(folder / 'import_audit.json', audit)
        atomic_json(output / 'latest_run.json', {'run_id': run_id, 'status': audit['status'],
                                                'reports_ready': audit['reports_ready']})

    save()
    try:
        path = Path(path)
        if (not path.exists() and path.name == 'iot_telemetry_data.csv'
                and os.getenv('DOWNLOAD_DATA_IF_MISSING', '0') == '1'):
            from .source import download_source
            LOG.info('Source CSV missing; attempting verified Kaggle download')
            download_source(path)
        audit['source_sha256'] = digest(path)
        # Count source records before writing, so an interrupted run reports unread rows.
        with path.open(encoding='utf-8-sig', newline='') as f:
            rows = csv.reader(f, strict=True)
            next(rows, None)
            audit['source_total'] = sum(1 for row in rows if row)
        save()
        store.setup()
        audit['database_connected'] = True
        audit['stored_before'] = store.count()
        save()
        with path.open(encoding='utf-8-sig', newline='') as source, \
             (folder / 'rejected_rows.csv').open('w', newline='', encoding='utf-8') as rejects:
            reader = csv.DictReader(source, strict=True)
            if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)) or not FIELDS <= set(reader.fieldnames):
                raise ValueError('CSV header does not match required source fields')
            writer = csv.writer(rejects)
            writer.writerow(['source_row', 'reason', 'original_record_json'])
            batch = []

            def process(rows):
                audit['pending_rows'] = len(rows)
                audit['failed_batch'] = audit['completed_batches'] + 1
                save()
                if fail_after_batches is not None and audit['completed_batches'] >= fail_after_batches:
                    raise RuntimeError('controlled interruption for testing')
                valid = []
                rejected = duplicates = conflicts = 0
                for line, raw in rows:
                    try:
                        valid.append((line, raw, parse_row(raw)))
                    except ValueError as exc:
                        writer.writerow([line, str(exc), json.dumps(raw)])
                        rejected += 1
                existing = store.existing([key(doc) for _, _, doc in valid])
                new = []
                for line, raw, doc in valid:
                    k = key(doc)
                    if k in existing:
                        if existing[k]['measurements'] == doc['measurements']:
                            duplicates += 1
                        else:
                            conflicts += 1
                            rejected += 1
                            writer.writerow([line, 'conflicting measurement for existing key; original retained', json.dumps(raw)])
                    else:
                        new.append(doc)
                        existing[k] = doc
                audit['write_outcome_uncertain'] = bool(new)
                save()
                inserted = store.insert(new)
                if inserted != len(new):
                    raise RuntimeError('unexpected write count; check for concurrent imports and retry')
                rejects.flush()
                for k, n in [('inserted', inserted), ('duplicates', duplicates),
                             ('rejected', rejected), ('conflicts', conflicts)]:
                    audit[k] += n
                audit['write_outcome_uncertain'] = False
                audit['completed_batches'] += 1
                audit['pending_rows'] = 0
                audit['failed_batch'] = None
                save()
                LOG.info('Batch %s committed; %s source rows read', audit['completed_batches'], audit['source_rows'])

            for raw in reader:
                audit['source_rows'] += 1
                batch.append((reader.line_num, raw))
                if len(batch) >= batch_size:
                    process(batch)
                    batch = []
            if batch:
                process(batch)
        audit['stored_after'] = store.count()
        audit['reconciled'] = (audit['source_total'] == audit['source_rows'] == audit['inserted'] + audit['duplicates'] + audit['rejected']
                               and audit['stored_after'] == audit['stored_before'] + audit['inserted'])
        if not audit['reconciled']:
            raise RuntimeError('record counts do not reconcile')
        audit.update(generate_reports(store, folder))
        if audit['reported_records'] != audit['stored_after']:
            raise RuntimeError('report count does not match database')
        store.ping()
        audit.update(status='completed', reports_ready=True, database_status_at_end='reachable')
    except (Exception, KeyboardInterrupt) as exc:
        audit.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        try:
            store.ping()
            audit['database_status_at_end'] = 'reachable'
        except Exception:
            audit['database_status_at_end'] = 'unreachable'
        LOG.error('Import failed: %s. Retry the same source file.', exc)
    finally:
        if 'source_total' in audit:
            audit['unread_rows'] = audit['source_total'] - audit['source_rows']
        audit['finished_at'] = now()
        save()
    return audit, folder