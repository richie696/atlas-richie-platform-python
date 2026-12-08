"""MongoDB document operations with explicit tenant, auditing and deletion policy."""

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from bson import ObjectId
from pymongo import ReturnDocument

from .runtime import MongoRuntime, monitored
from .cache import MongoObjectCache

__all__ = ["DocumentRepository", "MongoObjectCache", "MongoRuntime", "Page"]

_RESERVED = frozenset(
    ("_id", "tenantId", "deleted", "createdAt", "updatedAt", "createdBy", "updatedBy")
)


@dataclass(frozen=True)
class Page:
    items: tuple
    total: int
    number: int
    size: int


class DocumentRepository:
    def __init__(
        self, collection, *, tenant=None, actor=None, soft_delete=True, runtime=None
    ):
        self.runtime = runtime
        self.collection = collection
        self.tenant = tenant
        self.actor = actor
        self.soft_delete = soft_delete

    def _scope(self):
        if self.tenant is None:
            return {}
        tenant = self.tenant()
        if (
            not isinstance(tenant, (str, int, ObjectId, UUID, bytes))
            or isinstance(tenant, bool)
            or tenant in ("", b"")
        ):
            raise ValueError("a scalar tenant identifier is required")
        return {"tenantId": tenant}

    def _filter(self, criteria):
        base = self._scope()
        if self.soft_delete:
            base["deleted"] = {"$ne": True}
        return {"$and": [base, criteria]} if criteria else base

    def _audit(self):
        fields = {"updatedAt": datetime.now(timezone.utc)}
        if self.actor:
            fields["updatedBy"] = self.actor()
        return fields

    def _new(self, document):
        doc = dict(document)
        doc_id = doc.pop("_id", None)
        self._check_fields(doc)
        audit = self._audit()
        doc.update(
            self._scope(),
            **audit,
            _id=doc_id if doc_id is not None else ObjectId(),
            createdAt=audit["updatedAt"],
        )
        if "updatedBy" in audit:
            doc["createdBy"] = audit["updatedBy"]
        if self.soft_delete:
            doc["deleted"] = False
        return doc

    @staticmethod
    def _check_fields(mapping):
        for key in mapping:
            if (
                not isinstance(key, str)
                or not key
                or key.split(".")[0] in _RESERVED
                or any(not part or part.startswith("$") for part in key.split("."))
                or "\0" in key
            ):
                raise ValueError("invalid or repository-managed field")

    @monitored
    def insert(self, document, *, session=None):
        new = self._new(document)
        self.collection.insert_one(new, session=session)
        return new

    @monitored
    def insert_many(self, documents, *, session=None):
        rows = [self._new(document) for document in documents]
        if rows:
            self.collection.insert_many(rows, session=session)
        return rows

    @monitored
    def find_by_id(self, key, *, session=None):
        return self.collection.find_one(self._filter({"_id": key}), session=session)

    @monitored
    def count(self, criteria=None, *, session=None):
        return self.collection.count_documents(self._filter(criteria), session=session)

    @monitored
    def page(self, criteria=None, *, page=1, size=50, sort=(), session=None):
        if page < 1 or not 1 <= size <= 1000:
            raise ValueError("page must be positive and size within 1–1000")
        where = self._filter(criteria)
        ordering = list(sort)
        if "_id" not in dict(ordering):
            ordering.append(("_id", 1))
        with (
            self.collection.find(where, session=session)
            .sort(ordering)
            .skip((page - 1) * size)
            .limit(size) as result
        ):
            items = tuple(result)
        return Page(
            items, self.collection.count_documents(where, session=session), page, size
        )

    def _changes(self, values, increments, unset):
        values, increments, unset = (
            dict(values or {}),
            dict(increments or {}),
            tuple(unset),
        )
        self._check_fields((*values, *increments, *unset))
        update = {"$set": {**values, **self._audit()}}
        if increments:
            update["$inc"] = increments
        if unset:
            update["$unset"] = {name: "" for name in unset}
        return update

    @monitored
    def update(self, key, *, values=None, increments=None, unset=(), session=None):
        update = self._changes(values, increments, unset)
        return self.collection.find_one_and_update(
            self._filter({"_id": key}),
            update,
            session=session,
            return_document=ReturnDocument.AFTER,
        )

    @monitored
    def update_many(
        self, criteria, *, values=None, increments=None, unset=(), session=None
    ):
        if not criteria:
            raise ValueError("a filter is required for a bulk update")
        changes = self._changes(values, increments, unset)
        return self.collection.update_many(
            self._filter(criteria), changes, session=session
        ).modified_count

    @monitored
    def delete(self, key, *, session=None):
        where = self._filter({"_id": key})
        if self.soft_delete:
            return (
                self.collection.update_one(
                    where, {"$set": {"deleted": True, **self._audit()}}, session=session
                ).modified_count
                == 1
            )
        return self.collection.delete_one(where, session=session).deleted_count == 1

    @monitored
    def ensure_index(self, keys, **options):
        keys = list(keys)
        if "expireAfterSeconds" in options:
            if len(keys) != 1:
                raise ValueError("MongoDB TTL indexes require one field")
        elif self.tenant is not None and "tenantId" not in dict(keys):
            keys.insert(0, ("tenantId", 1))
        return self.collection.create_index(keys, **options)

    def transaction(self, callback, **options):
        """PyMongo may retry the callback. Pass its session to every repository operation."""
        with self.collection.database.client.start_session() as session:
            return session.with_transaction(callback, **options)
