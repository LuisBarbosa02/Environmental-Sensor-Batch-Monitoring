"""Check the provider's entire replacement day before changing stored measurements."""
from itertools import batched
from statistics import median

from . import audit as audit_log
from .config import REFERENCE, STATIONS
from .coverage import Delivery, problems, unusual_count
from .validation import key


def checked_correction(store, rows, day, replace_day=False):
    # Keep the checked rows so a later change to the CSV cannot affect this import.
    checked = []
    measurements = {}
    delivery = Delivery(day)
    for record in rows:
        line, _, doc, error = record
        if error:
            raise ValueError(f'correction line {line}: {error}')
        value = doc['measurements']
        if measurements.setdefault(key(doc), value) != value:
            raise ValueError(f'correction line {line}: conflicting measurements in the same file')
        delivery.add(doc)
        checked.append(record)

    supplied = delivery.summarize()
    removals = []
    for doc in store.readings(start=day, end=day):
        if key(doc) not in measurements:
            if not replace_day:
                raise ValueError('correction omits a stored reading for this day')
            removals.append({k: doc[k] for k in ('device', 'timestamp_us', 'measurements')})

    # Count reference readings in MongoDB without transferring the documents.
    # A proposed reference day must also agree with days later in the period.
    available = day >= REFERENCE[0] and not any(
        d != day and store.day_state(d).get('status') in ('hold', 'pending') for d in REFERENCE)

    for device in STATIONS:
        row = supplied.get((device, day))
        reference = []
        if available:
            received = row['records'] if row else 0
            reference = [received if d == day else store.count_day(device, d) for d in REFERENCE]
        typical = median(reference) if reference and all(reference) else None
        errors = problems(row, typical)
        if errors:
            raise ValueError(f'correction for {device}: {", ".join(errors)}')
        if day in REFERENCE:
            if typical is None and replace_day:
                raise ValueError('restore the other reference days before replacing this day')
            if typical is not None and any(unusual_count(n, typical) for n in reference):
                raise ValueError(f'correction for {device} invalidates another reference day')
        elif removals and day > REFERENCE[-1] and typical is None:
            raise ValueError('restore the reference counts before removing readings')
    return checked, removals


def remove_superseded(store, removals, folder, audit, batch_size):
    """Keep the previous values for review. Recheck each value before removing it."""
    audit_log.atomic_json(folder / 'planned_removals.json', removals)
    audit['write_outcome_uncertain'] = True
    audit_log.save(folder, audit)
    for batch in batched(removals, batch_size):
        count = store.remove_unchanged(batch)
        audit['removed'] += count
        if count != len(batch):
            raise RuntimeError('a stored reading changed during replacement, check the day and retry')
    audit['write_outcome_uncertain'] = False
