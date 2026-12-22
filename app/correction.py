"""Check the provider's entire replacement day before changing stored temperatures."""
from collections import Counter
from statistics import median

from .config import REFERENCE, STATIONS
from .coverage import Delivery, problems
from .validation import key


def checked_correction(store, rows, day):
    # Keep the checked rows so a later change to the CSV cannot affect this import.
    checked = []
    temperatures = {}
    delivery = Delivery(day)
    for record in rows:
        line, _, doc, error = record
        if error:
            raise ValueError(f'correction line {line}: {error}')
        value = doc['measurements']['temp']
        if temperatures.setdefault(key(doc), value) != value:
            raise ValueError(f'correction line {line}: conflicting temperatures in the same file')
        delivery.add(doc)
        checked.append(record)

    supplied = delivery.summarize()
    counts = Counter()
    for doc in store.readings():
        stored_day = doc['timestamp'].date()
        if stored_day == day and key(doc) not in temperatures:
            raise ValueError('correction omits a stored reading for this day')
        if stored_day in REFERENCE:
            counts[doc['device'], stored_day] += 1

    held = store.held_dates() - {day}
    for device in STATIONS:
        row = supplied.get((device, day))
        counts[device, day] = row['records'] if row else 0
        reference = [counts[device, d] for d in REFERENCE if d not in held and d <= day]
        typical = median(reference) if len(reference) == len(REFERENCE) and all(reference) else None
        errors = problems(row, typical)
        if errors:
            raise ValueError(f'correction for {device}: {", ".join(errors)}')
    return checked
