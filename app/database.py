"""
MongoDB access through PyMongo.
"""
from datetime import date

from .config import STATIONS
from .validation import key

READING_INDEX = [('device', 1), ('timestamp_us', 1)]
DAY_US = 86_400_000_000


def midnight_us(day):
    return (day - date(1970, 1, 1)).days * DAY_US


def date_filter(start=None, end=None, device=None):
    """Include both UTC dates, using the index's exact integer microseconds."""
    bounds = {}
    if start is not None:
        bounds['$gte'] = midnight_us(start)
    if end is not None:
        bounds['$lt'] = midnight_us(end) + DAY_US
    if not bounds:
        return {}
    return {'device': device if device else {'$in': list(STATIONS)}, 'timestamp_us': bounds}


class MongoStore:
    def __init__(self, uri, database):
        from pymongo import MongoClient
        from pymongo.write_concern import WriteConcern
        self.client = MongoClient(uri, serverSelectionTimeoutMS=5000,
                                  connectTimeoutMS=5000, socketTimeoutMS=15000,
                                  tz_aware=True)
        self.collection = self.client[database].get_collection(
            'readings', write_concern=WriteConcern(w=1, j=True))

        self.deliveries = self.client[database].get_collection(
            'delivery_status', write_concern=self.collection.write_concern)

        self.summaries = self.client[database].get_collection(
            'daily_summaries', write_concern=self.collection.write_concern)

    def invalidate_day(self, day):
        self.summaries.delete_many({'row.date_utc': day.isoformat()})

    def save_summary(self, info, blocks):
        self.summaries.replace_one({'_id': info['_id']}, dict(info, blocks=blocks), upsert=True)

    def earlier_summaries(self, target):
        return self.summaries.find({'row.date_utc': {'$lt': target.isoformat()}}, {'blocks': 0})

    def read_blocks(self, day_id, keys):
        fields = {f'blocks.{key}': 1 for key in keys}
        return self.summaries.find_one({'_id': day_id}, fields)['blocks']

    def day_state(self, day):
        return self.deliveries.find_one({'_id': day.isoformat()}) or {}

    def set_status(self, day, status, *, source=None, protect=False):
        fields = {'status': status}
        if protect:
            fields['replaced'] = True  # Keep blocking new keys after the replacement succeeds.
            fields['replacement_pending'] = True
        update = {'$set': fields}
        if source:
            fields['pending_source'] = source
        else:
            update['$unset'] = {'pending_source': ''}
            if status == 'approved':
                update['$unset']['replacement_pending'] = ''
        self.deliveries.update_one({'_id': day.isoformat()}, update, upsert=True)

    def held_dates(self, end=None):
        query = {'status': {'$in': ['hold', 'pending']}}
        if end is not None:
            query['_id'] = {'$lte': end.isoformat()}
        return {date.fromisoformat(item['_id'])
                for item in self.deliveries.find(query, {'_id': 1})}

    def ping(self):
        self.client.admin.command('ping')

    def setup(self):
        self.ping()
        self.collection.create_index(READING_INDEX, unique=True)
        self.summaries.create_index('row.date_utc')
        # Retire only the plain secondary index created by the previous version.
        name = 'device_1_timestamp_1'
        old = self.collection.index_information().get(name, {})
        if old.get('key') == [('device', 1), ('timestamp', 1)] and set(old) <= {'key', 'v', 'ns'}:
            self.collection.drop_index(name)

    def existing(self, keys):
        groups = {}
        for device, ts in keys:
            groups.setdefault(device, []).append(ts)
        if not groups:
            return {}
        query = {'$or': [{'device': d, 'timestamp_us': {'$in': times}}
                         for d, times in groups.items()]}
        return {key(doc): doc for doc in self.collection.find(query, {'_id': 0})}

    def insert(self, docs):
        from pymongo import UpdateOne
        if not docs:
            return 0
        ops = [UpdateOne({'device': d['device'], 'timestamp_us': d['timestamp_us']},
                         {'$setOnInsert': d}, upsert=True) for d in docs]
        result = self.collection.bulk_write(ops, ordered=True)
        return result.upserted_count

    def count(self):
        return self.collection.count_documents({}, hint='_id_')

    def count_day(self, device, day):
        return self.collection.count_documents(date_filter(day, day, device))

    def count_after(self, day):
        return self.collection.count_documents({
            'device': {'$in': list(STATIONS)},
            'timestamp_us': {'$gte': midnight_us(day) + DAY_US},
        })

    def correct(self, changes):
        """Update the validated fields only if the stored measurements are unchanged."""
        from pymongo import UpdateOne
        if not changes:
            return 0
        ops = [UpdateOne({'device': doc['device'], 'timestamp_us': doc['timestamp_us'],
                          'measurements': old},
                         {'$set': {f'measurements.{field}': value
                                   for field, value in doc['measurements'].items()}})
               for doc, old in changes]
        return self.collection.bulk_write(ops, ordered=True).modified_count

    def remove_unchanged(self, readings):
        from pymongo import DeleteOne
        # Each filter includes the device, exact UTC microsecond and original values.
        return self.collection.bulk_write([DeleteOne(row) for row in readings], ordered=True).deleted_count

    def readings(self, start=None, end=None):
        query = date_filter(start, end)
        return self.collection.find(query, {'_id': 0}).sort(READING_INDEX)

    def close(self):
        self.client.close()
