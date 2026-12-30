import json
import threading
import time
import unittest
import httpx
from unittest.mock import Mock, patch

from backend.app.ai_provider import build_request, encode
from scripts.verify_vidu_s3 import envelope, initial_card, vision_fixture
from vidu_adapter.adapter import (Adapter, PROFILE, ProbeError, instructions,
                                  read_answer, unpack, validate)
from vidu_adapter.service import Handler, ThreadingHTTPServer


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.doc = envelope('ordered_media', '5309', initial_card(), '记录')
        self.reply = dict(memory='保留5309', reply='5309\n[[SPLIT]]\n[[STICKER:wave]]', role_card_update='')
        self.adapter = Adapter(Mock(), 'fake', 'avatar', Mock())

    def payload(self, image=False):
        if image:
            self.doc['messages'][0]['content']['image'] = dict(mime_type='image/jpeg',
                data_base64=vision_fixture('蓝', '圆形'))
            self.doc['trigger_messages'] = []
        _, _, data = build_request(PROFILE, 'fake', self.doc, 'schema')
        return json.loads(data)

    def test_matching_images(self):
        body = self.payload(True)
        _, doc, images = unpack(body)
        self.assertEqual(len(images), 1)
        self.assertNotIn('data_base64', instructions(doc, None))
        self.assertEqual(doc['messages'][0]['content']['image_reference'], 'ordered_media')
        for i, value in [(1, 'wrong'), (2, 'https://example.org/a')]:
            part = body['messages'][1]['content'][i]
            if i == 1:
                part['text'] = value
            else:
                body['messages'][1]['content'][1]['text'] = 'Image message_id: ordered_media'
                part['image_url']['url'] = value
            with self.assertRaises((ValueError, ProbeError)):
                unpack(body)

    def test_trigger_frame_not_duplicated_into_text(self):
        body = self.payload(True)
        item = body['messages'][1]['content'][0]
        doc = json.loads(item['text'])
        doc['trigger_messages'] = [dict(message_id='ordered_media', content=dict(image={'data_base64': 'fake'}))]
        item['text'] = encode(doc)
        _, actual, _ = unpack(body)
        self.assertNotIn('data_base64', instructions(actual, None))
        self.assertEqual(actual['trigger_messages'][0]['content'], {'image_reference': 'ordered_media'})

    def test_authentication_busy_and_unsupported_paths_never_bill(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            server.auth = b'Bearer fake'
            server.adapter = Mock()
            server.lock = threading.Lock()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = 'http://127.0.0.1:' + str(server.server_port)
            try:
                with httpx.Client(base_url=url, trust_env=False) as client:
                    self.assertEqual(client.post('/v1/chat/completions', json={}).status_code, 401)
                    client.headers['Authorization'] = 'Bearer fake'
                    self.assertEqual(client.post('/v1/audio/speech', json={}).status_code, 404)
                    with server.lock:
                        self.assertEqual(client.post('/v1/chat/completions', json={}).status_code, 429)
                server.adapter.complete.assert_not_called()
            finally:
                server.shutdown()
                thread.join(1)

    def test_refuse_partial_or_invented_media(self):
        self.assertIn('choices', validate(encode(self.reply), self.doc))
        for reply in ('5309', '[[STICKER:wave]]', '5309\n[[SPLIT]]\n[[STICKER:invented]]',
                      '[[VOICE]]\n您好', ['5309']):
            with self.assertRaises(ProbeError):
                validate(encode(dict(self.reply, reply=reply)), self.doc)

    def test_vidu_missing_newline_requires_explicit_split_and_known_sticker(self):
        observed = '5309[[SPLIT]]\n[[STICKER:wave]]'
        raw = encode(dict(self.reply, reply=observed))
        response = validate(raw, self.doc)
        self.assertEqual(json.loads(response['choices'][0]['message']['content']), self.reply)
        for candidate in (observed.replace('wave', 'unknown'), observed.replace('[[SPLIT]]', ''),
                          observed.replace('[[SPLIT]]', ' '), observed.replace('5309', '[[VOICE]]')):
            with self.assertRaises(ProbeError):
                validate(encode(dict(self.reply, reply=candidate)), self.doc)

    def test_permissions_and_fields(self):
        doc = dict(self.doc, reply_allowed=False, reply_required=False)
        for raw in (encode(self.reply), '{"memory":"ok","reply":""}',
                    '{"memory":"ok","memory":"x","reply":"","role_card_update":""}',
                    encode(dict(self.reply, reply='', role_card_update='{"personality":"bad"}')),
                    encode(dict(self.reply, reply='', extra='unexpected'))):
            with self.assertRaises(ProbeError):
                validate(raw, doc)

    def test_image_and_text_share_one_request(self):
        seen = []
        def run(system, vision, callback, end):
            seen.append(vision)
            def send(kind, payload):
                text = payload['text_dialog']['content']
                self.assertIn('蓝色圆形', text)
                self.assertNotIn('data_base64', text)
            return callback(send, Mock(), Mock(), 0, end)
        with patch.object(self.adapter, 'run', side_effect=run), patch(
                'vidu_adapter.adapter.read_answer', side_effect=['蓝色圆形。', encode(self.reply)]):
            self.adapter.complete(self.payload(True))
        self.assertEqual(seen, [True, False])

    def test_bad_media_has_one_correction_in_same_session(self):
        send = Mock()
        def run(system, vision, callback, end):
            return callback(send, Mock(), None, 0, end)
        with patch.object(self.adapter, 'run', side_effect=run) as live, patch(
                'vidu_adapter.adapter.read_answer', return_value=encode(dict(self.reply, reply='5309'))):
            with self.assertRaisesRegex(ProbeError, 'media_order'):
                self.adapter.complete(self.payload())
        self.assertEqual(live.call_count, 1)
        self.assertEqual(send.call_count, 2)
        self.assertIn('correction', send.call_args.args[1]['text_dialog']['content'])

    def test_deltas_and_cumulative_frames(self):
        raw = encode(self.reply)
        replies = [(10, dict(content=x)) for x in (raw[:7], raw[:15], raw[15:])]
        self.assertEqual(read_answer(Mock(side_effect=replies), time.monotonic()+5), raw)

    def test_multiple_visual_sentences_and_deadline(self):
        replies = [(10, dict(content='白色背景。')), (10, dict(content='中间有蓝色圆形。')), TimeoutError()]
        with patch('vidu_adapter.adapter.time.monotonic', side_effect=[0, 2, 2, 2, 2.1, 2.2, 2.2, 2.3]):
            self.assertEqual(read_answer(Mock(side_effect=replies), 45, vision=True), '白色背景。中间有蓝色圆形。')
        with self.assertRaises(TimeoutError):
            read_answer(Mock(side_effect=TimeoutError), time.monotonic()+5, vision=True)

    def test_early_transcript_before_audio_finishes_is_not_the_image_answer(self):
        replies = [(10, dict(content='提前到达的问候。', is_final=True)),
                   (10, dict(content='蓝色圆形。', is_final=True))]
        with patch('vidu_adapter.adapter.time.monotonic', side_effect=[0, 0, 3, 3, 9]):
            result = read_answer(Mock(side_effect=replies), 45, vision=True, not_before=8.2)
        self.assertEqual(result, '蓝色圆形。')

    def test_requested_detail_must_reach_reply_not_only_memory(self):
        doc = envelope('realtime_reply', '4567', initial_card(), '')
        doc['messages'][0]['content'] = dict(text='请说出颜色和形状，并记住它。',
                                           image_description='画面中间有一个黄色三角形。')
        self.assertIn('reply', json.loads(instructions(doc, None))['output_contract']['answer'])
        for missed in ('记住了。', '黄色', '三角形'):
            with self.assertRaisesRegex(ProbeError, 'missing_visual_detail'):
                validate(encode(dict(memory='黄色三角形', reply=missed, role_card_update='')), doc)
        raw = encode(dict(memory='黄色三角形', reply='黄色三角形', role_card_update=''))
        self.assertEqual(validate(raw, doc)['choices'][0]['message']['content'], raw)
        doc['messages'][0]['content']['text'] = '不用说出颜色和形状，记住即可。'
        self.assertNotIn('answer', json.loads(instructions(doc, None))['output_contract'])

    def test_unknown_payment_blocks_new_lives(self):
        self.adapter.browser.open.return_value = unittest.mock.MagicMock()
        with patch('vidu_adapter.adapter.session', side_effect=TimeoutError) as create:
            with self.assertRaises(TimeoutError):
                self.adapter.complete(self.payload())
            with self.assertRaisesRegex(ProbeError, 'billing_unconfirmed'):
                self.adapter.complete(self.payload())
        self.assertEqual(create.call_count, 1)
        self.adapter.record.assert_called_once_with({}, True)
