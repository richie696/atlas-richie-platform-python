"""Collection-backed BSON object cache, with optional tenant scoping and expiry."""

from datetime import datetime, timedelta, timezone

from .runtime import monitored


class MongoObjectCache:
    def __init__(self, collection, *, tenant=None, runtime=None):
        self.collection = collection
        self.tenant = tenant
        self.runtime = runtime

    def _id(self, key):
        if not isinstance(key, str) or not key:
            raise ValueError("a non-empty cache key is required")
        if self.tenant is None:
            return {"key": key}
        tenant = self.tenant()
        if type(tenant) not in (str, int) or tenant == "":
            raise ValueError("a string or integer tenant ID is required")
        return {"tenant": tenant, "key": key}

    def ensure_expiry_index(self):
        return self.collection.create_index("expiresAt", expireAfterSeconds=0)

    @monitored
    def put(self, key, value, *, ttl=None, session=None):
        doc = {"_id": self._id(key), "value": value}
        if ttl is not None:
            if not isinstance(ttl, timedelta) or ttl <= timedelta():
                raise ValueError("ttl must be a positive timedelta")
            doc["expiresAt"] = datetime.now(timezone.utc) + ttl
        self.collection.replace_one(
            {"_id": doc["_id"]}, doc, upsert=True, session=session
        )

    @monitored
    def get(self, key, *, default=None, session=None):
        entry = self.collection.find_one(
            {
                "_id": self._id(key),
                "$or": [
                    {"expiresAt": {"$exists": False}},
                    {"expiresAt": {"$gt": datetime.now(timezone.utc)}},
                ],
            },
            session=session,
        )
        return default if entry is None else entry["value"]

    @monitored
    def invalidate(self, key, *, session=None):
        return bool(
            self.collection.delete_one(
                {"_id": self._id(key)}, session=session
            ).deleted_count
        )
