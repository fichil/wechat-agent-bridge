"""Durable trigger eligibility and an at-most-one-attempt outbox per reply part."""
from datetime import datetime, timezone
import json
import re
import time
import unicodedata
from uuid import uuid4
from .conversations import ConversationError
from .reply_timing import note_first_sent

REPLY_FORMAT_VERSION = 3
ISOLATED_UNKNOWN = 'send_unknown_isolated'


def delivery_blocking_sql(alias='', *, queued=True):
    """One blocking rule for model selection, outbox selection and atomic claim."""
    prefix = alias + '.' if alias else ''
    states = "'failed','sending','queued'" if queued else "'failed','sending'"
    return (f"({prefix}status IN ({states}) OR ({prefix}status='unknown' "
            f"AND COALESCE({prefix}code,'')<>'{ISOLATED_UNKNOWN}'))")


DELIVERY_SCHEMA = (
    "CREATE TABLE delivery_sessions(account_id TEXT NOT NULL, conversation_id TEXT NOT NULL, enabled_at TEXT NOT NULL, watermarks TEXT NOT NULL, last_trigger_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(account_id,conversation_id), FOREIGN KEY(account_id,conversation_id) REFERENCES conversations(account_id,conversation_id))",
    "CREATE TABLE reply_triggers(message_id TEXT PRIMARY KEY REFERENCES messages, account_id TEXT NOT NULL, conversation_id TEXT NOT NULL, epoch INTEGER NOT NULL, consumed_run_id TEXT)",
    "CREATE TABLE deliveries(run_id TEXT NOT NULL REFERENCES ai_runs, part_index INTEGER NOT NULL, account_id TEXT NOT NULL, conversation_id TEXT NOT NULL, epoch INTEGER NOT NULL, target TEXT NOT NULL, text TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, code TEXT, confirmation TEXT, archive_message_id TEXT, created_at TEXT NOT NULL, PRIMARY KEY(run_id,part_index))",
    "CREATE INDEX delivery_queue ON deliveries(status,account_id,conversation_id)",
    "CREATE TABLE delivery_attempts(attempt_id TEXT PRIMARY KEY,run_id TEXT NOT NULL,part_index INTEGER NOT NULL,started_at TEXT NOT NULL,completed_at TEXT,status TEXT NOT NULL,code TEXT,FOREIGN KEY(run_id,part_index) REFERENCES deliveries(run_id,part_index))",
)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def text_units(text):
    """Keep combining marks, emoji modifiers/ZWJ chains and flag pairs together."""
    unit=''; regional=0
    for ch in text:
        cp=ord(ch)
        is_regional=0x1F1E6<=cp<=0x1F1FF
        extend=(unicodedata.category(ch).startswith('M') or cp==0x200D or
                0x1F3FB<=cp<=0x1F3FF or 0xE0020<=cp<=0xE007F)
        joined=unit and (extend or unit.endswith('\u200d') or (is_regional and regional==1) or (unit=='\r' and ch=='\n'))
        if unit and not joined:
            yield unit
            unit=''; regional=0
        unit+=ch
        regional=regional+1 if is_regional else 0
    if unit: yield unit


def split_reply(text, limit=1000):
    if '\0' in text:
        raise ConversationError('reply_invalid', '回复包含无法发送的 NUL 字符。', 422)
    parts=[]; part=''; length=0
    for ch in text_units(text):
        width=len(ch.encode('utf-8'))
        if width>limit:
            raise ConversationError('reply_invalid', '回复包含超过单段限制的连续组合字符。', 422)
        if length+width>limit:
            parts.append(part); part=''; length=0
        part+=ch; length+=width
    if part: parts.append(part)
    return parts


class DeliveryStoreMixin:
    def _delivery_enable(self, aid, cid):
        watermarks={r['shard']+'|'+r['table_name']:dict(generation=r['generation'],
                    upper=max(r['last_id'],r['upper_id'] or 0)) for r in self.db.execute(
            'SELECT * FROM sync_state WHERE account_id=? AND source_id=(SELECT source_id FROM conversations WHERE conversation_id=?)',(aid,cid))}
        self.db.execute('INSERT OR REPLACE INTO delivery_sessions VALUES(?,?,?,?,0)',(aid,cid,stamp(),json.dumps(watermarks)))

    def _delivery_resume(self, aid, cid, previous_epoch):
        # Re-login is not a user enable action: retain its original time/cursor.
        if not self.db.execute('SELECT 1 FROM delivery_sessions WHERE account_id=? AND conversation_id=?',(aid,cid)).fetchone():
            self._delivery_enable(aid,cid)
            return
        epoch = self._ai_session(aid,cid)['epoch']
        if previous_epoch is None or epoch != previous_epoch + 1:
            return  # A user disable/re-enable during the outage starts a new window.
        for table in ('reply_triggers','group_message_eligibility'):
            self.db.execute('UPDATE '+table+' SET epoch=? WHERE account_id=? AND conversation_id=? AND epoch=? AND consumed_run_id IS NULL',
                            (epoch,aid,cid,previous_epoch))
        self._delivery_reopen_pending(aid,cid)
        if any(self.db.execute('SELECT 1 FROM '+table+' WHERE account_id=? AND conversation_id=? AND epoch=? AND consumed_run_id IS NULL LIMIT 1',
                              (aid,cid,epoch)).fetchone() for table in ('reply_triggers','group_message_eligibility')):
            self.db.execute('UPDATE ai_sessions SET auto_pending=1 WHERE account_id=? AND conversation_id=?',(aid,cid))

    def _delivery_recover(self):
        self.db.execute("UPDATE deliveries SET status='unknown',code='send_interrupted' WHERE status='sending'")
        self.db.execute("UPDATE delivery_attempts SET status='unknown',code='send_interrupted',completed_at=? WHERE status='sending'",(stamp(),))

    def _delivery_preference_change(self, previous, current):
        aid,cid=current['account_id'],current['conversation_id']
        if current['ai_enabled'] and not previous['ai_enabled']:
            self._delivery_enable(aid,cid)
        if previous['ai_enabled'] and not current['ai_enabled']:
            self.db.execute("UPDATE deliveries SET status='cancelled',code='ai_disabled' WHERE account_id=? AND conversation_id=? AND status IN ('queued','failed')",(aid,cid))

    def _delivery_note_message(self, aid, cid, item, ref, incremental):
        if item.get('is_self') is True:
            # Corroboration only; this never resolves an ambiguous native call.
            if self.db.execute('SELECT 1 FROM deliveries WHERE archive_message_id=?',(item['message_id'],)).fetchone(): return
            candidates=self.db.execute("SELECT d.run_id,d.part_index FROM deliveries d WHERE d.kind='text' AND d.account_id=? AND d.conversation_id=? AND d.text=? AND d.archive_message_id IS NULL AND d.status IN ('sent','sending','unknown') AND EXISTS(SELECT 1 FROM delivery_attempts a WHERE a.run_id=d.run_id AND a.part_index=d.part_index AND unixepoch(a.started_at)<=unixepoch(?))",(aid,cid,item.get('content',{}).get('text'),item.get('sent_at') or '')).fetchall()
            if len(candidates)==1:
                self.db.execute('UPDATE deliveries SET archive_message_id=? WHERE run_id=? AND part_index=?',(item['message_id'],*candidates[0]))
            return
        if not incremental or item.get('is_self') is not False or item.get('type') not in ('text','image','sticker','voice','video'):
            return
        if not self._compatibility_capture_allowed(aid) and not self._compatibility_defer_triggers(aid):
            return
        prefs=self._preferences(aid,cid)
        if not prefs['ai_enabled']: return
        session=self.db.execute('SELECT * FROM delivery_sessions WHERE account_id=? AND conversation_id=?',(aid,cid)).fetchone()
        if not session or not item.get('sent_at'): return
        try:
            if datetime.fromisoformat(item['sent_at'].replace('Z','+00:00')) < datetime.fromisoformat(session['enabled_at']): return
        except ValueError: return
        conv=self._conversation(aid,cid); source=conv['source_id']
        mark=next((v for k,v in json.loads(session['watermarks']).items() if k.startswith(ref['shard']+'|')),None)
        if mark and mark['generation']==ref.get('generation') and ref['local_id']<=mark['upper']: return
        self._paused_arrival(aid,cid,item['message_id'])
        if source.endswith('@chatroom'):
            counted = self._group_note_live(aid, cid, item)
            if (item.get('mention_status')!='known' or item.get('mentions_all') or
                    self._account(aid)['wxid'] not in item.get('mentioned_wxids',[])): return counted
        elif conv['category'] not in ('contact','enterprise_contacts'):
            return
        # Messages already owned by a running batch do not extend the next batch's merge window.
        pending = self.db.execute("SELECT 1 FROM reply_triggers t WHERE t.account_id=? AND t.conversation_id=? "
                                  "AND t.epoch=? AND t.consumed_run_id IS NULL AND NOT EXISTS ("
                                  "SELECT 1 FROM ai_run_messages rm JOIN ai_runs r USING(run_id) "
                                  "WHERE rm.message_id=t.message_id AND r.status IN ('queued','running')) LIMIT 1",
                                  (aid, cid, self._ai_session(aid,cid)['epoch'])).fetchone()
        inserted=self.db.execute('INSERT OR IGNORE INTO reply_triggers VALUES(?,?,?,?,NULL)',
            (item['message_id'],aid,cid,self._ai_session(aid,cid)['epoch'])).rowcount
        if inserted:
            if source.endswith('@chatroom'):
                self._group_silence_round(aid, cid)
            else:
                self.db.execute('INSERT INTO private_reply_observations VALUES(?,?)',
                                (item['message_id'], time.time()))
            if not pending:
                self.db.execute('UPDATE delivery_sessions SET last_trigger_at=? WHERE account_id=? AND conversation_id=?',(time.time(),aid,cid))
            # A history refresh may have memorized this message before the live cursor reaches it.
            self.db.execute("UPDATE ai_message_state SET status='pending',memorized_at=NULL WHERE message_id=? AND status='memorized'",(item['message_id'],))
            self.db.execute('UPDATE ai_sessions SET auto_pending=1 WHERE account_id=? AND conversation_id=?',(aid,cid))

        return bool(inserted)

    def _delivery_reopen_pending(self, aid, cid):
        # Eligibility discovered during a memory-only model call belongs to its next round.
        group = self._group_round(aid, cid)
        held = group['reply_trigger_ids'] if group and not group.get('memory_only') else []
        exclusion = ' AND message_id NOT IN (' + ','.join('?' for _ in held) + ')' if held else ''
        self.db.execute("UPDATE ai_message_state SET status='pending',memorized_at=NULL WHERE status='memorized' AND message_id IN (SELECT message_id FROM reply_triggers WHERE account_id=? AND conversation_id=? AND epoch=? AND consumed_run_id IS NULL)"+exclusion,(aid,cid,self._ai_session(aid,cid)['epoch'],*held))

    def _reply_ids(self, aid, cid, mids):
        if not mids: return []
        epoch=self._ai_session(aid,cid)['epoch']
        return [r[0] for r in self.db.execute('SELECT message_id FROM reply_triggers WHERE account_id=? AND conversation_id=? AND epoch=? AND consumed_run_id IS NULL',(aid,cid,epoch)) if r[0] in mids]

    def _delivery_blocked(self, aid, cid):
        return bool(self.db.execute("SELECT 1 FROM deliveries WHERE account_id=? AND conversation_id=? AND " +
                                    delivery_blocking_sql() + " LIMIT 1", (aid, cid)).fetchone())

    def delivery_recovery_candidates(self):
        def query():
            return [dict(account_id=row[0]) for row in self.db.execute(
                "SELECT DISTINCT d.account_id FROM deliveries d "
                "JOIN conversation_preferences p USING(account_id,conversation_id) "
                "JOIN ai_sessions s USING(account_id,conversation_id) "
                "WHERE d.status='unknown' AND COALESCE(d.code,'')<>? "
                "AND p.ai_enabled=1 AND s.paused=0", (ISOLATED_UNKNOWN,))
                if not self._compatibility_blocked(row[0])]
        return self.call(query)

    def isolate_unknown_deliveries(self, aid, expected):
        """After a fresh idle-channel check, retain ambiguity but release new work."""
        def write():
            events, recovered = [], []
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                self._compatibility_check_fence(aid, expected)
                if self._compatibility_blocked(aid): return []
                if self.db.execute("SELECT 1 FROM deliveries WHERE account_id=? AND status='sending'", (aid,)).fetchone():
                    return []
                rows = self.db.execute(
                    "SELECT d.* FROM deliveries d JOIN conversation_preferences p USING(account_id,conversation_id) "
                    "JOIN ai_sessions s USING(account_id,conversation_id) "
                    "WHERE d.account_id=? AND d.status='unknown' AND COALESCE(d.code,'')<>? "
                    "AND p.ai_enabled=1 AND s.paused=0", (aid, ISOLATED_UNKNOWN)).fetchall()
                for row in rows:
                    rid, cid = row['run_id'], row['conversation_id']
                    evidence = json.loads(row['native_evidence'] or '{}')
                    evidence['bridge_recovery'] = dict(at=stamp(), original_code=row['code'],
                        action='isolate_without_retry', epoch=self._ai_session(aid, cid)['epoch'])
                    # Never change the outcome, confirmation, attempt count or native evidence.
                    self.db.execute("UPDATE deliveries SET code=?,native_evidence=? WHERE run_id=? AND part_index=? AND status='unknown'",
                                    (ISOLATED_UNKNOWN, json.dumps(evidence), rid, row['part_index']))
                    self.db.execute("UPDATE deliveries SET status='cancelled',code='unknown_reply_stopped' "
                                    "WHERE run_id=? AND status IN ('queued','failed')", (rid,))
                    recovered.append(dict(run_id=rid, conversation_id=cid, part_index=row['part_index']))
                for cid in {r['conversation_id'] for r in recovered}:
                    epoch = self._ai_session(aid, cid)['epoch']
                    pending = any(self.db.execute('SELECT 1 FROM ' + table +
                        ' WHERE account_id=? AND conversation_id=? AND epoch=? AND consumed_run_id IS NULL LIMIT 1',
                        (aid, cid, epoch)).fetchone() for table in ('reply_triggers', 'group_message_eligibility'))
                    if pending:
                        self.db.execute('UPDATE ai_sessions SET auto_pending=1 WHERE account_id=? AND conversation_id=?', (aid, cid))
                    events.append(self._ai_touch(aid, cid, []))
            for event in events: self.notify(event)
            return recovered
        return self.call(write)

    def _delivery_debouncing(self, aid, cid):
        if self._group_round(aid, cid): return False
        row=self.db.execute('SELECT last_trigger_at FROM delivery_sessions WHERE account_id=? AND conversation_id=?',(aid,cid)).fetchone()
        return bool(row and row[0]>time.time()-1) or (self._is_group(aid,cid) and self._group_debouncing(aid,cid))

    def _delivery_public(self, rid):
        parts=[dict(index=r['part_index'],kind=r['kind'],media=self._media_value(r['media_id']) if r['media_id'] else None,status=r['status'],attempts=r['attempts'],code=r['code'],
                    archive_message_id=r['archive_message_id'],confirmation=r['confirmation'], audio=self._audio_value(r['audio_id']) if r['audio_id'] else None)
               for r in self.db.execute('SELECT * FROM deliveries WHERE run_id=? ORDER BY part_index',(rid,))]
        statuses={p['status'] for p in parts}
        status=next((s for s in ('unknown','sending','failed','queued','cancelled','sent') if s in statuses),'not_required')
        return dict(status=status,sent_parts=sum(p['status']=='sent' for p in parts),total_parts=len(parts),parts=parts)

    def _delivery_context(self, aid, cid):
        return [dict(run_id=r['run_id'],reply=json.loads(r['payload']).get('reply'),delivery=self._delivery_public(r['run_id']))
                for r in self.db.execute("SELECT run_id,payload FROM ai_runs WHERE account_id=? AND conversation_id=? AND status='completed' ORDER BY rowid DESC LIMIT 10",(aid,cid))]

    def _queue_delivery(self, run):
        aid,cid,rid=run['account_id'],run['conversation_id'],run['run_id']
        # Capturing validated work is safe during transient holds. Claiming/sending
        # remains gated by the stricter compatibility check below.
        if not self._compatibility_capture_allowed(aid):
            run['reply']=''
            return
        mids=[r[0] for r in self.db.execute('SELECT message_id FROM ai_run_messages WHERE run_id=?',(rid,))]
        group_round = bool(run.get('round_id'))
        if group_round:
            if not self._ai_reply_envelope(run)['reply_allowed'] or not self._group_run_allowed(run):
                run['reply']=''
                return
            mids = run['reply_trigger_ids']
        triggers=[mid for mid in self._reply_ids(aid,cid,mids) if mid in run.get('reply_trigger_ids',[])]
        if not triggers and not (group_round and run['trigger_reason']=='group_threshold'):
            run['reply']=''
            return
        if not run.get('reply','').strip(): return
        self.db.executemany('UPDATE reply_triggers SET consumed_run_id=? WHERE message_id=? AND consumed_run_id IS NULL',((rid,mid) for mid in triggers))
        target=self._conversation(aid,cid)['source_id']
        parts = run.get('reply_parts')
        if parts is None: parts = [dict(index=i,kind='text',text=text) for i,text in enumerate(split_reply(run['reply']))]
        for part in parts:
            self.db.execute('INSERT INTO deliveries(run_id,part_index,account_id,conversation_id,epoch,target,text,status,created_at,kind,media_id,audio_id) VALUES(?,?,?,?,?,?,?,\'queued\',?,?,?,?)',
                (rid,part['index'],aid,cid,run['epoch'],target,part.get('text') or '',stamp(),part['kind'],part.get('media',{}).get('media_id'),part.get('audio',{}).get('audio_id')))

    def delivery_candidates(self):
        def query():
            return [dict(r) for r in self.db.execute("SELECT d.* FROM deliveries d JOIN conversation_preferences p USING(account_id,conversation_id) JOIN ai_sessions s USING(account_id,conversation_id) WHERE d.status='queued' AND p.ai_enabled=1 AND s.paused=0 AND NOT EXISTS(SELECT 1 FROM deliveries x WHERE x.account_id=d.account_id AND x.conversation_id=d.conversation_id AND " + delivery_blocking_sql('x', queued=False) + ") AND NOT EXISTS(SELECT 1 FROM deliveries x WHERE x.run_id=d.run_id AND x.part_index<d.part_index AND x.status<>'sent') ORDER BY d.rowid LIMIT 100") if self._delivery_format_supported(r['run_id']) and not self._compatibility_blocked(r["account_id"]) and self.configuration_ready(r["account_id"],r["conversation_id"])]
        return self.call(query)

    def _delivery_format_supported(self, rid):
        # A rollback must preserve every part of a media run, including preceding text.
        row = self.db.execute('SELECT payload FROM ai_runs WHERE run_id=?', (rid,)).fetchone()
        return bool(row and json.loads(row[0]).get('reply_format_version', 1) <= REPLY_FORMAT_VERSION)

    def claim_delivery(self, rid, part):
        def write():
            with self.db:
                row=self.db.execute('SELECT * FROM deliveries WHERE run_id=? AND part_index=?',(rid,part)).fetchone()
                if not row or row['status']!='queued': return None
                if not self._delivery_format_supported(rid): return None
                aid,cid=row['account_id'],row['conversation_id']
                if self._compatibility_blocked(aid): return None
                if not self._preferences(aid,cid)['ai_enabled'] or self._ai_session(aid,cid)['epoch']!=row['epoch']:
                    self.db.execute("UPDATE deliveries SET status='cancelled',code='ai_disabled' WHERE run_id=? AND part_index=?",(rid,part)); return None
                run = json.loads(self.db.execute('SELECT payload FROM ai_runs WHERE run_id=?',(rid,)).fetchone()[0])
                if run.get('trigger_reason')=='group_threshold' and not self._preferences(aid,cid)['group_proactive_message_threshold']:
                    self.db.execute("UPDATE deliveries SET status='cancelled',code='group_proactive_disabled' WHERE run_id=? AND part_index=?",(rid,part)); return None
                if self._ai_session(aid,cid)['paused']: return None
                if self.db.execute("SELECT 1 FROM deliveries WHERE account_id=? AND conversation_id=? AND " + delivery_blocking_sql(queued=False),(aid,cid)).fetchone(): return None
                if self.db.execute("SELECT 1 FROM deliveries WHERE run_id=? AND part_index<? AND status<>'sent'",(rid,part)).fetchone(): return None
                attempt=uuid4().hex
                self.db.execute("UPDATE deliveries SET status='sending',attempts=attempts+1,code=NULL WHERE run_id=? AND part_index=?",(rid,part))
                self.db.execute("INSERT INTO delivery_attempts VALUES(?,?,?,?,NULL,'sending',NULL)",(attempt,rid,part,stamp()))
                event=self._ai_touch(aid,cid,[])
            self.notify(event)
            return dict(row,attempt_id=attempt)
        return self.call(write)

    def finish_delivery(self, job, result):
        def write():
            completed_run = None
            row=self.db.execute('SELECT * FROM deliveries WHERE run_id=? AND part_index=?', (job['run_id'],job['part_index'])).fetchone()
            if not row: return
            state=result.get('status')
            if state not in ('sent','failed','unknown'): state='unknown'
            code=result.get('code','native_result_uncertain')[:100]
            archive=None
            if row['kind']!='text' and state=='sent':
                archive=self._corroborate_delivery(job,result.get('evidence',{}))
                if not archive: state,code='unknown','native_result_uncertain'
            with self.db:
                confirmed = stamp()
                recorded = self.db.execute("UPDATE delivery_attempts SET status=?,code=?,completed_at=? WHERE attempt_id=? AND status='sending'",(state,code,confirmed,job['attempt_id'])).rowcount
                if state=='failed' and code in ('source_offline','native_unavailable','native_busy','source_identity_changed','native_acceptance_required','native_version_unsupported'):
                    current=self._preferences(job['account_id'],job['conversation_id'])
                    state='queued' if current['ai_enabled'] and self._ai_session(job['account_id'],job['conversation_id'])['epoch']==job['epoch'] else 'cancelled'
                self.db.execute("UPDATE deliveries SET status=?,code=?,confirmation=?,archive_message_id=COALESCE(?,archive_message_id) WHERE run_id=? AND part_index=? AND status='sending'",(state,code,('native_archive' if archive else 'native') if state=='sent' else None,archive,job['run_id'],job['part_index']))
                last = state == 'sent' and recorded and not self.db.execute(
                    "SELECT 1 FROM deliveries WHERE run_id=? AND status!='sent'", (job['run_id'],)).fetchone()
                if state == 'sent' and recorded and (job['part_index'] == 0 or last):
                    record = self.db.execute('SELECT payload FROM ai_runs WHERE run_id=?', (job['run_id'],)).fetchone()
                    if record:
                        run = json.loads(record[0])
                        if job['part_index'] == 0:
                            note_first_sent(run, confirmed)
                        if last:
                            run['sent_at'] = confirmed
                            if run.get('completed_at'):
                                run.setdefault('timings_ms', {})['generated_to_sent'] = max(0, round((datetime.fromisoformat(confirmed) - datetime.fromisoformat(run['completed_at'])).total_seconds() * 1000, 3))
                            completed_run = run
                            self._ai_write_run(run)
                        elif run.get('first_sent_at'):
                            # Timing only: do not repeat terminal run cleanup between parts.
                            self.db.execute("UPDATE ai_runs SET payload=json_set(payload,'$.first_sent_at',?,"
                                            "'$.timings_ms',json(?)) WHERE run_id=?",
                                            (run['first_sent_at'],json.dumps(run['timings_ms']),job['run_id']))
                event=self._ai_touch(job['account_id'],job['conversation_id'],[])
            self.notify(event)
            return completed_run
        completed_run = self.call(write)
        if completed_run:
            self.log_application(completed_run['run_id'], completed_run)

    def save_delivery_evidence(self,job,evidence):
        def write():
            with self.db:
                self.db.execute("UPDATE deliveries SET native_evidence=? WHERE run_id=? AND part_index=? AND status='sending'",
                    (json.dumps(evidence),job['run_id'],job['part_index']))
        self.call(write)

    def _corroborate_delivery(self,job,evidence):
        local_id=evidence.get('local_id');created=evidence.get('create_time');milliseconds=evidence.get('timestamp_ms')
        if (type(local_id) is not int or not 0<local_id<=0xffffffff
            or type(created) is not int or not 0<created<=0xffffffff
            or type(milliseconds) is not int or milliseconds//1000!=created
            or not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}',str(evidence.get('source_uuid','')))
            or not re.fullmatch(r'[0-9a-f]{32}',str(evidence.get('token','')))
            or evidence.get('target')!=job['target']
            or evidence.get('message_type')!={'image':3,'sticker':47,'voice':34}.get(job.get('kind'))): return None
        rows=self.db.execute("SELECT m.message_id,m.payload,m.server_id FROM messages m WHERE m.account_id=? AND m.conversation_id=? AND m.local_id=? AND unixepoch(json_extract(m.payload,'$.sent_at'))=? AND EXISTS(SELECT 1 FROM delivery_attempts a WHERE a.attempt_id=? AND unixepoch(a.started_at)<=unixepoch(json_extract(m.payload,'$.sent_at')))",
            (job['account_id'],job['conversation_id'],local_id,created,job['attempt_id'])).fetchall()
        matches=[r['message_id'] for r in rows if re.fullmatch(r'[1-9][0-9]{0,19}',r['server_id'] or '') and json.loads(r['payload']).get('is_self') is True and json.loads(r['payload']).get('type')==job['kind']
                 and not self.db.execute('SELECT 1 FROM deliveries WHERE archive_message_id=? AND (run_id<>? OR part_index<>?)',(r['message_id'],job['run_id'],job['part_index'])).fetchone()]
        return matches[0] if len(matches)==1 else None

    def corroborate_delivery(self,job,evidence):
        return self.call(self._corroborate_delivery,job,evidence)

    def update_delivery(self, aid, cid, rid, resolution=None):
        def write():
            with self.db:
                if not self.db.execute('SELECT 1 FROM ai_runs WHERE run_id=? AND account_id=? AND conversation_id=?',(rid,aid,cid)).fetchone():
                    raise ConversationError('ai_run_not_found','AI 任务不存在。',404)
                status=self._delivery_public(rid)['status']
                if resolution is None:
                    self._compatibility_require(aid)
                    if status!='failed' or not self._preferences(aid,cid)['ai_enabled']:
                        raise ConversationError('delivery_retry_invalid','只能重试明确未发送的失败项，并且需要开启 AI。',409)
                    self.db.execute("UPDATE deliveries SET status='queued',code=NULL WHERE run_id=? AND status='failed'",(rid,))
                else:
                    if status!='unknown': raise ConversationError('delivery_resolve_invalid','仅可确认结果不确定的发送。',409)
                    if resolution=='confirmed_sent':
                        self.db.execute("UPDATE deliveries SET status='sent',confirmation='user',code='user_confirmed' WHERE run_id=? AND status='unknown'",(rid,))
                    elif resolution=='abandoned':
                        self.db.execute("UPDATE deliveries SET status='cancelled',code='user_abandoned' WHERE run_id=? AND status IN ('unknown','queued','failed')",(rid,))
                    else: raise ConversationError('delivery_resolve_invalid','确认方式无效。',422)
                value=self._delivery_public(rid); event=self._ai_touch(aid,cid,[])
            self.notify(event); return value
        return self.call(write)
