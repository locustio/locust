import socket
import unittest

import pytest

pytest.importorskip("dns")

from locust.contrib.dns import DNSClient
from locust.event import EventHook

import dns.exception
import dns.message
import dns.rdatatype


class TestDNSClient(unittest.TestCase):
    def setUp(self):
        self.requests = []
        request_event = EventHook()
        request_event.add_listener(lambda **kwargs: self.requests.append(kwargs))
        self.client = DNSClient(request_event)
        self.message = dns.message.make_query("example.com", dns.rdatatype.A)

    def test_refused_connection_is_reported_as_failure(self):
        # a bound socket that does not listen refuses connections, and no other process can take its port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            response = self.client.tcp(self.message, "127.0.0.1", port=sock.getsockname()[1], timeout=5)

        self.assertIsNone(response)
        self.assertEqual(1, len(self.requests))
        self.assertEqual("DNS", self.requests[0]["request_type"])
        self.assertEqual("tcp", self.requests[0]["name"])
        self.assertIsInstance(self.requests[0]["exception"], ConnectionRefusedError)

    def test_timeout_is_reported_as_failure(self):
        # nothing ever answers on this socket
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            response = self.client.udp(self.message, "127.0.0.1", port=sock.getsockname()[1], timeout=0.1)

        self.assertIsNone(response)
        self.assertEqual(1, len(self.requests))
        self.assertIsInstance(self.requests[0]["exception"], dns.exception.Timeout)
