"""In-memory storage and sample rows shared by the tests."""
from app.config import STATIONS
from app.validation import key


class MemoryStore:
    def __init__(self):
        self.docs = {}
        self.statuses = {}

    def set_status(self, day, status):
        self.statuses[day] = status

    def held_dates(self):
        return {day for day, status in self.statuses.items() if status == 'hold'}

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
    def readings(self):
        return (self.docs[k] for k in sorted(self.docs))


def row(ts='1594512000.123456', **updates):
    return dict(ts=ts, device=STATIONS[0], temp='22', humidity='50', co='0.004',
                lpg='0.007', smoke='0.02', light='False', motion='True') | updates
