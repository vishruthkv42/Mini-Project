import os
import unittest
from unittest.mock import patch

os.environ.setdefault("MONGODB_URL", "mongodb://test.invalid/decision_platform")
os.environ.setdefault("DATABASE_NAME", "decision_platform")

import database
from models import User


class FakeCursor(list):
    def sort(self, fields):
        for field, direction in reversed(fields):
            super().sort(
                key=lambda document: document.get(field),
                reverse=direction < 0,
            )
        return self

    def limit(self, count):
        return FakeCursor(self[:count])


class FakeCollection:
    def __init__(self):
        self.documents = {}

    def find_one(self, filters, sort=None):
        matches = [doc for doc in self.documents.values() if _matches(doc, filters)]
        if sort:
            for field, direction in reversed(sort):
                matches.sort(
                    key=lambda doc: doc.get(field),
                    reverse=direction < 0,
                )
        return dict(matches[0]) if matches else None

    def find(self, filters):
        return FakeCursor(
            dict(doc)
            for doc in self.documents.values()
            if _matches(doc, filters)
        )

    def insert_one(self, document):
        self.documents[document["_id"]] = dict(document)

    def replace_one(self, filters, document):
        if filters["_id"] in self.documents:
            self.documents[filters["_id"]] = dict(document)

    def delete_one(self, filters):
        self.documents.pop(filters["_id"], None)


class FakeCounter:
    def __init__(self):
        self.values = {}

    def find_one_and_update(self, filters, update, **kwargs):
        name = filters["_id"]
        self.values[name] = self.values.get(name, 0) + update["$inc"]["value"]
        return {"_id": name, "value": self.values[name]}


class FakeDatabase:
    def __init__(self):
        self.collections = {}
        self.counters = FakeCounter()

    def __getitem__(self, name):
        return self.collections.setdefault(name, FakeCollection())


def _matches(document, filters):
    for key, expected in filters.items():
        if key == "$or":
            if not any(_matches(document, clause) for clause in expected):
                return False
        elif key == "$and":
            if not all(_matches(document, clause) for clause in expected):
                return False
        elif isinstance(expected, dict) and "$in" in expected:
            if document.get(key) not in expected["$in"]:
                return False
        elif document.get(key) != expected:
            return False
    return True


class MongoSessionTests(unittest.TestCase):
    def test_insert_update_read_and_delete(self):
        fake_database = FakeDatabase()
        with patch.object(database, "database", fake_database):
            session = database.MongoSession()
            user = User(name="Avery", email="avery@example.test")
            session.add(user)
            self.assertEqual(user.id, 1)
            session.commit()

            loaded = session.find_one(User, {"id": user.id})
            self.assertEqual(loaded.name, "Avery")
            loaded.name = "Avery Patel"
            session.commit()
            self.assertEqual(
                session.find_one(User, {"id": user.id}).name,
                "Avery Patel",
            )

            loaded = session.find_one(User, {"id": user.id})
            session.delete(loaded)
            session.commit()
            self.assertIsNone(session.find_one(User, {"id": user.id}))

    def test_id_filters_and_sort_map_to_mongo_primary_key(self):
        fake_database = FakeDatabase()
        with patch.object(database, "database", fake_database):
            collection = fake_database["users"]
            collection.insert_one({"_id": 2, "name": "B"})
            collection.insert_one({"_id": 1, "name": "A"})

            session = database.MongoSession()
            users = session.find(User, {"id": {"$in": [1, 2]}}, sort=[("id", -1)])

            self.assertEqual([user.id for user in users], [2, 1])


if __name__ == "__main__":
    unittest.main()
