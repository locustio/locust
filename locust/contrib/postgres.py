from locust import User, events
from locust.event import EventHook

import time

import psycopg
from psycopg.rows import TupleRow


class PostgresClient:
    def __init__(self, conn_string, request_event: EventHook | None = None):
        self.connection = psycopg.connect(conn_string, autocommit=True)
        self.request_event = request_event if request_event is not None else events.request

    def execute_query(self, query) -> psycopg.Cursor[TupleRow] | None:
        start_time = time.time()
        try:
            cursor = self.connection.execute(query)
            response_time = int((time.time() - start_time) * 1000)
            self.request_event.fire(
                request_type="psql",
                name="execute_query",
                response_time=response_time,
                response_length=0,
                exception=None,
                context={},
                start_time=start_time,
            )
            return cursor
        except Exception as e:
            response_time = int((time.time() - start_time) * 1000)
            self.request_event.fire(
                request_type="psql",
                name="execute_query",
                response_time=response_time,
                response_length=0,
                exception=e,
                context={},
                start_time=start_time,
            )
            return None

    def close(self):
        self.connection.close()


class PostgresUser(User):
    abstract = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.client = PostgresClient(conn_string=self.conn_string, request_event=self.environment.events.request)

    def on_stop(self):
        self.client.close()
