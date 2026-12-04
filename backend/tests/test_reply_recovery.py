from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import subprocess
import threading
from unittest.mock import Mock, patch

from backend.app.conversations import ConversationError
from backend.app.delivery import NativeTransport
from backend.app.business_control import BusinessControl
from backend.app.reply_recovery import apply_startup_request, REQUEST_FILE
from backend.app.storage import Store
import test_delivery as delivery
import test_group_scheduling as groups
import test_compatibility as compatibility
from test_roles import RoleTestCase


class ReplyRecoveryTests(RoleTestCase):
    configured = delivery.DeliveryTests.configured
    delta = delivery.DeliveryTests.delta
    start = delivery.DeliveryTests.start
    wait_run = delivery.DeliveryTests.wait_run
    finish = delivery.DeliveryTests.finish
    group = groups.GroupSchedulingTests.group
    settle = groups.GroupSchedulingTests.settle
    enable = compatibility.CompatibilityTests.enable
    revision = compatibility.CompatibilityTests.revision
    restore = compatibility.CompatibilityTests.restore

    def sql(self, statement, args=()):
        def write():
            with self.store.db: return self.store.db.execute(statement, args).rowcount
        return self.store.call(write)

    def unknown(self, multipart=False):
        self.configured()
        self.delta()
        with patch.object(self.provider, 'generate', return_value={'reply': '汉' * (800 if multipart else 2), 'memory': 'observed'}):
            run = self.wait_run(self.start())
        self.finish(run, 'unknown')
        return run

    def recover(self):
        aid = self.ids[0]
        return self.store.isolate_unknown_deliveries(aid, self.store.compatibility_fence(aid))

    def ready_candidates(self):
        self.sql('UPDATE delivery_sessions SET last_trigger_at=0')
        return self.store.ai_candidates()

    def request(self):
        path = self.path.parent / REQUEST_FILE
        path.write_text(json.dumps(dict(version=1, request_id='synthetic-recovery', mode='new_messages_only',
            expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())), encoding='utf-8')

    def test_old_unknown_does_not_block_new_epoch_after_idle_check(self):
        old = self.unknown()
        self.sql('UPDATE ai_sessions SET epoch=epoch+6')
        self.delta(2)
        self.assertEqual(self.ready_candidates(), [])
        before = self.store.call(lambda: [tuple(r) for r in self.store.db.execute('SELECT * FROM delivery_attempts')])
        recovered = self.recover()
        self.assertEqual(len(recovered), 1)
        self.assertEqual(len(self.ready_candidates()), 1)
        new = self.wait_run(self.start())
        self.finish(new)
        self.assertEqual(self.store.delivery_candidates(), [])
        self.assertIsNone(self.store.claim_delivery(old['run_id'], 0))
        part = self.store.ai_run(self.ids[0], self.cids[0], old['run_id'])['delivery']['parts'][0]
        self.assertEqual((part['status'], part['code'], part['attempts'], part['confirmation']),
                         ('unknown', 'send_unknown_isolated', 1, None))
        self.assertEqual(before, self.store.call(lambda: [tuple(r) for r in self.store.db.execute(
            'SELECT * FROM delivery_attempts WHERE run_id=?', (old['run_id'],))]))
        self.assertEqual(self.recover(), [])

    def test_same_epoch_unknown_stops_its_remaining_parts_but_not_next_reply(self):
        old = self.unknown(multipart=True)
        self.delta(2)
        self.recover()
        parts = self.store.ai_run(self.ids[0], self.cids[0], old['run_id'])['delivery']['parts']
        self.assertEqual(parts[0]['status'], 'unknown')
        self.assertTrue(all(p['status'] == 'cancelled' and p['attempts'] == 0 for p in parts[1:]))
        self.assertIsNone(self.store.claim_delivery(old['run_id'], 1))
        response = self.post('ai-deliveries/retry', account_id=self.ids[0], conversation_id=self.cids[0], run_id=old['run_id'])
        self.assertEqual(response.status_code, 409)
        self.finish(self.wait_run(self.start()))

    def test_busy_sender_and_changed_fence_keep_unknown_blocking(self):
        old = self.unknown(multipart=True)
        self.sql("UPDATE deliveries SET status='sending' WHERE run_id=? AND part_index=1", (old['run_id'],))
        self.assertEqual(self.recover(), [])
        self.sql("UPDATE deliveries SET status='queued' WHERE run_id=? AND part_index=1", (old['run_id'],))
        fence = self.store.compatibility_fence(self.ids[0])
        self.store.call(lambda: setattr(self.store, 'source_generation', self.store.source_generation + 1))
        with self.assertRaises(ConversationError): self.store.isolate_unknown_deliveries(self.ids[0], fence)
        sender = self.app.state.sender
        binding = dict(account='synthetic', pid=1, created='1')
        with patch.object(sender, 'binding', return_value=binding), patch.object(sender, 'capability', return_value=dict(ready=False, code='native_busy')):
            sender.recover_unknown(dict(account_id=self.ids[0]))
        self.assertEqual(len(self.store.delivery_recovery_candidates()), 1)
        with patch.object(sender, 'binding', return_value=binding), patch.object(sender, 'capability', return_value=dict(ready=True, code='ready')):
            sender.recover_unknown(dict(account_id=self.ids[0]))
        self.assertEqual(self.store.delivery_recovery_candidates(), [])

    def test_disabled_or_paused_conversation_is_not_resumed(self):
        self.unknown()
        self.sql('UPDATE ai_sessions SET paused=1')
        self.assertEqual(self.recover(), [])
        self.sql('UPDATE ai_sessions SET paused=0')
        self.update(self.preferences()['revision'], ai_enabled=False)
        self.assertEqual(self.store.delivery_recovery_candidates(), [])
        self.assertEqual(self.recover(), [])

    def test_restart_preserves_isolation_without_another_attempt(self):
        old = self.unknown()
        self.recover()
        self.store.close()
        with closing(Store(self.path)) as store:
            self.assertFalse(store.call(store._delivery_blocked, self.ids[0], self.cids[0]))
            self.assertEqual(store.delivery_recovery_candidates(), [])
            part = store.ai_run(self.ids[0], self.cids[0], old['run_id'])['delivery']['parts'][0]
            self.assertEqual((part['status'], part['attempts']), ('unknown', 1))

    def test_explicit_cutoff_skips_backlog_and_late_old_messages(self):
        old = self.unknown()
        self.delta(2)
        prefs = self.preferences()
        self.request()
        receipt = apply_startup_request(self.store, self.path.parent)
        self.assertTrue(receipt['backup_sha256'])
        self.assertEqual(apply_startup_request(self.store, self.path.parent), receipt)
        self.recover()
        self.assertEqual(self.ready_candidates(), [])
        self.assertEqual(self.preferences()['memory'], prefs['memory'])
        self.assertTrue(self.preferences()['ai_enabled'])
        self.delta(3, sent_at=(datetime.fromisoformat(receipt['cutoff']) - timedelta(seconds=1)).isoformat())
        self.assertEqual(self.wait_run(self.start())['delivery']['status'], 'not_required')
        self.delta(4)
        new = self.wait_run(self.start())
        self.assertEqual(len(new['reply_trigger_ids']), 1)
        self.finish(new)
        self.assertEqual(self.store.ai_run(self.ids[0], self.cids[0], old['run_id'])['delivery']['parts'][0]['attempts'], 1)
        self.assertEqual(apply_startup_request(self.store, self.path.parent)['cutoff'], receipt['cutoff'])

    def test_cutoff_cancels_unsubmitted_reply_and_blocks_duplicate_request_edit(self):
        self.configured(); self.delta()
        run = self.wait_run(self.start())
        self.request()
        apply_startup_request(self.store, self.path.parent)
        self.assertIsNone(self.store.claim_delivery(run['run_id'], 0))
        self.assertEqual(self.store.ai_run(self.ids[0], self.cids[0], run['run_id'])['delivery']['status'], 'cancelled')
        path = self.path.parent / REQUEST_FILE
        path.write_text(path.read_text(encoding='utf-8') + ' ', encoding='utf-8')
        with self.assertRaises(ValueError): apply_startup_request(self.store, self.path.parent)

    def test_cutoff_failure_rolls_back_all_business_changes_and_preserves_backup(self):
        self.unknown(); self.delta(2); self.request()
        tables = ('ai_sessions', 'deliveries', 'reply_triggers', 'delivery_sessions', 'ai_message_state')
        def snapshot():
            return {table: [tuple(row) for row in self.store.db.execute('SELECT * FROM ' + table)] for table in tables}
        before = self.store.call(snapshot)
        with patch.object(self.store, '_delivery_enable', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaisesRegex(RuntimeError, 'synthetic failure'):
                apply_startup_request(self.store, self.path.parent)
        self.assertEqual(self.store.call(snapshot), before)
        self.assertIsNone(self.store.call(lambda: self.store.db.execute(
            "SELECT value FROM metadata WHERE key='reply-recovery:synthetic-recovery'").fetchone()))
        self.assertEqual(len(list((self.path.parent / 'maintenance-backups').glob('*.sqlite3'))), 1)
        self.assertTrue(apply_startup_request(self.store, self.path.parent)['cutoff'])

    def test_lingering_native_worker_is_not_reported_idle(self):
        transport = NativeTransport()
        child = Mock()
        child.poll.return_value = None
        release, settling = threading.Event(), threading.Event()
        def communicate(*args, **kwargs):
            if kwargs.get('timeout'): raise subprocess.TimeoutExpired('synthetic', 150)
            settling.set()
            release.wait(2)
            child.poll.return_value = 0
            return b'{}', None
        child.communicate.side_effect = communicate
        try:
            with patch('backend.app.delivery.subprocess.Popen', return_value=child) as popen:
                result = transport.invoke(dict(operation='send'))
                self.assertEqual(result['status'], 'unknown')
                self.assertTrue(settling.wait(1))
                self.assertEqual(transport.inspect({})['code'], 'native_busy')
                self.assertEqual(popen.call_count, 1)
        finally:
            release.set()

    def test_relogin_same_binding_recovers_unknown_without_replaying_it(self):
        self.configured(); self.enable(); self.delta()
        old = self.wait_run(self.start()); self.finish(old, 'unknown')
        self.store.compatibility_hold('source_offline')
        self.assertEqual(self.store.delivery_recovery_candidates(), [])
        self.store.compatibility_observe(self.states, [])
        self.restore()
        self.delta(2)
        self.recover()
        self.finish(self.wait_run(self.start()))
        self.assertEqual(self.store.ai_run(self.ids[0], self.cids[0], old['run_id'])['delivery']['parts'][0]['attempts'], 1)

    def test_group_cutoff_drops_old_mentions_and_accepts_new_exact_mention_once(self):
        self.group()
        mention = dict(mentioned_wxids=['wxid_synthetic_0'], mention_status='known')
        self.delta(1, **mention)
        self.request()
        receipt = apply_startup_request(self.store, self.path.parent)
        self.delta(2, sent_at=(datetime.fromisoformat(receipt['cutoff']) - timedelta(seconds=1)).isoformat(), **mention)
        self.settle()
        self.assertEqual(self.store.ai_candidates(), [])
        self.delta(3, **mention)
        self.settle()
        run = self.wait_run(self.start())
        self.assertEqual(len(run['reply_trigger_ids']), 1)
        self.finish(run)
        self.delta(3, **mention)
        self.assertEqual(self.store.delivery_candidates(), [])

    def test_startup_applies_cutoff_before_any_automatic_worker(self):
        self.unknown(); self.delta(2); self.request()
        owner = BusinessControl.__new__(BusinessControl)
        owner.bridge, owner.data = self.app.state.bridge, self.path.parent
        owner.ai, owner.sender = Mock(), Mock()
        owner.monitor, owner.ai_auto, owner.send_auto, owner.active = False, True, True, False
        owner.publish = Mock()
        seen = []
        def started():
            seen.append(self.store.call(lambda: self.store.db.execute(
                "SELECT value FROM metadata WHERE key='reply-recovery:synthetic-recovery'").fetchone()[0]))
            self.assertEqual(self.ready_candidates(), [])
        owner.ai.start_automatic.side_effect = started
        owner.sender.start_automatic.side_effect = started
        hold = owner.data / 'deployment-hold.json'
        hold.write_text('{}', encoding='utf-8')
        owner.step()
        self.assertEqual(seen, [])
        hold.unlink()
        owner.step()
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], seen[1])
