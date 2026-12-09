"""MongoDB client, document session and startup helpers."""

import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, TypeVar

from dotenv import load_dotenv
from pymongo import MongoClient, ReturnDocument
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import ConfigurationError, OperationFailure

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
load_dotenv(dotenv_path=ENV_FILE)

T = TypeVar("T")


class DatabaseConfigurationError(RuntimeError):
    """Raised when the MongoDB connection configuration is unusable."""


def _require_mongodb_url() -> str:
    url = (os.getenv("MONGODB_URL") or "").strip()
    if not url:
        raise DatabaseConfigurationError(
            f"MONGODB_URL is not set. Add it to {ENV_FILE} or the process environment."
        )
    if not url.startswith(("mongodb://", "mongodb+srv://")):
        raise DatabaseConfigurationError(
            "MONGODB_URL must start with mongodb:// or mongodb+srv://."
        )
    return url


MONGODB_URL = _require_mongodb_url()
DATABASE_NAME = (os.getenv("DATABASE_NAME") or "decision_platform").strip()
client = MongoClient(MONGODB_URL, tz_aware=True)
database: Database = client[DATABASE_NAME]


def _collection(model: type) -> Collection:
    return database[model.collection]


def _to_document(record: Any) -> dict[str, Any]:
    document = asdict(record)
    document["_id"] = document.pop("id")
    return document


def _from_document(model: type[T], document: dict[str, Any]) -> T:
    values = dict(document)
    values["id"] = values.pop("_id")
    return model(**values)


def _mongo_filters(filters: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for key, value in filters.items():
        if key.startswith("$"):
            if isinstance(value, list):
                result[key] = [
                    _mongo_filters(item) if isinstance(item, dict) else item
                    for item in value
                ]
            elif isinstance(value, dict):
                result[key] = _mongo_filters(value)
            else:
                result[key] = value
        else:
            result["_id" if key == "id" else key] = value
    return result


def _mongo_sort(sort: list[tuple[str, int]] | None) -> list[tuple[str, int]] | None:
    if sort is None:
        return None
    return [("_id" if name == "id" else name, direction) for name, direction in sort]


class MongoSession:
    """Small request-scoped unit of work over the shared MongoClient."""

    def __init__(self) -> None:
        self._tracked: dict[tuple[type, int], tuple[Any, dict[str, Any]]] = {}
        self._new: list[Any] = []
        self._deleted: list[tuple[type, int]] = []

    def _track(self, model: type[T], document: dict[str, Any]) -> T:
        record = _from_document(model, document)
        key = (model, record.id)
        self._tracked[key] = (record, asdict(record))
        return record

    def find_one(
        self,
        model: type[T],
        filters: dict[str, Any] | None = None,
        sort: list[tuple[str, int]] | None = None,
    ) -> T | None:
        document = _collection(model).find_one(
            _mongo_filters(filters or {}), sort=_mongo_sort(sort)
        )
        return self._track(model, document) if document else None

    def find(
        self,
        model: type[T],
        filters: dict[str, Any] | None = None,
        sort: list[tuple[str, int]] | None = None,
        limit: int | None = None,
    ) -> list[T]:
        cursor = _collection(model).find(_mongo_filters(filters or {}))
        if sort:
            cursor = cursor.sort(_mongo_sort(sort))
        if limit is not None:
            cursor = cursor.limit(limit)
        return [self._track(model, document) for document in cursor]

    def count(self, model: type, filters: dict[str, Any] | None = None) -> int:
        return _collection(model).count_documents(_mongo_filters(filters or {}))

    def add(self, record: Any) -> None:
        if record.id is None:
            counter = database.counters.find_one_and_update(
                {"_id": record.collection},
                {"$inc": {"value": 1}},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
            record.id = counter["value"]
            self._new.append(record)
        else:
            key = (type(record), record.id)
            self._tracked.setdefault(key, (record, asdict(record)))

    def update_many(
        self, model: type, filters: dict[str, Any], updates: dict[str, Any]
    ) -> int:
        result = _collection(model).update_many(
            _mongo_filters(filters), {"$set": updates}
        )
        return result.modified_count

    def delete_many(self, model: type, filters: dict[str, Any]) -> int:
        result = _collection(model).delete_many(_mongo_filters(filters))
        return result.deleted_count

    def delete(self, record: Any) -> None:
        self._deleted.append((type(record), record.id))

    def commit(self) -> None:
        deleted = set(self._deleted)
        for record in self._new:
            if (type(record), record.id) not in deleted:
                _collection(type(record)).insert_one(_to_document(record))

        for key, (record, original) in self._tracked.items():
            if key not in deleted:
                current = asdict(record)
                if current != original:
                    _collection(type(record)).replace_one(
                        {"_id": record.id}, _to_document(record)
                    )

        for model, record_id in self._deleted:
            _collection(model).delete_one({"_id": record_id})

        self._new.clear()
        self._deleted.clear()
        self._tracked.clear()

    def close(self) -> None:
        self._tracked.clear()
        self._new.clear()
        self._deleted.clear()


Session = MongoSession


def SessionLocal() -> MongoSession:
    return MongoSession()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_indexes() -> None:
    database.users.create_index("email", unique=True)
    database.decisions.create_index([("user_id", 1), ("_id", -1)])
    database.notifications.create_index(
        [("user_id", 1), ("created_at", -1), ("_id", -1)]
    )
    database.approvals.create_index(
        [("requested_by", 1), ("status", 1), ("created_at", -1), ("_id", -1)]
    )
    database.outcomes.create_index("decision_id", unique=True)
    for collection, field in (
        ("decisions", "status"),
        ("decisions", "category"),
        ("alternatives", "decision_id"),
        ("reviews", "decision_id"),
        ("decision_history", "decision_id"),
        ("documents", "decision_id"),
        ("comments", "decision_id"),
        ("approvals", "decision_id"),
        ("approvals", "status"),
        ("notifications", "decision_id"),
        ("notifications", "is_read"),
        ("audit_logs", "user_id"),
        ("audit_logs", "action"),
        ("audit_logs", "decision_id"),
        ("audit_logs", "timestamp"),
    ):
        database[collection].create_index(field)


def close_client() -> None:
    client.close()


def wait_for_database(timeout: int = 90, interval: float = 2.0) -> bool:
    deadline = time.time() + timeout
    attempt = 0
    while True:
        attempt += 1
        try:
            database.command("ping")
            return True
        except Exception as exc:  # noqa: BLE001 - driver errors indicate not ready
            if isinstance(exc, ConfigurationError) or (
                isinstance(exc, OperationFailure) and exc.code == 18
            ):
                print(
                    "[database] MongoDB configuration/authentication error "
                    f"({exc.__class__.__name__}); not retrying",
                    flush=True,
                )
                return False
            if time.time() >= deadline:
                print(
                    f"[database] MongoDB unavailable after {attempt} attempt(s) "
                    f"({exc.__class__.__name__})",
                    flush=True,
                )
                return False
            print(
                f"[database] waiting for MongoDB (attempt {attempt}): "
                f"{exc.__class__.__name__}",
                flush=True,
            )
            time.sleep(interval)
