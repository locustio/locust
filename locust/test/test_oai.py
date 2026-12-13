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
