"""Offline only. No credentials, live sessions, database or WeChat client."""
import json
import re
import time
import unittest
from unittest.mock import patch, Mock

import httpx

from backend.app.ai_provider import parse_response
from scripts import verify_vidu_s3 as s3


def result(index, markers):
    return s3.encode(dict(memory='代号' + '、'.join(markers),
                          reply=(markers[0], '', markers[-1] + '\n[[SPLIT]]\n[[STICKER:wave]]')[index],
                          role_card_update='{"personality":"简洁"}' if index == 0 else ''))


class FakeSocket:
    def __init__(self, bad=None):
        self.bad = bad
        self.sent, self.markers, self.frames = [], [], []

    def send(self, text):
        signal = json.loads(text)
        self.sent.append(signal)
        if signal['type'] == 1:
            self.frames.append(dict(type=2, payload=dict(conn_init_ack=dict(success=True))))
        if signal['type'] == 102:
            if self.bad:
                self.frames.append(self.bad)
                return
            request = json.loads(signal['payload']['text_dialog']['content'])
            index = len(self.markers)
            if index:
                assert request['character_card']['data']['personality'] == '简洁'
                assert self.markers[-1] in request['memory']
            self.markers.append(re.search(r'\d{4}', request['messages'][0]['content']['text'])[0])
            raw = result(index, self.markers)
            # Independently check the same text with the existing local response parser.
            parse_response('openai_chat_completions', dict(choices=[dict(finish_reason='stop',
                           message=dict(content=raw))]), reply_required=request['reply_required'])
            self.frames.append(dict(type=9, payload=dict(text=raw)))
            for fragment in (raw[:10], raw[10:]):
                self.frames.append(dict(type=10, payload=dict(text_msg=dict(content=fragment))))

    def recv(self, timeout):
        assert 0 < timeout <= 45
        return s3.encode(self.frames.pop(0))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class TestViduS3(unittest.TestCase):
    def test_vision_is_scored_without_sending_answers_over_text(self):
        body = s3.vision_body('fixture')
        self.assertEqual(body['call_mode'], 'video')
        self.assertEqual(body['voice_model']['provider'], 'doubao')
        self.assertNotIn('llm', body)
        self.assertFalse(body['enable_recording'])
        ws, report, seen = FakeSocket(), dict(turns=[], signals={}), []
        now = [0]

        def ask(item, deadline):
            seen.append(item)
            expected = ''.join(report['turns'][-1]['expected'])
            self.assertNotIn(expected, body['avatar']['persona'])
            ws.frames.append(dict(type=10, payload=dict(text_msg=dict(content=expected + '。'))))

        def clock():
            now[0] += 1
            return now[0]
        with patch.object(s3.time, 'monotonic', side_effect=clock):
            s3.run_dialog(ws, 'r', 'c', {}, lambda rtc, deadline: ask, 45, report, True)
        self.assertEqual([f['type'] for f in ws.sent], [1, 5])
        self.assertEqual(len({item['jpeg'] for item in seen}), 3)
        self.assertEqual(len({step['expected'][0] for step in report['turns']}), 3)
        self.assertEqual({step['expected'][1] for step in report['turns']}, set(s3.SHAPES))
        for item, step in zip(seen, report['turns']):
            color, shape = step['recognized']
            self.assertEqual(item, dict(jpeg=s3.vision_fixture(color, shape)))
            self.assertEqual(step['status'], 'matched')

    def test_vision_rejects_guessing_multiple_answers(self):
        self.assertEqual(s3.visual_answer('蓝色的三角形。'), ('蓝', '三角形'))
        for raw in ('也许是绿色圆形。', '蓝色或绿色正方形', '红色圆形黄色三角形', '不知道', '白色', ''):
            self.assertIsNone(s3.visual_answer(raw))

    def test_one_correction_preserves_input_and_only_accepts_valid_result(self):
        for fix in (False, True):
            ws, report, requests = FakeSocket(), dict(turns=[], signals={}), []
            send = ws.send

            def intercept(text):
                frame = json.loads(text)
                if frame['type'] != 102:
                    return send(text)
                req = json.loads(frame['payload']['text_dialog']['content'])
                if req['messages'][0]['message_id'] != 'ordered_media':
                    return send(text)
                requests.append(req)
                marker = re.search(r'\d{4}', req['messages'][0]['content']['text'])[0]
                raw = result(2, ws.markers + [marker])
                if len(requests) == 1 or not fix:
                    invalid = json.loads(raw)
                    invalid['reply'] = [marker]
                    raw = json.dumps(invalid)
                ws.frames.append(dict(type=10, payload=dict(text=raw)))
            ws.send = intercept
            args = (ws, 'r', 'c', {}, Mock(), time.monotonic() + 20, report)
            if fix:
                s3.run_dialog(*args)
                self.assertTrue(report['turns'][-1]['sticker_id_match'])
            else:
                with self.assertRaisesRegex(s3.ProbeError, 'non_string_field'):
                    s3.run_dialog(*args)
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[0]['memory'], requests[1]['memory'])
            self.assertEqual(requests[0]['messages'], requests[1]['messages'])
            self.assertIn('correction', requests[1]['output_contract'])
            self.assertEqual(report['turns'][2]['status'], 'rejected')
            self.assertEqual(ws.sent[-1]['type'], 5)

    def test_full_mock_session(self):
        calls, report, ws = [], {}, FakeSocket()

        def server(request):
            calls.append((request.method, request.url.path))
            self.assertEqual(request.url.host, 'api.vidu.cn')
            if request.method == 'POST':
                body = json.loads(request.content)
                self.assertIn('role_card_update', body['avatar']['persona'])
                self.assertTrue(body['audio']['enable_transcription'])
                self.assertFalse(body['enable_recording'])
                self.assertEqual(body['voice_model']['provider'], 'qwen_omni')
                return httpx.Response(200, json=dict(
                    live=dict(id='room', model='vidu-s3', status='waiting', call_mode='audio'),
                    rtc={'provider': 'artc'}, client_secret='only-a-test'))
            return httpx.Response(200, json=dict(live=dict(id='room', status='ended', credits_cost=3)))

        with httpx.Client(base_url='https://api.vidu.cn', transport=httpx.MockTransport(server)) as client, \
                patch.object(s3, 'connect', return_value=ws):
            s3.one_session(client, 'fake-only', 'avatar', Mock(), report)
        self.assertEqual(calls, [('POST', '/live/s_avatar/realtime'), ('GET', '/live/v1/lives/room')])
        self.assertEqual([f['type'] for f in ws.sent], [1, 102, 102, 102, 5])
        self.assertEqual([f['seq_id'] for f in ws.sent], [1, 2, 3, 4, 5])
        self.assertTrue(report['ended'] and report['hangup_sent'])
        self.assertEqual(report['credits_cost'], 3)
        self.assertEqual([t['case'] for t in report['turns']], list(s3.CASES))
        self.assertTrue(all(t['status'] == 'valid_json_candidate' for t in report['turns']))
        self.assertNotIn('fake-only', s3.encode(report))
        self.assertNotIn('简洁', s3.encode(report))
        self.assertEqual(report['turns'][0]['changed'], ['personality'])
        self.assertTrue(report['turns'][1]['silent'])
        self.assertEqual(report['turns'][2]['part_types'], ['text', 'sticker'])
        self.assertTrue(report['turns'][2]['sticker_id_match'])

    def test_no_retry_on_create_timeout(self):
        def timeout(request):
            raise httpx.ReadTimeout('unconfirmed')
        mock = Mock(side_effect=timeout)
        with httpx.Client(base_url='https://api.vidu.cn', transport=httpx.MockTransport(mock)) as client:
            with self.assertRaises(httpx.ReadTimeout):
                s3.one_session(client, 'fake', 'avatar', Mock(), {})
        self.assertEqual(mock.call_count, 1)

    def test_bad_signals_stop_and_hang_up(self):
        for frame in (dict(type=103), dict(type=6), dict(type=10, live_id='another'),
                      dict(type=10, payload={'unknown': 'text'}),
                      dict(type=10, payload=dict(text_msg=dict(content='plain speech', is_final=True)))):
            with self.subTest(frame=frame):
                ws = FakeSocket(frame)
                with self.assertRaises(s3.ProbeError):
                    s3.run_dialog(ws, 'r', 'c', {}, Mock(), time.monotonic() + 20, dict(signals={}, turns=[]))
                self.assertEqual([f['type'] for f in ws.sent], [1, 102, 5])

    def test_deadline_shared_across_turns(self):
        ws = FakeSocket()
        with patch.object(s3.time, 'monotonic', side_effect=[0, 1, 2, 16, 17, 28, 29, 46]):
            with self.assertRaisesRegex(s3.ProbeError, 'deadline'):
                s3.run_dialog(ws, 'r', 'c', {}, Mock(), 45, dict(signals={}, turns=[]))
        self.assertEqual([f['type'] for f in ws.sent], [1, 102, 5])

    def test_rejects_invalid_contract(self):
        base = dict(memory='1234', reply='1234', role_card_update='{"personality":"简洁"}')
        request = s3.envelope('realtime_reply', '1234', s3.initial_card(), '')
        for raw in ('好的', '{"memory":"1234","reply":"1234"}', s3.encode(base) + '说明',
                    '{"memory":"1234","memory":"1234","reply":"1234","role_card_update":""}',
                    s3.encode(dict(base, memory='丢失代号')), s3.encode(dict(base, reply='')),
                    s3.encode(dict(base, role_card_update='{"name":"禁止改名"}')),
                    s3.encode(dict(base, role_card_update='')), s3.encode(dict(base, reply='[[VOICE]]\n1234'))):
            with self.subTest(raw=raw), self.assertRaises(s3.ProbeError):
                s3.validate(raw, request, ['1234'])

    def test_reports_shape_but_not_generated_names_or_values(self):
        request = s3.envelope('ordered_media', '1234', s3.initial_card(), '')
        for obj, error in ((dict(memory='1234', reply='private'), 'unexpected_field_set'),
                           (dict(memory='1234', reply=['private'], role_card_update=''), 'non_string_field'),
                           (dict(memory='1234', reply='private', role_card_update='', private=9),
                            'unexpected_field_set')):
            step = {}
            with self.subTest(error=error), self.assertRaisesRegex(s3.ProbeError, error):
                s3.validate(s3.encode(obj), request, ['1234'], step)
            self.assertNotIn('private', s3.encode(step))
            self.assertEqual(step['extra_field_count'], int('private' in obj))
            self.assertEqual(step['fields']['role_card_update'], 'str' if 'role_card_update' in obj else 'missing')

    def test_receipt_is_exclusive_before_any_paid_request(self):
        with patch.object(s3, 'credentials', return_value=('fake', 'id')), \
                patch.object(s3, 'check_avatar'), patch.object(s3, 'rtc_process'), \
                patch.object(s3, 'one_session') as session, patch('builtins.print'), \
                patch.object(s3.sys, 'argv', ['check', '--run', '--report', 'occupied.json']), \
                patch.object(s3.Path, 'open', side_effect=FileExistsError) as reserved:
            self.assertEqual(s3.main(), 1)
            reserved.assert_called_once_with('x', encoding='utf-8')
            session.assert_not_called()

    def test_no_reply_or_patch_for_backfill(self):
        request = s3.envelope('memory_backfill', '1234', s3.initial_card(), '')
        for reply, role in (('1234', ''), ('', '{"personality":"简洁"}')):
            with self.assertRaises(s3.ProbeError):
                s3.validate(s3.encode(dict(memory='1234', reply=reply, role_card_update=role)), request, ['1234'])

    def test_media_must_be_in_order_and_in_catalog(self):
        request = s3.envelope('ordered_media', '1234', s3.initial_card(), '')
        for reply in ('1234', '1234\n[[SPLIT]]\n[[STICKER:other]]', '[[STICKER:wave]]\n[[SPLIT]]\n1234'):
            with self.assertRaises(s3.ProbeError):
                s3.validate(s3.encode(dict(memory='1234', reply=reply, role_card_update='')), request, ['1234'])

    def test_bad_avatar_stops_before_session(self):
        for code, data in ((404, {}), (200, dict(id='expected', status='processing')),
                           (200, dict(id='different', status='success'))):
            with self.assertRaises(s3.ProbeError):
                s3.check_avatar(Mock(get=Mock(return_value=httpx.Response(code, json=data))), 'expected')
