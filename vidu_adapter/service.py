"""Loopback-only bridge adapter. No application database access."""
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
        raw = self.rfile.read(int(size))
        if not self.server.lock.acquire(blocking=False):
            return self.respond(429, {})
        start = time.monotonic()
        try:
            body = json.loads(raw, object_pairs_hook=unique_object)
            result = self.server.adapter.complete(body)
        except Exception as exc:
            # Never write provider responses, SDK errors, chat data or URLs.
            code = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
            log(self.server.state, error=code, seconds=round(time.monotonic()-start, 2))
            body = {'error': 'vidu_request_failed'}
            if isinstance(exc, ProbeError) and code in PUBLIC_REASONS:
                body['reason'] = code
            return self.respond(422, body)
        finally:
            self.server.lock.release()
        log(self.server.state, completed=True, seconds=round(time.monotonic()-start, 2))
        self.respond(200, result)


def build(state):
    logging.getLogger('websockets').setLevel(logging.CRITICAL)
    config = load(state)
    blocked = state / 'billing-hold.dpapi'

    def record(report, hold):
        if hold:
            blocked.write_bytes(secret_protection.protect(json.dumps(report)))
        log(state, **{k: report.get(k) for k in ('call_mode', 'create_http', 'initialized', 'rtc_joined',
            'hangup_sent', 'ended', 'elapsed_seconds', 'credits_cost', 'billed_seconds')})

    adapter = Adapter(Browser(state), config['key'], config['avatar'], record)
    adapter.blocked = blocked.exists()
    server = ThreadingHTTPServer(HOST, Handler)
    server.state = state
    server.adapter = adapter
    server.auth = ('Bearer ' + config['local']).encode()
    server.lock = threading.Lock()
    return server


if __name__ == '__main__':
    with build(base / 'state') as httpd:
        httpd.serve_forever()
