"""Regression cases for large group memory requests, with no external calls."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from backend.app.ai_execution_models import DEFAULT_INSTRUCTIONS
from backend.app.ai_instructions_v11 import V11_DEFAULT_INSTRUCTIONS
from backend.app.ai_provider import build_request, encode, system_instructions
from backend.app.reply_media import REPLY_INSTRUCTIONS
from scripts.verify_vidu_s3 import envelope, initial_card, vision_fixture
from vidu_adapter.adapter import (Adapter, LONG_TEXT_BYTES, PROFILE, ProbeError,
                                  instructions, read_answer, text_persona, validate)
from vidu_adapter.compact import compact, restore


def history(count=100, speakers=5):
    doc = envelope('memory_backfill', '5832', initial_card(), '记住旧代号 2196。')
    item = doc['messages'][0]
    doc['messages'] = [
        dict(item, message_id=f'm{i}', sent_at=f'2026-01-01T08:{i//60:02}:{i%60:02}Z',
             sender=dict(nickname='同名', user_id=f'id{i % speakers}', extra={'note': '完整资料' * 8}),
             is_self=bool(i % 2), content=dict(text=f'站点 {i} 的当班记录'))
        for i in range(count)]
    doc['deliveries'] = [dict(run_id=f'r{i}', reply='先前回复', delivery=dict(status='sent')) for i in range(5)]
    doc['reply_media'] = dict(capabilities=dict(image=True, sticker=True, voice=True),
                              stickers=[dict(asset_id='asset_unused', name='挥手')],
                              images=[dict(message_id='photo_unused')])
    return doc


class SenderTests(TestCase):
    def test_restore_both_batch_sizes_including_different_ids_with_same_name(self):
        for count, speakers in ((100, 5), (86, 11)):
            doc = history(count, speakers)
            before = encode(doc)
            packed = compact(doc)
            self.assertEqual(len(packed['messages']['senders']), speakers)
            self.assertLess(len(encode(packed).encode()), len(before.encode()))
            self.assertEqual(encode(restore(json.loads(encode(packed)))), before)
            self.assertEqual(encode(doc), before)

    def test_mixed_rows_typed_metadata_and_identical_triggers(self):
        doc = history(18, 1)
        doc['messages'][0]['sender']['flag'] = 1
        doc['messages'][1]['sender']['flag'] = True
        doc['messages'][2]['sender']['nickname'] = '新昵称'
        doc['messages'][3]['time_status'] = 'unknown'
        doc['trigger_messages'] = [deepcopy(doc['messages'][1])]
        packed = compact(doc)
        self.assertEqual(len(packed['messages']['senders']), 4)
        self.assertEqual(packed['trigger_messages'], ['m1'])
        self.assertEqual(encode(restore(json.loads(encode(packed)))), encode(doc))

    def test_unknown_sender_type_and_nonrepeating_values_do_not_create_aliases(self):
        for sender in [None, 's1', {'nickname': 'other'}]:
            doc = history(12, 12)
            doc['messages'][0]['sender'] = sender
            packed = compact(doc)
            self.assertNotIn('senders', packed['messages'])
            self.assertEqual(encode(restore(packed)), encode(doc))


class SilentPromptTests(TestCase):
    def test_only_backfill_copy_loses_unused_media_for_both_turns(self):
        doc = history()
        before = encode(doc)
        doc_without_media = {k: v for k, v in doc.items() if k != 'reply_media'}
        for error in (None, 'missing_patch'):
            request = json.loads(instructions(doc, error, compact_groups=True))
            rules = request.pop('output_contract')
            self.assertNotIn('example_reply', rules)
            self.assertEqual(encode(restore(request)), encode(doc_without_media))
        self.assertEqual(encode(doc), before)
        with self.assertRaisesRegex(ProbeError, 'forbidden_reply'):
            validate(encode(dict(memory='旧代号', reply='不能发', role_card_update='')), doc)

    def test_stock_sending_blocks_removed_but_custom_text_kept(self):
        doc = history()
        for stock in (DEFAULT_INSTRUCTIONS, V11_DEFAULT_INSTRUCTIONS):
            doc['instructions'] = stock + '\n补记忆时保留约定地点。'
            system = text_persona(system_instructions(doc), doc)
            for value in ('【回复形式】', '【选择表情包和图片】', '[[SPLIT]]', '[[STICKER:', REPLY_INSTRUCTIONS):
                self.assertNotIn(value, system)
            for value in ('【资料边界】', '保留约定地点', 'deliveries', 'role_card_update', 'messages.senders'):
                self.assertIn(value, system)
        custom = '【回复形式】\n这是业务说明，保留。\n【选择表情包和图片】\n自定义\n【资料边界】'
        doc['instructions'] = custom
        self.assertIn(custom, text_persona(system_instructions(doc), doc))

    def test_reply_and_other_processing_types_retain_original_material(self):
        for changes in [dict(processing_type='group_threshold'), dict(processing_type='realtime_reply',
                        reply_allowed=True, reply_required=True), dict(reply_allowed=True),
                        dict(reply_required=True), dict(role_card_edit_allowed=True)]:
            doc = dict(history(), **changes)
            self.assertIn(REPLY_INSTRUCTIONS, text_persona(system_instructions(doc), doc))
            outgoing = json.loads(instructions(doc, None, compact_groups=True))
            self.assertEqual(restore(outgoing)['reply_media'], doc['reply_media'])


class NamedStickerTests(TestCase):
    def test_explicit_sticker_is_in_final_template_and_mismatch_is_never_rewritten(self):
        doc = envelope('ordered_media', '7825', initial_card(), '次日保留码 5168')
        doc['reply_media']['stickers'].insert(0, dict(asset_id='nod', name='点头', description='同意'))
        for message in (doc['messages'][0], doc['trigger_messages'][0]):
            message['content']['text'] = '先用文字回复新口令数字，再单独发挥手表情。'
        self.assertNotIn('demo_id', text_persona(system_instructions(doc), doc))
        for error in (None, 'wrong_sticker'):
            request = json.loads(instructions(doc, error, compact_groups=True))
            contract = request.pop('output_contract')
            self.assertEqual(restore(request), doc)
            self.assertEqual(contract['required_sticker'], '[[STICKER:wave]]')
            self.assertEqual(contract['format']['reply'], contract['example_reply'])
            self.assertTrue(contract['format']['reply'].endswith('\n[[SPLIT]]\n[[STICKER:wave]]'))
        body = json.loads(build_request(PROFILE, 'fake', doc, 'schema')[2])
        adapter = Adapter(Mock(), 'fake', 'fake', Mock())
        wrong = encode(dict(memory='7825', reply='7825\n[[SPLIT]]\n[[STICKER:nod]]', role_card_update=''))
        send = Mock()
        def run(system, vision, callback, end):
            return callback(send, Mock(return_value=(10, dict(content=wrong))), None, 0, end, [])
        with patch.object(adapter, 'run', side_effect=run) as live, self.assertRaisesRegex(ProbeError, 'wrong_sticker'):
            adapter.complete(body)
        self.assertEqual(send.call_count, 2)
        live.assert_called_once()


class BudgetTests(TestCase):
    def test_real_image_keeps_both_lives_on_normal_budget(self):
        doc = history(2, 1)
        doc['character_card']['data']['description'] = 'x' * LONG_TEXT_BYTES
        doc['messages'][0].update(type='image', content=dict(image=dict(
            mime_type='image/jpeg', data_base64=vision_fixture('蓝', '圆形'))))
        body = json.loads(build_request(PROFILE, 'fake', doc, 'schema')[2])
        adapter = Adapter(MagicMock(), 'fake', 'avatar', Mock())
        def confirmed(client, key, body, join, report, *args, **kwargs):
            report.update(create_http=200, ended=True, hangup_sent=True)

        with patch('vidu_adapter.adapter.session', side_effect=confirmed) as live, patch('vidu_adapter.adapter.httpx.Client'), \
                patch('vidu_adapter.adapter.time.monotonic', return_value=200):
            adapter.complete(body)
        self.assertEqual([(c.args[2]['call_mode'], c.args[5]) for c in live.call_args_list],
                         [('video', 245), ('audio', 245)])

    def test_budget_uses_prepared_text_and_caps_at_shared_deadline(self):
        for size, elapsed, expected in [(0, 0, 45), (LONG_TEXT_BYTES, 0, 65), (LONG_TEXT_BYTES, 15, 61)]:
            doc = history(3, 1)
            doc['character_card']['data']['description'] = 'x' * size
            body = json.loads(build_request(PROFILE, 'fake', doc, 'schema')[2])
            browser = MagicMock()
            adapter = Adapter(browser, 'fake', 'avatar', Mock())
            with patch('vidu_adapter.adapter.session') as live, patch('vidu_adapter.adapter.httpx.Client'), \
                    patch('vidu_adapter.adapter.time.monotonic', return_value=200):
                adapter.complete(body, started=200-elapsed)
            self.assertEqual(live.call_count, 1)
            self.assertEqual(live.call_args.args[5], 200 + expected)
            self.assertEqual(live.call_args.kwargs['verify_by'], 200 - elapsed + 84)
            self.assertNotIn('[[STICKER:', live.call_args.args[2]['avatar']['persona'])

    def long_dialog(self, events):
        doc = history(86, 11)
        doc['character_card']['data']['description'] = '背景' * 6000
        body = json.loads(build_request(PROFILE, 'fake', doc, 'schema')[2])
        self.turns, self.send, self.waits = [], Mock(), []
        clock = 0
        def run(persona, vision, callback, end, *, live_seconds):
            self.assertEqual(live_seconds, 65)
            def receive(timeout):
                nonlocal clock
                self.waits.append(timeout)
                if not events or events[0][0] > clock + timeout:
                    clock += timeout
                    raise TimeoutError()
                clock, content = events.pop(0)
                return 10, dict(content=content)
            return callback(self.send, receive, None, 0, live_seconds, self.turns)
        adapter = Adapter(Mock(), 'fake', 'fake', Mock())
        with patch.object(adapter, 'run', side_effect=run) as live, \
                patch('vidu_adapter.adapter.time.monotonic', side_effect=lambda: clock):
            try:
                return adapter.complete(body)['choices'][0]['message']['content']
            finally:
                live.assert_called_once()

    def test_late_first_text_and_stalled_fragment_share_one_live_and_one_correction(self):
        result = encode(dict(memory='保留旧代号2196和新代号5832', reply='', role_card_update=''))
        for frames, reason, waits in [
            ([], 'text_silent', [40, 25]),
            ([(5, '{"memory":"残片')], 'text_stalled', [40, 10, 50]),
        ]:
            self.assertEqual(self.long_dialog(frames + [(54, result)]), result)
            self.assertEqual(self.waits, waits)
            self.assertEqual(self.turns[0]['rejected'], reason)
            self.assertEqual(self.turns[1]['received_bytes'], len(result.encode()))
            self.assertEqual(self.send.call_count, 2)
            inputs = []
            for call in self.send.call_args_list:
                content = call.args[1]['text_dialog']['content']
                self.assertNotIn('asset_unused', content)
                request = json.loads(content)
                request.pop('output_contract')
                inputs.append(restore(request))
            self.assertEqual(len(inputs[0]['messages']), 86)
            self.assertEqual(inputs[0], inputs[1])
            self.assertTrue(self.turns[0]['memory_only'])
            self.assertNotIn('2196', encode(self.turns))
            self.assertNotIn('残片', encode(self.turns))

    def test_progress_extends_partial_read_until_completion_in_one_turn(self):
        result = encode(dict(memory='保留旧代号2196和新代号5832', reply='', role_card_update=''))
        self.assertEqual(self.long_dialog([(38, result[:4]), (46, result[:10]), (54, result)]), result)
        self.assertEqual(self.waits, [40, 10, 19])
        self.send.assert_called_once()

    def test_silence_and_incomplete_correction_never_start_another_turn(self):
        for frames, code in [([], 'text_no_transcript_timeout'),
                             ([(5, '{"memory":"旧'), (18, '{"memory":"新')], 'text_incomplete_timeout')]:
            with self.assertRaisesRegex(ProbeError, code):
                self.long_dialog(frames)
            self.assertEqual(self.turns[-1]['remaining_ms'], 0)
            self.assertEqual(self.send.call_count, 2)

    def test_short_budget_or_short_request_waits_to_deadline(self):
        for budget, recover in [(22, True), (45, False)]:
            receive = Mock(side_effect=[(10, dict(content='{"memory":')), TimeoutError()])
            with patch('vidu_adapter.adapter.time.monotonic', return_value=0), \
                    self.assertRaisesRegex(ProbeError, 'text_incomplete_timeout'):
                read_answer(receive, budget, recover_stalls=recover)
            self.assertEqual([call.args[0] for call in receive.call_args_list], [budget, budget])
