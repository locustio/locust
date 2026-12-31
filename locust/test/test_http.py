from locust.clients import HttpSession
from locust.exception import (
    CatchResponseError,
    InterruptTaskSet,
    LocustError,
    RescheduleTask,
    RescheduleTaskImmediately,
    StopTest,
    StopUser,
)
from locust.user.users import HttpUser

import time
from tempfile import NamedTemporaryFile

import gevent
import gevent.pywsgi
import pytest
import urllib3
from requests.auth import HTTPBasicAuth, _basic_auth_str
from requests.exceptions import InvalidSchema, InvalidURL, MissingSchema, RequestException
from urllib3.exceptions import SSLError

from .testcases import LocustTestCase, WebserverTestCase, app
from .util import create_tls_cert

urllib3.disable_warnings()


class TestHttpSession(WebserverTestCase):
    def get_client(self, base_url=None):
        if base_url is None:
            base_url = "http://127.0.0.1:%i" % self.port
        return HttpSession(
            base_url=base_url,
            request_event=self.environment.events.request,
            user=None,
        )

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

    def test_client_basic_auth_blank_username_or_password(self):
        received_auth = []

        def application(environ, start_response):
            received_auth.append(environ.get("HTTP_AUTHORIZATION"))
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [b"ok"]

        server = gevent.pywsgi.WSGIServer(("127.0.0.1", 0), application, log=None)
        server.start()
        self.addCleanup(server.stop)
        port = server.server_port

        captured_urls = []

        def on_request(**kw):
            captured_urls.append(kw["url"])

        self.environment.events.request.add_listener(on_request)

        for raw_user, raw_pass, expected_user, expected_pass in (
            ("apikey", "", "apikey", ""),
            ("", "token", "", "token"),
            ("api%3Akey", "", "api:key", ""),
            ("", "p%40ss%2Fword", "", "p@ss/word"),
        ):
            with self.subTest(raw_user=raw_user, raw_pass=raw_pass):
                received_auth.clear()
                captured_urls.clear()
                client = self.get_client(base_url=f"http://{raw_user}:{raw_pass}@127.0.0.1:{port}")
                self.addCleanup(client.close)
                expected_base = f"http://127.0.0.1:{port}"
                expected_header = _basic_auth_str(expected_user, expected_pass)

                self.assertEqual(expected_base, client.base_url)
                self.assertEqual(HTTPBasicAuth(expected_user, expected_pass), client.auth)

                client.get("/auth_check")
                self.assertEqual([expected_header], received_auth)
                self.assertEqual([f"{expected_base}/auth_check"], captured_urls)
                self.assertNotIn("@", captured_urls[0])
                if raw_user:
                    self.assertNotIn(raw_user, captured_urls[0])
                if raw_pass:
                    self.assertNotIn(raw_pass, captured_urls[0])

                # Absolute request without inline credentials still uses session auth.
                client.get(f"{expected_base}/auth_check")
                self.assertEqual([expected_header, expected_header], received_auth)

                # Clearing session auth stops sending the header.
                client.auth = None
                client.get("/auth_check")
                self.assertEqual([expected_header, expected_header, None], received_auth)

    def test_client_basic_auth_ipv6_and_edge_cases(self):
        for url, expected_base, expected_auth in (
            ("http://apikey:@[::1]:8089/base", "http://[::1]:8089/base", HTTPBasicAuth("apikey", "")),
            ("http://:token@[::1]:8089/base", "http://[::1]:8089/base", HTTPBasicAuth("", "token")),
            ("http://locust:p%40ss%2Fword@example.com", "http://example.com", HTTPBasicAuth("locust", "p@ss/word")),
            ("http://key@example.com", "http://key@example.com", None),
            ("http://:@example.com", "http://:@example.com", None),
            ("", "", None),
            (None, None, None),
        ):
            with self.subTest(url=url):
                client = HttpSession(
                    base_url=url,
                    request_event=self.environment.events.request,
                    user=None,
                )
                self.assertEqual(expected_base, client.base_url)
                self.assertEqual(expected_auth, client.auth)

    def test_bytes_urls_reach_the_http_server(self):
        for suffix in ("/ultra_fast", "/echo_target/café?q=hello", "/ultra_fast?query=value"):
            for absolute in (False, True):
                for as_bytes in (False, True):
                    with self.subTest(suffix=suffix, absolute=absolute, as_bytes=as_bytes):
                        client = self.get_client()
                        url = client.base_url + suffix if absolute else suffix
                        response = client.get(url.encode("utf-8") if as_bytes else url)
                        self.assertEqual(200, response.status_code)
                        self.assertNotIn("b'", response.url)
                        if "echo_target" in suffix:
                            self.assertEqual("/echo_target/café", response.json()["path"])
                        self.assertGreater(self.runner.stats.total.num_requests, 0)
                        self.assertEqual(0, self.runner.stats.total.num_failures)

    def test_connection_error(self):
        s = self.get_client(base_url="http://localhost:1")
        r = s.get("/", timeout=0.1)
        self.assertEqual(r.status_code, 0)
        self.assertEqual(None, r.content)
        self.assertRaises(RequestException, r.raise_for_status)

    def test_wrong_url(self):
        for url, exception in (
            ("http://\x94", InvalidURL),
            ("telnet://127.0.0.1", InvalidSchema),
            ("127.0.0.1", MissingSchema),
        ):
            s = self.get_client(base_url=url)
            try:
                self.assertRaises(exception, s.get, "/")
            except KeyError:
                self.fail(f"Invalid URL {url} was not propagated")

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
        self.assertGreater(self.runner.stats.get("/streaming/30", method="GET").avg_response_time, 0)
        self.assertLess(self.runner.stats.get("/streaming/30", method="GET").avg_response_time, 250)

        # download the content of the streaming response (so we don't get an ugly exception in the log)
        _ = r.content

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

    def test_cookie(self):
        s = self.get_client()
        r = s.post("/set_cookie?name=testcookie&value=1337")
        self.assertEqual(200, r.status_code)
        r = s.get("/get_cookie?name=testcookie")
        self.assertEqual("1337", r.content.decode())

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

    def test_options(self):
        s = self.get_client()
        r = s.options("/request_method")
        self.assertEqual(200, r.status_code)
        self.assertEqual("", r.content.decode())
        self.assertEqual(
            {"OPTIONS", "DELETE", "PUT", "GET", "POST", "HEAD", "PATCH"},
            set(r.headers["allow"].split(", ")),
        )

    def test_error_message(self):
        s = self.get_client()
        kwargs = {}

        def on_request(**kw):
            kwargs.update(kw)

        self.environment.events.request.add_listener(on_request)
        s.request("get", "/wrong_url", context={"foo": "bar"})
        self.assertIn("/wrong_url", str(kwargs["exception"]))
        self.assertDictEqual({"foo": "bar"}, kwargs["context"])

    def test_context_in_success(self):
        s = self.get_client()
        kwargs = {}

        def on_request(exception, **kw):
            self.assertIsNone(exception)
            kwargs.update(kw)

        self.environment.events.request.add_listener(on_request)
        s.request("get", "/request_method", context={"foo": "bar"})
        self.assertDictEqual({"foo": "bar"}, kwargs["context"])

    def test_response_parameter(self):
        s = self.get_client()
        kwargs = {}

        def on_request(**kw):
            kwargs.update(kw)

        self.environment.events.request.add_listener(on_request)
        s.request("get", "/request_method")
        self.assertEqual("GET", kwargs["response"].text)
        s.request("get", "/wrong_url")
        self.assertEqual("Not Found", kwargs["response"].text)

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
        self.assertIn("for url: replaced_url_name", str(kwargs["exception"]))
        self.assertAlmostEqual(before_request, kwargs["start_time"], delta=0.01)
        self.assertAlmostEqual(after_request, kwargs["start_time"] + kwargs["response_time"] / 1000, delta=0.01)
        self.assertEqual(s.base_url + "/wrong_url/01", kwargs["url"])  # url is unaffected by name
        self.assertDictEqual({"foo": "bar"}, kwargs["context"])

    def test_get_with_params(self):
        s = self.get_client()
        r = s.get("/get_arg", params={"arg": "test_123"})
        self.assertEqual(200, r.status_code)
        self.assertEqual("test_123", r.text)

    def test_catch_response_fail_successful_request(self):
        s = self.get_client()
        with s.get("/ultra_fast", catch_response=True) as r:
            r.failure("nope")
        self.assertEqual(1, self.environment.stats.get("/ultra_fast", "GET").num_requests)
        self.assertEqual(1, self.environment.stats.get("/ultra_fast", "GET").num_failures)

    def test_catch_response_fail_successful_request_with_non_string_error_message(self):
        s = self.get_client()
        with s.get("/ultra_fast", catch_response=True) as r:
            r.failure({"other types are also wrapped as exceptions": True})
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

    def test_catch_response_timeout(self):
        s = self.get_client()
        with s.get("/slow", catch_response=True, timeout=0.1) as r:
            self.assertAlmostEqual(r.request_meta["response_time"], 100, delta=50)
        self.assertEqual(1, self.environment.stats.total.num_requests)
        self.assertEqual(1, self.environment.stats.total.num_failures)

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

    def test_catch_response_with_name_replacement(self):
        s = self.get_client()
        kwargs = {}

        def on_request(**kw):
            self.assertIsNotNone(kw["exception"])
            kwargs.update(kw)

        self.environment.events.request.add_listener(on_request)

        with s.get("/wrong_url/01", name="replaced_url_name", catch_response=True):
            pass

        self.assertIn("for url: replaced_url_name", str(kwargs["exception"]))
        self.assertEqual(s.base_url + "/wrong_url/01", kwargs["url"])  # url is unaffected by name

    def test_catch_response_missing_with_block(self):
        s = self.get_client()
        # incorrect usage, missing with-block
        r = s.get("/fail", catch_response=True)
        self.assertRaises(LocustError, r.success)
        self.assertRaises(LocustError, r.failure, "")

    def test_missing_catch_response_true(self):
        s = self.get_client()

        def forgot_to_pass_catch_response():
            with s.get("/ultra_fast"):
                pass

        self.assertRaises(LocustError, forgot_to_pass_catch_response)

    def test_event_measure(self):
        kwargs = {}

        def on_request(**kw):
            kwargs.update(**kw)

        self.environment.events.request.add_listener(on_request)

        with self.environment.events.request.measure("GET", "/test") as request_meta:
            time.sleep(0.001)

        self.assertTrue(1 <= kwargs["response_time"] <= 1.5, kwargs["response_time"])
        self.assertEqual(kwargs["name"], "/test")
        self.assertIsNone(kwargs["exception"])

        with self.environment.events.request.measure("GET", "/test") as request_meta:
            request_meta["foo"] = "bar"
            raise Exception("nooo")

        self.assertEqual(kwargs["name"], "/test")
        self.assertEqual(kwargs["foo"], "bar")
        self.assertEqual(str(kwargs["exception"]), "nooo")

    def test_user_context(self):
        class TestUser(HttpUser):
            host = f"http://127.0.0.1:{self.port}"

            def context(self):
                return {"user": self.username}

        kwargs = {}

        def on_request(**kw):
            kwargs.update(kw)

        self.environment.events.request.add_listener(on_request)

        user = TestUser(self.environment)
        user.username = "foo"
        user.client.request("get", "/request_method")
        self.assertDictEqual({"user": "foo"}, kwargs["context"])
        self.assertEqual("GET", kwargs["response"].text)
        user.client.request("get", "/request_method", context={"user": "bar"})  # override User context
        self.assertDictEqual({"user": "bar"}, kwargs["context"])


class TestHttpSessionSsl(LocustTestCase):
    """Certificate checks against a local HTTPS server, so they don't depend on an outside host"""

    def setUp(self):
        super().setUp()
        # a self-signed certificate, which requests can't verify
        tls_cert, tls_key = create_tls_cert("127.0.0.1")
        self.tls_cert_file = NamedTemporaryFile()
        self.tls_key_file = NamedTemporaryFile()
        with open(self.tls_cert_file.name, "w") as f:
            f.write(tls_cert.decode())
        with open(self.tls_key_file.name, "w") as f:
            f.write(tls_key.decode())
        self._web_server = gevent.pywsgi.WSGIServer(
            ("127.0.0.1", 0), app, log=None, certfile=self.tls_cert_file.name, keyfile=self.tls_key_file.name
        )
        gevent.spawn(self._web_server.serve_forever)
        gevent.sleep(0.01)

    def tearDown(self):
        super().tearDown()
        self._web_server.stop()
        self.tls_cert_file.close()
        self.tls_key_file.close()

    def get_client(self):
        return HttpSession(
            base_url="https://127.0.0.1:%i" % self._web_server.server_port,
            request_event=self.environment.events.request,
            user=None,
        )

    def test_verify_true_fails_with_bad_cert(self):
        r = self.get_client().get("/ultra_fast", verify=True)
        self.assertTrue("exception" in r.request_meta)
        self.assertIsInstance(r.request_meta["exception"], SSLError)

    @pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")
    def test_verify_false_succeeds_with_bad_cert(self):
        r = self.get_client().get("/ultra_fast", verify=False)
        self.assertEqual(r.status_code, 200)
        self.assertEqual("This is an ultra fast response", r.text)


class TestHttpUserRest(WebserverTestCase):
    def setUp(self):
        super().setUp()

        class MyUser(HttpUser):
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

    def test_rest_exception_in_with_block(self):
        with self.user.rest("POST", "/rest", json={"foo": "bar"}) as response:
            response.js["missing"]

        self.assertIn("KeyError: 'missing'", str(self.last_failure_exception))
        self.assertEqual(1, self.num_failures)
        self.assertEqual(0, self.num_success)

    def test_rest_does_not_catch_task_control_exceptions(self):
        for exception_type in (StopUser, StopTest, RescheduleTask, RescheduleTaskImmediately, InterruptTaskSet):
            with self.subTest(exception_type=exception_type.__name__):
                with self.assertRaises(exception_type):
                    with self.user.rest("POST", "/rest", json={"foo": "bar"}):
                        raise exception_type()

        self.assertEqual(0, self.num_failures)

    def test_rest_invalid_json(self):
        with self.user.rest("GET", "/ultra_fast") as response:
            self.assertIsNone(response.js)

        self.assertIn("Could not parse response as JSON", str(self.last_failure_exception))
        self.assertEqual(1, self.num_failures)
        self.assertEqual(0, self.num_success)

    def test_rest_connection_error(self):
        with self.user.rest("GET", "http://localhost:1/", timeout=0.1) as response:
            self.assertIsNone(response.js)

        self.assertEqual(1, self.num_failures)
        self.assertEqual(0, self.num_success)

    def test_rest_with_timestamp(self):
        with self.user.rest_("POST", "/rest", json={"foo": "bar"}) as response:
            assert response.js["foo"] == "bar"
            self.assertRegex(response.request.path_url, r"^/rest\?_=\d+$")

        self.assertEqual(1, self.num_success)
        self.assertEqual(1, self.environment.stats.get("/rest?_=...", "POST").num_requests)

    def test_rest_does_not_modify_the_given_headers(self):
        headers = {"X-Header-Test": "hello"}
        with self.user.rest("POST", "/rest", json={"foo": "bar"}, headers=headers) as response:
            assert response.js["foo"] == "bar"
            self.assertEqual("hello", response.request.headers["X-Header-Test"])
            self.assertEqual("application/json", response.request.headers["Content-Type"])

        self.assertEqual({"X-Header-Test": "hello"}, headers)
        self.assertEqual(0, self.num_failures)
        self.assertEqual(1, self.num_success)
