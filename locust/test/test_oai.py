from locust.event import EventHook

import pytest

pytest.importorskip("openai")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    from locust.contrib.oai import OpenAIClient

    client = OpenAIClient(EventHook(), user=None)
    yield client
    client.close()


def test_nested_rename_request_restores_outer_name(client):
    with client.rename_request("outer"):
        with client.rename_request("inner"):
            assert client.request_name == "inner"
        assert client.request_name == "outer"
    assert client.request_name is None


def test_nested_rename_request_restores_outer_name_on_exception(client):
    with client.rename_request("outer"):
        with pytest.raises(ValueError):
            with client.rename_request("inner"):
                raise ValueError("boom")
        assert client.request_name == "outer"
    assert client.request_name is None


@pytest.mark.parametrize("raises", [False, True])
def test_rename_request_restores_existing_name(client, raises):
    client.request_name = "existing"
    try:
        with client.rename_request("temporary"):
            assert client.request_name == "temporary"
            if raises:
                raise ValueError("boom")
    except ValueError:
        pass
    assert client.request_name == "existing"


@pytest.mark.parametrize(
    "status, path, body, tokens",
    [
        (200, "/v1/responses", b'{"usage":{"output_tokens":7}}', 7),
        (200, "/v1/chat/completions", b'{"usage":{"completion_tokens":9,"total_tokens":15}}', 9),
        (200, "/v1/chat/completions", b'{"usage":null}', 0),
        (400, "/v1/responses", b'{"error":{"message":"bad input"}}', 0),
    ],
)
def test_openai_request_event(monkeypatch, status, path, body, tokens):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    from locust.contrib.oai import OpenAIClient

    from gevent.pywsgi import WSGIServer
    from openai import BadRequestError

    def application(environ, start_response):
        start_response("200 OK" if status == 200 else "400 Bad Request", [("Content-Type", "application/json")])
        return [body]

    events = []
    hook = EventHook()
    hook.add_listener(lambda **kwargs: events.append(kwargs))
    with WSGIServer(("127.0.0.1", 0), application, log=None) as server:
        server.start()
        with OpenAIClient(hook, user=None, base_url=f"http://127.0.0.1:{server.server_port}/v1") as sdk:
            if status == 400:
                with pytest.raises(BadRequestError):
                    sdk.responses.create(model="test", input="hello")
            elif path == "/v1/chat/completions":
                sdk.chat.completions.create(model="test", messages=[{"role": "user", "content": "hello"}])
            else:
                sdk.responses.create(model="test", input="hello")

    (event,) = events
    assert event["name"] == path
    assert event["response_length"] == tokens
    assert (event["exception"] is None) == (status == 200)


@pytest.mark.parametrize(
    "status, content_type, body",
    [
        ("502 Bad Gateway", "text/html", b"<html>Bad Gateway</html>"),
        ("503 Service Unavailable", "text/plain", b""),
        ("500 Internal Server Error", "application/json", b'["not an object"]'),
        ("200 OK", "application/json", b'{"usage":{"output_tokens":"7"}}'),
        ("200 OK", "text/event-stream", b"data: [DONE]\n\n"),
    ],
)
def test_request_event_is_fired_when_body_has_no_usage(monkeypatch, status, content_type, body):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    from locust.contrib.oai import OpenAIClient

    from gevent.pywsgi import WSGIServer
    from openai import InternalServerError

    def application(environ, start_response):
        start_response(status, [("Content-Type", content_type)])
        return [body]

    failed = status.startswith("5")
    events = []
    hook = EventHook()
    hook.add_listener(lambda **kwargs: events.append(kwargs))
    with WSGIServer(("127.0.0.1", 0), application, log=None) as server:
        server.start()
        base_url = f"http://127.0.0.1:{server.server_port}/v1"
        with OpenAIClient(hook, user=None, base_url=base_url, max_retries=0) as sdk:
            if failed:
                with pytest.raises(InternalServerError):
                    sdk.responses.create(model="test", input="hello")
            else:
                sdk.responses.create(model="test", input="hello", stream=content_type == "text/event-stream")

    (event,) = events
    assert event["response_length"] == 0
    assert (event["exception"] is not None) == failed


def test_request_event_is_fired_on_connection_error(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    from locust.contrib.oai import OpenAIClient, httpx

    import socket

    from openai import APIConnectionError

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    events = []
    hook = EventHook()
    hook.add_listener(lambda **kwargs: events.append(kwargs))
    base_url = f"http://127.0.0.1:{port}/v1"
    with OpenAIClient(hook, user=None, base_url=base_url, max_retries=0) as sdk:
        with sdk.rename_request("chat-endpoint"):
            with pytest.raises(APIConnectionError):
                sdk.responses.create(model="test", input="hello")

    (event,) = events
    assert event["request_type"] == "POST"
    assert event["name"] == "chat-endpoint"
    assert event["response"] is None
    assert event["response_length"] == 0
    assert isinstance(event["exception"], httpx.RequestError)
    assert event["response_time"] >= 0
    assert event["url"].path == "/v1/responses"


def test_request_event_is_fired_on_timeout(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    from locust.contrib.oai import OpenAIClient, httpx

    import gevent
    from gevent.pywsgi import WSGIServer
    from openai import APITimeoutError

    def application(environ, start_response):
        gevent.sleep(0.3)
        start_response("200 OK", [("Content-Type", "application/json")])
        return [b'{"usage":{"output_tokens":1}}']

    events = []
    hook = EventHook()
    hook.add_listener(lambda **kwargs: events.append(kwargs))
    with WSGIServer(("127.0.0.1", 0), application, log=None) as server:
        server.start()
        base_url = f"http://127.0.0.1:{server.server_port}/v1"
        with OpenAIClient(hook, user=None, base_url=base_url, timeout=0.05, max_retries=0) as sdk:
            with pytest.raises(APITimeoutError):
                sdk.responses.create(model="test", input="hello")

    (event,) = events
    assert event["request_type"] == "POST"
    assert event["name"] == "/v1/responses"
    assert event["response"] is None
    assert event["response_length"] == 0
    assert isinstance(event["exception"], httpx.TimeoutException)
    assert event["response_time"] >= 0
    assert event["url"].path == "/v1/responses"


@pytest.mark.parametrize("stream", [False, True])
def test_request_event_is_fired_on_truncated_response_body(monkeypatch, stream):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    from locust.contrib.oai import OpenAIClient, httpx

    from gevent.server import StreamServer
    from openai import APIConnectionError

    def handler(sock, address):
        try:
            sock.recv(4096)
            sock.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{"partial":')
        finally:
            sock.close()

    events = []
    hook = EventHook()
    hook.add_listener(lambda **kwargs: events.append(kwargs))
    server = StreamServer(("127.0.0.1", 0), handler)
    server.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}/v1"
        with OpenAIClient(hook, user=None, base_url=base_url, max_retries=0) as sdk:
            with pytest.raises(APIConnectionError):
                sdk.responses.create(model="test", input="hello", stream=stream)
    finally:
        server.stop()

    (event,) = events
    assert event["request_type"] == "POST"
    assert event["name"] == "/v1/responses"
    assert event["response"] is not None
    assert event["response"].status_code == 200
    assert event["response_length"] == 0
    assert isinstance(event["exception"], httpx.RemoteProtocolError)
    assert event["response_time"] >= 0
    assert event["url"].path == "/v1/responses"
