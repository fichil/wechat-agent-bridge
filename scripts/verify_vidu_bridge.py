"""Run the paid synthetic acceptance on a managed installation before activating the sidecar."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
import threading
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--paid', action='store_true', required=True)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    base = root / 'vidu'
    state = base / 'state'
    commit = json.loads((root / 'current.json').read_text('utf-8-sig'))['commit']
    sys.path[:0] = [str(base), str(root / 'releases' / commit)]

    import httpx
    from backend.app.ai_models import ProfileFields
    from backend.app.voice_provider import SpeechProvider
    from vidu_adapter.acceptance import exercise
    from vidu_adapter.adapter import PROFILE
    from vidu_adapter.service import build, load
    from vidu_adapter.wire import ProbeError, check

    report = dict(commit=commit, passed=False, checks={})
    report['files'] = {p.name: sha256(p.read_bytes()).hexdigest()
                       for p in (base / 'vidu_adapter').iterdir() if p.is_file()}
    uri = (root / 'data' / 'bridge.sqlite3').as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        instructions, report['revision'] = db.execute(
            'SELECT instructions, revision FROM ai_settings WHERE singleton=1').fetchone()
    token = load(state)['local']
    log = state / 'events.jsonl'
    target = base / f'acceptance-{time.time_ns()}.json'

    def record(name, ms):
        report['checks'][name] = ms
        target.write_text(json.dumps(report), 'utf-8')
        print(name, ms, flush=True)

    # Binding the same loopback port prevents running against an active service.
    with build(state) as server:
        check(not server.adapter.blocked, 'billing_unconfirmed')
        offset = log.stat().st_size if log.exists() else 0
        with target.open('x', encoding='utf-8') as f:
            json.dump(report, f)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            response = httpx.post(PROFILE['base_url'] + '/chat/completions', json={}, trust_env=False)
            check(response.status_code == 401, 'authentication')
            verification = exercise(token, record, instructions)
            verification['speech'] = SpeechProvider().test(ProfileFields(**PROFILE).model_dump(), token)
            report['verification'] = verification
        except Exception as exc:
            report['failure'] = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
        finally:
            server.shutdown()

    events = []
    if log.exists():
        with log.open('rb') as f:
            f.seek(offset)
            events = [json.loads(line) for line in f]
    report['cost'] = sum(x.get('credits_cost') or 0 for x in events)
    report['lives'] = sum(x.get('ended') is True for x in events)
    report['errors'] = [x['error'] for x in events if 'error' in x]
    report['passed'] = ('verification' in report and not report['errors'] and report['lives'] == 10
                        and not server.adapter.blocked and all(x.get('hangup_sent') for x in events if 'ended' in x))
    target.write_text(json.dumps(report), 'utf-8')
    print(target.name, report['passed'], report['cost'], report['lives'], report.get('failure', ''))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
