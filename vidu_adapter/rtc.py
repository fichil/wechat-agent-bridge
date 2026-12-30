"""Serve one authenticated RTC page on a random loopback port for Edge."""
import base64
from contextlib import contextmanager, suppress
from hashlib import sha256
from pathlib import Path
import queue
import secrets
import subprocess
import threading
import time

import httpx
from websockets.sync.server import serve

from .wire import check, remaining, ProbeError

HERE = Path(__file__).resolve().parent
SDK = 'https://g.alicdn.com/apsara-media-box/imp-web-rtc/7.1.9/aliyun-rtc-sdk.js'
SDK_HASH = '8100338351ce622a1d25e26997247e55b09135f458b90e748995b357ce26e376'
AUDIO_HASH = '43bb2c6490bb281e06acac8ecf6c8b6a6ea81db7cb91ad9d0160b594f3891273'
EDGE = Path(r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe')


class Browser:
    def __init__(self, state):
        self.state = state
        self.closing = None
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

    @contextmanager
    def open(self, vision, deadline):
        # Windows may finish terminating a process asynchronously under memory
        # pressure. Never discard an accepted, already billed reply for this.
        if self.closing is not None:
            self.closing.wait(timeout=min(6, remaining(deadline)))
            self.closing = None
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
            args = [str(EDGE), '--headless=new', '--no-first-run', '--disable-background-networking',
                    '--disable-extensions', '--inprivate', '--use-fake-device-for-media-stream',
                    '--autoplay-policy=no-user-gesture-required', '--mute-audio', '--disable-sync',
                    '--user-data-dir=' + str(self.state / ('video' if vision else 'audio')),
                    'http://' + host + path]
            proc = subprocess.Popen(args, creationflags=subprocess.CREATE_NO_WINDOW,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                try:
                    ws = ready.get(timeout=min(15, remaining(deadline)))
                except queue.Empty:
                    raise ProbeError('rtc_open') from None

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

                def join(rtc, end):
                    check(rtc.get('provider', 'artc') == 'artc' and rtc.get('token') and
                          rtc.get('user_id'), 'invalid_rtc')
                    command('join', end, token=rtc['token'], user=str(rtc['user_id']))
                    return lambda jpeg: command('ask', end, jpeg=jpeg)

                command('init', deadline, audio=self.audio if vision else None)
                yield join
                with suppress(Exception):
                    command('leave', time.monotonic() + 1)
            finally:
                done.set()
                server.shutdown()
                thread.join(1)
                try:
                    proc.wait(timeout=0.6)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    self.closing = proc
