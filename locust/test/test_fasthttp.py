from locust import FastHttpUser
from locust.contrib.fasthttp import ErrorResponse, FastHttpSession, FastRequest, FastResponse, _construct_basic_auth_str
from locust.exception import (
    CatchResponseError,
    InterruptTaskSet,
    LocustError,
    RescheduleTask,
    RescheduleTaskImmediately,
    ResponseError,
    StopTest,
    StopUser,
)
from locust.user import TaskSet, task
from locust.util.load_locustfile import is_user_class

import gzip
import random
import socket
import time
import zlib
from tempfile import NamedTemporaryFile
from unittest.mock import MagicMock, patch

import gevent
from gevent.pywsgi import WSGIServer
from gevent.server import StreamServer
from geventhttpclient._parser import HTTPParseError
from geventhttpclient.client import HTTPClientPool
from pyquery import PyQuery as pq

from .testcases import LocustTestCase, WebserverTestCase
from .util import create_tls_cert


class TestFastHttpSession(WebserverTestCase):
    def get_client(self):
        return FastHttpSession("http://127.0.0.1:%i" % self.port, self.environment.events.request, user=None)

    def test_nested_rename_request_restores_outer_name(self):
        client = self.get_client()
        with client.rename_request("outer"):
            client.get("/ultra_fast")
            with client.rename_request("inner"):
                client.get("/ultra_fast")
            client.get("/ultra_fast")
        self.assertEqual(2, self.runner.stats.get("outer", "GET").num_requests)
        self.assertEqual(1, self.runner.stats.get("inner", "GET").num_requests)
        self.assertNotIn(("/ultra_fast", "GET"), self.runner.stats.entries)
        self.assertIsNone(client.request_name)

    def test_nested_rename_request_restores_outer_name_on_exception(self):
        client = self.get_client()
        with client.rename_request("outer"):
            with self.assertRaises(ValueError):
                with client.rename_request("inner"):
                    raise ValueError("boom")
            client.get("/ultra_fast")
        self.assertEqual(1, self.runner.stats.get("outer", "GET").num_requests)
        self.assertIsNone(client.request_name)

    def test_params_dict_is_not_modified(self):
        s = self.get_client()
        params = {"arg": "hello"}
        r = s.get("/get_arg", params=params, other="extra")
        self.assertEqual("hello", r.text)
        self.assertEqual({"arg": "hello"}, params)

    def test_unknown_kwargs_are_still_sent_as_query_parameters(self):
        # backwards compatibility: geventhttpclient sends unknown keyword arguments as request parameters
        s = self.get_client()
        r = s.get("/get_arg", arg="from-kwarg")
        self.assertEqual("from-kwarg", r.text)

    def test_rename_request_restores_existing_name(self):
        client = self.get_client()
        client.request_name = "existing"
        with client.rename_request("temporary"):
            client.get("/ultra_fast")
        client.get("/ultra_fast")
        self.assertEqual(1, self.runner.stats.get("temporary", "GET").num_requests)
        self.assertEqual(1, self.runner.stats.get("existing", "GET").num_requests)
        self.assertEqual("existing", client.request_name)

    def test_rename_request_restores_existing_name_on_exception(self):
        client = self.get_client()
        client.request_name = "existing"
        with self.assertRaises(ValueError):
            with client.rename_request("temporary"):
                raise ValueError("boom")
        client.get("/ultra_fast")
        self.assertEqual(1, self.runner.stats.get("existing", "GET").num_requests)
        self.assertEqual("existing", client.request_name)

    def test_get(self):
        s = self.get_client()
        r = s.get("/ultra_fast")
        self.assertEqual(200, r.status_code)

    def test_connection_error(self):
        s = FastHttpSession("http://localhost:1", self.environment.events.request, user=None)
        r = s.get("/", headers={"X-Test-Headers": "hello"})
        self.assertEqual(r.status_code, 0)
        self.assertEqual(None, r.content)
        self.assertEqual(1, len(self.runner.stats.errors))
        self.assertTrue(isinstance(r.error, ConnectionRefusedError))
        self.assertTrue(isinstance(next(iter(self.runner.stats.errors.values())).error, ConnectionRefusedError))
        self.assertEqual(r.url, "http://localhost:1/")
        self.assertEqual(r.request.url, r.url)
        self.assertEqual(r.request.headers.get("X-Test-Headers", ""), "hello")

    def test_malformed_response_is_reported_as_failure(self):
        def handle(sock, address):
            sock.recv(4096)
            sock.sendall(b"HTTP/1.1 200 OK\r\nBad Header Name: x\r\nContent-Length: 0\r\n\r\n")
            sock.close()

        server = StreamServer(("127.0.0.1", 0), handle)
        server.start()
        s = FastHttpSession("http://127.0.0.1:%i" % server.server_port, self.environment.events.request, user=None)
        r = s.get("/")
        server.stop()
        self.assertEqual(r.status_code, 0)
        self.assertTrue(isinstance(r.error, HTTPParseError))
        self.assertEqual(1, self.runner.stats.get("/", "GET").num_requests)
        self.assertEqual(1, self.runner.stats.get("/", "GET").num_failures)

    def test_error_message(self):
        s = self.get_client()
        kwargs = {}

        def on_request(**kw):
            kwargs.update(kw)

        self.environment.events.request.add_listener(on_request)
        r = s.request("get", "/wrong_url", context={"foo": "bar"})
        self.assertIn("/wrong_url", str(kwargs["exception"]))
        self.assertIn(f"code={r.status_code}", str(kwargs["exception"]))
        self.assertDictEqual({"foo": "bar"}, kwargs["context"])

    def test_404(self):
        s = self.get_client()
        r = s.get("/does_not_exist")
        self.assertEqual(404, r.status_code)
        self.assertEqual(1, self.runner.stats.get("/does_not_exist", "GET").num_failures)

    def test_204(self):
        s = self.get_client()
        r = s.get("/status/204")
        self.assertEqual(204, r.status_code)
        self.assertEqual(1, self.runner.stats.get("/status/204", "GET").num_requests)
        self.assertEqual(0, self.runner.stats.get("/status/204", "GET").num_failures)
        self.assertEqual(r.url, "http://127.0.0.1:%i/status/204" % self.port)
        self.assertEqual(r.request.url, r.url)

    def test_streaming_response(self):
        """
        Test a request to an endpoint that returns a streaming response
        """
        s = self.get_client()
        r = s.get("/streaming/30")

        # verify that the time reported includes the download time of the whole streamed response
        self.assertGreater(self.runner.stats.get("/streaming/30", method="GET").avg_response_time, 250)
        self.runner.stats.clear_all()

        # verify that response time does NOT include whole download time, when using stream=True
        r = s.get("/streaming/30", stream=True)
        self.assertGreaterEqual(self.runner.stats.get("/streaming/30", method="GET").avg_response_time, 0)
        self.assertLess(self.runner.stats.get("/streaming/30", method="GET").avg_response_time, 250)

        # download the content of the streaming response (so we don't get an ugly exception in the log)
        _ = r.content

    def test_streaming_response_catch_response(self):
        """
        Test a request to an endpoint that returns a streaming response, and uses catch_response
        """
        s = self.get_client()

        with s.get("/streaming/30", stream=True, catch_response=True) as r:
            # typical usage of r when stream=True is to read the stream as desired,
            # with the possibility to "fail fast" when some things are read early on
            response_content = str(r.stream.read())
            r.failure("some error")

        self.assertRegex(response_content, "streaming response")

        stats = self.runner.stats.get("/streaming/30", "GET")
        self.assertEqual(1, stats.num_requests)
        self.assertEqual(1, stats.num_failures)

        # verify that response time does NOT include whole download time, when using stream=True
        self.assertGreaterEqual(stats.avg_response_time, 0)
        self.assertLess(stats.avg_response_time, 250)

    def test_iter_lines(self):
        session = self.get_client()

        url = "/streaming/10"

        response_mock = MagicMock()
        response_mock.iter_content = MagicMock(
            return_value=iter(
                [
                    b"<span>0</span>\n",
                    b"<span>1</span>\n",
                    b"<span>2</span>\n",
                    b"<span>3</span>\n",
                    b"<span>4</span>\n",
                    b"<span>5</span>\n",
                    b"<span>6</span>\n",
                    b"<span>7</span>\n",
                    b"<span>8</span>\n",
                    b"<span>9</span>\n",
                ]
            )
        )
        response_mock.raise_for_status = MagicMock()

        session.request = MagicMock(return_value=response_mock)

        lines = list(session.iter_lines(url, method="POST"))

        expected_lines = [f"<span>{i}</span>" for i in range(10)]

        self.assertEqual(lines, expected_lines)

        session.request.assert_called_once_with(
            "POST",
            url,
            stream=True,
        )

    def _iter_content_client(self, body, content_type="text/plain; charset=utf-8"):
        def application(environ, start_response):
            start_response("200 OK", [("Content-Type", content_type)])
            return [body]

        server = WSGIServer(("127.0.0.1", 0), application, log=None)
        server.start()
        self.addCleanup(server.stop)
        return FastHttpSession(f"http://127.0.0.1:{server.server_port}", self.environment.events.request, user=None)

    def test_iter_content_decodes_a_multibyte_character_split_between_reads(self):
        body = "héllo wörld é界😀".encode()
        client = self._iter_content_client(body)
        # one byte per read: every multi-byte character is split between two reads
        self.assertEqual(list(body.decode("utf-8")), list(client.get("/", stream=True).iter_content(chunk_size=1)))

    def test_iter_content_replaces_a_character_split_between_reads_when_the_rest_is_invalid(self):
        # the first byte of "é" is buffered by the decoder, then an invalid byte arrives
        body = "é".encode()[:1] + b"\xff"
        client = self._iter_content_client(body)
        chunks = list(client.get("/", stream=True).iter_content(chunk_size=1))
        self.assertEqual([str], [type(chunk) for chunk in chunks])
        # nothing disappears: the same text comes out as decoding the whole body at once
        self.assertEqual(body.decode("utf-8", errors="replace"), "".join(chunks))

    def test_iter_content_replaces_a_character_the_body_ends_in_the_middle_of(self):
        body = b"h" + "é".encode()[:-1]
        client = self._iter_content_client(body)
        self.assertEqual(["h", "\ufffd"], list(client.get("/", stream=True).iter_content(chunk_size=1)))

    def test_iter_content_decodes_with_the_charset_the_response_declares(self):
        body = "héllo".encode("latin-1")
        client = self._iter_content_client(body, content_type="text/plain; charset=latin-1")
        self.assertEqual("héllo", "".join(client.get("/", stream=True).iter_content(chunk_size=1)))

    def test_iter_content_hands_over_bytes_for_a_charset_python_does_not_know(self):
        body = b"\xe9"
        client = self._iter_content_client(body, content_type="text/plain; charset=bogus-charset")
        self.assertEqual([body], list(client.get("/", stream=True).iter_content(chunk_size=1024)))

    def test_slow_redirect(self):
        s = self.get_client()
        url = "/redirect?url=/redirect&delay=0.5"
        s.get(url)
        stats = self.runner.stats.get(url, method="GET")
        self.assertEqual(1, stats.num_requests)
        self.assertGreater(stats.avg_response_time, 500)

    def test_post_redirect(self):
        s = self.get_client()
        url = "/redirect"
        r = s.post(url)
        self.assertEqual(200, r.status_code)
        post_stats = self.runner.stats.get(url, method="POST")
        get_stats = self.runner.stats.get(url, method="GET")
        self.assertEqual(1, post_stats.num_requests)
        self.assertEqual(0, get_stats.num_requests)

    def test_allow_redirects_false_is_reset_when_the_request_raises(self):
        s = self.get_client()
        with patch.object(s.client, "urlopen", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                s.get("/redirect", allow_redirects=False)
        r = s.get("/redirect")
        self.assertEqual(200, r.status_code)
        self.assertNotIn("location", r.headers)

    def test_cookie(self):
        s = self.get_client()
        r = s.post("/set_cookie?name=testcookie&value=1337")
        self.assertEqual(200, r.status_code)
        r = s.get("/get_cookie?name=testcookie")
        self.assertEqual("1337", r.content.decode())
        self.assertEqual("1337", r.text)

    def test_head(self):
        s = self.get_client()
        r = s.head("/request_method")
        self.assertEqual(200, r.status_code)
        self.assertEqual("", r.content.decode())

    def test_delete(self):
        s = self.get_client()
        r = s.delete("/request_method")
        self.assertEqual(200, r.status_code)
        self.assertEqual("DELETE", r.content.decode())

    def test_patch(self):
        s = self.get_client()
        r = s.patch("/request_method")
        self.assertEqual(200, r.status_code)
        self.assertEqual("PATCH", r.content.decode())

    def test_options(self):
        s = self.get_client()
        r = s.options("/request_method")
        self.assertEqual(200, r.status_code)
        self.assertEqual("", r.content.decode())
        self.assertEqual(
            {"OPTIONS", "DELETE", "PUT", "GET", "POST", "HEAD", "PATCH"},
            set(r.headers["allow"].split(", ")),
        )

    def test_json_payload(self):
        s = self.get_client()
        r = s.post("/request_method", json={"foo": "bar"})
        self.assertEqual(200, r.status_code)
        self.assertEqual(r.request.body, '{"foo": "bar"}')
        self.assertEqual(r.request.headers.get("Content-Type"), "application/json")

    def test_dict_payload_sends_a_list_value_as_one_field_per_item(self):
        s = self.get_client()
        r = s.post("/post", data={"arg": ["hello", "world"], "page": 2})
        self.assertEqual(r.request.body, "arg=hello&arg=world&page=2")
        self.assertEqual(r.request.headers.get("Content-Type"), "application/x-www-form-urlencoded; charset=utf-8")
        # the server reads the first of the two arg fields
        self.assertEqual("hello", r.text)

    def test_list_of_pairs_payload_is_sent_as_a_form(self):
        cases = [
            ([("arg", "hello"), ("arg", "world"), ("page", 2)], "arg=hello&arg=world&page=2"),
            ((("arg", "hello"), ("page", 2)), "arg=hello&page=2"),
        ]
        for data, body in cases:
            with self.subTest(data=data):
                # a new client for each case, so a request that fails halfway can't leave the next one waiting
                r = self.get_client().post("/post", data=data)
                self.assertEqual(200, r.status_code)
                self.assertEqual(r.request.body, body)
                self.assertEqual(
                    r.request.headers.get("Content-Type"), "application/x-www-form-urlencoded; charset=utf-8"
                )
                self.assertEqual("hello", r.text)

    def test_form_payload_leaves_out_none_values(self):
        s = self.get_client()
        r = s.post("/post", data={"arg": None, "page": 2, "tags": ["a", None]})
        self.assertEqual(r.request.body, "page=2&tags=a")
        # the server gets no arg field at all, not the text "None"
        self.assertEqual("", r.text)

    def test_catch_response_fail_successful_request(self):
        s = self.get_client()
        with s.get("/ultra_fast", catch_response=True) as r:
            r.failure("nope")
        self.assertEqual(1, self.environment.stats.get("/ultra_fast", "GET").num_requests)
        self.assertEqual(1, self.environment.stats.get("/ultra_fast", "GET").num_failures)

    def test_catch_response_pass_failed_request(self):
        s = self.get_client()
        with s.get("/fail", catch_response=True) as r:
            r.success()
        self.assertEqual(1, self.environment.stats.total.num_requests)
        self.assertEqual(0, self.environment.stats.total.num_failures)

    def test_catch_response_multiple_failure_and_success(self):
        s = self.get_client()
        with s.get("/ultra_fast", catch_response=True) as r:
            r.failure("nope")
            r.success()
            r.failure("nooo")
            r.success()
        self.assertEqual(1, self.environment.stats.total.num_requests)
        self.assertEqual(0, self.environment.stats.total.num_failures)

    def test_catch_response_pass_failed_request_with_other_exception_within_block(self):
        class OtherException(Exception):
            pass

        s = self.get_client()
        try:
            with s.get("/fail", catch_response=True) as r:
                r.success()
                raise OtherException("wtf")
        except OtherException:
            pass
        else:
            self.fail("OtherException should have been raised")

        self.assertEqual(1, self.environment.stats.total.num_requests)
        self.assertEqual(0, self.environment.stats.total.num_failures)

    def test_catch_response_default_success(self):
        s = self.get_client()
        with s.get("/ultra_fast", catch_response=True):
            pass
        self.assertEqual(1, self.environment.stats.get("/ultra_fast", "GET").num_requests)
        self.assertEqual(0, self.environment.stats.get("/ultra_fast", "GET").num_failures)

    def test_catch_response_default_fail(self):
        s = self.get_client()
        with s.get("/fail", catch_response=True):
            pass
        self.assertEqual(1, self.environment.stats.total.num_requests)
        self.assertEqual(1, self.environment.stats.total.num_failures)

    def test_error_message_with_name_replacement(self):
        s = self.get_client()
        kwargs = {}

        def on_request(**kw):
            self.assertIsNotNone(kw["exception"])
            kwargs.update(kw)

        self.environment.events.request.add_listener(on_request)
        before_request = time.time()
        s.request("get", "/wrong_url/01", name="replaced_url_name", context={"foo": "bar"})
        after_request = time.time()
        # self.assertIn("for url: replaced_url_name", str(kwargs["exception"])) # this is actually broken for FastHttpUser right now...
        self.assertAlmostEqual(before_request, kwargs["start_time"], delta=0.01)
        self.assertAlmostEqual(after_request, kwargs["start_time"] + kwargs["response_time"] / 1000, delta=0.01)
        self.assertEqual(s.base_url + "/wrong_url/01", kwargs["url"])  # url is unaffected by name
        self.assertDictEqual({"foo": "bar"}, kwargs["context"])

    def test_custom_ssl_context_fail_with_bad_context(self):
        """
        Test FastHttpSession with a custom SSLContext factory that will fail as
        we can not set verify_mode to CERT_NONE when check_hostname is enabled
        """

        def create_custom_context():
            context = gevent.ssl.create_default_context()
            context.check_hostname = True
            context.verify_mode = gevent.ssl.CERT_NONE
            return context

        s = FastHttpSession(
            "https://127.0.0.1:%i" % self.port,
            self.environment.events.request,
            ssl_context_factory=create_custom_context,
            user=None,
        )
        with self.assertRaises(ValueError) as e:
            s.get("/")
        self.assertEqual(e.exception.args, ("Cannot set verify_mode to CERT_NONE when check_hostname is enabled.",))

    def test_custom_ssl_context_passed_correct_to_client_pool(self):
        """
        Test FastHttpSession with a custom SSLContext factory with a options.name
        that will be passed correctly to the ClientPool. It will also test a 2nd
        factory which is not the correct one.
        """

        def custom_ssl_context():
            context = gevent.ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = gevent.ssl.CERT_NONE
            context.options.name = "FAKEOPTION"
            return context

        def custom_context_with_wrong_option():
            context = gevent.ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = gevent.ssl.CERT_NONE
            context.options.name = "OPTIONFAKED"
            return context

        s = FastHttpSession(
            "https://127.0.0.1:%i" % self.port,
            self.environment.events.request,
            ssl_context_factory=custom_ssl_context,
            user=None,
        )
        self.assertEqual(s.client.clientpool.client_args["ssl_context_factory"], custom_ssl_context)
        self.assertNotEqual(s.client.clientpool.client_args["ssl_context_factory"], custom_context_with_wrong_option)

    def test_response_ok(self):
        client = self.get_client()
        self.assertTrue(client.get("/ultra_fast").ok)
        self.assertFalse(client.get("/fail").ok)

        error_resp = ErrorResponse(FastRequest("GET", "http://127.0.0.1/"), ConnectionError("boom"))
        self.assertEqual(0, error_resp.status_code)
        self.assertFalse(error_resp.ok)

        empty_resp = FastResponse(MagicMock(), request=FastRequest("GET", "http://127.0.0.1/"))
        empty_resp._response = None
        self.assertEqual(0, empty_resp.status_code)
        self.assertFalse(empty_resp.ok)

        failed_client = FastHttpSession("http://127.0.0.1:1", self.environment.events.request, user=None)
        with failed_client.get("/", catch_response=True) as resp:
            self.assertFalse(resp.ok)


class TestRequestStatsWithWebserver(WebserverTestCase):
    def test_request_stats_content_length(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        locust.client.get("/ultra_fast")
        self.assertEqual(
            self.runner.stats.get("/ultra_fast", "GET").avg_content_length, len("This is an ultra fast response")
        )
        locust.client.get("/ultra_fast")
        self.assertEqual(
            self.runner.stats.get("/ultra_fast", "GET").avg_content_length, len("This is an ultra fast response")
        )

    def test_request_stats_no_content_length(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        l = MyUser(self.environment)
        path = "/no_content_length"
        l.client.get(path)
        self.assertEqual(
            self.runner.stats.get(path, "GET").avg_content_length,
            len("This response does not have content-length in the header"),
        )

    def test_request_stats_no_content_length_streaming(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        l = MyUser(self.environment)
        path = "/no_content_length"
        l.client.get(path, stream=True)
        self.assertEqual(0, self.runner.stats.get(path, "GET").avg_content_length)

    def test_request_stats_named_endpoint(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        locust.client.get("/ultra_fast", name="my_custom_name")
        self.assertEqual(1, self.runner.stats.get("my_custom_name", "GET").num_requests)

    def test_request_stats_named_endpoint_request_name(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        self.assertIsNone(locust.client.request_name)
        locust.client.request_name = "my_custom_name_1"
        locust.client.get("/ultra_fast")
        locust.client.get("/ultra_fast")
        self.assertEqual(2, self.runner.stats.get("my_custom_name_1", "GET").num_requests)
        self.assertNotIn(("/ultra_fast", "GET"), self.runner.stats.entries)
        locust.client.request_name = None
        locust.client.get("/ultra_fast")
        self.assertEqual(1, self.runner.stats.get("/ultra_fast", "GET").num_requests)

    def test_request_stats_named_endpoint_rename_request(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        with locust.client.rename_request("my_custom_name_3"):
            locust.client.get("/ultra_fast")
            locust.client.post("/post", json={"a": 1})
        self.assertEqual(1, self.runner.stats.get("my_custom_name_3", "GET").num_requests)
        self.assertEqual(1, self.runner.stats.get("my_custom_name_3", "POST").num_requests)
        # outside the with-block, requests are named after their URL again
        self.assertIsNone(locust.client.request_name)
        locust.client.get("/ultra_fast")
        self.assertEqual(1, self.runner.stats.get("/ultra_fast", "GET").num_requests)

    def test_rename_request_resets_name_on_exception(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        with self.assertRaises(ValueError):
            with locust.client.rename_request("my_custom_name_4"):
                raise ValueError("boom")
        self.assertIsNone(locust.client.request_name)

    def test_rename_request_with_catch_response(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        with locust.client.rename_request("my_custom_name_5"):
            with locust.client.get("/ultra_fast", catch_response=True) as response:
                response.failure("nope")
        self.assertEqual(1, self.runner.stats.get("my_custom_name_5", "GET").num_failures)

    def test_name_argument_takes_precedence_over_request_name(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        with locust.client.rename_request("group_name"):
            locust.client.get("/ultra_fast", name="explicit_name")
        self.assertEqual(1, self.runner.stats.get("explicit_name", "GET").num_requests)
        self.assertNotIn(("group_name", "GET"), self.runner.stats.entries)

    def test_request_stats_query_variables(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        locust.client.get("/ultra_fast?query=1")
        self.assertEqual(1, self.runner.stats.get("/ultra_fast?query=1", "GET").num_requests)

    def test_request_stats_put(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        locust.client.put("/put")
        self.assertEqual(1, self.runner.stats.get("/put", "PUT").num_requests)

    def test_request_connection_error(self):
        class MyUser(FastHttpUser):
            host = "http://localhost:1"

        locust = MyUser(self.environment)
        response = locust.client.get("/")
        self.assertEqual(response.status_code, 0)
        self.assertEqual(1, self.runner.stats.get("/", "GET").num_failures)
        self.assertEqual(1, self.runner.stats.get("/", "GET").num_requests)


class TestFastHttpUserClass(WebserverTestCase):
    def test_is_abstract(self):
        self.assertTrue(FastHttpUser.abstract)
        self.assertFalse(is_user_class(FastHttpUser))

    def test_class_context(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

            def context(self):
                return {"user": self.username}

        kwargs = {}

        def on_request(**kw):
            kwargs.update(kw)

        self.environment.events.request.add_listener(on_request)
        user = MyUser(self.environment)
        user.username = "foo"
        user.client.request("get", "/request_method")
        self.assertDictEqual({"user": "foo"}, kwargs["context"])
        self.assertEqual("GET", kwargs["response"].text)
        user.client.request("get", "/request_method", context={"user": "bar"})
        self.assertDictEqual({"user": "bar"}, kwargs["context"])

    def test_get_request(self):
        self.response = ""

        def t1(l):
            self.response = l.client.get("/ultra_fast")

        class MyUser(FastHttpUser):
            tasks = [t1]
            host = "http://127.0.0.1:%i" % self.port

        my_locust = MyUser(self.environment)
        t1(my_locust)
        self.assertEqual(self.response.text, "This is an ultra fast response")

    def test_client_request_headers(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        r = locust.client.get("/request_header_test", headers={"X-Header-Test": "hello"})
        self.assertEqual("hello", r.text)
        self.assertEqual("hello", r.headers.get("X-Header-Test"))
        self.assertEqual("hello", r.request.headers.get("X-Header-Test"))

    def test_client_request_does_not_modify_the_given_headers(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        headers = {"X-Header-Test": "hello"}
        r = locust.client.get("/request_header_test", headers=headers)
        self.assertEqual("hello", r.text)
        self.assertEqual({"X-Header-Test": "hello"}, headers)

    def test_client_leaves_out_headers_set_to_none(self):
        # Like HttpSession, a header set to None is not sent, also when it overrides a default header
        def application(environ, start_response):
            sent = sorted(f"{key}={value}" for key, value in environ.items() if key.startswith("HTTP_X_"))
            start_response("200 OK", [("Content-Type", "text/plain")])
            return ["\n".join(sent).encode()]

        server = WSGIServer(("127.0.0.1", 0), application, log=None)
        server.start()
        self.addCleanup(server.stop)

        class MyUser(FastHttpUser):
            host = f"http://127.0.0.1:{server.server_port}"
            default_headers = {"X-Default": "kept", "X-Dropped-Default": "dropped"}

        locust = MyUser(self.environment)
        r = locust.client.get("/", headers={"X-Given": "kept", "X-None": None, "X-Dropped-Default": None})
        self.assertEqual("HTTP_X_DEFAULT=kept\nHTTP_X_GIVEN=kept", r.text)

    def test_client_get(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        self.assertEqual("GET", locust.client.get("/request_method").text)

    def test_client_get_absolute_url(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        self.assertEqual("GET", locust.client.get("http://127.0.0.1:%i/request_method" % self.port).text)

    def _get_echo_target(self, url):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        events = []
        self.environment.events.request.add_listener(lambda **kw: events.append(kw))
        response = MyUser(self.environment).client.get(url)
        self.assertEqual(1, len(events))
        self.assertIsNone(events[0]["exception"])
        return response.json()

    def test_client_get_space_in_path_is_percent_encoded(self):
        self.assertEqual("/echo_target/a b", self._get_echo_target("/echo_target/a b")["path"])

    def test_client_get_space_in_query_is_percent_encoded(self):
        target = self._get_echo_target("/echo_target/x?q=a b")
        self.assertEqual("/echo_target/x", target["path"])
        self.assertEqual("q=a%20b", target["query_string"])

    def test_client_get_non_ascii_path_is_utf8_percent_encoded(self):
        self.assertEqual("/echo_target/über", self._get_echo_target("/echo_target/über")["path"])

    def test_client_get_percent_encoded_url_is_sent_unchanged(self):
        self.assertEqual("/echo_target/a b", self._get_echo_target("/echo_target/a%20b")["path"])
        # a literal "%20" in the path is sent as %2520 and must not be encoded a second time
        self.assertEqual("/echo_target/a%20b", self._get_echo_target("/echo_target/a%2520b")["path"])
        self.assertEqual("q=a%20b", self._get_echo_target("/echo_target/x?q=a%20b")["query_string"])

    def test_client_post(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        self.assertEqual("POST", locust.client.post("/request_method", {"arg": "hello world"}).text)
        self.assertEqual("hello world", locust.client.post("/post", {"arg": "hello world"}).text)

    def test_client_put(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        self.assertEqual("PUT", locust.client.put("/request_method", {"arg": "hello world"}).text)
        self.assertEqual("hello world", locust.client.put("/put", {"arg": "hello world"}).text)

    def test_client_delete(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        self.assertEqual("DELETE", locust.client.delete("/request_method").text)
        self.assertEqual(200, locust.client.delete("/request_method").status_code)

    def test_client_head(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        self.assertEqual(200, locust.client.head("/request_method").status_code)

    def test_complex_content_type(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)

        self.assertEqual("stuff", locust.client.get("/content_type_missing_charset").text)
        self.assertEqual("stuff", locust.client.get("/content_type_regular").text)
        self.assertEqual("stuff", locust.client.get("/content_type_with_extra_stuff").text)

    def test_log_request_name_argument(self):
        self.response = ""

        class MyUser(FastHttpUser):
            tasks = []
            host = "http://127.0.0.1:%i" % self.port

            @task()
            def t1(l):
                self.response = l.client.get("/ultra_fast", name="new name!")

        my_locust = MyUser(self.environment)
        my_locust.t1()

        self.assertEqual(1, self.runner.stats.get("new name!", "GET").num_requests)
        self.assertEqual(0, self.runner.stats.get("/ultra_fast", "GET").num_requests)

    def test_redirect_url_original_path_as_name(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        l = MyUser(self.environment)
        l.client.get("/redirect")

        self.assertEqual(1, len(self.runner.stats.entries))
        self.assertEqual(1, self.runner.stats.get("/redirect", "GET").num_requests)
        self.assertEqual(0, self.runner.stats.get("/ultra_fast", "GET").num_requests)

    def test_network_timeout_setting(self):
        class MyUser(FastHttpUser):
            network_timeout = 0.5
            host = "http://127.0.0.1:%i" % self.port

        l = MyUser(self.environment)

        timeout = gevent.Timeout(
            seconds=0.6,
            exception=AssertionError(
                "Request took longer than 0.6 even though FastHttpUser.network_timeout was set to 0.5"
            ),
        )
        timeout.start()
        r = l.client.get("/redirect?url=/redirect&delay=5.0")
        timeout.cancel()

        self.assertTrue(isinstance(r.error.original, socket.timeout))
        self.assertEqual(1, self.runner.stats.get("/redirect?url=/redirect&delay=5.0", "GET").num_failures)

    def test_max_redirect_setting(self):
        class MyUser(FastHttpUser):
            max_redirects = 0
            host = "http://127.0.0.1:%i" % self.port

        l = MyUser(self.environment)
        response = l.client.get("/redirect")
        self.assertEqual(302, response.status_code)
        self.assertTrue(response.headers["location"].endswith("/ultra_fast"))  # type: ignore
        self.assertEqual(1, self.runner.stats.get("/redirect", "GET").num_requests)
        self.assertEqual(0, self.runner.stats.get("/redirect", "GET").num_failures)
        self.assertEqual(0, self.runner.stats.get("/ultra_fast", "GET").num_requests)

    def test_allow_redirects_override(self):
        class MyLocust(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        l = MyLocust(self.environment)
        resp = l.client.get("/redirect", allow_redirects=False)
        self.assertTrue(resp.headers["location"].endswith("/ultra_fast"))
        resp = l.client.get("/redirect")  # ensure redirect still works
        self.assertFalse("location" in resp.headers)

    def test_iter_lines_preserves_utf8_across_read_boundaries(self):
        payloads = {
            "two_byte_split": b"a" * 1023 + "é\n".encode(),
            "three_byte_split_first": b"a" * 1023 + "界\n".encode(),
            "three_byte_split_second": b"a" * 1022 + "界\n".encode(),
            "four_byte_split_first": b"a" * 1023 + "😀\n".encode(),
            "four_byte_split_second": b"a" * 1022 + "😀\n".encode(),
            "four_byte_split_third": b"a" * 1021 + "😀\n".encode(),
            "aligned": b"a" * 1024 + "é\n".encode(),
            "ascii": b"first\nsecond\n",
            "crlf_boundary": b"a" * 1023 + b"\r\nlast\r\n",
            "final_line": "first\né".encode(),
            "empty": b"",
            "invalid": b"first\na\xffb\n",
            "truncated": b"last\xe2\x82",
        }

        def application(environ, start_response):
            body = payloads[environ["PATH_INFO"].lstrip("/")]
            start_response("200 OK", [("Content-Type", "text/plain; charset=utf-8")])
            return [body]

        server = WSGIServer(("127.0.0.1", 0), application, log=None)
        server.start()
        self.addCleanup(server.stop)

        class StreamingUser(FastHttpUser):
            host = f"http://127.0.0.1:{server.server_port}"

        client = StreamingUser(self.environment).client
        events = []
        self.environment.events.request.add_listener(lambda **kwargs: events.append(kwargs))
        for name, body in payloads.items():
            with self.subTest(name=name):
                events.clear()
                lines = list(client.iter_lines(f"/{name}"))
                expected = body.decode("utf-8", errors="replace").split("\n")
                if expected[-1] == "":
                    expected.pop()
                self.assertEqual(expected, lines)
                self.assertEqual(1, len(events))
                self.assertIsNone(events[0]["exception"])
                stats = self.runner.stats.get(f"/{name}", "GET")
                self.assertEqual(1, stats.num_requests)
                self.assertEqual(0, stats.num_failures)

    def test_iter_lines_and_iter_content_decompress_encoded_responses(self):
        import brotli  # geventhttpclient uses it to decompress "br" responses

        # Random ids keep the compressed body far larger than one 1024-byte read
        rng = random.Random(0)
        body = "".join(f'{{"n": {i}, "id": "{rng.getrandbits(64):016x}", "text": "é界😀"}}\n' for i in range(1000))
        body = body.encode()
        raw_deflate = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        encoded = {
            "identity": (None, body),
            "gzip": ("gzip", gzip.compress(body)),
            "deflate": ("deflate", zlib.compress(body)),
            "raw_deflate": ("deflate", raw_deflate.compress(body) + raw_deflate.flush()),
            "br": ("br", brotli.compress(body)),
        }

        def application(environ, start_response):
            content_encoding, data = encoded[environ["PATH_INFO"].lstrip("/")]
            headers = [("Content-Type", "application/x-ndjson")]
            if content_encoding:
                headers.append(("Content-Encoding", content_encoding))
            start_response("200 OK", headers)
            return [data]

        server = WSGIServer(("127.0.0.1", 0), application, log=None)
        server.start()
        self.addCleanup(server.stop)

        class StreamingUser(FastHttpUser):
            host = f"http://127.0.0.1:{server.server_port}"

        client = StreamingUser(self.environment).client
        for name, (_, data) in encoded.items():
            with self.subTest(name=name):
                self.assertGreater(len(data), 4096)
                lines = list(client.iter_lines(f"/{name}"))
                self.assertEqual(body.decode().split("\n")[:-1], lines)
                response = client.get(f"/{name}", stream=True)
                self.assertEqual(body, b"".join(response.iter_content(decode_content=False)))

    def test_slow_redirect(self):
        s = FastHttpSession("http://127.0.0.1:%i" % self.port, self.environment.events.request, user=None)
        url = "/redirect?url=/redirect&delay=0.5"
        s.get(url)
        stats = self.runner.stats.get(url, method="GET")
        self.assertEqual(1, stats.num_requests)
        self.assertGreater(stats.avg_response_time, 500)

    def test_bytes_urls_reach_the_http_server(self):
        # as with HttpSession (#3588)
        for suffix in ("/ultra_fast", "/echo_target/café?q=hello", "/ultra_fast?query=value"):
            for absolute in (False, True):
                with self.subTest(suffix=suffix, absolute=absolute):
                    s = FastHttpSession("http://127.0.0.1:%i" % self.port, self.environment.events.request, user=None)
                    url = s.base_url + suffix if absolute else suffix
                    response = s.get(url.encode("utf-8"))
                    self.assertEqual(200, response.status_code)
                    if "echo_target" in suffix:
                        self.assertEqual("/echo_target/café", response.json()["path"])
                    stats = self.runner.stats.get(url, "GET")
                    self.assertEqual(1, stats.num_requests)
                    self.assertEqual(0, stats.num_failures)

    def test_client_basic_auth(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        class MyAuthorizedUser(FastHttpUser):
            host = "http://locust:menace@127.0.0.1:%i" % self.port

        class MyUnauthorizedUser(FastHttpUser):
            host = "http://locust:wrong@127.0.0.1:%i" % self.port

        locust = MyUser(self.environment)
        unauthorized = MyUnauthorizedUser(self.environment)
        authorized = MyAuthorizedUser(self.environment)
        response = authorized.client.get("/basic_auth")
        self.assertEqual(200, response.status_code)
        self.assertEqual("Authorized", response.text)
        self.assertEqual(401, locust.client.get("/basic_auth").status_code)
        self.assertEqual(401, unauthorized.client.get("/basic_auth").status_code)

    def test_client_basic_auth_percent_encoded_credentials(self):
        class MyAuthorizedUser(FastHttpUser):
            host = f"http://loc%75st:men%61ce@127.0.0.1:{self.port}"

        authorized = MyAuthorizedUser(self.environment)
        response = authorized.client.get("/basic_auth")
        self.assertEqual(200, response.status_code)
        self.assertEqual("Authorized", response.text)

    def test_client_basic_auth_credentials_are_unquoted(self):
        class MyUser(FastHttpUser):
            host = "http://locust:p%40ss%2Fword@example.com"

        locust = MyUser(self.environment)
        self.assertEqual("http://example.com", locust.client.base_url)
        self.assertEqual(_construct_basic_auth_str("locust", "p@ss/word"), locust.client.auth_header)

    def test_client_basic_auth_blank_username_or_password(self):
        for username, password in (("apikey", ""), ("", "token")):

            class MyUser(FastHttpUser):
                host = f"http://{username}:{password}@example.com"

            locust = MyUser(self.environment)
            self.assertEqual("http://example.com", locust.client.base_url)
            self.assertEqual(_construct_basic_auth_str(username, password), locust.client.auth_header)

    def test_client_basic_auth_ipv6_host(self):
        class MyUser(FastHttpUser):
            host = "http://locust:menace@[::1]:8089/base"

        locust = MyUser(self.environment)
        self.assertEqual("http://[::1]:8089/base", locust.client.base_url)

    def test_shared_client_pool(self):
        shared_client_pool = HTTPClientPool(concurrency=1)

        class MyUserA(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port
            client_pool = shared_client_pool

        class MyUserB(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port
            client_pool = shared_client_pool

        user_a = MyUserA(self.environment)
        user_b = MyUserB(self.environment)

        user_a.client.get("/ultra_fast")
        user_b.client.get("/ultra_fast")
        user_b.client.get("/ultra_fast")
        user_a.client.get("/ultra_fast")

        self.assertEqual(1, self.connections_count)
        self.assertEqual(4, self.requests_count)

    def test_client_pool_per_user_instance(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        user_a = MyUser(self.environment)
        user_b = MyUser(self.environment)

        user_a.client.get("/ultra_fast")
        user_b.client.get("/ultra_fast")
        user_b.client.get("/ultra_fast")
        user_a.client.get("/ultra_fast")

        self.assertEqual(2, self.connections_count)
        self.assertEqual(4, self.requests_count)

    def test_client_pool_concurrency(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

            @task
            def t(self):
                def concurrent_request(url):
                    response = self.client.get(url)
                    assert response.status_code == 200

                pool = gevent.pool.Pool()
                urls = ["/slow?delay=0.2"] * 20  # these urls are all the same, but they could be different
                for url in urls:
                    pool.spawn(concurrent_request, url)
                pool.join()

        user = MyUser(self.environment)
        before_requests = time.time()
        user.t()
        after_requests = time.time()
        expected_delta = 0.4  # 20 requests with concurrency 10 and response time 0.2
        self.assertAlmostEqual(before_requests + expected_delta, after_requests, delta=0.1)


class TestFastHttpCatchResponse(WebserverTestCase):
    def setUp(self):
        super().setUp()

        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port

        self.user = MyUser(self.environment)

        self.num_failures = 0
        self.num_success = 0

        def on_request(exception, **kwargs):
            if exception:
                self.num_failures += 1
                self.last_failure_exception = exception
            else:
                self.num_success += 1

        self.environment.events.request.add_listener(on_request)

    def test_catch_response(self):
        self.assertEqual(500, self.user.client.get("/fail").status_code)
        self.assertEqual(1, self.num_failures)
        self.assertEqual(0, self.num_success)

        with self.user.client.get("/ultra_fast", catch_response=True) as response:
            pass
        self.assertEqual(1, self.num_failures)
        self.assertEqual(1, self.num_success)
        self.assertIn("ultra fast", str(response.content))

        with self.user.client.get("/ultra_fast", catch_response=True) as response:
            raise ResponseError("Not working")

        self.assertEqual(2, self.num_failures)
        self.assertEqual(1, self.num_success)

    def test_catch_response_http_fail(self):
        with self.user.client.get("/fail", catch_response=True):
            pass
        self.assertEqual(1, self.num_failures)
        self.assertEqual(0, self.num_success)

    def test_catch_response_http_manual_fail(self):
        with self.user.client.get("/ultra_fast", catch_response=True) as response:
            response.failure("Haha!")
        self.assertEqual(1, self.num_failures)
        self.assertEqual(0, self.num_success)
        self.assertTrue(
            isinstance(self.last_failure_exception, CatchResponseError),
            "Failure event handler should have been passed a CatchResponseError instance",
        )

    def test_catch_response_http_manual_success(self):
        with self.user.client.get("/fail", catch_response=True) as response:
            response.success()
        self.assertEqual(0, self.num_failures)
        self.assertEqual(1, self.num_success)

    def test_catch_response_allow_404(self):
        with self.user.client.get("/does/not/exist", catch_response=True) as response:
            self.assertEqual(404, response.status_code)
            if response.status_code == 404:
                response.success()
        self.assertEqual(0, self.num_failures)
        self.assertEqual(1, self.num_success)

    def test_interrupt_taskset_with_catch_response(self):
        class MyTaskSet(TaskSet):
            @task
            def interrupted_task(self):
                with self.client.get("/ultra_fast", catch_response=True):
                    raise InterruptTaskSet()

        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:%i" % self.port
            tasks = [MyTaskSet]

        l = MyUser(self.environment)
        ts = MyTaskSet(l)
        self.assertRaises(InterruptTaskSet, lambda: ts.interrupted_task())
        self.assertEqual(0, self.num_failures)
        self.assertEqual(0, self.num_success)

    def test_catch_response_connection_error_success(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:1"

        l = MyUser(self.environment)
        with l.client.get("/", catch_response=True) as r:
            self.assertEqual(r.status_code, 0)
            self.assertEqual(None, r.content)
            r.success()
        self.assertEqual(1, self.num_success)
        self.assertEqual(0, self.num_failures)

    def test_catch_response_connection_error_fail(self):
        class MyUser(FastHttpUser):
            host = "http://127.0.0.1:1"

        l = MyUser(self.environment)
        with l.client.get("/", catch_response=True) as r:
            self.assertEqual(r.status_code, 0)
            self.assertEqual(None, r.content)
            r.failure("Manual fail")
        self.assertEqual(0, self.num_success)
        self.assertEqual(1, self.num_failures)

    def test_catch_response_missing_with_block(self):
        # incorrect usage, missing with-block
        r = self.user.client.get("/fail", catch_response=True)
        self.assertRaises(LocustError, r.success)
        self.assertRaises(LocustError, r.failure, "")

    def test_missing_catch_response_true(self):
        # incorrect usage, missing catch_response=True
        def missing_catch_response():
            with self.user.client.get("/fail") as resp:
                resp.success()

        self.assertRaises(LocustError, missing_catch_response)

    def test_rest_success(self):
        self.last_failure_exception = None
        with self.user.rest("POST", "/rest", json={"foo": "bar"}) as response:
            assert response.js["foo"] == "bar"

        self.assertEqual(0, self.num_failures)
        self.assertEqual(1, self.num_success)

    def test_rest_fail(self):
        with self.user.rest("POST", "/rest", json={"foo": "bar"}) as response:
            assert response.js["foo"] == "NOPE"

        self.assertTrue(
            isinstance(self.last_failure_exception, CatchResponseError),
            "Failure event handler should have been passed a CatchResponseError instance",
        )
        self.assertEqual(1, self.num_failures)
        self.assertEqual(0, self.num_success)

    def test_rest_fail_with_non_string_assertion_message(self):
        # e.g. `assert response.js["foo"] == "NOPE", response.js` in a locustfile (not rewritten by pytest)
        with self.user.rest("POST", "/rest", json={"foo": "bar"}) as response:
            raise AssertionError(response.js)

        self.assertEqual("{'foo': 'bar'}", str(self.last_failure_exception))
        self.assertEqual(1, self.num_failures)
        self.assertEqual(0, self.num_success)

    def test_rest_does_not_catch_task_control_exceptions(self):
        for exception_type in (StopUser, StopTest, RescheduleTask, RescheduleTaskImmediately, InterruptTaskSet):
            with self.subTest(exception_type=exception_type.__name__):
                with self.assertRaises(exception_type):
                    with self.user.rest("POST", "/rest", json={"foo": "bar"}):
                        raise exception_type()

        self.assertEqual(0, self.num_failures)

    def test_catch_response_exception_in_with_block_is_reported_and_raised(self):
        with self.assertRaises(AssertionError):
            with self.user.client.get("/ultra_fast", catch_response=True) as response:
                assert response.text == "NOPE", "unexpected body"

        self.assertEqual(1, self.num_failures)
        self.assertEqual(0, self.num_success)
        self.assertIsInstance(self.last_failure_exception, AssertionError)

    def test_catch_response_task_control_exception_discards_sample(self):
        # existing behaviour, unlike other exceptions: no sample is reported
        for exception_type in (StopUser, StopTest, RescheduleTask, RescheduleTaskImmediately, InterruptTaskSet):
            with self.subTest(exception_type=exception_type.__name__):
                with self.assertRaises(exception_type):
                    with self.user.client.get("/ultra_fast", catch_response=True):
                        raise exception_type()

        self.assertEqual(0, self.num_success)
        self.assertEqual(0, self.num_failures)

    def test_rest_does_not_modify_the_given_headers(self):
        headers = {"X-Header-Test": "hello"}
        with self.user.rest("POST", "/rest", json={"foo": "bar"}, headers=headers) as response:
            assert response.js["foo"] == "bar"
            self.assertEqual("hello", response.request.headers.get("X-Header-Test"))
            self.assertEqual("application/json", response.request.headers.get("Content-Type"))

        self.assertEqual({"X-Header-Test": "hello"}, headers)
        self.assertEqual(0, self.num_failures)
        self.assertEqual(1, self.num_success)


class TestFastHttpSsl(LocustTestCase):
    def setUp(self):
        super().setUp()
        tls_cert, tls_key = create_tls_cert("127.0.0.1")
        self.tls_cert_file = NamedTemporaryFile()
        self.tls_key_file = NamedTemporaryFile()
        with open(self.tls_cert_file.name, "w") as f:
            f.write(tls_cert.decode())
        with open(self.tls_key_file.name, "w") as f:
            f.write(tls_key.decode())

        self.web_ui = self.environment.create_web_ui(
            "127.0.0.1",
            0,
            tls_cert=self.tls_cert_file.name,
            tls_key=self.tls_key_file.name,
        )
        gevent.sleep(0.01)
        self.web_port = self.web_ui.server.server_port

    def tearDown(self):
        super().tearDown()
        self.web_ui.stop()

    def test_ssl_request_insecure(self):
        s = FastHttpSession(
            "https://127.0.0.1:%i" % self.web_port, self.environment.events.request, insecure=True, user=None
        )
        response = s.get("/")
        d = pq(response.content.decode("utf-8"))

        self.assertEqual(200, response.status_code)
        self.assertIn('"users": null', str(d))
