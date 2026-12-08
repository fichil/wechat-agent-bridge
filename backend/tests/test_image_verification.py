import json
import threading
import time
from unittest.mock import patch

import httpx

from backend.app.conversations import ConversationError
from backend.app.ai_provider import Provider
from test_roles import RoleTestCase


class ImageVerificationTests(RoleTestCase):
    def setup_profile(self):
        self.create()
        self.profile = self.create_api()
        self.backup = self.create_api(name='图片备用')
        self.update(ai_enabled=True)
        self.store.save_verification(self.profile['profile_id'], 1, dict(
            status='passed', vision='unverified', output_mode='schema', tested_at='original-text-test',
            latency_ms=123, error=None, message=None, speech={'status':'unsupported'}, future_field={'keep':True}))
        self.store.call(lambda: self.store.db.execute('UPDATE ai_sessions SET auto_pending=0'))
        self.store.call(self.store.db.commit)
        for _ in range(200):
            if not self.app.state.ai.pending:
                break
            time.sleep(.01)
        self.assertFalse(self.app.state.ai.pending)
        self.app.state.ai.wake.clear()
        self.provider.requests.clear()

    def wait_image(self, response):
        self.assertEqual(response.status_code, 202, response.text)
        task_id = response.json()['task_id']
        for _ in range(500):
            task = self.post('api-profiles/tasks/query', task_id=task_id).json()
            if task['status'] in ('completed', 'failed') and not self.app.state.ai.pending:
                return task
            time.sleep(.01)
        self.fail('Image test did not finish')

    def start_image(self):
        return self.post('api-profiles/test-image', profile_id=self.profile['profile_id'], expected_revision=1)

    def business_snapshot(self):
        return self.store.call(lambda: {table:[tuple(row) for row in self.store.db.execute('SELECT * FROM '+table)]
            for table in ('ai_sessions', 'conversation_preferences', 'messages', 'ai_runs', 'ai_message_state',
                          'delivery_sessions', 'deliveries', 'delivery_attempts', 'reply_triggers', 'ai_defaults', 'api_profiles')})

    def vision_candidates(self):
        return self.store.call(lambda: [p['profile_id'] for p in self.store._routing_profiles(
            self.store._preferences(self.ids[0], self.cids[0]), vision=True)])

    def test_success_changes_only_image_evidence_and_routes_primary_first(self):
        self.setup_profile()
        before = self.business_snapshot()
        original = self.store.api_profile(self.profile['profile_id'])['verification']
        self.assertEqual(self.vision_candidates(), [self.backup['profile_id']])
        events = []
        with patch.object(self.store, 'notify', side_effect=events.append), \
             patch.object(self.app.state.ai.speech, 'test', side_effect=AssertionError('speech must not run')), \
             patch.object(self.provider, 'test', side_effect=AssertionError('text test must not run')):
            task = self.wait_image(self.start_image())
        self.assertEqual(task['status'], 'completed', task)
        self.assertEqual(task['operation'], 'test_image')
        updated = self.store.api_profile(self.profile['profile_id'])['verification']
        self.assertEqual(updated['vision'], 'supported')
        self.assertEqual({k:v for k,v in updated.items() if k not in ('vision','vision_test')},
                         {k:v for k,v in original.items() if k not in ('vision','vision_test')})
        self.assertEqual(self.business_snapshot(), before)
        self.assertFalse(self.app.state.ai.wake.is_set())
        self.assertTrue(all(set(e.get('resources', [])) <= {'api_verifications','api_tasks','logs'} for e in events), events)
        self.assertEqual(self.vision_candidates(), [self.profile['profile_id'], self.backup['profile_id']])
        self.assertEqual(len(self.provider.requests), 1)
        body = self.provider.requests[0]
        envelope = json.loads(body['input'][0]['content'][0]['text'])
        self.assertTrue(envelope['reply_allowed'])
        self.assertTrue(envelope['reply_required'])
        self.assertFalse(envelope['role_card_edit_allowed'])
        self.assertEqual(envelope['messages'][0]['type'], 'image')

    def test_failure_keeps_text_and_business_state_and_retains_image_error(self):
        self.setup_profile()
        for code, vision in [('ai_network_error','unverified'), ('ai_vision_unsupported','unsupported')]:
            with self.subTest(code=code):
                before = self.business_snapshot()
                with patch.object(self.provider, 'generate', side_effect=ConversationError(code,'synthetic-test-only 不可用',422)):
                    task = self.wait_image(self.start_image())
                self.assertEqual(task['status'], 'failed')
                self.assertEqual(task['error'], code)
                saved = self.store.api_profile(self.profile['profile_id'])['verification']
                self.assertEqual((saved['status'],saved['vision']), ('passed',vision))
                self.assertEqual(saved['vision_test']['error'], code)
                self.assertNotIn('synthetic-test-only', json.dumps(task))
                self.assertEqual(self.business_snapshot(), before)
                self.assertEqual(self.vision_candidates(), [self.backup['profile_id']])
                self.assertFalse(self.app.state.ai.wake.is_set())

    def test_wrong_color_and_red_substrings_do_not_prove_image_support(self):
        self.setup_profile()
        for reply in ('blue', 'infrared', 'not red'):
            with self.subTest(reply=reply), patch.object(self.provider, 'generate', return_value={'reply':reply}):
                task = self.wait_image(self.start_image())
                self.assertEqual(task['error'], 'ai_vision_test_mismatch')
                self.assertEqual(task['verification']['vision'], 'unverified')

    def test_changed_profile_rejects_stale_result_and_parallel_click_is_bounded(self):
        self.setup_profile()
        entered, release = threading.Event(), threading.Event()
        real = self.provider.test_image
        def blocked(*args):
            entered.set()
            if not release.wait(5): raise AssertionError('test release timed out')
            return real(*args)
        with patch.object(self.provider, 'test_image', side_effect=blocked):
            response = self.start_image()
            self.assertTrue(entered.wait(3))
            duplicate = self.start_image()
            self.assertEqual((duplicate.status_code, duplicate.json()['code']), (409,'api_test_in_progress'))
            fields = {k:self.profile[k] for k in ('name','provider','protocol','base_url','model','anthropic_version','workspace_id')}
            self.store.save_api_profile(fields, identity=self.profile['profile_id'], expected_revision=1,
                                        verification=dict(status='passed',vision='unsupported',output_mode='json'))
            release.set()
            task = self.wait_image(response)
        self.assertEqual(task['error'], 'revision_conflict')
        saved = self.store.api_profile(self.profile['profile_id'])
        self.assertEqual((saved['revision'],saved['verification']['vision']), (2,'unsupported'))
        self.assertNotIn('vision_test', saved['verification'])

    def test_image_write_merges_latest_text_result_at_same_revision(self):
        self.setup_profile()
        entered, release = threading.Event(), threading.Event()
        real = self.provider.test_image
        def blocked(*args):
            entered.set()
            if not release.wait(5): raise AssertionError('test release timed out')
            return real(*args)
        with patch.object(self.provider, 'test_image', side_effect=blocked):
            response = self.start_image()
            self.assertTrue(entered.wait(3))
            self.store.save_verification(self.profile['profile_id'], 1,
                dict(status='failed',vision='unverified',output_mode='json',message='latest text error',speech={'status':'supported'}))
            release.set()
            task = self.wait_image(response)
        saved = self.store.api_profile(self.profile['profile_id'])['verification']
        self.assertEqual(task['status'], 'completed')
        self.assertEqual((saved['status'],saved['message'],saved['output_mode']), ('failed','latest text error','json'))
        self.assertEqual(saved['speech']['status'], 'supported')
        self.assertEqual(self.vision_candidates(), [self.backup['profile_id']])

    def test_image_endpoint_requires_login_and_csrf(self):
        self.setup_profile()
        self.client.headers.pop('X-CSRF-Token')
        self.assertEqual(self.start_image().status_code, 403)
        self.client.cookies.clear()
        self.assertEqual(self.start_image().status_code, 401)

    def test_transport_error_is_diagnosable_without_response_body_or_key(self):
        self.setup_profile()
        for status, body, code in [(401, 'synthetic-test-only secret response', 'ai_provider_error'),
                                  (422, 'image unsupported', 'ai_vision_unsupported')]:
            with self.subTest(status=status):
                provider = Provider(httpx.MockTransport(lambda _request:httpx.Response(status,text=body)))
                result = provider.test_image(self.profile, 'synthetic-test-only', 'Return JSON', 'schema')
                self.assertEqual(result['error'], code)
                self.assertNotIn('synthetic-test-only', json.dumps(result))
