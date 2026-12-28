from locust.exception import RPCError, RPCReceiveError, RPCSendError
from locust.rpc import Message, zmqrpc
from locust.test.testcases import LocustTestCase

from time import sleep

import msgpack
import zmq


class ZMQRPC_tests(LocustTestCase):
    def setUp(self):
        super().setUp()
        self.server = zmqrpc.Server("*", 0)
        self.client = zmqrpc.Client("localhost", self.server.port, "identity")

    def tearDown(self):
        self.server.close()
        self.client.close()
        super().tearDown()

    def test_constructor(self):
        self.assertEqual(self.server.socket.getsockopt(zmq.TCP_KEEPALIVE), 1)
        self.assertEqual(self.server.socket.getsockopt(zmq.TCP_KEEPALIVE_IDLE), 30)
        self.assertEqual(self.server.socket.getsockopt(zmq.IPV6), 1)
        self.assertEqual(self.client.socket.getsockopt(zmq.TCP_KEEPALIVE), 1)
        self.assertEqual(self.client.socket.getsockopt(zmq.TCP_KEEPALIVE_IDLE), 30)
        self.assertEqual(self.client.socket.getsockopt(zmq.IPV6), 1)

    def test_client_send(self):
        self.client.send(Message("test", "message", "identity"))
        addr, msg = self.server.recv_from_client()
        self.assertEqual(addr, "identity")
        self.assertEqual(msg.type, "test")
        self.assertEqual(msg.data, "message")

    def test_client_recv(self):
        sleep(0.1)
        # We have to wait for the client to finish connecting
        # before sending a msg to it.
        self.server.send_to_client(Message("test", "message", "identity"))
        msg = self.client.recv()
        self.assertEqual(msg.type, "test")
        self.assertEqual(msg.data, "message")
        self.assertEqual(msg.node_id, "identity")

    def test_malformed_message_raises_rpc_receive_error(self):
        malformed_messages = {
            "empty": b"",
            "truncated": Message("test", "message", "identity").serialize()[:-1],
            "not a sequence": msgpack.dumps(1),
            "wrong number of fields": msgpack.dumps(("test", "message")),
            "bad datetime": msgpack.dumps(("test", {"__datetime__": True}, "identity")),
        }
        for name, payload in malformed_messages.items():
            with self.subTest(name):
                self.client.socket.send(payload)
                with self.assertRaises(RPCReceiveError) as context:
                    self.server.recv_from_client()
                self.assertEqual(context.exception.addr, "identity")

    def test_client_retry(self):
        server = zmqrpc.Server("*", 0)
        server.socket.close()
        with self.assertRaises(RPCError):
            server.recv_from_client()

    def test_rpc_error(self):
        server = zmqrpc.Server("*", 0)
        with self.assertRaises(RPCError):
            server = zmqrpc.Server("*", server.port)
        server.close()
        with self.assertRaises(RPCSendError):
            server.send_to_client(Message("test", "message", "identity"))
