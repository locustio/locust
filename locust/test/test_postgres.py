from locust.env import Environment

from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("psycopg")

from locust.contrib import postgres


def test_postgres_user_reports_successful_query_to_its_environment():
    class MyPostgresUser(postgres.PostgresUser):
        conn_string = "postgresql://localhost/test"

    environment = Environment()
    env_requests = []
    global_requests = []

    def on_env_request(**kwargs):
        env_requests.append(kwargs)

    def on_global_request(**kwargs):
        global_requests.append(kwargs)

    environment.events.request.add_listener(on_env_request)
    postgres.events.request.add_listener(on_global_request)
    try:
        cursor = object()
        mock_conn = MagicMock()
        mock_conn.execute.return_value = cursor
        with patch("locust.contrib.postgres.psycopg.connect", return_value=mock_conn):
            user = MyPostgresUser(environment)
            result = user.client.execute_query("SELECT 1")
            user.on_stop()
    finally:
        postgres.events.request.remove_listener(on_global_request)

    assert result is cursor
    assert len(env_requests) == 1
    assert env_requests[0]["request_type"] == "psql"
    assert env_requests[0]["name"] == "execute_query"
    assert env_requests[0]["response_length"] == 0
    assert env_requests[0]["exception"] is None
    assert env_requests[0]["context"] == {}
    assert env_requests[0]["start_time"] > 0
    assert global_requests == []


def test_postgres_user_reports_failed_query_to_its_environment():
    class MyPostgresUser(postgres.PostgresUser):
        conn_string = "postgresql://localhost/test"

    environment = Environment()
    env_requests = []
    global_requests = []

    def on_env_request(**kwargs):
        env_requests.append(kwargs)

    def on_global_request(**kwargs):
        global_requests.append(kwargs)

    environment.events.request.add_listener(on_env_request)
    postgres.events.request.add_listener(on_global_request)
    try:
        error = RuntimeError("db error")
        mock_conn = MagicMock()
        mock_conn.execute.side_effect = error
        with patch("locust.contrib.postgres.psycopg.connect", return_value=mock_conn):
            user = MyPostgresUser(environment)
            result = user.client.execute_query("SELECT 1")
            user.on_stop()
    finally:
        postgres.events.request.remove_listener(on_global_request)

    assert result is None
    assert len(env_requests) == 1
    assert env_requests[0]["request_type"] == "psql"
    assert env_requests[0]["name"] == "execute_query"
    assert env_requests[0]["exception"] is error
    assert env_requests[0]["context"] == {}
    assert env_requests[0]["start_time"] > 0
    assert global_requests == []


def test_postgres_client_defaults_to_global_request_event():
    global_requests = []

    def on_global_request(**kwargs):
        global_requests.append(kwargs)

    postgres.events.request.add_listener(on_global_request)
    try:
        mock_conn = MagicMock()
        mock_conn.execute.return_value = object()
        with patch("locust.contrib.postgres.psycopg.connect", return_value=mock_conn):
            client = postgres.PostgresClient("postgresql://localhost/test")
            client.execute_query("SELECT 1")
            client.close()
    finally:
        postgres.events.request.remove_listener(on_global_request)

    assert len(global_requests) == 1
    assert global_requests[0]["request_type"] == "psql"
    assert global_requests[0]["name"] == "execute_query"
