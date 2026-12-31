"""Apply an explicit new-messages-only recovery before starting business workers.

The local request is an operations instruction, not a default startup action.
Its durable receipt makes restarts idempotent. No submitted send is retried.
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

REQUEST_FILE = 'reply-recovery-request.json'


def apply_startup_request(store, data):
    request_path = Path(data) / REQUEST_FILE
    if not request_path.is_file(): return None
    raw = request_path.read_bytes()
    if len(raw) > 16384: raise ValueError('回复恢复请求过大，未启动自动回复。')
    request = json.loads(raw)
    rid = request.get('request_id', '')
    if (request.get('version') != 1 or request.get('mode') != 'new_messages_only'
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,96}', rid)):
        raise ValueError('回复恢复请求无效，未启动自动回复。')
    marker = 'reply-recovery:' + rid
    request_hash = hashlib.sha256(raw).hexdigest()

    def apply():
        db = store.db
        saved = db.execute('SELECT value FROM metadata WHERE key=?', (marker,)).fetchone()
        if saved:
            receipt = json.loads(saved[0])
            if receipt['request_sha256'] != request_hash:
                raise ValueError('相同恢复请求的内容已变化，未启动自动回复。')
            return receipt
        expires = datetime.fromisoformat(request['expires_at'])
        if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
            raise ValueError('回复恢复请求已过期，未启动自动回复。')
        if db.execute('PRAGMA user_version').fetchone()[0] != 13:
            raise ValueError('回复恢复只支持当前数据库版本。')
        if db.execute("SELECT 1 FROM deliveries WHERE status='sending'").fetchone():
            raise ValueError('仍有在途发送，未设置回复恢复分界。')
        # Business workers have not started. Save and validate a separate backup
        # before the transaction; preserve it even if the transaction fails.
        directory = Path(data) / 'maintenance-backups'
        directory.mkdir(exist_ok=True)
        backup = directory / ('reply-recovery-' + rid + '-' + uuid4().hex + '.sqlite3')
        with closing(sqlite3.connect(backup)) as target:
            db.backup(target)
            if target.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or target.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('回复恢复前备份校验失败，未修改业务数据。')
        with backup.open('rb') as stream:
            backup_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
        cutoff = datetime.now(timezone.utc).isoformat()
        sessions = []
        with db:
            db.execute('BEGIN IMMEDIATE')
            for aid, cid in db.execute('SELECT account_id,conversation_id FROM conversation_preferences WHERE ai_enabled=1').fetchall():
                if store._manual_pause(aid,cid) or store._resume_members(aid,cid):
                    continue
                previous_epoch = store._ai_session(aid, cid)['epoch']
                # Cancel unsubmitted work, preserving all historical content and
                # native outcomes (including unknown/sent attempts).
                for row in db.execute("SELECT payload FROM ai_runs WHERE account_id=? AND conversation_id=? "
                                      "AND status IN ('queued','running','suspended')", (aid, cid)).fetchall():
                    run = json.loads(row[0])
                    run.update(status='cancelled', error='reply_recovery_cutoff',
                               message='恢复前的积压任务已停止，仅处理恢复后的新消息。',
                               completed_at=cutoff, next_retry_at=None)
                    store._ai_write_run(run)
                    db.execute('DELETE FROM ai_request_snapshots WHERE run_id=?', (run['run_id'],))
                    db.execute('DELETE FROM reply_candidates WHERE run_id=?', (run['run_id'],))
                db.execute("UPDATE ai_message_state SET status='pending' WHERE status='processing' AND message_id IN "
                           "(SELECT message_id FROM messages WHERE account_id=? AND conversation_id=?)", (aid, cid))
                db.execute("UPDATE deliveries SET status='cancelled',code='reply_recovery_cutoff' "
                           "WHERE account_id=? AND conversation_id=? AND status IN ('queued','failed')", (aid, cid))
                for table in ('reply_triggers', 'group_message_eligibility'):
                    db.execute('UPDATE ' + table + ' SET consumed_run_id=? WHERE account_id=? AND conversation_id=? AND consumed_run_id IS NULL',
                               (marker, aid, cid))
                for row in db.execute("SELECT round_id,payload FROM group_rounds WHERE account_id=? AND conversation_id=? AND status='active'", (aid, cid)).fetchall():
                    payload = json.loads(row['payload'])
                    payload['status'] = 'cancelled'
                    db.execute("UPDATE group_rounds SET status='cancelled',payload=? WHERE round_id=?", (json.dumps(payload), row['round_id']))
                db.execute('UPDATE ai_sessions SET epoch=epoch+1,auto_pending=0 WHERE account_id=? AND conversation_id=?', (aid, cid))
                store._delivery_enable(aid, cid)
                db.execute('UPDATE delivery_sessions SET enabled_at=? WHERE account_id=? AND conversation_id=?', (cutoff, aid, cid))
                # A pre-recovery login snapshot must not revive the old epoch.
                state = store._compatibility_row(aid)
                snapshot = json.loads(state['snapshot'])
                if snapshot.pop('reply_resume', None) is not None:
                    db.execute('UPDATE compatibility_state SET snapshot=? WHERE scope=?', (json.dumps(snapshot), aid))
                sessions.append(dict(account_id=aid, conversation_id=cid, previous_epoch=previous_epoch,
                                     epoch=store._ai_session(aid, cid)['epoch']))
            receipt = dict(request_id=rid, request_sha256=request_hash, mode='new_messages_only',
                           cutoff=cutoff, backup=str(backup), backup_sha256=backup_hash, sessions=sessions)
            db.execute('INSERT INTO metadata(key,value) VALUES(?,?)', (marker, json.dumps(receipt)))
        return receipt

    return store.call(apply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--request-id', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,96}', args.request_id):
        parser.error('Invalid request ID')
    data = args.data.resolve(strict=True)
    if not (data / 'bridge.sqlite3').is_file(): parser.error('Expected existing bridge.sqlite3')
    request = dict(version=1, request_id=args.request_id, mode='new_messages_only',
                   expires_at=(datetime.now(timezone.utc) + timedelta(hours=24)).isoformat())
    path = data / REQUEST_FILE
    with path.open('x', encoding='utf-8') as stream:
        json.dump(request, stream)
    print(json.dumps(dict(status='requested', path=str(path), request_id=args.request_id)))


if __name__ == '__main__': main()
