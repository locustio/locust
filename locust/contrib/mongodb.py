from locust import User, events
from locust.event import EventHook

import time

from pymongo import MongoClient
from pymongo.errors import PyMongoError


class MongoDBClient(MongoClient):
    def __init__(self, conn_string, db_name, request_event: EventHook | None = None):
        super().__init__(conn_string)
        self.db = self[db_name]
        self.request_event = request_event if request_event is not None else events.request

    def execute_query(self, collection_name, query):
        start_time = time.time()
        try:
            collection = self.db[collection_name]
            list(collection.find(query))  # find() is lazy, so fetch the documents to actually run the query

            response_time = int((time.time() - start_time) * 1000)
            self.request_event.fire(
                request_type="MONGODB",
                name="QUERY",
                response_time=response_time,
                response_length=0,
                exception=None,
                context={},
                start_time=start_time,
            )
        except PyMongoError as e:
            response_time = int((time.time() - start_time) * 1000)
            self.request_event.fire(
                request_type="MONGODB",
                name="QUERY",
                response_time=response_time,
                response_length=0,
                exception=e,
                context={},
                start_time=start_time,
            )


class MongoDBUser(User):
    abstract = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.client = MongoDBClient(
            conn_string=self.conn_string, db_name=self.db_name, request_event=self.environment.events.request
        )

    def on_stop(self):
        self.client.close()
