"""Serve one authenticated RTC page on a random loopback port for Edge."""
import base64
from contextlib import contextmanager, ExitStack, suppress
from hashlib import sha256
from pathlib import Path
import queue
import secrets
import threading
import time

import httpx
from websockets.sync.server import serve

from .edge import Edge
from .wire import check, remaining, ProbeError

HERE = Path(__file__).resolve().parent
SDK = 'https://g.alicdn.com/apsara-media-box/imp-web-rtc/7.1.9/aliyun-rtc-sdk.js'
SDK_HASH = '8100338351ce622a1d25e26997247e55b09135f458b90e748995b357ce26e376'
AUDIO_HASH = '43bb2c6490bb281e06acac8ecf6c8b6a6ea81db7cb91ad9d0160b594f3891273'


class Browser:
    def __init__(self, state):
        self.state = state
        self.edge = None
        cache = state / 'rtc-sdk.js'
        sdk = cache.read_bytes() if cache.exists() else httpx.get(
            SDK, timeout=15, trust_env=False, follow_redirects=False).raise_for_status().content
        check(sha256(sdk).hexdigest() == SDK_HASH, 'sdk_digest')
        if not cache.exists():
            cache.write_bytes(sdk)
        self.sdk = sdk.decode()
        audio = (HERE / 'describe.mp3').read_bytes()
        check(sha256(audio).hexdigest() == AUDIO_HASH, 'audio_digest')
        self.audio = base64.b64encode(audio).decode()
        self.page = '<!doctype html><meta name="referrer" content="no-referrer"><script>' + (
            HERE / 'rtc.js').read_text('utf-8') + '</script>'

    def close(self):
        edge, self.edge = self.edge, None
        if edge is not None:
            edge.close()

    def prewarm(self):
        with self.open(False, time.monotonic() + 30):
            pass  # SDK initialization only. No Vidu create or RTC join.
        check(self.edge is not None and self.edge.proc.poll() is None, 'edge_prewarm')

    @contextmanager
    def open(self, vision, deadline):
        # The service admits a single owner. Never retry after control passes
        # to the caller: session creation may already have been billed.
        for attempt in range(2):
            remaining(deadline)
            stack = ExitStack()
            try:
                rebuilt = bool(attempt) or self.edge is not None and self.edge.proc.poll() is not None
                if self.edge is None or rebuilt:
                    self.close()
                    self.edge = Edge(self.state / 'edge-warm')
                join = stack.enter_context(self._page(vision, min(deadline, time.monotonic() + 12)))
            except Exception:
                self.close()
                if attempt:
                    raise
                continue
            try:
                join.rebuilt = rebuilt
                yield join
            finally:
                try:
                    stack.close()
                except Exception:
                    # A failed disposal poisons the browser, never a verified reply.
                    with suppress(Exception):
                        self.close()
            return

    @contextmanager
    def _page(self, vision, deadline):
        path = '/' + secrets.token_urlsafe(28) + '/'
        ready = queue.Queue(maxsize=1)
        done = threading.Event()

        def request(conn, req):
            if req.headers.get('Host') != host:
                return conn.respond(403, 'forbidden')
            if req.path == path + 'rtc' and req.headers.get('Origin') == 'http://' + host:
                return None
            if req.path not in (path, path + 'sdk.js'):
                return conn.respond(404, 'unknown')
            page = req.path == path
            result = conn.respond(200, self.page if page else self.sdk)
            del result.headers['Content-Type']
            result.headers['Content-Type'] = ('text/html' if page else 'text/javascript') + '; charset=utf-8'
            result.headers['Cache-Control'] = 'no-store'
            return result

        def connected(conn):
            ready.put_nowait(conn)
            done.wait(90)

        with serve(connected, '127.0.0.1', 0, process_request=request, close_timeout=0.5,
                   open_timeout=5, max_size=64, compression=None) as server:
            host = '127.0.0.1:' + str(server.socket.getsockname()[1])
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with self.edge.page('http://' + host + path, deadline) as context:
                    try:
                        ws = ready.get(timeout=min(8, remaining(deadline)))
                    except queue.Empty:
                        raise ProbeError('rtc_open') from None
                    with ExitStack() as cleanup:
                        yield self._initialize(ws, vision, deadline, context, cleanup)
            finally:
                done.set()
                server.shutdown()
                thread.join(1)

    def _initialize(self, ws, vision, deadline, context, cleanup):
        def command(action, end, **data):
            import json
            sent = time.monotonic()
            ws.send(json.dumps(dict(action=action, **data)))
            result = ws.recv(timeout=min(10, remaining(end)))
            if action == 'ask' and result.startswith('ask:'):
                duration = float(result[4:])
                check(5 < duration < 12, 'rtc_audio_duration')
                return sent + duration
            check(action != 'ask' and result == action, 'rtc_' + action)

        def leave():
            with suppress(Exception):
                command('leave', time.monotonic() + 1)

        def join(rtc, end):
            check(rtc.get('provider', 'artc') == 'artc' and rtc.get('token') and
                  rtc.get('user_id'), 'invalid_rtc')
            command('join', end, token=rtc['token'], user=str(rtc['user_id']))
            cleanup.callback(leave)
            return lambda jpeg: command('ask', end, jpeg=jpeg)

        command('init', deadline, audio=self.audio if vision else None)
        join.context = context
        return join
