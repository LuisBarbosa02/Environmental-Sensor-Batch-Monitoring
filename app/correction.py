"""Check the provider's entire replacement day before changing stored measurements."""
from collections import Counter
from itertools import batched
from statistics import median

from . import audit as audit_log
from .config import REFERENCE, STATIONS
from .coverage import Delivery, problems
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
    counts = Counter()
    for doc in store.readings():
        stored_day = doc['timestamp'].date()
        if stored_day == day and key(doc) not in measurements:
            if not replace_day:
                raise ValueError('correction omits a stored reading for this day')
            removals.append({k: doc[k] for k in ('device', 'timestamp_us', 'measurements')})
        if stored_day in REFERENCE:
            counts[doc['device'], stored_day] += 1

    held = store.held_dates() - {day}
    for device in STATIONS:
        row = supplied.get((device, day))
        counts[device, day] = row['records'] if row else 0
        reference = [counts[device, d] for d in REFERENCE if d not in held and d <= day]
        typical = median(reference) if len(reference) == len(REFERENCE) and all(reference) else None
        if removals and day > REFERENCE[-1] and typical is None:
            raise ValueError('restore the reference counts before removing readings')
        errors = problems(row, typical)
        if errors:
            raise ValueError(f'correction for {device}: {", ".join(errors)}')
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
