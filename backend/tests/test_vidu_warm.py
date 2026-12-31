from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

import httpx

from backend.app.ai_provider import Provider, build_request, encode, system_instructions
from backend.app.conversations import ConversationError
from scripts.verify_vidu_s3 import envelope, initial_card
from vidu_adapter.adapter import Adapter, PROFILE, group_system, instructions, requested_sticker
from vidu_adapter.compact import compact, restore
from vidu_adapter.rtc import Browser
from vidu_adapter.service import BillingGuard, FifoGate, Handler, Server
from vidu_adapter.wire import ProbeError, confirm_ended


def group():
    doc = envelope('ordered_media', '7825', initial_card(), '次日保留码 5168')
    item = doc['messages'][0]
    doc['messages'].extend(dict(item, message_id=f'id{i}', content=dict(text=f'消息{i}')) for i in range(19))
    doc['deliveries'] = [dict(run_id=str(i), reply='收到', delivery=dict(status='sent', parts=[])) for i in range(8)]
    doc['reply_media']['stickers'].extend(dict(asset_id=f'm{i}', name='微笑', description=str(i)) for i in range(20))
    return doc


class CompactTests(unittest.TestCase):
    def test_round_trip_and_original_validation_input(self):
        doc = group()
        before = encode(doc)
        packed = compact(doc)
        self.assertEqual(packed['trigger_messages'], ['ordered_media'])
        self.assertEqual(encode(restore(json.loads(encode(packed)))), before)
        self.assertEqual(encode(doc), before)
        self.assertLess(len(encode(packed).encode()), len(before.encode()))
        for error in (None, 'missing_patch'):
            sent = json.loads(instructions(doc, error, compact_groups=True))
            sent.pop('output_contract')
            self.assertEqual(encode(restore(sent)), before)

    def test_earlier_mentions_must_survive(self):
        doc = group()
        item = doc['messages'][0]
        for other in [dict(item, sent_at='different'), dict(item, content=dict(text='old')),
                      dict(item, content=dict(image_description='蓝色')), dict(item, message_id='another'),
                      dict(item, is_self=0)]:
            doc['trigger_messages'] = [other]
            packed = compact(doc)
            self.assertEqual(packed['trigger_messages'], [other])
            self.assertEqual(encode(restore(packed)), encode(doc))

    def test_no_ambiguous_ids_private_or_unverified_transform(self):
        doc = group()
        doc['messages'].append(doc['messages'][0])
        self.assertIs(compact(doc), doc)
        doc['messages'].pop()
        with patch('vidu_adapter.compact.restore', return_value={}):
            self.assertIs(compact(doc), doc)
        doc.pop('memory_max_chars')
        self.assertIs(compact(doc), doc)

    def test_only_builtin_size_advice_changes(self):
        doc = group()
        doc['instructions'] = '保留 targeting 3000'
        system = group_system(system_instructions(doc))
        self.assertIn('targeting 800', system)
        self.assertIn(doc['instructions'], system)

    def test_explicit_sticker_name_must_match_even_if_both_ids_are_in_catalog(self):
        doc = group()
        doc['reply_media']['stickers'].insert(0, dict(asset_id='nod', name='点头', description='同意'))
        for message in (doc['messages'][0], doc['trigger_messages'][0]):
            message['content']['text'] = '@助手 先用文字回复新口令数字，再单独发挥手表情。'
        self.assertEqual(requested_sticker(doc), 'wave')
        body = json.loads(build_request(PROFILE, 'fake', doc, 'schema')[2])
        adapter = Adapter(Mock(), 'fake', 'fake', Mock())
        turns, sent = [], Mock()
        def run(system, vision, callback, end):
            frames = [(10, dict(content=encode(dict(memory='7825', reply=f'7825\n[[SPLIT]]\n[[STICKER:{ref}]]',
                                                    role_card_update='')))) for ref in ('nod', 'wave')]
            return callback(sent, Mock(side_effect=frames), None, 0, end, turns)
        with patch.object(adapter, 'run', side_effect=run) as live:
            result = adapter.complete(body)
        self.assertEqual(live.call_count, 1)
        self.assertEqual(turns[0]['rejected'], 'wrong_sticker')
        self.assertEqual(turns[1]['phase'], 'correction')
        for call in sent.call_args_list:
            contract = json.loads(call.args[1]['text_dialog']['content'])['output_contract']
            self.assertIn('[[STICKER:wave]]', contract['example_reply'])
        self.assertIn('[[STICKER:wave]]', result['choices'][0]['message']['content'])

    def test_unknown_duplicate_negated_or_optional_sticker_is_not_forced(self):
        doc = group()
        for text in ('先文字再发跳舞表情', '不要先文字再发挥手表情', '请随便发一个表情'):
            doc['messages'][0]['content']['text'] = text
            self.assertIsNone(requested_sticker(doc))
        doc['messages'][0]['content']['text'] = '先文字再发挥手表情'
        self.assertIsNone(requested_sticker(dict(doc, reply_required=False)))
        doc['reply_media']['stickers'].append(dict(asset_id='wave2', name='挥手'))
        self.assertIsNone(requested_sticker(doc))


class GateTests(unittest.TestCase):
    @patch('vidu_adapter.service.log')
    def test_queue_expiry_is_not_a_retryable_provider_error(self, log):
        with Server(('127.0.0.1', 0), Handler) as server:
            server.adapter = Mock()
            server.state = None
            server.auth = b'Bearer fake'
            server.lock = FifoGate()
            self.assertEqual(server.queue_seconds, 10)
            server.queue_seconds = 0.03
            self.assertTrue(server.lock.acquire(1))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f'http://127.0.0.1:{server.server_port}/v1'
            provider = Provider(transport=httpx.HTTPTransport())
            try:
                with self.assertRaises(ConversationError) as raised:
                    provider.generate(dict(PROFILE, base_url=url), 'fake', group(), 'schema')
                self.assertEqual(raised.exception.code, 'ai_provider_error')
                self.assertFalse(raised.exception.retryable)
                server.lock.release()
                self.assertFalse(server.lock.locked())
                server.adapter.complete.assert_not_called()
            finally:
                provider.close()
                server.shutdown()
                thread.join(1)

    def test_fifo_expiry_never_runs_later(self):
        gate, finished = FifoGate(), []
        self.assertTrue(gate.acquire(1))
        def waiter(n, timeout):
            if gate.acquire(timeout):
                finished.append(n)
                gate.release()
        threads = []
        for n in range(3):
            t = threading.Thread(target=waiter, args=(n, 0.2 if n == 1 else 2))
            t.start()
            threads.append(t)
            with gate.condition:
                self.assertTrue(gate.condition.wait_for(lambda: len(gate.waiters) == n+1, timeout=1))
        threads[1].join(1)
        self.assertFalse(threads[1].is_alive())
        gate.release()
        for t in threads:
            t.join(1)
        self.assertEqual(finished, [0, 2])
        self.assertFalse(gate.locked())

    def test_total_deadline_includes_wait_and_refuses_late_create(self):
        adapter = Adapter(MagicMock(), 'fake', 'fake', Mock())
        body = json.loads(build_request(PROFILE, 'fake', group(), 'schema')[2])
        start = time.monotonic() - 9
        with patch.object(adapter, 'run') as run:
            adapter.complete(body, started=start)
            self.assertEqual(run.call_args.args[3], start + 76)
        with patch('vidu_adapter.adapter.session') as session:
            with self.assertRaisesRegex(ProbeError, 'deadline'):
                adapter.complete(body, started=start-56)
            session.assert_not_called()
            self.assertFalse(adapter.blocked)

    def test_lookup_deadline_and_uncertain_end(self):
        client, report = Mock(), {}
        confirm_ended(client, 'synthetic', report, time.monotonic()-1)
        client.get.assert_not_called()
        adapter = Adapter(MagicMock(), 'fake', 'fake', Mock())
        def unknown(client, key, body, join, data, *args, **kwargs):
            data.update(create_http=200, ended=False)
            raise ProbeError('end_unconfirmed')
        with patch('vidu_adapter.adapter.session', side_effect=unknown) as create:
            with self.assertRaisesRegex(ProbeError, 'end_unconfirmed'):
                adapter.run('', False, Mock(), time.monotonic()+45)
            with self.assertRaisesRegex(ProbeError, 'billing_unconfirmed'):
                adapter.run('', False, Mock(), time.monotonic()+45)
            self.assertEqual(create.call_count, 1)

    @patch('vidu_adapter.service.secret_protection.protect', side_effect=lambda s: s.encode())
    def test_interrupted_create_survives_restart_and_cannot_overwrite_another_hold(self, protect):
        with TemporaryDirectory() as directory:
            billing = BillingGuard(Path(directory))
            billing.reserve()
            restarted = BillingGuard(Path(directory))
            self.assertTrue(restarted.path.exists())
            with self.assertRaises(FileExistsError):
                restarted.reserve()
            billing.finish({'ended': True}, False)
            self.assertFalse(restarted.path.exists())
            restarted.reserve()
            restarted.finish({'ended': False}, True)
            self.assertEqual(json.loads(billing.path.read_bytes()), {'ended': False})
            with self.assertRaisesRegex(ProbeError, 'billing_unconfirmed'):
                restarted.finish({}, False)
            self.assertTrue(billing.path.exists())

    def test_initial_and_correction_diagnostics_stay_separate(self):
        adapter = Adapter(Mock(), 'fake', 'fake', Mock())
        doc = group()
        body = json.loads(build_request(PROFILE, 'fake', deepcopy(doc), 'schema')[2])
        turns = []
        def run(system, vision, callback, end):
            frames = [(10, dict(content='{"memory":"private","reply":"ok"}')), TimeoutError()]
            return callback(Mock(), Mock(side_effect=frames), None, 0, end, turns)
        with patch.object(adapter, 'run', side_effect=run):
            with self.assertRaisesRegex(ProbeError, 'text_no_transcript_timeout'):
                adapter.complete(body)
        first, second = turns
        self.assertEqual(first['rejected'], 'missing_patch')
        self.assertIsNotNone(first['first_ms'])
        self.assertEqual(second['error'], 'text_no_transcript_timeout')
        self.assertIsNone(second['first_ms'])
        self.assertGreater(second['input_bytes'], first['input_bytes'])
        self.assertNotIn('private', encode(turns))


class WarmTests(unittest.TestCase):
    def test_recovery_only_before_entering_paid_body(self):
        browser = Browser.__new__(Browser)
        browser.state = MagicMock()
        browser.edge = None
        attempts = []
        @contextmanager
        def page(*args):
            attempts.append(len(attempts))
            if len(attempts) == 1:
                raise ProbeError('rtc_open')
            yield Mock()
        with patch('vidu_adapter.rtc.Edge') as edge, patch.object(browser, '_page', page):
            edge.return_value.proc.poll.return_value = None
            with self.assertRaisesRegex(ProbeError, 'after_create'):
                with browser.open(False, time.monotonic()+45) as join:
                    self.assertTrue(join.rebuilt)
                    raise ProbeError('after_create')
            self.assertEqual(edge.call_count, 2)
            self.assertEqual(len(attempts), 2)
            edge.return_value.close.assert_called_once()

    def test_failure_disposing_partition_never_reuses_it(self):
        browser = Browser.__new__(Browser)
        browser.edge = Mock()
        browser.edge.proc.poll.return_value = None
        @contextmanager
        def failed(*args):
            yield Mock()
            raise ProbeError('edge_command')
        with patch.object(browser, '_page', failed):
            with browser.open(True, time.monotonic()+45):
                pass
        self.assertIsNone(browser.edge)
