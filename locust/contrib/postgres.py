from locust import User, events

import time

import psycopg
from psycopg.rows import TupleRow


class PostgresClient:
    def __init__(self, conn_string):
        self.connection = psycopg.connect(conn_string, autocommit=True)

    def execute_query(self, query) -> psycopg.Cursor[TupleRow] | None:
        start_time = time.time()
        try:
            cursor = self.connection.execute(query)
            response_time = int((time.time() - start_time) * 1000)
            events.request.fire(
                request_type="psql",
                name="execute_query",
                response_time=response_time,
                response_length=0,
            )
            return cursor
        except Exception as e:
            response_time = int((time.time() - start_time) * 1000)
            events.request.fire(
                request_type="psql",
                name="execute_query",
                response_time=response_time,
                response_length=0,
                exception=e,
            )
            return None

    def close(self):
        self.connection.close()


class PostgresUser(User):
    abstract = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.client = PostgresClient(conn_string=self.conn_string)

    def on_stop(self):
        self.client.close()
