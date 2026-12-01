"""
MongoDB access through PyMongo.
"""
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

    def readings(self):
        return self.collection.find({}, {'_id': 0}).sort([('device', 1), ('timestamp_us', 1)])

    def close(self):
        self.client.close()