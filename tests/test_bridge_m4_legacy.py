"""Old IPC and the resident Bridge share only the port, never a live session."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import queue
import socket
import unittest
from unittest.mock import patch

from bridge import protocol
from bridge.agent_server import Server
from bridge.agent_state import Bridge


HOST = "127.0.0.1"
TOKEN = "synthetic"
HELLO = {"type": "hello", "client": "sim", "version": "test", "token": TOKEN}


@contextmanager
def waiting_for_dll(timeout=3):
    # Publish the actual ephemeral address after listen(), without releasing
    # the port between selecting it and starting the listener.
    ready = queue.Queue()
    accept = socket.socket.accept

    def announce(server):
        ready.put(server.getsockname())
        return accept(server)

    with ThreadPoolExecutor(max_workers=1) as workers:
        with patch.object(socket.socket, "accept", announce):
            result = workers.submit(protocol.listen, HOST, 0, TOKEN, timeout)
            address = ready.get(timeout=2)
        yield address, result


class LegacyHandoff(unittest.TestCase):
    def assert_exclusive(self, address):
        # A Windows SO_REUSEADDR listener can otherwise steal an active port.
        with socket.socket() as competitor:
            competitor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with self.assertRaises(OSError):
                competitor.bind(address)
                competitor.listen(1)
        with self.assertRaisesRegex(protocol.ProtocolError, "Agent Bridge"):
            protocol.listen(*address, TOKEN, timeout=0.05)

    def test_handoff_before_and_after_legacy_accept(self):
        async def try_bridge(port, busy):
            server = Server(Bridge(), bytes(32))
            try:
                if busy:
                    with self.assertRaises(OSError):
                        await server.start(port)
                else:
                    await server.start(port)
                    self.assert_exclusive((HOST, port))
            finally:
                await server.close()

        with waiting_for_dll() as (address, result):
            self.assert_exclusive(address)
            with socket.create_connection(address, timeout=2) as game:
                game.sendall(protocol.dumps(HELLO) + protocol.dumps({"type": "state"})
                             + protocol.dumps({"type": "ack", "ok": True}))
                sock, reader = result.result(timeout=2)
                with sock:
                    welcome = protocol.recv_json(protocol.LineReader(game), timeout=1)
                    protocol.check(welcome, TOKEN, "welcome")
                    self.assertEqual(protocol.recv_json(reader, 1)["type"], "state")
                    self.assertTrue(protocol.recv_json(reader, 1)["ok"])
                    self.assert_exclusive(address)
                    asyncio.run(try_bridge(address[1], busy=True))
                    game.shutdown(socket.SHUT_WR)
                    self.assertEqual(sock.recv(1), b"")
                # The caller may retain both objects after an explicit close.
                self.assertEqual(reader.sock.fileno(), -1)
            asyncio.run(try_bridge(address[1], busy=False))
            with self.assertRaises(TimeoutError):
                protocol.listen(*address, TOKEN, timeout=0.03)

    def test_rejected_handshake_releases_port_without_a_welcome(self):
        for hello in (dict(HELLO, v=2), dict(HELLO, token="wrong"),
                      dict(HELLO, v=True), dict(HELLO, v=1.0)):
            with self.subTest(hello=hello), waiting_for_dll() as (address, result):
                with socket.create_connection(address, timeout=2) as game:
                    game.sendall(protocol.dumps(hello))
                    with self.assertRaises(protocol.ProtocolError):
                        result.result(timeout=2)
                    self.assertEqual(game.recv(1), b"")
                with self.assertRaises(TimeoutError):
                    protocol.listen(*address, TOKEN, timeout=0.03)

    def test_legacy_timeout_includes_incomplete_hello(self):
        with waiting_for_dll(timeout=0.4) as (address, result):
            with socket.create_connection(address, timeout=2) as game:
                game.sendall(b'{"type":')
                # Future.result timeout is itself TimeoutError. Require a
                # completed task and check its exception separately.
                self.assertIsInstance(result.exception(timeout=2), TimeoutError)
                self.assertEqual(game.recv(1), b"")
            with self.assertRaises(TimeoutError):
                protocol.listen(*address, TOKEN, timeout=0.03)

    def test_poll_deadline_preserves_buffer_and_socket_timeout(self):
        left, right = socket.socketpair()
        with left, right:
            right.settimeout(2)
            reader = protocol.LineReader(right)
            left.sendall(b'{"type":')
            with self.assertRaises(TimeoutError):
                protocol.recv_json(reader, timeout=0.03)
            self.assertEqual(right.gettimeout(), 2)
            left.sendall(b'"ack"}\n')
            self.assertEqual(protocol.recv_json(reader, timeout=1), {"type": "ack"})
            self.assertEqual(right.gettimeout(), 2)

    def test_outbound_bad_welcome_closes_socket(self):
        left, right = socket.socketpair()
        with left, right, patch.object(socket, "create_connection", return_value=right):
            left.sendall(protocol.dumps({"type": "welcome", "token": "wrong"}))
            with self.assertRaisesRegex(protocol.ProtocolError, "bad token"):
                protocol.connect(HOST, 0, TOKEN, timeout=1)
            self.assertEqual(right.fileno(), -1)


if __name__ == "__main__":
    unittest.main()
