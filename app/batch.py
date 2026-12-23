"""Insert one batch. Only a checked correction may replace stored measurements."""
import json
from .validation import key


def write_batch(store, rows, rejects, audit, delivery, recovery):
    valid_keys = [key(doc) for _, _, doc, _ in rows if doc is not None]
    existing = store.existing(valid_keys)
    new = []
    changes = []
    rejected = duplicates = conflicts = 0
    for line, selected, doc, error in rows:
        if doc is not None:
            identity = key(doc)
            if not recovery.allow(doc, identity not in existing):
                error = 'new key on a replaced day, confirm the complete correction first'
            elif identity not in existing:
                new.append(doc)
                existing[identity] = doc
            elif all(existing[identity]['measurements'].get(field) == value
                     for field, value in doc['measurements'].items()):
                duplicates += 1
            elif audit['correction_mode']:
                changes.append((doc, existing[identity]['measurements']))
                existing[identity] = doc
            else:
                conflicts += 1
                error = 'conflicting measurement for existing key, original retained'
            if not error:
                delivery.add(doc)
        if error:
            recovery.reject(selected)
            rejects.writerow([line, error, json.dumps(selected)])
            reasons = audit['rejection_reasons']
            reasons[error] = reasons.get(error, 0) + 1
            rejected += 1

    audit['write_outcome_uncertain'] = bool(new or changes)
    inserted = store.insert(new)
    if inserted != len(new):
        raise RuntimeError('unexpected write count, check for concurrent imports and retry')
    if changes:
        corrected = store.correct(changes)
        if corrected != len(changes):
            raise RuntimeError('measurements changed during correction, check the delivery and retry')
        audit['corrected'] += corrected
    audit['write_outcome_uncertain'] = False
    audit['inserted'] += inserted
    audit['duplicates'] += duplicates
    audit['rejected'] += rejected
    audit['conflicts'] += conflicts
