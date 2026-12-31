import base64
from datetime import datetime
import io
import json
import threading
import time
import unittest
import wave
from unittest.mock import patch

import httpx

from backend.app.ai_execution import AiExecution
from backend.app.conversations import ConversationError
from backend.app.reply_media import parse_reply
from backend.app.storage import Store
from backend.app.voice_audio import encode_audio, make_wav, normalize_audio, silk_duration, split_voice_text
from backend.app.voice_provider import SpeechProvider, voice_for_card, instructions_for_card, SPEECH_CONTENT_INSTRUCTIONS
from backend.app.role_evolution import merge_role_patch
from test_roles import RoleTestCase, card
import test_reply_media as media


WAV = make_wav(b'\0\0'*2400)


class VoiceCodecTests(unittest.TestCase):
    def test_real_codec_and_streaming_wav(self):
        audio = encode_audio(WAV)
        self.assertEqual(audio['duration_ms'],100)
        self.assertEqual(silk_duration(audio['silk']),100)
        with wave.open(io.BytesIO(audio['wav'])) as stream:
            self.assertEqual((stream.getnchannels(),stream.getframerate(),stream.getnframes()),(1,24000,2400))
        streaming = bytearray(WAV); streaming[4:8] = b'\xff'*4; streaming[40:44] = b'\xff'*4
        self.assertEqual(normalize_audio(bytes(streaming)),normalize_audio(WAV))
        for broken in (b'',WAV[:43],WAV+b'junk'):
            with self.assertRaises(ConversationError): normalize_audio(broken)
        for broken in (audio['silk'][:-1],audio['silk']+b'\0\0',b'#!SILK_V3'):
            with self.assertRaises(ConversationError): silk_duration(broken)

    def test_duration_and_text_are_bounded_without_losing_characters(self):
        with self.assertRaises(ConversationError): encode_audio(make_wav(b'\0\0'*24000*61))
        text = ('中文和 English 👨‍👩‍👧‍👦。下一句！'*40)+'结束'
        pieces = split_voice_text(text)
        self.assertEqual(''.join(pieces),text)
        self.assertTrue(all(len(p)<=160 for p in pieces))
        self.assertTrue(all(p.count('👨')==p.count('👦') for p in pieces))

    def test_voice_marker_must_be_its_own_first_line(self):
        self.assertEqual([p['kind'] for p in parse_reply('前文\n[[SPLIT]]\n[[VOICE]]\n朗读原文\n[[SPLIT]]\n后文')],['text','voice','text'])
        for text in ('[[VOICE]]','[[VOICE]]hi','前文[[VOICE]]\nhi','[[VOICE]]\n[[STICKER:id]]'):
            with self.assertRaises(ConversationError): parse_reply(text)

    def test_provider_uses_same_origin_and_key_and_native_gemini_audio(self):
        requests = []
        def handle(request):
            requests.append(request)
            if 'generateContent' in str(request.url):
                return httpx.Response(200,json={'candidates':[{'finishReason':'STOP','content':{'parts':[{'inlineData':{'mimeType':'audio/L16;rate=24000','data':base64.b64encode(b'\0\0'*2400).decode()}}]}}]})
            return httpx.Response(200,content=WAV)
        provider = SpeechProvider(httpx.MockTransport(handle))
        profile = dict(protocol='openai_responses',base_url='https://same-origin.test/v1',model='chat',speech_model='speech')
        self.assertEqual(provider.synthesize(profile,'test-secret','你好','nova')['duration_ms'],100)
        self.assertEqual(str(requests[0].url),'https://same-origin.test/v1/audio/speech')
        self.assertEqual(requests[0].headers['Authorization'],'Bearer test-secret')
        self.assertEqual(json.loads(requests[0].content),dict(model='speech',input='你好',voice='nova',response_format='wav'))
        profile.update(protocol='gemini_generate_content',base_url='https://same-origin.test/v1beta',speech_model='gemini-2.5-flash-preview-tts')
        self.assertEqual(provider.synthesize(profile,'test-secret','你好')['duration_ms'],100)
        self.assertEqual(requests[1].headers['x-goog-api-key'],'test-secret')
        self.assertNotIn('authorization',requests[1].headers)

    def test_failed_verification_hides_provider_response(self):
        provider = SpeechProvider(httpx.MockTransport(lambda request:httpx.Response(400,text='test-secret raw provider body')))
        result = provider.test(dict(protocol='openai_responses',base_url='https://same.test',model='chat'),'test-secret')
        self.assertEqual(result['status'],'unsupported')
        self.assertNotIn('test-secret',json.dumps(result))

    def test_style_is_separate_from_verbatim_input_and_keeps_selected_voice(self):
        requests = []
        def handle(request):
            requests.append(request)
            return httpx.Response(200,content=WAV)
        provider = SpeechProvider(httpx.MockTransport(handle))
        profile = dict(protocol='openai_responses',base_url='https://same.test/v1',model='chat',speech_model='gpt-4o-mini-tts')
        for model in ('gpt-4o-mini-tts','gpt-4o-mini-tts-2025-12-15'):
            profile['speech_model'] = model
            text = '典。\nI am Finn!  原文保留。'
            provider.synthesize(profile,'test-secret',text,'marin',instructions='清亮女声。\n短句利落。')
            body = json.loads(requests[-1].content)
            self.assertEqual(body['input'],text)
            self.assertEqual(body['voice'],'marin')
            self.assertEqual(body['instructions'],'清亮女声。\n短句利落。\n\n'+SPEECH_CONTENT_INSTRUCTIONS)
            self.assertNotIn('test-secret',json.dumps(body))

    def test_unsupported_style_fails_before_http_without_default_voice_retry(self):
        def unexpected(_request): raise AssertionError('unsupported styles must not send HTTP requests')
        provider = SpeechProvider(httpx.MockTransport(unexpected))
        for protocol, model in (('openai_responses','tts-1'),('openai_responses','custom-speech'),('gemini_generate_content','gemini-2.5-flash-preview-tts')):
            with self.subTest(model=model), self.assertRaises(ConversationError) as caught:
                provider.synthesize(dict(protocol=protocol,base_url='https://same.test',model=model),'test-secret','原文','marin',instructions='女声')
            self.assertEqual(caught.exception.code,'voice_style_unsupported')


class FakeSpeech:
    def __init__(self): self.calls=[]; self.options=[]; self.hook=None; self.audio=encode_audio(WAV)
    def test(self,profile,key): return dict(status='supported',default_voice='alloy')
    def synthesize(self,profile,key,text,voice=None,**kwargs):
        self.calls.append((profile['profile_id'],key,text,voice))
        self.options.append(dict(kwargs))
        if self.hook: self.hook()
        return dict(self.audio)


class VoiceStyleCardTests(RoleTestCase):
    def test_style_roundtrip_copy_and_role_evolution_preserve_all_extensions(self):
        document = card()
        document['data']['extensions']['wechat_agent_bridge'] = {
            'voices': {'API_voice':'marin'}, 'voice_instructions': {'API_voice':'清亮女声\n情绪克制'}, 'future': {'keep':True}}
        saved = self.create(document)
        exported = self.post('role-cards/get',card_code=saved['card_code']).json()['card']
        imported = self.create(json.loads(json.dumps(exported)))
        self.assertEqual(imported['card'],document)
        changed, fields = merge_role_patch(exported,json.dumps({'personality':'新的长期性格'}),True)
        self.assertEqual(fields,['personality'])
        self.assertEqual(changed['data']['extensions'],document['data']['extensions'])
        with self.assertRaises(ConversationError):
            merge_role_patch(exported,json.dumps({'extensions':{}}),True)
        self.assertEqual(instructions_for_card(changed,{'profile_id':'API_voice'}),'清亮女声\n情绪克制')
        self.assertEqual(instructions_for_card(changed,{'profile_id':'API_other'}),'')
        self.assertEqual(instructions_for_card(card(),{'profile_id':'API_voice'}),'')

    def test_style_validation_and_preview_limits_do_not_change_role(self):
        for value in ([], {'bad id':'自然'}, {'API_voice':None}, {'API_voice':'a'*2001}, {'API_voice':'bad\x00text'}, {f'API_{n}':'风格' for n in range(101)}):
            document = card()
            document['data']['extensions']['wechat_agent_bridge'] = {'voice_instructions':value}
            result = self.post('role-cards/create',card=document)
            self.assertEqual((result.status_code,result.json()['code']),(422,'voice_instructions_invalid'))
        for field, value in (('instructions','a'*2001),('instructions','bad\x01'),('text','a'*501),('text','bad\x00')):
            response = self.post('voice/preview',profile_id='API_voice',expected_revision=1,**{field:value})
            self.assertEqual(response.status_code,422)
        self.assertEqual(self.store.role_cards()['items'],[])


class VoiceReplyTests(RoleTestCase):
    http_speech = True
    configured = media.ReplyMediaStoreTests.configured
    delta = media.ReplyMediaStoreTests.delta
    start = media.ReplyMediaStoreTests.start
    wait_run = media.ReplyMediaStoreTests.wait_run
    prepare = media.ReplyMediaStoreTests.prepare
    reply = media.ReplyMediaStoreTests.reply

    def setUp(self):
        super().setUp()
        self.speech = FakeSpeech()
        self.app.state.ai.speech.provider = self.speech

    def test_mixed_queue_snapshot_preview_and_uncertain_send_stops_tail(self):
        self.prepare()
        run = self.reply('前文\n[[SPLIT]]\n[[VOICE]]\n你好呀\n[[SPLIT]]\n后文')
        self.assertEqual(run['status'],'completed',run)
        self.assertEqual([p['kind'] for p in run['reply_parts']],['text','voice','text'])
        self.assertEqual(run['reply_format_version'],3)
        self.assertEqual(self.speech.calls,[(self.profile['profile_id'],'synthetic-test-only','你好呀','alloy')])
        preview = self.post('ai-runs/media/query',account_id=self.ids[0],conversation_id=self.cids[0],run_id=run['run_id'],part_index=1)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(base64.b64decode(preview.json()['data_base64']),self.speech.audio['wav'])
        wrong = self.post('ai-runs/media/query',account_id=self.ids[1],conversation_id=self.cids[1],run_id=run['run_id'],part_index=1)
        self.assertEqual(wrong.status_code,404)
        first = self.store.claim_delivery(run['run_id'],0)
        self.store.finish_delivery(first,dict(status='sent'))
        job = self.store.claim_delivery(run['run_id'],1)
        self.assertEqual(self.store.delivery_media(job)['data'],self.speech.audio['silk'])
        self.store.finish_delivery(job,dict(status='unknown',code='native_result_uncertain'))
        self.assertEqual(self.store.delivery_candidates(),[])
        self.assertEqual(self.store.ai_run(self.ids[0],self.cids[0],run['run_id'])['delivery']['parts'][2]['status'],'queued')

    def test_voice_failure_falls_back_to_whole_original_segment_once(self):
        self.prepare()
        original = '一句较长的中文。'*40
        def fail():
            if len(self.speech.calls)==2: raise ConversationError('voice_network_error','连接失败',503)
        self.speech.hook=fail
        with patch.object(self.provider,'generate',return_value=dict(memory='新记忆',reply='[[VOICE]]\n'+original)) as generate:
            run = self.wait_run(self.start())
        self.assertEqual(run['status'],'completed',run)
        self.assertEqual(''.join(p['text'] for p in run['reply_parts']),original)
        self.assertTrue(all(p['kind']=='text' and p['fallback_reason']=='voice_network_error' for p in run['reply_parts']))
        self.assertEqual(generate.call_count,1)
        self.assertEqual(self.store.call(lambda:self.store.db.execute('SELECT count(*) FROM reply_audio').fetchone()[0]),0)

    def test_voice_receipt_requires_type_34_and_matching_archive(self):
        self.prepare()
        run=self.reply('[[VOICE]]\n归档确认')
        job=self.store.claim_delivery(run['run_id'],0)
        item=self.delta(3,type='voice',is_self=True,content={})
        created=int(datetime.fromisoformat(item['sent_at']).timestamp())
        evidence=dict(token='f'*32,local_id=item['_ref']['local_id'],create_time=created,
                      timestamp_ms=created*1000,source_uuid='12345678-1234-1234-1234-123456789abc',
                      message_type=34,target=job['target'])
        def assign():
            with self.store.db:
                self.store.db.execute('UPDATE messages SET server_id=? WHERE local_id=? AND account_id=?',
                                      ('999',item['_ref']['local_id'],self.ids[0]))
        self.store.call(assign)
        self.assertIsNone(self.store.corroborate_delivery(job,dict(evidence,message_type=3)))
        self.assertIsNone(self.store.corroborate_delivery(job,dict(evidence,target='other')))
        self.assertIsNotNone(self.store.corroborate_delivery(job,evidence))
        self.store.finish_delivery(job,dict(status='sent',evidence=evidence))
        self.assertEqual(self.store.ai_run(self.ids[0],self.cids[0],run['run_id'])['delivery']['parts'][0]['confirmation'],'native_archive')

    def test_cancel_discards_prepared_audio_without_delivery(self):
        self.prepare()
        def cancel_second():
            if len(self.speech.calls)==2:
                self.update(self.preferences()['revision'],ai_enabled=False)
        self.speech.hook=cancel_second
        run=self.reply('[[VOICE]]\n第一段\n[[SPLIT]]\n[[VOICE]]\n第二段')
        self.assertEqual(run['status'],'cancelled',run)
        self.assertEqual(run['delivery']['total_parts'],0)
        for table in ('voice_preparations','reply_audio'):
            self.assertEqual(self.store.call(lambda:self.store.db.execute('SELECT count(*) FROM '+table).fetchone()[0]),0)

    def test_unverified_voice_is_text_without_synthesis(self):
        self.prepare()
        self.store.save_speech_verification(self.profile['profile_id'],1,dict(status='unsupported'))
        run=self.reply('[[VOICE]]\n原文保留')
        self.assertEqual(run['status'],'completed',run)
        self.assertEqual(run['reply_parts'][0]['kind'],'text')
        self.assertEqual(self.speech.calls,[])

    def test_cancelled_synthesis_finishes_logs_and_rejects_stale_worker_status(self):
        self.prepare()
        entered, release = threading.Event(), threading.Event()
        def block():
            entered.set()
            self.assertTrue(release.wait(5))
        self.speech.hook = block
        ai = self.app.state.ai
        run = self.store.start_ai_run(self.ids[0],self.cids[0],'voice-log-cancel','manual')
        rid = run['run_id']
        def logs():
            return self.store.call(lambda: [(row[0],json.loads(row[1])) for row in
                self.store.db.execute('SELECT active,payload FROM diagnostic_logs WHERE task_id=?',(rid,))])
        try:
            with patch.object(self.provider,'generate',return_value=dict(memory='不能保存',reply='[[VOICE]]\n正在合成')):
                ai.perform(self.ids[0],self.cids[0],rid)
            self.assertTrue(entered.wait(2))
            stale = self.store.ai_run(self.ids[0],self.cids[0],rid)
            self.assertEqual(stale['status'],'running')
            self.assertEqual([r[0] for r in logs()],[1])
            self.update(self.preferences()['revision'],ai_enabled=False)
        finally:
            release.set()
        for _ in range(200):
            if 'run:'+rid not in ai.speech.pending: break
            time.sleep(.01)
        self.assertNotIn('run:'+rid,ai.speech.pending)
        self.assertEqual([(r[0],r[1]['application_status']) for r in logs()],[(0,'cancelled')])
        self.store.log_application(rid,stale)
        self.assertEqual([(r[0],r[1]['application_status']) for r in logs()],[(0,'cancelled')])
        self.assertEqual(self.preferences()['memory'],'')
        self.assertEqual(self.store.ai_run(self.ids[0],self.cids[0],rid)['delivery']['total_parts'],0)

    def test_cancel_and_revision_change_during_synthesis_never_commit(self):
        self.prepare()
        self.speech.hook=lambda:self.update(self.preferences()['revision'],memory='手工保留')
        run=self.reply('[[VOICE]]\n不能覆盖手工修改')
        self.assertEqual(run['status'],'conflicted',run)
        self.assertEqual(self.preferences()['memory'],'手工保留')
        self.assertEqual(run['delivery']['total_parts'],0)

    def test_disable_during_synthesis_never_sends(self):
        self.prepare()
        self.speech.hook=lambda:self.update(self.preferences()['revision'],ai_enabled=False)
        run=self.reply('[[VOICE]]\n不应发送')
        self.assertEqual(run['status'],'cancelled',run)
        self.assertEqual(run['delivery']['total_parts'],0)

    def test_role_voice_binding_is_used_and_preview_does_not_enqueue(self):
        self.prepare()
        role=self.store.role_card(self.preferences()['effective']['role_card_code'])
        style='清亮自然的女声。\n短句利落，认真时温柔克制。'
        role['card']['data']['extensions']['wechat_agent_bridge']={'voices':{self.profile['profile_id']:'marin'},'voice_instructions':{self.profile['profile_id']:style}}
        self.store.save_role_card(role['card'],role['card_code'],role['revision'])
        run=self.reply('[[VOICE]]\n按角色朗读')
        self.assertEqual(run['status'],'completed',run)
        self.assertEqual(self.speech.calls[-1][-1],'marin')
        self.assertEqual(self.speech.options[-1]['instructions'],style)
        count=self.store.call(lambda:self.store.db.execute('SELECT count(*) FROM deliveries').fetchone()[0])
        preview=self.post('voice/preview',profile_id=self.profile['profile_id'],expected_revision=1,voice='marin',instructions=style,text='I am Finn!')
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(self.speech.calls[-1][-2:],('I am Finn!','marin'))
        self.assertEqual(self.speech.options[-1]['instructions'],style)
        self.assertEqual(self.store.call(lambda:self.store.db.execute('SELECT count(*) FROM deliveries').fetchone()[0]),count)
        legacy=self.post('voice/preview',profile_id=self.profile['profile_id'],expected_revision=1,voice='shimmer')
        self.assertEqual(legacy.status_code,200,legacy.text)
        self.assertEqual(self.speech.calls[-1][-2:],('你好，这是一条人工智能合成的音色试听。','shimmer'))
        self.assertEqual(self.speech.options[-1]['instructions'],'')

    def test_role_style_change_during_synthesis_conflicts_without_sending(self):
        self.prepare()
        role=self.store.role_card(self.preferences()['effective']['role_card_code'])
        def revise():
            role['card']['data']['extensions']['wechat_agent_bridge']={'voices':{self.profile['profile_id']:'marin'},'voice_instructions':{self.profile['profile_id']:'新风格'}}
            self.store.save_role_card(role['card'],role['card_code'],role['revision'])
        self.speech.hook=revise
        run=self.reply('[[VOICE]]\n不能按过期角色继续发送')
        self.assertEqual(run['status'],'conflicted',run)
        self.assertEqual(run['delivery']['total_parts'],0)

    def test_restart_resumes_prepared_result_without_chat_request(self):
        self.prepare()
        role=self.store.role_card(self.preferences()['effective']['role_card_code'])
        role['card']['data']['extensions']['wechat_agent_bridge']={'voices':{self.profile['profile_id']:'marin'},'voice_instructions':{self.profile['profile_id']:'冷淡懒散，短句克制'}}
        self.store.save_role_card(role['card'],role['card_code'],role['revision'])
        with patch.object(self.app.state.ai.speech,'start_run'), patch.object(self.provider,'generate',return_value=dict(memory='保存的记忆',reply='[[VOICE]]\n保存的原文')):
            run=self.start()
            for _ in range(200):
                if self.store.voice_preparation(run['run_id']): break
                time.sleep(.01)
        self.assertIsNotNone(self.store.voice_preparation(run['run_id']))
        self.store.close()
        reopened=Store(self.path)
        worker=AiExecution(reopened,self.app.state.bridge,self.provider,False,self.speech)
        try:
            with patch.object(self.provider,'generate',side_effect=AssertionError('must not repeat chat')) as generate:
                worker.perform(self.ids[0],self.cids[0],run['run_id'])
                worker.close()
            result=reopened.ai_run(self.ids[0],self.cids[0],run['run_id'])
            self.assertEqual(result['status'],'completed',result)
            self.assertEqual(result['reply_parts'][0]['text'],'保存的原文')
            self.assertEqual(self.speech.calls[-1][-1],'marin')
            self.assertEqual(self.speech.options[-1]['instructions'],'冷淡懒散，短句克制')
            generate.assert_not_called()
            self.assertEqual(reopened.call(lambda:reopened.db.execute('PRAGMA foreign_key_check').fetchall()),[])
        finally: worker.close();reopened.close()

    def test_fallback_chat_profile_supplies_its_own_key_model_and_role_voice(self):
        self.prepare()
        backup=self.create_api(name='备用',api_key='backup-only-key',speech_model='backup-speech')
        self.route(tts=[backup['profile_id']])
        role=self.store.role_card(self.preferences()['effective']['role_card_code'])
        role['card']['data']['extensions']['wechat_agent_bridge']={'voices':{self.profile['profile_id']:'alloy',backup['profile_id']:'nova'},'voice_instructions':{self.profile['profile_id']:'主配置风格',backup['profile_id']:'备用配置风格'}}
        self.store.save_role_card(role['card'],role['card_code'],role['revision'])
        seen=[]
        def generate(profile,key,envelope,mode):
            seen.append(profile['profile_id'])
            if profile['profile_id']==self.profile['profile_id']:
                error=ConversationError('ai_provider_error','当前 Agent 不可用',503);error.retryable=False
                raise error
            self.assertTrue(envelope['reply_media']['capabilities']['voice'])
            return dict(memory='切换后的记忆',reply='[[VOICE]]\n备用角色语音')
        with patch.object(self.provider,'generate',side_effect=generate):
            run=self.store.start_ai_run(self.ids[0],self.cids[0],'voice-fallback','manual')
            self.app.state.ai.perform(self.ids[0],self.cids[0],run['run_id'])
            self.app.state.ai.perform(self.ids[0],self.cids[0],run['run_id'])
            run=self.wait_run(run)
        self.assertEqual(run['status'],'completed',run)
        self.assertEqual(seen,[self.profile['profile_id'],backup['profile_id']])
        self.assertEqual(self.speech.calls,[(backup['profile_id'],'backup-only-key','备用角色语音','nova')])
        self.assertEqual([o['instructions'] for o in self.speech.options],['备用配置风格'])

    def test_invalid_mixed_reply_retries_backup_without_reusing_old_voice(self):
        self.prepare()
        backup = self.create_api(name='备用',api_key='backup-only-key',speech_model='backup-speech')
        seen = []
        def generate(profile,key,envelope,mode):
            seen.append(profile['profile_id'])
            reply = ('[[VOICE]]\n旧语音\n[[SPLIT]]\n[[IMAGE:data:image/png;base64,'+media.encoded()+']]'
                     if profile['profile_id']==self.profile['profile_id'] else '[[VOICE]]\n备用回复')
            return dict(memory='备用记忆',reply=reply)
        prepare = self.store.prepare_reply_candidates
        def no_images(aid,cid,rid,caps):
            return prepare(aid,cid,rid,{**caps,'image':False})
        ai = self.app.state.ai
        run = self.store.start_ai_run(self.ids[0],self.cids[0],'voice-invalid-fallback','manual')
        rid = run['run_id']
        with patch.object(self.provider,'generate',side_effect=generate), patch.object(self.store,'prepare_reply_candidates',side_effect=no_images):
            ai.perform(self.ids[0],self.cids[0],rid)
            for _ in range(200):
                if 'run:'+rid not in ai.speech.pending: break
                time.sleep(.01)
            self.assertNotIn('run:'+rid,ai.speech.pending)
            failed = self.store.ai_run(self.ids[0],self.cids[0],rid)
            self.assertEqual(failed['status'],'queued',failed)
            self.assertEqual(failed['profile_id'],backup['profile_id'])
            self.assertIsNone(self.store.voice_preparation(rid))
            self.assertNotIn('voice_phase',failed)
            self.assertEqual(self.store.call(lambda:self.store.db.execute('SELECT count(*) FROM reply_audio').fetchone()[0]),0)
            self.assertEqual(self.preferences()['memory'],'')
            self.assertEqual(failed['delivery']['total_parts'],0)
            ai.perform(self.ids[0],self.cids[0],rid)
            run = self.wait_run(run)
        self.assertEqual(run['status'],'completed',run)
        self.assertEqual(seen,[self.profile['profile_id'],backup['profile_id']])
        self.assertEqual([p['text'] for p in run['reply_parts']],['备用回复'])
        self.assertEqual([c[2] for c in self.speech.calls],['旧语音','备用回复'])
        self.assertEqual(self.preferences()['memory'],'备用记忆')
