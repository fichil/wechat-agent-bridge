"""Loopback-only bridge adapter. No application database access."""
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import secrets
import sys
import threading
import time

if __name__ == '__main__':
    base = Path(__file__).resolve().parents[1]
    release = json.loads((base.parent / 'current.json').read_text('utf-8-sig'))['commit']
    sys.path[:0] = [str(base), str(base.parent / 'releases' / release)]

from backend.app import secret_protection
from backend.app.role_evolution import unique_object
from vidu_adapter.adapter import Adapter
from vidu_adapter.rtc import Browser
from vidu_adapter.wire import ProbeError

HOST = ('127.0.0.1', 18769)
PUBLIC_REASONS = frozenset({
    'text_no_transcript_timeout', 'text_incomplete_timeout', 'missing_patch',
    'ai_response_invalid', 'ai_empty_reply', 'reply_invalid', 'memory_limit',
    'billing_unconfirmed', 'end_unconfirmed', 'hangup_unconfirmed',
})


def load(state):
    return json.loads(secret_protection.reveal((state / 'credentials.dpapi').read_bytes()))


def log(state, **fields):
    with (state / 'events.jsonl').open('a', encoding='utf-8') as f:
        f.write(json.dumps(dict(time=datetime.now(timezone.utc).isoformat(), **fields)) + '\n')


class FifoGate:
    """Only the waiter itself may claim the slot. Expiry leaves no deferred job."""
    def __init__(self):
        self.condition = threading.Condition()
        self.waiters = deque()
        self.active = False

    def locked(self):
        with self.condition:
            return self.active or bool(self.waiters)

    def acquire(self, timeout):
        ticket = object()
        until = time.monotonic() + timeout
        with self.condition:
            self.waiters.append(ticket)
            try:
                while (left := until - time.monotonic()) > 0:
                    if not self.active and self.waiters[0] is ticket:
                        self.active = True
                        return True
                    self.condition.wait(left)
                return False
            finally:
                self.waiters.remove(ticket)
                self.condition.notify_all()

    def release(self):
        with self.condition:
            self.active = False
            self.condition.notify_all()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(6)

    def respond(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != '/health':
            return self.respond(404, {})
        ok = not self.server.adapter.blocked
        self.respond(200 if ok else 503, dict(ready=ok, busy=self.server.lock.locked()))

    def do_POST(self):
        size = self.headers.get('Content-Length', '')
        if not size.isascii() or not size.isdigit() or len(size) > 8 or not 0 < int(size) <= 33554432:
            return self.respond(413, {})
        # Drain small rejected requests before closing the Windows socket.
        valid = secrets.compare_digest(self.headers.get('Authorization', '').encode(), self.server.auth)
        if self.path != '/v1/chat/completions' or not valid:
            if int(size) <= 4096:
                self.rfile.read(int(size))
            return self.respond(404 if valid else 401, {})
        start = time.monotonic()
        raw = self.rfile.read(int(size))
        waiting = time.monotonic()
        if not self.server.lock.acquire(timeout=self.server.queue_seconds):
            log(self.server.state, error='queue_timeout', queue_ms=round((time.monotonic()-waiting)*1000))
            # Bridge will fail over on 422, but could resubmit a 429 to Vidu
            # after exhausting the other models.
            return self.respond(422, {'error': 'vidu_request_failed', 'reason': 'queue_timeout'})
        queue_ms = round((time.monotonic()-waiting)*1000)
        try:
            body = json.loads(raw, object_pairs_hook=unique_object)
            # Authenticated local clients may request the original representation
            # for a paired acceptance measurement. Validation and billing are identical.
            compact_groups = self.headers.get('X-Vidu-Group-Encoding') != 'original'
            result = self.server.adapter.complete(body, started=start, compact_groups=compact_groups)
        except Exception as exc:
            # Never write provider responses, SDK errors, chat data or URLs.
            code = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
            log(self.server.state, error=code, seconds=round(time.monotonic()-start, 2), queue_ms=queue_ms)
            body = {'error': 'vidu_request_failed'}
            if isinstance(exc, ProbeError) and code in PUBLIC_REASONS:
                body['reason'] = code
            return self.respond(422, body)
        finally:
            self.server.lock.release()
        log(self.server.state, completed=True, seconds=round(time.monotonic()-start, 2), queue_ms=queue_ms)
        self.respond(200, result)


class Server(ThreadingHTTPServer):
    queue_seconds = 10
    daemon_threads = False

    def server_close(self):
        super().server_close()
        if hasattr(self, 'adapter'):
            self.adapter.browser.close()


class BillingGuard:
    """Leave a durable hold even if the process dies during a paid request."""
    def __init__(self, state):
        self.path = state / 'billing-hold.dpapi'
        self.marker = None

    def reserve(self):
        pending = dict(pending_since=datetime.now(timezone.utc).isoformat())
        self.marker = secret_protection.protect(json.dumps(pending))
        with self.path.open('xb') as f:
            f.write(self.marker)

    def finish(self, report, hold):
        if self.marker is None or self.path.read_bytes() != self.marker:
            raise ProbeError('billing_unconfirmed')
        if hold:
            self.path.write_bytes(secret_protection.protect(json.dumps(report)))
        else:
            self.path.unlink()
        self.marker = None


def build(state):
    logging.getLogger('websockets').setLevel(logging.CRITICAL)
    config = load(state)
    billing = BillingGuard(state)

    def record(report, hold):
        billing.finish(report, hold)
        log(state, **{k: report.get(k) for k in ('call_mode', 'create_http', 'initialized', 'rtc_joined',
            'hangup_sent', 'ended', 'elapsed_seconds', 'credits_cost', 'billed_seconds',
            'rtc_open_ms', 'rebuilt', 'turns')})

    adapter = Adapter(Browser(state), config['key'], config['avatar'], record, reserve=billing.reserve)
    adapter.blocked = billing.path.exists()
    server = Server(HOST, Handler)
    server.state = state
    server.adapter = adapter
    server.auth = ('Bearer ' + config['local']).encode()
    server.lock = FifoGate()
    start = time.monotonic()
    try:
        adapter.browser.prewarm()
        log(state, prewarm_ms=round((time.monotonic()-start)*1000))
    except Exception:
        server.server_close()
        raise
    return server


if __name__ == '__main__':
    with build(base / 'state') as httpd:
        httpd.serve_forever()
