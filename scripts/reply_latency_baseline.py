"""Read-only report on automatic private replies and exact group mentions.

Only scalar timestamps, states and counts leave SQLite. No message bodies,
addresses, model prompts or credentials are needed. Compatible with old archives.
"""
import argparse
import hashlib
import json
import math
import sqlite3
import statistics
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def instant(value):
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError("use ISO timestamps with an explicit timezone")
    return dt.astimezone(timezone.utc)


def summary(values):
    values = sorted(values)
    return dict(n=len(values), median_s=round(statistics.median(values), 3) if values else None,
                p90_s=round(values[math.ceil(.9 * len(values)) - 1], 3) if len(values) >= 10 else None)


def config_label(key):
    # Stable across windows without exporting profile IDs or names.
    return 'config_' + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:12]


SQL = """
WITH runs AS (
    SELECT r.run_id, r.status,
        CASE WHEN c.source_id LIKE '%@chatroom' THEN 'group_mention' ELSE 'private' END AS scene,
        json_extract(r.payload,'$.started_at') AS started,
        json_extract(r.payload,'$.received_at') AS received,
        coalesce(json_extract(r.payload,'$.first_request_started_at'),json_extract(r.payload,'$.profile_attempts[0].started_at'),
          CASE WHEN json_extract(r.payload,'$.attempt_count')=1
               THEN json_extract(r.payload,'$.request_started_at') END) AS requested,
        json_extract(r.payload,'$.completed_at') AS generated,
        json_extract(r.payload,'$.profile_id') AS profile,
        json_extract(r.payload,'$.profile_revision') AS revision,
        json_extract(r.payload,'$.attempt_count') AS attempts,
        json_extract(r.payload,'$.timings_ms.model_request') AS model_ms
    FROM ai_runs r JOIN conversations c USING(account_id,conversation_id)
    WHERE json_extract(r.payload,'$.trigger')='auto'
      AND json_extract(r.payload,'$.started_at') >= ?1 AND json_extract(r.payload,'$.started_at') <= ?2
      AND ((c.source_id LIKE '%@chatroom' AND json_extract(r.payload,'$.processing_type')='realtime_reply')
        OR (c.source_id NOT LIKE '%@chatroom' AND json_array_length(r.payload,'$.reply_trigger_ids')>0))
), successes AS (
    SELECT run_id, started_at, completed_at,
           row_number() OVER (PARTITION BY run_id ORDER BY completed_at,attempt_id) AS seq
    FROM delivery_attempts WHERE part_index=0 AND status='sent'
      AND completed_at>=?1 AND completed_at<=?2
)
SELECT r.*, d.status AS delivery, d.confirmation, d.created_at AS queued,
       a.started_at AS claimed, a.completed_at AS confirmed
FROM runs r LEFT JOIN deliveries d ON d.run_id=r.run_id AND d.part_index=0
LEFT JOIN successes a ON a.run_id=r.run_id AND a.seq=1
"""


def measure(rows):
    counts, profiles, metrics = Counter(), Counter(), defaultdict(list)
    bad_intervals = Counter()
    def interval(key, start, end):
        if start and end:
            elapsed = (instant(end) - instant(start)).total_seconds()
            if elapsed >= 0:
                metrics[key].append(elapsed)
            else:
                bad_intervals[key] += 1

    outcomes = Counter()
    for row in rows:
        counts['runs'] += 1
        profiles[(row['profile'], row['revision'])] += 1
        counts['retried_runs'] += int((row['attempts'] or 0) > 1)
        counts['missing_observation'] += int(not row['received'])
        interval('observed_to_first_request', row['received'], row['requested'])
        if row['model_ms'] is not None and row['model_ms'] >= 0:
            metrics['model_reported'].append(row['model_ms']/1000)
        if row['delivery'] == 'sent' and row['confirmation'] in ('native','native_archive'):
            outcomes['native_sent'] += 1
            counts['missing_first_confirmation_time'] += int(not row['confirmed'])
            interval('generated_to_first_sent', row['generated'], row['confirmed'])
            interval('observed_to_first_sent', row['received'], row['confirmed'])
            interval('queued_to_successful_claim', row['queued'], row['claimed'])
            interval('successful_claim_to_sent', row['claimed'], row['confirmed'])
        elif row['delivery'] == 'sent':
            outcomes['other_confirmation'] += 1
        else:
            outcomes[row['delivery'] or ('run_' + row['status'])] += 1
    return dict(runs=counts['runs'], first_part_outcomes=dict(outcomes),
                retried_runs=counts['retried_runs'], missing_observation=counts['missing_observation'],
                missing_first_confirmation_time=counts['missing_first_confirmation_time'],
                profile_revision_count=len(profiles), invalid_intervals=dict(bad_intervals),
                seconds={k:summary(metrics[k]) for k in (
                    'observed_to_first_sent','observed_to_first_request','model_reported',
                    'generated_to_first_sent','queued_to_successful_claim','successful_claim_to_sent')})


def report(db, since, until):
    if since >= until:
        raise ValueError("since must precede the measurement time")
    db.row_factory = sqlite3.Row
    groups = defaultdict(list)
    for row in db.execute(SQL, (since.isoformat(), until.isoformat())):
        groups[row['scene']].append(row)
    profiles = sorted({(row['profile'] or '', row['revision'] or 0)
                       for rows in groups.values() for row in rows})
    pending = dict(db.execute("""
        SELECT CASE WHEN c.source_id LIKE '%@chatroom' THEN 'group_mention' ELSE 'private' END, count(*)
        FROM reply_triggers t JOIN conversations c USING(account_id,conversation_id)
        JOIN ai_sessions s USING(account_id,conversation_id)
        WHERE t.epoch=s.epoch AND t.consumed_run_id IS NULL GROUP BY 1"""))
    return dict(since_utc=since.isoformat(), observed_at_utc=until.isoformat(),
                cohort="automatic runs started in window with identified reply targets",
                unconsumed_current_epoch_triggers={s:pending.get(s,0) for s in ('private','group_mention')},
                scenes={s:measure(groups[s]) for s in ('private','group_mention')},
                by_config={config_label(key):{s:measure([r for r in groups[s]
                           if (r['profile'] or '',r['revision'] or 0)==key])
                           for s in ('private','group_mention')} for key in profiles})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--since", required=True, type=instant)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")  # One WAL snapshot for runs, observations and pending triggers.
        print(json.dumps(report(conn, args.since, datetime.now(timezone.utc)), indent=2))
