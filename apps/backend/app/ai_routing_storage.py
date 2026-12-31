"""Per-run Agent routing; all helpers run on the SQL owner thread."""
import json
import math
import time

from .ai_execution_storage import pack, stamp
from .ai_timeouts import DEFAULT_RESPONSE_SECONDS
from .conversations import ConversationError


FAILOVER_ERRORS = {
    'ai_network_error', 'ai_provider_error', 'ai_response_invalid', 'ai_empty_reply', 'reply_invalid',
    'ai_format_unsupported', 'ai_vision_unsupported', 'ai_input_too_large',
    'api_key_unreadable', 'api_profile_unavailable',
    'ai_output_capacity', 'cli_unavailable', 'cli_failed',
}


class AiRoutingStoreMixin:
    def _route_configuration(self, prefs):
        policy = self._policy()
        pid = next(iter(policy['routes']['text']), None)
        return dict(profile_id=pid,revision=self._revision_of(pid),source='default',policy_revision=policy['revision'])

    def _routing_profiles(self, prefs, vision=False):
        result = []
        for pid in self._ordered('image' if vision else 'text'):
            if pid=='vidu':
                result.append(dict(profile_id=pid))
            elif self._revision_of(pid):
                p=self._profile(pid)
                if p['key_readable'] and p['verification']['status']=='passed' and (not vision or p['verification'].get('vision')=='supported'):
                    result.append(p)
        return result

    def _route_requires_vision(self, aid, cid):
        return any((state := self._ai_item(row, True)[3]) and state['status'] in ('pending', 'failed')
                   for row in self.db.execute(
                       "SELECT m.* FROM messages m JOIN media_cache c ON c.cache_key='image:'||m.message_id "
                       "AND c.account_id=m.account_id WHERE m.account_id=? AND m.conversation_id=? "
                       "AND json_extract(m.payload,'$.type') IN ('image','sticker')", (aid, cid)))

    def _route_initialize(self, run, prefs, profiles):
        run.update(route_configuration=self._route_configuration(prefs),
                   route_candidates=[dict(profile_id=p['profile_id'], revision=p['revision']) for p in profiles],
                   route_tried=[], route_errors={}, retry_count=0, profile_attempts=[])

    def _route_attempt_result(self, run, status, error=None):
        attempts = run.get('profile_attempts', [])
        if attempts and attempts[-1]['status'] == 'running':
            attempts[-1].update(status=status, completed_at=stamp(), error=error)

    def _route_candidate(self, candidate, vision):
        pid=candidate['profile_id']
        if pid not in self._ordered('text') or self._revision_of(pid)!=candidate['revision']:
            return None
        profile=self._profile(pid)
        return profile if profile['key_readable'] and profile['verification']['status']=='passed' else None

    def _openai_retry_seconds(self, profile):
        # Use recent real first-attempt successes for this exact profile version.
        rows = self.db.execute("""
            SELECT json_extract(payload,'$.duration_ms') FROM diagnostic_logs
            WHERE category='ai' AND status='completed' AND task_id IS NOT NULL
              AND json_extract(payload,'$.operation')='conversation'
              AND json_extract(payload,'$.profile_id')=? AND json_extract(payload,'$.profile_revision')=?
              AND json_extract(payload,'$.model')=? AND json_extract(payload,'$.attempt_count')=1
              AND json_extract(payload,'$.duration_ms')>0
              AND started_at>=strftime('%Y-%m-%dT%H:%M:%S','now','-7 days')
            ORDER BY started_at DESC LIMIT 100
        """, (profile['profile_id'], profile['revision'], profile['model']))
        durations = sorted(row[0] for row in rows)
        if len(durations) < 10:
            return None
        p90 = durations[math.ceil(len(durations) * .9) - 1]
        return min(DEFAULT_RESPONSE_SECONDS, math.ceil(p90 / 1000) + 2)

    def _schedule_route_retry(self, run, error):
        """Charge repeat attempts to the run's existing retry budget."""
        self._route_attempt_result(run, 'failed', error.code)
        row = self.db.execute('SELECT payload FROM ai_request_snapshots WHERE run_id=?', (run['run_id'],)).fetchone()
        if error.code not in FAILOVER_ERRORS or not row:
            return False
        if run.get('capacity_fallback_used'):
            return False
        if error.code == 'ai_output_capacity':
            run['capacity_failures'] = run.get('capacity_failures', 0) + 1
        if run.get('capacity_failures', 0) >= 2:
            return False
        snapshot = json.loads(row[0])
        vision = any(m['content'].get('image') for m in snapshot['envelope']['messages'])
        pid = run['profile_id']
        if pid not in run['route_tried']:
            run['route_tried'].append(pid)
        retryable = getattr(error, 'retryable', error.code in ('ai_network_error', 'ai_response_invalid', 'ai_empty_reply'))
        run['route_errors'][pid] = dict(retryable=retryable,
                                       retry_at=time.time() + (getattr(error, 'retry_after', 0) or 0))
        candidates = run['route_candidates']
        index = next((i for i, p in enumerate(candidates) if p['profile_id'] == pid), -1)
        ordered = candidates[index + 1:] + candidates[:index + 1]
        available = [p for c in ordered if (p := self._route_candidate(c, vision)) is not None]
        chosen = next((p for p in available if p['profile_id'] not in run['route_tried']), None)
        delay = 0
        primary = next((p for p in available if p['profile_id'] == pid), None)
        run.pop('openai_retry_until', None)
        if chosen is None:
            if run.get('capacity_failures'):
                return False
            if run['retry_count'] >= run['max_retries']:
                return False
            retryable_profiles = [p for p in available if run['route_errors'].get(p['profile_id'], {}).get('retryable')]
            if not retryable_profiles:
                return False
            # Respect each provider's Retry-After without holding a model worker.
            chosen = min(retryable_profiles, key=lambda p: run['route_errors'][p['profile_id']]['retry_at'])
            delay = max(min(30, 2 ** min(run['retry_count'] + 1, 5)),
                        run['route_errors'][chosen['profile_id']]['retry_at'] - time.time())
        if run.get('capacity_failures'):
            run['capacity_fallback_used'] = True
        snapshot['profile'] = chosen
        self.db.execute('UPDATE ai_request_snapshots SET payload=? WHERE run_id=?', (pack(snapshot), run['run_id']))
        run.update(status='queued', profile_id=chosen['profile_id'], profile_revision=chosen['revision'],
                   profile_name=chosen['name'], next_retry_at=time.time() + delay, error=error.code,
                   message=(f"等待重试 Agent：{chosen['name']}（已额外重试 {run['retry_count']}/{run['max_retries']} 次）。"
                            if delay else f"正在切换到下一条 Agent：{chosen['name']}。"))
        self._ai_write_run(run)
        return True

    def _recover_route(self, run, snapshot):
        if (snapshot and run['status'] == 'running' and run.get('profile_attempts')
                and run['profile_attempts'][-1]['status'] == 'running'):
            self._route_attempt_result(run, 'interrupted', 'ai_interrupted')
            # An interrupted HTTP request has consumed its attempt, even after restart.
            error = ConversationError('ai_network_error', '服务重启，恢复同一批消息。')
            if not self._schedule_route_retry(run, error):
                return False
        if not snapshot:
            self.db.execute('DELETE FROM ai_run_messages WHERE run_id=?', (run['run_id'],))
            self.db.execute("UPDATE ai_message_state SET status='pending' WHERE run_id=? AND status='processing'", (run['run_id'],))
            run['snapshot_taken'] = False
        run.update(status='queued', next_retry_at=max(time.time(), run.get('next_retry_at') or 0))
        self._ai_write_run(run)
        return True
