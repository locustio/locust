from locust.contrib.socketio import SocketIOUser

import time
from unittest.mock import patch

import gevent
import socketio
from gevent import pywsgi
from retry import retry  # type: ignore

from .testcases import LocustTestCase


class TestSocketIOUser(LocustTestCase):
    def test_everything(self):
        def connect(self, *args, **kwargs): ...
        def emit(self, *args, **kwargs): ...
        def call(self, event, data, *args, **kwargs):
            if event == "error":
                raise Exception("Simulated error")
            time.sleep(0.001)
            return {"mock": "response"}

        with patch.multiple(socketio.Client, connect=connect, emit=emit, call=call) as _mocks:
            user = SocketIOUser(self.environment)
            user.sio.connect("http://fake-url.com")
            user.sio.emit("test_event", {"data": "test_data"})
            resp = user.sio.call("test_2", {"data": "test_data"})
            user.sio.call("error", {})
            self.assertEqual(1, self.environment.stats.entries[("connect", "WS")].num_requests)
            self.assertEqual(1, self.environment.stats.entries[("test_event", "WSE")].num_requests)
            self.assertEqual(1, self.environment.stats.entries[("test_2", "WSC")].num_requests)
            assert isinstance(resp, dict)
            self.assertDictEqual({"mock": "response"}, resp)
            self.assertLess(0.001, self.environment.stats.entries[("test_2", "WSC")].avg_response_time)
            self.assertEqual(1, self.environment.stats.entries[("error", "WSC")].num_requests)
            self.assertEqual(1, len(self.environment.stats.errors))

    def test_payloads_without_length(self):
        def emit(self, *args, **kwargs): ...
        def send(self, *args, **kwargs): ...

        with patch.multiple(socketio.Client, emit=emit, send=send) as _mocks:
            user = SocketIOUser(self.environment)
            user.sio.emit("number", 5)
            user.sio.send(5, name="sent number")
            # dispatch incoming events the way socketio.Client does: event name followed by any number of arguments
            user.sio._trigger_event("chat", "/", "hello")
            user.sio._trigger_event("count", "/", 5)
            user.sio._trigger_event("ping", "/")
            user.sio._trigger_event("pair", "/", "a", "b")
            self.assertEqual(1, self.environment.stats.entries[("number", "WSE")].num_requests)
            self.assertEqual(1, self.environment.stats.entries[("sent number", "WSS")].num_requests)
            for event in ["chat", "count", "ping", "pair"]:
                self.assertEqual(1, self.environment.stats.entries[(event, "WSR")].num_requests)
            # the length is that of the first argument, and 0 when there is none or it has no length
            expected_lengths = {("number", "WSE"): 0, ("sent number", "WSS"): 0, ("chat", "WSR"): 5}
            expected_lengths.update({("count", "WSR"): 0, ("ping", "WSR"): 0, ("pair", "WSR"): 1})
            for key, length in expected_lengths.items():
                self.assertEqual(length, self.environment.stats.entries[key].total_content_length)
            self.assertEqual(0, len(self.environment.stats.errors))

    def test_stopping_a_user_disconnects_it(self):
        connected_sids: list[str] = []
        disconnected_sids: list[str] = []
        server = socketio.Server(async_mode="gevent")

        @server.event
        def connect(sid, environ, auth=None):
            connected_sids.append(sid)

        @server.event
        def disconnect(sid, reason=None):
            disconnected_sids.append(sid)

        wsgi_server = pywsgi.WSGIServer(("127.0.0.1", 0), socketio.WSGIApp(server), log=None)
        wsgi_server.start()
        try:
            user = SocketIOUser(self.environment)
            # websocket transport would need gevent-websocket, and polling exercises the same client
            user.sio.connect(f"http://127.0.0.1:{wsgi_server.server_port}", transports=["polling"], wait_timeout=5)
            gevent.sleep(0.1)
            self.assertEqual(1, len(connected_sids))
            self.assertFalse(user.sio_greenlet.dead)

            user.on_stop()

            self.assertFalse(user.sio.connected, "the user kept its connection after it stopped")
            self.assertTrue(user.sio_greenlet.dead, "the greenlet waiting for events outlived the user")

            @retry(AssertionError, tries=10, delay=0.1)
            def assert_the_server_saw_the_disconnect():
                self.assertEqual(connected_sids, disconnected_sids)

            assert_the_server_saw_the_disconnect()
        finally:
            wsgi_server.stop()

    def test_a_subclass_that_calls_super_on_stop_disconnects(self):
        server = socketio.Server(async_mode="gevent")
        wsgi_server = pywsgi.WSGIServer(("127.0.0.1", 0), socketio.WSGIApp(server), log=None)
        wsgi_server.start()
        stopped = []

        class MyUser(SocketIOUser):
            def on_stop(self):
                stopped.append(True)
                super().on_stop()

        try:
            user = MyUser(self.environment)
            user.sio.connect(f"http://127.0.0.1:{wsgi_server.server_port}", transports=["polling"], wait_timeout=5)
            gevent.sleep(0.1)
            self.assertTrue(user.sio.connected)

            user.on_stop()

            self.assertEqual([True], stopped)
            self.assertFalse(user.sio.connected, "a subclass calling super().on_stop() kept its connection")
            self.assertTrue(user.sio_greenlet.dead, "a subclass calling super().on_stop() kept its greenlet")
        finally:
            wsgi_server.stop()
