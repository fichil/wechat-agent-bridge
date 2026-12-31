"""Version 1 isolated recognition worker. No conversation or text generation."""

import hashlib
import json
from pathlib import Path
import sys
from vidu_adapter.adapter import Adapter
from vidu_adapter.rtc import Browser, AUDIO_HASH, HERE
from vidu_adapter.service import BillingGuard, load


def run(state, request):
    if request["protocol"] != 1:
        raise ValueError("protocol")
    if request["operation"] == "check":
        return hashlib.sha256((HERE / "describe.mp3").read_bytes()).hexdigest() == AUDIO_HASH
    config = load(state)
    billing = BillingGuard(state)
    if billing.path.exists():
        raise RuntimeError("billing_unconfirmed")
    browser = Browser(state)
    try:
        adapter = Adapter(browser, config["key"], config["avatar"], billing.finish, reserve=billing.reserve)
        return adapter.describe(request["jpeg"])
    finally:
        browser.close()


def main():
    request = json.loads(sys.stdin.buffer.read(12 * 1024 * 1024))
    result = run(Path(sys.argv[2]), request)
    sys.stdout.buffer.write(json.dumps(dict(protocol=1, result=result)).encode())
