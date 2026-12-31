import unittest
from unittest.mock import patch

import pytest

pytest.importorskip("pymongo")

from locust.contrib import mongodb
from locust.env import Environment

from pymongo.collection import Collection
from pymongo.database import Database

# nothing listens on port 1, so every operation fails fast without needing a MongoDB server
UNREACHABLE_SERVER = "mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=100"


class TestMongoDBClient(unittest.TestCase):
    def setUp(self):
        self.client = mongodb.MongoDBClient(UNREACHABLE_SERVER, "my_db")
        self.addCleanup(self.client.close)

    def test_db_is_the_named_database(self):
        self.assertIsInstance(self.client.db, Database)
        self.assertEqual("my_db", self.client.db.name)

    def test_execute_query_reports_failed_request(self):
        requests = []

        def on_request(**kwargs):
            requests.append(kwargs)

        mongodb.events.request.add_listener(on_request)
        self.addCleanup(mongodb.events.request.remove_listener, on_request)

        self.client.execute_query("my_collection", {"field": "value"})

        self.assertEqual(1, len(requests))
        self.assertEqual("MONGODB", requests[0]["request_type"])
        self.assertIsInstance(requests[0]["exception"], mongodb.PyMongoError)


class TestMongoDBUser(unittest.TestCase):
    def _make_user(self):
        class MyMongoUser(mongodb.MongoDBUser):
            conn_string = UNREACHABLE_SERVER
            db_name = "my_db"

        environment = Environment()
        env_requests = []
        global_requests = []

        def on_env_request(**kwargs):
            env_requests.append(kwargs)

        def on_global_request(**kwargs):
            global_requests.append(kwargs)

        environment.events.request.add_listener(on_env_request)
        mongodb.events.request.add_listener(on_global_request)
        self.addCleanup(mongodb.events.request.remove_listener, on_global_request)

        user = MyMongoUser(environment)
        self.addCleanup(user.on_stop)
        return user, env_requests, global_requests

    def test_execute_query_reports_success_to_user_environment(self):
        user, env_requests, global_requests = self._make_user()

        with patch.object(Collection, "find", return_value=[{"_id": 1}]):
            user.client.execute_query("my_collection", {"field": "value"})

        self.assertEqual(1, len(env_requests))
        self.assertEqual("MONGODB", env_requests[0]["request_type"])
        self.assertEqual("QUERY", env_requests[0]["name"])
        self.assertEqual(0, env_requests[0]["response_length"])
        self.assertIsNone(env_requests[0]["exception"])
        self.assertEqual({}, env_requests[0]["context"])
        self.assertGreater(env_requests[0]["start_time"], 0)
        self.assertEqual([], global_requests)

    def test_execute_query_reports_failure_to_user_environment(self):
        user, env_requests, global_requests = self._make_user()

        user.client.execute_query("my_collection", {"field": "value"})

        self.assertEqual(1, len(env_requests))
        self.assertEqual("MONGODB", env_requests[0]["request_type"])
        self.assertEqual("QUERY", env_requests[0]["name"])
        self.assertIsInstance(env_requests[0]["exception"], mongodb.PyMongoError)
        self.assertEqual([], global_requests)
