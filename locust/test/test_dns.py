import pytest

pytest.importorskip("dns")

from locust.contrib.dns import DNSClient
from locust.event import EventHook

import dns.message


def test_refused_connection_is_reported_as_a_failed_request():
    requests = []
    request_event = EventHook()
    request_event.add_listener(lambda **kwargs: requests.append(kwargs))

    response = DNSClient(request_event).tcp(dns.message.make_query("example.com", "A"), "127.0.0.1", port=1, timeout=1)

    assert response is None
    assert len(requests) == 1
    assert requests[0]["name"] == "tcp"
    assert isinstance(requests[0]["exception"], ConnectionRefusedError)
