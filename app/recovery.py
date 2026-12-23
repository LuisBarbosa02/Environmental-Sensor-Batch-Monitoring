"""Keep unconfirmed writes out of later temperature decisions."""
from . import audit as audit_log
from .preprocess import parse_time


class Recovery:
    def __init__(self, store, audit):
        self.store = store
        self.source = audit['source_sha256']
        self.archive = audit['expected_date'] is None
        self.correction = audit['correction_mode']
        self.states = {}
        self.pending = set()
        self.undated_rejections = 0

    @property
    def releasable(self):
        """An undated error could belong to any day written by this archive."""
        return set() if self.undated_rejections else self.pending

    def allow(self, doc, is_new):
        """Check a date once per run and mark it pending before the first archive write."""
        if self.correction:
            return True
        day = doc['timestamp'].date()
        if day not in self.states:
            self.states[day] = self.store.day_state(day)
        state = self.states[day]
        if is_new and state.get('replaced'):
            return False
        if self.archive and day not in self.pending:
            status = state.get('status')
            if status == 'pending' and state.get('pending_source') == self.source:
                self.pending.add(day)  # A retry may consist entirely of duplicates.
            elif is_new and status not in ('hold', 'pending'):
                self.store.set_status(day, 'pending', source=self.source)
                self.pending.add(day)
        return True

    def reject(self, selected):
        """A known validation error requires a confirmed daily retry."""
        if not self.archive:
            return
        try:
            day = parse_time(selected.get('ts') or '')[1].date()
        except ValueError:
            self.undated_rejections += 1
            return
        if self.states.get(day, {}).get('status') != 'hold':
            self.store.set_status(day, 'hold')
            self.states[day] = self.store.day_state(day)
        self.pending.discard(day)

    def release(self, day, ready, folder, audit):
        """Publish only after the run audit is saved and eligible days are approved."""
        audit_log.finish(folder, audit)
        if day is not None:
            days = [day] if ready else []
        else:
            # Coverage checks can turn pending dates into durable holds.
            days = [d for d in sorted(self.releasable)
                    if self.store.day_state(d).get('pending_source') == self.source]
        try:
            for current in days:
                self.store.set_status(current, 'approved')
            audit_log.publish(folder, audit)
        except (Exception, KeyboardInterrupt):
            # Best effort if MongoDB itself went offline during finalisation.
            for current in days:
                if self.archive:
                    self.store.set_status(current, 'pending', source=self.source)
                else:
                    self.store.set_status(current, 'hold', protect=audit['replace_day'])
            raise
