"""A connection to Discord's gateway, kept open to hear presses of the picture buttons (INTERACTION_CREATE events).

The bot asks for no events at all (intents 0): presses of its own buttons reach it all the same. The connection goes
out from the bot, like its HTTP calls; nothing listens for a connection coming in.

Python's standard library has no websocket client, so the part of RFC 6455 the gateway needs is written here: the
opening handshake over TLS, masked frames from the client, text messages (also in fragments), ping, pong and close.
Messages are JSON text without compression. Then the gateway's own rules: HELLO gives the heartbeat interval; a
heartbeat goes out at that interval, the first after a random part of it, and each must be acknowledged before the
next is due, or the connection is taken as dead. IDENTIFY starts a session, RESUME continues it on a new connection
at the address READY gave (a new session is started when that address cannot be reached). RECONNECT and
INVALID_SESSION end the connection; a close code saying that the token, the
version or the intents are wrong ends all attempts. Every other end leads to a new connection, after a wait that
doubles from 1 second to 5 minutes while connections keep failing quickly. A new session is started only while
Discord allows more than KEEP_STARTS of them: it allows about 1000 a day and resets the token of a bot that goes
beyond.
"""
import base64
import hashlib
import json
import logging
import os
import random
import re
import socket
import ssl
import struct
import time

from .discord import USER_AGENT, DiscordError, gateway_bot

LOG = logging.getLogger('rehome-bot')
GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'  # RFC 6455's constant for the handshake's accept key
GATEWAY = re.compile(r'wss://((?:[a-z0-9-]+\.)*discord\.gg)/?')
SESSION = re.compile(r'[0-9A-Za-z_-]{1,128}')
PATH = '/?v=10&encoding=json'
MAX_MESSAGE = 1 << 20
TIMEOUT = 30  # seconds for connecting, the handshake, HELLO and every send
# Close codes after which connecting again cannot help: authentication failed, invalid shard, sharding required,
# invalid API version, invalid intents, disallowed intents.
FATAL = {4004, 4010, 4011, 4012, 4013, 4014}
NEW_SESSION = {4007, 4009}  # The session cannot be resumed: invalid sequence, session timed out.
KEEP_STARTS = 20


class GatewayError(Exception):
    """The connection ended or cannot go on. wait: seconds to wait at least before the next one."""
    def __init__(self, message, wait=0.0):
        super().__init__(message)
        self.wait = wait


class Closed(GatewayError):
    """Discord closed the connection with this code (1006: without saying why)."""
    def __init__(self, code):
        super().__init__(f'Discord closed the connection ({code})')
        self.code = code


def open_socket(host: str, timeout: float):
    """A TLS connection to the host's port 443, its certificate checked."""
    raw = socket.create_connection((host, 443), timeout=timeout)
    try:
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return context.wrap_socket(raw, server_hostname=host)
    except BaseException:
        raw.close()
        raise


class WebSocket:
    """The client end of one websocket connection (RFC 6455) that carries text messages."""
    def __init__(self, sock, clock=time.monotonic):
        self.sock, self.clock = sock, clock
        self.buffer, self.parts, self.kind, self.closed = bytearray(), [], None, False

    @classmethod
    def open(cls, host: str, connect=open_socket, clock=time.monotonic) -> 'WebSocket':
        """The opening handshake: an HTTP request to upgrade the connection, and the answer checked."""
        sock = connect(host, TIMEOUT)
        try:
            key = base64.b64encode(os.urandom(16)).decode('ascii')
            sock.settimeout(TIMEOUT)
            sock.sendall(f'GET {PATH} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                         f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: {USER_AGENT}\r\n\r\n'
                         .encode('ascii'))
            answer = bytearray()
            while b'\r\n\r\n' not in answer:
                if len(answer) > 16384:
                    raise GatewayError('The answer to the handshake is too long')
                data = sock.recv(4096)
                if not data:
                    raise GatewayError('The connection closed during the handshake')
                answer += data
            head, _, rest = bytes(answer).partition(b'\r\n\r\n')
            status, *lines = head.decode('latin-1').split('\r\n')
            headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(':') for line in lines)}
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode('ascii')).digest()).decode('ascii')
            if (status.split(' ')[1:2] != ['101'] or headers.get('upgrade', '').lower() != 'websocket'
                    or 'upgrade' not in headers.get('connection', '').lower()
                    or headers.get('sec-websocket-accept') != accept):
                raise GatewayError('Discord did not open a websocket')
        except BaseException:
            sock.close()
            raise
        websocket = cls(sock, clock)
        websocket.buffer += rest
        return websocket

    def send(self, text: str) -> None:
        self._send(1, text.encode('utf-8'))

    def _send(self, opcode: int, payload: bytes) -> None:
        """One whole frame, masked as RFC 6455 requires of a client."""
        length, mask = len(payload), os.urandom(4)
        if length < 126:
            header = struct.pack('>BB', 0x80 | opcode, 0x80 | length)
        elif length < 65536:
            header = struct.pack('>BBH', 0x80 | opcode, 0x80 | 126, length)
        else:
            header = struct.pack('>BBQ', 0x80 | opcode, 0x80 | 127, length)
        self.sock.settimeout(TIMEOUT)
        self.sock.sendall(header + mask + bytes(byte ^ mask[at & 3] for at, byte in enumerate(payload)))

    def close(self, code: int = 4000) -> None:
        """Sends a close frame, once, and closes the connection. 4000 and not 1000: Discord ends the session of a
        connection closed with 1000 or 1001, and the bot may want to resume it."""
        if not self.closed:
            self.closed = True
            try:
                self._send(8, struct.pack('>H', code))
            except OSError:
                pass
            self.sock.close()

    def _frame(self) -> tuple[bool, int, bytes] | None:
        """The next frame in the buffer as (final, opcode, payload); None while it has not all arrived."""
        buffer = self.buffer
        if len(buffer) < 2:
            return None
        first = buffer[0]
        if first & 0x70 or buffer[1] & 0x80:
            raise GatewayError('A frame uses an extension or is masked')  # None was agreed on; a server never masks.
        length, at = buffer[1] & 0x7f, 2
        if length == 126:
            if len(buffer) < 4:
                return None
            length, at = struct.unpack_from('>H', buffer, 2)[0], 4
        elif length == 127:
            if len(buffer) < 10:
                return None
            length, at = struct.unpack_from('>Q', buffer, 2)[0], 10
        if length > MAX_MESSAGE:
            raise GatewayError('A frame is too large')
        if len(buffer) < at + length:
            return None
        payload = bytes(buffer[at:at + length])
        del buffer[:at + length]
        return bool(first & 0x80), first & 0x0f, payload

    def receive(self, timeout: float) -> str | None:
        """The next text message; None when none has arrived whole within timeout seconds. A ping is answered on the
        way. Closed when Discord closes the connection."""
        deadline = self.clock() + timeout
        while True:
            frame = self._frame()
            if frame is None:
                left = deadline - self.clock()
                if left <= 0:
                    return None
                self.sock.settimeout(left)
                try:
                    data = self.sock.recv(65536)
                except TimeoutError:
                    return None
                if not data:
                    raise Closed(1006)
                self.buffer += data
                continue
            final, opcode, payload = frame
            if opcode & 8:  # Ping, pong or close: these may come between the fragments of a message.
                if not final or len(payload) > 125:
                    raise GatewayError('A control frame is malformed')
                if opcode == 9:
                    self._send(10, payload)
                elif opcode == 8:
                    self.close()
                    raise Closed(struct.unpack('>H', payload[:2])[0] if len(payload) >= 2 else 1005)
                elif opcode != 10:
                    raise GatewayError('A control frame is not one the protocol has')
                continue
            if opcode not in (0, 1, 2) or (opcode == 0) == (self.kind is None):
                raise GatewayError('A frame is out of order')
            self.kind = opcode or self.kind
            self.parts.append(payload)
            if sum(map(len, self.parts)) > MAX_MESSAGE:
                raise GatewayError('A message is too large')
            if final:
                data, kind, self.parts, self.kind = b''.join(self.parts), self.kind, [], None
                if kind != 1:
                    raise GatewayError('A binary message came where only text was asked for')
                return data.decode('utf-8')


def _decode(text: str | None) -> dict:
    if text is None:
        raise GatewayError('Discord sent nothing in time')
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise GatewayError('Discord sent something that is not a gateway payload')
    return payload


class Gateway:
    """The bot's session on the gateway, kept up for as long as the bot runs (run, in a thread of its own).
    on_interaction receives each INTERACTION_CREATE event's data on this thread and must return at once."""
    def __init__(self, token: str, on_interaction, *, connect=open_socket, locate=gateway_bot, clock=time.monotonic,
                 sleep=time.sleep, rand=random.random):
        self.token, self.on_interaction = token, on_interaction
        self.connect, self.locate, self.clock, self.sleep, self.rand = connect, locate, clock, sleep, rand
        self.session = self.resume_host = self.sequence = None

    def run(self) -> None:
        """Connects, and connects again after every end, until Discord refuses the token, the version or the
        intents."""
        delay = 1
        while True:
            started, wait = self.clock(), 0.0
            try:
                self.connect_once()
            except Closed as error:
                if error.code in FATAL:
                    LOG.error('Discord refused the connection to its gateway (%d): the picture buttons are not '
                              'answered until the bot is started again', error.code)
                    return
                if error.code in NEW_SESSION:
                    self.session = None
                LOG.info('%s; connecting again', error)
            except GatewayError as error:
                LOG.info('%s; connecting again', error)
                wait = error.wait
            except DiscordError as error:
                LOG.warning('The address of Discord\'s gateway could not be asked for: %s', error)
                wait = error.retry_after or 0.0
            except Exception as error:  # Anything else (no network, a broken message) ends this connection only.
                LOG.warning('The connection to Discord\'s gateway failed: %s', type(error).__name__)
            delay = 1 if self.clock() - started >= 60 else min(delay * 2, 300)
            self.sleep(max(delay, wait))

    def connect_once(self) -> None:
        """One connection, from the handshake to its end, which is always an exception."""
        if self.session is None:
            url, remaining, reset_after = self.locate(self.token)
            if remaining <= KEEP_STARTS:
                raise GatewayError(f'Discord allows only {remaining} more new sessions for now', reset_after)
            match = GATEWAY.fullmatch(url)
            host = match[1] if match else 'gateway.discord.gg'
        else:
            host = self.resume_host
        try:
            websocket = WebSocket.open(host, self.connect, self.clock)
        except BaseException:
            self.session = None  # The address to resume at cannot be reached: the next connection starts anew.
            raise
        try:
            self._converse(websocket)
        finally:
            websocket.close()

    def _converse(self, websocket: WebSocket) -> None:
        hello = _decode(websocket.receive(TIMEOUT))
        data = hello.get('d')
        interval = data.get('heartbeat_interval') if hello.get('op') == 10 and isinstance(data, dict) else None
        if type(interval) not in (int, float) or not 1000 <= interval <= 600000:
            raise GatewayError('Discord did not say hello')
        interval /= 1000
        if self.session is None:
            websocket.send(json.dumps({'op': 2, 'd': {'token': self.token, 'intents': 0, 'properties': {
                'os': 'linux', 'browser': 'reframed-rehome-bot', 'device': 'reframed-rehome-bot'}}}))
        else:
            websocket.send(json.dumps({'op': 6, 'd': {'token': self.token, 'session_id': self.session,
                                                      'seq': self.sequence}}))
        beat_at, acknowledged = self.clock() + interval * self.rand(), True
        while True:
            text = websocket.receive(beat_at - self.clock())
            if text is None:
                if not acknowledged:
                    raise GatewayError('Discord did not acknowledge a heartbeat')
                websocket.send(json.dumps({'op': 1, 'd': self.sequence}))
                beat_at, acknowledged = self.clock() + interval, False
                continue
            payload = _decode(text)
            op = payload.get('op')
            if op == 0:
                self._dispatch(payload)
            elif op == 1:
                websocket.send(json.dumps({'op': 1, 'd': self.sequence}))
            elif op == 7:
                raise GatewayError('Discord asked for a new connection')
            elif op == 9:
                if payload.get('d') is not True:
                    self.session = None
                raise GatewayError('Discord ended the session')
            elif op == 11:
                acknowledged = True

    def _dispatch(self, payload: dict) -> None:
        if type(payload.get('s')) is int:
            self.sequence = payload['s']
        kind, data = payload.get('t'), payload.get('d')
        if kind == 'READY' and isinstance(data, dict):
            session, url = data.get('session_id'), data.get('resume_gateway_url')
            match = GATEWAY.fullmatch(url) if isinstance(url, str) else None
            valid = isinstance(session, str) and SESSION.fullmatch(session) and match
            self.session, self.resume_host = (session, match[1]) if valid else (None, None)
            LOG.info('Connected to Discord\'s gateway: presses of the picture buttons are answered')
        elif kind == 'INTERACTION_CREATE':
            try:
                self.on_interaction(data)
            except Exception as error:  # One press must not end the connection that serves all the others.
                LOG.warning('A button press could not be taken: %s', type(error).__name__)
