"""Timing metadata only. Missing timestamps are never inferred from message age."""
from datetime import datetime, timezone
import json


def interval(run, key, start, end):
    if start and end:
        elapsed = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
        if elapsed >= 0:
            run.setdefault('timings_ms', {})[key] = round(elapsed * 1000, 3)


def note_request(db, run):
    ids = run.get('reply_trigger_ids')
    if not ids or (run.get('round_id') and run.get('processing_type') != 'realtime_reply'):
        return
    if run['attempt_count'] == 1:
        run['first_request_started_at'] = run['request_started_at']
    if not run.get('received_at'):
        table = 'group_message_eligibility' if run.get('processing_type') == 'realtime_reply' else 'private_reply_observations'
        # A partially observed merged batch cannot supply a reliable first timestamp.
        earliest, n = db.execute(
            f'SELECT MIN(o.observed_at),COUNT(o.observed_at) FROM json_each(?) j '
            f'LEFT JOIN {table} o ON o.message_id=j.value', (json.dumps(ids),)).fetchone()
        if earliest is not None and n == len(ids):
            run['received_at'] = datetime.fromtimestamp(earliest, timezone.utc).isoformat()
    interval(run, 'received_to_request', run.get('received_at'), run['request_started_at'])
    interval(run, 'received_to_first_request', run.get('received_at'), run.get('first_request_started_at'))


def note_first_sent(run, confirmed):
    if not run.get('reply_trigger_ids') or run.get('first_sent_at'):
        return
    run['first_sent_at'] = confirmed
    interval(run, 'generated_to_first_sent', run.get('completed_at'), confirmed)
    interval(run, 'received_to_first_sent', run.get('received_at'), confirmed)
