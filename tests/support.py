"""In-memory storage and sample rows shared by the tests."""
from app.config import STATIONS
from app.validation import key


class MemoryStore:
    def __init__(self):
        self.docs = {}
        self.summaries = {}
        self.statuses = {}
        self.sources = {}
        self.replaced = set()
        self.replacement_pending = set()

    def invalidate_day(self, day):
        for device in STATIONS:
            self.summaries.pop(f'{day}|{device}', None)

    def save_summary(self, info, blocks):
        self.summaries[info['_id']] = info, blocks

    def earlier_summaries(self, target):
        return (info for info, _ in self.summaries.values() if info['row']['date_utc'] < target.isoformat())

    def read_blocks(self, day_id, keys):
        return {key: self.summaries[day_id][1][key] for key in keys}

    def day_state(self, day):
        return dict(status=self.statuses.get(day), replaced=day in self.replaced,
                    replacement_pending=day in self.replacement_pending,
                    pending_source=self.sources.get(day))

    def set_status(self, day, status, *, source=None, protect=False):
        self.statuses[day] = status
        self.sources[day] = source
        if protect:
            self.replaced.add(day)
            self.replacement_pending.add(day)
        if status == 'approved':
            self.replacement_pending.discard(day)

    def held_dates(self, end=None):
        return {day for day, status in self.statuses.items()
                if status in ('hold', 'pending') and (end is None or day <= end)}

    def correct(self, changes):
        for doc, old in changes:
            if self.docs[key(doc)]['measurements'] != old:
                raise RuntimeError('unexpected old value')
            self.docs[key(doc)]['measurements'].update(doc['measurements'])
        return len(changes)

    def remove_unchanged(self, readings):
        removed = 0
        for row in readings:
            current = self.docs.get(key(row))
            if current and current['measurements'] == row['measurements']:
                del self.docs[key(row)]
                removed += 1
        return removed

    def ping(self):
        pass
    def setup(self):
        self.ping()
    def existing(self, keys):
        return {k: self.docs[k] for k in keys if k in self.docs}
    def insert(self, docs):
        for doc in docs:
            self.docs[key(doc)] = doc
        return len(docs)
    def count(self):
        return len(self.docs)

    def count_day(self, device, day):
        return sum(d['device'] == device and d['timestamp'].date() == day for d in self.docs.values())

    def count_after(self, day):
        return sum(d['timestamp'].date() > day for d in self.docs.values())

    def readings(self, start=None, end=None):
        for k in sorted(self.docs):
            doc = self.docs[k]
            day = doc['timestamp'].date()
            if (start is None or start <= day) and (end is None or day <= end):
                yield doc


def row(ts='1594512000.123456', **updates):
    return dict(ts=ts, device=STATIONS[0], temp='22', humidity='50', co='0.004',
                lpg='0.007', smoke='0.02', light='False', motion='True') | updates
