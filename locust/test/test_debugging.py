from locust import debug, task
from locust.clients import HttpSession
from locust.contrib.fasthttp import FastHttpSession
from locust.env import Environment
from locust.test.testcases import LocustTestCase, WebserverTestCase
from locust.user.task import LOCUST_STATE_STOPPING
from locust.user.users import HttpUser

import contextlib
import io
import os
from threading import Timer
from unittest import mock


class DebugTestCase(LocustTestCase):
    def setUp(self):
        super().setUp()
        debug._env = None


class TestDebugging(DebugTestCase):
    @mock.patch.dict(os.environ, {"LOCUST_HOST": "http://localhost"})
    def test_run_single_user_pass_host_to_user_classes(self):
        """
        HttpUser should receive host from environment variable
        """

        class MyUser1(HttpUser):
            @task
            def my_task(self):
                pass

        def _stop_user():
            if user := getattr(debug._env, "single_user_instance", None):
                user._state = LOCUST_STATE_STOPPING

        t = Timer(1, _stop_user)
        t.start()

        debug.run_single_user(
            MyUser1,
            loglevel=None,  # another log setup might mess with other tests...
        )


class TestPrintListener(WebserverTestCase):
    def _printed(self, send_request):
        environment = Environment()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            debug.PrintListener(environment, include_payload=True)
            send_request(environment.events.request)
        return output.getvalue()

    def test_include_payload_http_session(self):
        base_url = f"http://127.0.0.1:{self.port}"
        with self.assertNoLogs(level="ERROR"):
            printed = self._printed(
                lambda request_event: HttpSession(base_url, request_event, user=None).post("/ultra_fast", data="a=1")
            )
        self.assertIn("a=1", printed)

    def test_include_payload_fast_http_session_connection_error(self):
        with self.assertNoLogs(level="ERROR"):
            printed = self._printed(
                lambda request_event: FastHttpSession("http://127.0.0.1:1", request_event, user=None).post(
                    "/", data="a=1"
                )
            )
        self.assertIn("a=1", printed)

    def test_include_payload_without_response(self):
        with self.assertNoLogs(level="ERROR"):
            printed = self._printed(
                lambda request_event: request_event.fire(
                    request_type="CUSTOM",
                    name="no response",
                    response_time=1,
                    response_length=0,
                    exception=None,
                    context={},
                )
            )
        self.assertIn("no response", printed)
