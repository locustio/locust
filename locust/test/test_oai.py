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


@pytest.mark.parametrize("status", [200, 400])
def test_openai_request_event(monkeypatch, status):
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    from locust.contrib.oai import OpenAIClient

    from gevent.pywsgi import WSGIServer
    from openai import BadRequestError

    def application(environ, start_response):
        start_response("200 OK" if status == 200 else "400 Bad Request", [("Content-Type", "application/json")])
        return [b'{"usage":{"output_tokens":7}}' if status == 200 else b'{"error":{"message":"bad input"}}']

    events = []
    hook = EventHook()
    hook.add_listener(lambda **kwargs: events.append(kwargs))
    with WSGIServer(("127.0.0.1", 0), application, log=None) as server:
        server.start()
        with OpenAIClient(hook, user=None, base_url=f"http://127.0.0.1:{server.server_port}/v1") as sdk:
            if status == 400:
                with pytest.raises(BadRequestError):
                    sdk.responses.create(model="test", input="hello")
            else:
                sdk.responses.create(model="test", input="hello")

    (event,) = events
    assert event["name"] == "/v1/responses"
    assert event["response_length"] == (7 if status == 200 else 0)
    assert (event["exception"] is None) == (status == 200)
