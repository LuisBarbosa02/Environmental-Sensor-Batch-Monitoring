"""
MongoDB access through PyMongo.
"""
from datetime import date

from .validation import key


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

    def set_status(self, day, status):
        self.deliveries.update_one({'_id': day.isoformat()}, {'$set': {'status': status}}, upsert=True)

    def held_dates(self):
        return {date.fromisoformat(item['_id'])
                for item in self.deliveries.find({'status': 'hold'}, {'_id': 1})}

    def ping(self):
        self.client.admin.command('ping')

    def setup(self):
        self.ping()
        self.collection.create_index([('device', 1), ('timestamp_us', 1)], unique=True)
        self.collection.create_index([('device', 1), ('timestamp', 1)])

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
        return self.collection.count_documents({})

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

    def readings(self):
        return self.collection.find({}, {'_id': 0}).sort([('device', 1), ('timestamp_us', 1)])

    def close(self):
        self.client.close()
