from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch

from backend.app.storage import Store
from backend.app.reply_timing import note_request
from scripts.reply_latency_baseline import report, summary
import test_delivery as delivery
from test_roles import RoleTestCase


class FirstReplyTimingTests(RoleTestCase):
    configured = delivery.DeliveryTests.configured
    start = delivery.DeliveryTests.start
    delta = delivery.DeliveryTests.delta
    finish = delivery.DeliveryTests.finish
    wait_run = delivery.DeliveryTests.wait_run

    def test_retried_request_uses_first_attempt_and_report_distinguishes_manual_resolution(self):
        aid, cid = self.ids[0], self.cids[0]
        self.configured()
        self.delta()
        run = self.store.start_ai_run(aid, cid, 'test-auto', 'auto')
        self.app.state.ai.perform(aid, cid, run['run_id'])
        first = self.store.ai_run(aid, cid, run['run_id'])
        self.assertIn('received_to_first_request', first['timings_ms'])
        later = dict(first, timings_ms=dict(first['timings_ms']), attempt_count=2, request_started_at='2099-01-01T00:00:00+00:00')
        self.store.call(note_request,self.store.db,later)
        self.assertEqual(later['timings_ms']['received_to_first_request'], first['timings_ms']['received_to_first_request'])
        self.finish(run, 'unknown')
        self.post('ai-deliveries/resolve', account_id=aid, conversation_id=cid, run_id=run['run_id'], resolution='confirmed_sent')
        self.delta(2)
        second = self.store.start_ai_run(aid, cid, 'test-auto-next', 'auto')
        self.app.state.ai.perform(aid, cid, second['run_id'])
        self.finish(second)
        actual = self.store.call(report,self.store.db,datetime(2020,1,1,tzinfo=timezone.utc),datetime.now(timezone.utc))
        actual = actual['scenes']['private']
        self.assertEqual(actual['first_part_outcomes'], {'native_sent':1, 'other_confirmation':1})
        self.assertEqual(actual['seconds']['observed_to_first_sent']['n'], 1)
        self.assertIsNone(actual['seconds']['observed_to_first_sent']['p90_s'])
        self.assertEqual(summary(range(1,11))['p90_s'],9)

    def test_merged_private_triggers_keep_original_observation_after_duplicate_and_restart(self):
        self.configured()
        self.delta()
        self.delta(2)
        self.delta(1, content={'text':'corrected'})
        def observed():
            return [r[0] for r in self.store.db.execute(
                'SELECT observed_at FROM private_reply_observations ORDER BY observed_at')]
        times = self.store.call(observed)
        self.assertEqual(len(times), 2)
        run = self.wait_run(self.start())
        self.assertEqual(datetime.fromisoformat(run['received_at']),
                         datetime.fromtimestamp(times[0], timezone.utc))
        self.finish(run)
        self.store.close()
        with closing(Store(self.path)) as reopened:
            item = reopened.ai_run(self.ids[0], self.cids[0], run['run_id'])
            self.assertGreaterEqual(item['timings_ms']['received_to_first_sent'], 0)
            self.assertIn('generated_to_first_sent', item['timings_ms'])

    def test_mixed_legacy_batch_has_no_guessed_start(self):
        self.configured()
        self.delta()
        self.store.call(lambda: self.store.db.execute('DELETE FROM private_reply_observations'))
        self.store.call(self.store.db.commit)
        self.delta(2)
        run = self.wait_run(self.start())
        self.assertFalse(run.get('received_at'))
        self.finish(run)
        timings = self.store.ai_run(self.ids[0], self.cids[0], run['run_id'])['timings_ms']
        self.assertNotIn('received_to_first_sent', timings)
        self.assertIn('generated_to_first_sent', timings)

    def test_first_segment_measured_before_last_and_unknown_is_not_success(self):
        self.configured()
        self.delta()
        old = self.provider.generate
        def two_parts(*args):
            result = old(*args)
            result['reply'] = 'x' * 1500
            return result
        with patch.object(self.provider, 'generate', side_effect=two_parts):
            run = self.wait_run(self.start())
        self.assertGreater(run['delivery']['total_parts'], 1)
        self.finish(run)
        first = self.store.ai_run(self.ids[0], self.cids[0], run['run_id'])
        self.assertIn('received_to_first_sent', first['timings_ms'])
        self.assertNotIn('generated_to_sent', first['timings_ms'])
        self.finish(run)
        last = self.store.ai_run(self.ids[0], self.cids[0], run['run_id'])
        self.assertEqual(first['timings_ms']['received_to_first_sent'], last['timings_ms']['received_to_first_sent'])
        self.assertIn('generated_to_sent', last['timings_ms'])
        self.delta(3)
        second = self.wait_run(self.start())
        self.finish(second, 'unknown')
        self.assertNotIn('received_to_first_sent', self.store.ai_run(self.ids[0],self.cids[0],second['run_id'])['timings_ms'])
