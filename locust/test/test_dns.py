import socket
import unittest
from unittest import mock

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
        with mock.patch("dns.query.tcp", side_effect=ConnectionRefusedError("refused")):
            response = self.client.tcp(self.message, "127.0.0.1")

        self.assertIsNone(response)
        self.assertEqual(1, len(self.requests))
        self.assertEqual("DNS", self.requests[0]["request_type"])
        self.assertEqual("tcp", self.requests[0]["name"])
        self.assertIsInstance(self.requests[0]["exception"], ConnectionRefusedError)

    def test_https_error_status_is_reported_as_failure(self):
        # dns.query.https raises a plain ValueError for these
        with mock.patch("dns.query.https", side_effect=ValueError("responded with status code 503")):
            response = self.client.https(self.message, "127.0.0.1")

        self.assertIsNone(response)
        self.assertEqual(1, len(self.requests))
        self.assertIsInstance(self.requests[0]["exception"], ValueError)

    def test_wrong_arguments_are_raised(self):
        with self.assertRaises(TypeError):
            self.client.tcp(self.message, "127.0.0.1", unknown_argument=1)

        self.assertEqual([], self.requests)

    def test_timeout_is_reported_as_failure(self):
        # nothing ever answers on this socket
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            response = self.client.udp(self.message, "127.0.0.1", port=sock.getsockname()[1], timeout=0.1)

        self.assertIsNone(response)
        self.assertEqual(1, len(self.requests))
        self.assertIsInstance(self.requests[0]["exception"], dns.exception.Timeout)
