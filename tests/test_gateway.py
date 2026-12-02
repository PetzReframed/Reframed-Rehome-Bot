"""The connection to Discord's gateway, against a stand-in for the gateway on a fake socket and a clock of the test's
own: time passes only when the bot waits for something the stand-in has not sent yet."""
import base64
import hashlib
import json
import re
import ssl
import struct
import unittest
from unittest.mock import patch

from rehome_bot.discord import DiscordError
from rehome_bot.gateway import KEEP_STARTS, MAX_MESSAGE, Closed, Gateway, GatewayError, WebSocket, open_socket

GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
T0 = 100.0
READY = {'session_id': 'f3a1c0ffee', 'resume_gateway_url': 'wss://gateway-us-east1-b.discord.gg'}
UPGRADED = ('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
            'Sec-WebSocket-Accept: {accept}\r\n\r\n')


def frame(opcode, payload=b'', *, final=True, masked=False):
    """A frame as the gateway sends it (masked only to see the bot refuse it)."""
    payload = payload.encode('utf-8') if isinstance(payload, str) else payload
    head, length, mask = bytes([(0x80 if final else 0) | opcode]), len(payload), 0x80 if masked else 0
    if length < 126:
        head += bytes([mask | length])
    elif length < 65536:
        head += bytes([mask | 126]) + struct.pack('>H', length)
    else:
        head += bytes([mask | 127]) + struct.pack('>Q', length)
    if masked:
        head += b'\1\2\3\4'
        payload = bytes(byte ^ (1, 2, 3, 4)[at % 4] for at, byte in enumerate(payload))
    return head + payload


def event(op, d=None, s=None, t=None):
    return frame(1, json.dumps({'op': op, 'd': d, 's': s, 't': t}))


def hello(interval=30000):
    return event(10, {'heartbeat_interval': interval})


def dispatch(kind, data, sequence):
    return event(0, data, sequence, kind)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


class Connection:
    """One connection to a stand-in for the gateway. It answers the handshake, then hands out the chunks a test
    queued as (time, bytes), each once the test's clock has reached its time. While none is due, a wait passes on
    that clock and times out."""
    def __init__(self, clock, *chunks, answer=UPGRADED, after=b''):
        self.clock, self.chunks, self.answer, self.after = clock, list(chunks), answer, after
        self.request, self.sent, self.timeout, self.closed = None, b'', None, False

    def settimeout(self, timeout):
        self.timeout = timeout

    def sendall(self, data):
        if self.request is not None:
            self.sent += data
            return
        self.request = data.decode('ascii')
        key = re.search(r'Sec-WebSocket-Key: (\S+)\r\n', self.request)[1]
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode('ascii')).digest()).decode('ascii')
        self.chunks.insert(0, (0, self.answer.format(accept=accept).encode('ascii') + self.after))

    def recv(self, size):
        if self.chunks and self.chunks[0][0] <= self.clock.now + self.timeout:
            at, data = self.chunks.pop(0)
            self.clock.now = max(self.clock.now, at)
            if len(data) > size:
                self.chunks.insert(0, (at, data[size:]))
            return data[:size]
        self.clock.now += self.timeout
        raise TimeoutError

    def close(self):
        self.closed = True

    def frames(self):
        """What the bot sent after the handshake, as (opcode, payload); each frame must be whole and masked."""
        frames, data, at = [], self.sent, 0
        while at < len(data):
            first, second = data[at], data[at + 1]
            assert first & 0x80 and second & 0x80, 'A frame of the bot is not whole or not masked'
            length, at = second & 0x7f, at + 2
            if length == 126:
                length, at = struct.unpack_from('>H', data, at)[0], at + 2
            elif length == 127:
                length, at = struct.unpack_from('>Q', data, at)[0], at + 8
            mask, at = data[at:at + 4], at + 4
            frames.append((first & 0x0f, bytes(byte ^ mask[n % 4] for n, byte in enumerate(data[at:at + length]))))
            at += length
        return frames

    def payloads(self):
        return [json.loads(payload) for opcode, payload in self.frames() if opcode == 1]


class Stop(Exception):
    """Ends a test's run of the gateway at its wait before the next connection."""


class GatewayTLSTests(unittest.TestCase):
    def test_gateway_requires_tls12_and_checks_the_discord_hostname(self):
        host = 'gateway.discord.gg'
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        with patch('rehome_bot.gateway.ssl.create_default_context', return_value=context), \
             patch('rehome_bot.gateway.socket.create_connection') as tcp, \
             patch.object(context, 'wrap_socket') as handshake:
            self.assertIs(open_socket(host, 12), handshake.return_value)
        tcp.assert_called_once_with((host, 443), timeout=12)
        handshake.assert_called_once_with(tcp.return_value, server_hostname=host)
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)


class WebSocketTests(unittest.TestCase):
    def open(self, *chunks, **answer):
        self.clock = Clock()
        self.connection = Connection(self.clock, *chunks, **answer)
        return WebSocket.open('gateway.discord.gg', lambda host, timeout: self.connection, self.clock)

    def test_pings_are_answered_and_a_message_in_fragments_is_joined(self):
        websocket = self.open((T0, frame(1, '{"op":', final=False)), (T0, frame(9, b'still there?')),
                              (T0, frame(0, ' 11}')), (T0 + 1, frame(1, 'x' * 200)), (T0 + 1, frame(1, 'y' * 70000)))
        self.assertEqual(websocket.receive(1), '{"op": 11}')
        self.assertEqual(self.connection.frames(), [(10, b'still there?')])
        self.assertEqual((websocket.receive(1), websocket.receive(1)), ('x' * 200, 'y' * 70000))
        # Nothing more comes within the time asked for.
        self.assertIsNone(websocket.receive(2))
        self.assertEqual(self.clock.now, T0 + 3)
        # The bot's own messages of every length are framed and masked.
        for text in ('a', 'b' * 200, 'c' * 70000):
            websocket.send(text)
        self.assertEqual(self.connection.frames()[1:], [(1, b'a'), (1, b'b' * 200), (1, b'c' * 70000)])

    def test_a_frame_that_came_with_the_answer_to_the_handshake_is_kept(self):
        self.assertEqual(self.open(after=frame(1, 'first')).receive(1), 'first')

    def test_frames_the_protocol_does_not_allow_end_the_connection(self):
        for label, data in (
                ('masked by the server', frame(1, '{}', masked=True)),
                ('an extension bit', bytes([0xc1, 2]) + b'{}'),
                ('longer than the bot takes', bytes([0x81, 127]) + struct.pack('>Q', MAX_MESSAGE + 1)),
                ('binary', frame(2, b'\0')),
                ('a continuation without a start', frame(0, 'x')),
                ('a new message inside another', frame(1, 'x', final=False) + frame(1, 'y')),
                ('a control frame in fragments', frame(9, final=False)),
                ('a control frame of 126 bytes', frame(9, bytes(126))),
                ('an unknown opcode', frame(3, 'x')),
                ('an unknown control frame', frame(11)),
                ('text that is not UTF-8', frame(1, b'\xff'))):
            with self.subTest(label), self.assertRaises((GatewayError, ValueError)):
                self.open((T0, data)).receive(1)

    def test_a_close_from_discord_is_answered_and_reported_with_its_code(self):
        websocket = self.open((T0, frame(8, struct.pack('>H', 4004) + b'Authentication failed.')))
        with self.assertRaises(Closed) as raised:
            websocket.receive(1)
        self.assertEqual(raised.exception.code, 4004)
        self.assertEqual(self.connection.frames(), [(8, struct.pack('>H', 4000))])
        self.assertTrue(self.connection.closed)
        # A connection that just ends has no code.
        with self.assertRaises(Closed) as raised:
            self.open((T0, b'')).receive(1)
        self.assertEqual(raised.exception.code, 1006)

    def test_a_handshake_that_does_not_open_a_websocket_is_refused(self):
        for label, answer in (
                ('another status', UPGRADED.replace('101 Switching Protocols', '200 OK')),
                ('a wrong accept key', UPGRADED.replace('{accept}', 'AAAA')),
                ('no upgrade', UPGRADED.replace('Upgrade: websocket\r\n', ''))):
            with self.subTest(label):
                with self.assertRaises(GatewayError):
                    self.open(answer=answer)
                self.assertTrue(self.connection.closed)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.connections, self.hosts, self.located, self.slept, self.interactions = (
            Clock(), [], [], [], [], [])

    def gateway(self, remaining=1000, stop_after=None):
        def connect(host, timeout):
            self.hosts.append(host)
            if not self.connections:
                raise ConnectionRefusedError
            return self.connections.pop(0)

        def locate(token):
            self.located.append(token)
            return 'wss://gateway.discord.gg', remaining, 3600.0

        def sleep(seconds):
            self.slept.append(seconds)
            if len(self.slept) == stop_after:
                raise Stop
        return Gateway('secret-token', self.interactions.append, connect=connect, locate=locate, clock=self.clock,
                       sleep=sleep, rand=lambda: 0.5)

    def connection(self, *chunks):
        self.connections.append(Connection(self.clock, *chunks))
        return self.connections[-1]

    def test_a_new_session_is_identified_and_kept_by_acknowledged_heartbeats(self):
        connection = self.connection((T0, hello(10000)), (T0, dispatch('READY', READY, 1)), (T0 + 6, event(11)))
        gateway = self.gateway()
        with self.assertRaises(GatewayError) as raised:
            gateway.connect_once()
        self.assertIn('did not acknowledge a heartbeat', str(raised.exception))
        self.assertTrue(connection.request.startswith('GET /?v=10&encoding=json HTTP/1.1\r\nHost: gateway.discord.gg\r\n'))
        self.assertIn('Upgrade: websocket\r\n', connection.request)
        self.assertIn('Sec-WebSocket-Version: 13\r\n', connection.request)
        identify, *heartbeats = connection.payloads()
        # No privileged intents, and no events asked for at all: presses of the bot's buttons come all the same.
        self.assertEqual(identify, {'op': 2, 'd': {'token': 'secret-token', 'intents': 0, 'properties': {
            'os': 'linux', 'browser': 'reframed-rehome-bot', 'device': 'reframed-rehome-bot'}}})
        # The first heartbeat comes after half the interval here (the random part is 0.5), the next a whole interval
        # later. That one is not acknowledged, so the connection is given up when the third would be due.
        self.assertEqual(heartbeats, [{'op': 1, 'd': 1}] * 2)
        self.assertEqual(self.clock.now, T0 + 5 + 10 + 10)
        self.assertEqual((gateway.session, gateway.resume_host), ('f3a1c0ffee', 'gateway-us-east1-b.discord.gg'))
        # Closed with 4000 and not 1000, which would end the session.
        self.assertEqual((connection.frames()[-1], connection.closed), ((8, struct.pack('>H', 4000)), True))

    def test_discord_may_ask_for_a_heartbeat_at_once(self):
        connection = self.connection((T0, hello()), (T0 + 1, event(1)))
        with self.assertRaises(GatewayError):
            self.gateway().connect_once()
        self.assertEqual([payload['op'] for payload in connection.payloads()], [2, 1, 1])
        self.assertEqual(self.clock.now, T0 + 15 + 30)

    def test_a_lost_connection_is_resumed_at_the_address_ready_gave(self):
        self.connection((T0, hello()), (T0, dispatch('READY', READY, 1)), (T0, dispatch('MESSAGE', {}, 2)),
                        (T0 + 1, b''))
        second = self.connection((T0 + 1, hello()), (T0 + 1, dispatch('RESUMED', {}, 3)))
        gateway = self.gateway()
        with self.assertRaises(Closed) as raised:
            gateway.connect_once()
        self.assertEqual(raised.exception.code, 1006)
        with self.assertRaises(GatewayError):
            gateway.connect_once()
        self.assertEqual(self.hosts, ['gateway.discord.gg', 'gateway-us-east1-b.discord.gg'])
        self.assertEqual(second.payloads()[0], {'op': 6, 'd': {'token': 'secret-token', 'session_id': 'f3a1c0ffee',
                                                               'seq': 2}})
        # Resuming needs no new address and starts no new session.
        self.assertEqual((self.located, gateway.sequence), (['secret-token'], 3))

    def test_reconnect_resumes_and_a_session_discord_ended_is_started_anew(self):
        # RECONNECT; INVALID_SESSION that may be resumed; one that may not; a close saying the session timed out.
        self.connection((T0, hello()), (T0, dispatch('READY', READY, 1)), (T0, event(7)))
        resumed = self.connection((T0, hello()), (T0, event(9, True)))
        refused = self.connection((T0, hello()), (T0, event(9, False)))
        anew = self.connection((T0, hello()), (T0, dispatch('READY', READY, 1)), (T0, frame(8, struct.pack('>H', 4009))))
        last = self.connection((T0, hello()))
        with self.assertLogs('rehome-bot', 'INFO') as logs, self.assertRaises(Stop):
            self.gateway(stop_after=5).run()
        self.assertEqual([connection.payloads()[0]['op'] for connection in (resumed, refused, anew, last)], [6, 6, 2, 2])
        self.assertEqual(len(self.located), 3)
        self.assertEqual(self.slept, [2, 4, 8, 16, 32])
        self.assertIn('asked for a new connection', logs.output[1])

    def test_an_interaction_is_handed_over_and_a_handler_that_fails_does_not_end_the_connection(self):
        def handler(data):
            self.interactions.append(data)
            if len(self.interactions) == 1:
                raise KeyError('handler')
        self.connection((T0, hello()), (T0, dispatch('READY', READY, 1)),
                        (T0, dispatch('INTERACTION_CREATE', {'id': '1'}, 2)),
                        (T0, dispatch('INTERACTION_CREATE', {'id': '2'}, 3)))
        gateway = self.gateway()
        gateway.on_interaction = handler
        with self.assertLogs('rehome-bot', 'WARNING') as logs, self.assertRaises(GatewayError):
            gateway.connect_once()
        self.assertEqual((self.interactions, gateway.sequence), ([{'id': '1'}, {'id': '2'}], 3))
        self.assertIn('KeyError', logs.output[0])

    def test_connections_that_keep_failing_are_tried_less_and_less_often(self):
        with self.assertLogs('rehome-bot', 'WARNING'), self.assertRaises(Stop):
            self.gateway(stop_after=10).run()
        self.assertEqual(self.slept, [2, 4, 8, 16, 32, 64, 128, 256, 300, 300])

    def test_after_a_connection_that_lasted_the_next_comes_soon_and_a_lost_resume_address_starts_anew(self):
        self.connection((T0, hello()), (T0, dispatch('READY', READY, 1)), (T0 + 16, event(11)), (T0 + 46, event(11)),
                        (T0 + 61, b''))
        gateway = self.gateway(stop_after=2)
        with self.assertLogs('rehome-bot', 'INFO'), self.assertRaises(Stop):
            gateway.run()
        self.assertEqual(self.slept, [1, 2])
        self.assertEqual(self.hosts, ['gateway.discord.gg', 'gateway-us-east1-b.discord.gg'])
        self.assertIsNone(gateway.session)

    def test_a_refused_token_ends_the_attempts(self):
        self.connection((T0, hello()), (T0, frame(8, struct.pack('>H', 4004))))
        with self.assertLogs('rehome-bot', 'ERROR') as logs:
            self.gateway(stop_after=1).run()  # Returns, and never waits for another attempt.
        self.assertEqual(self.slept, [])
        self.assertIn('4004', logs.output[-1])

    def test_no_new_session_is_started_while_discord_allows_few_more(self):
        with self.assertLogs('rehome-bot', 'INFO'), self.assertRaises(Stop):
            self.gateway(remaining=KEEP_STARTS, stop_after=1).run()
        self.assertEqual((self.slept, self.hosts), ([3600.0], []))

    def test_a_rate_limit_on_asking_for_the_address_is_waited_out(self):
        gateway = self.gateway(stop_after=1)

        def limited(token):
            raise DiscordError(429, 'Discord answered 429', 42.0)
        gateway.locate = limited
        with self.assertLogs('rehome-bot', 'WARNING'), self.assertRaises(Stop):
            gateway.run()
        self.assertEqual(self.slept, [42.0])


if __name__ == '__main__':
    unittest.main()
