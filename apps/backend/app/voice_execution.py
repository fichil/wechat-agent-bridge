"""Bounded speech work; HTTP and SILK encoding never run on the SQL thread."""
import base64
from concurrent.futures import ThreadPoolExecutor
import threading
import time

from . import secret_protection
from .conversations import ConversationError
from .reply_media import parse_reply
from .voice_audio import split_voice_text
from .voice_provider import SpeechProvider, voice_for_card, instructions_for_card
from .voice_service import service_for_card, service_profile


class SpeechExecution:
    def __init__(self, owner, provider=None):
        self.owner, self.store = owner, owner.store
        self.provider = provider
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='speech')
        self.lock = threading.RLock()
        self.pending = set()
        self.closed = False

    def submit(self, key, work):
        with self.lock:
            if self.closed or self.owner.update_draining or key in self.pending or len(self.pending) >= 2:
                return None
            self.pending.add(key)
        def perform():
            try: return work()
            finally:
                with self.lock: self.pending.discard(key)
                self.owner.wake.set()
        return self.executor.submit(perform)

    def test(self, fields, key):
        return self.provider.test(fields, key) if self.provider else dict(status='unverified')

    def sources(self):
        sources = []
        settings = self.store.agent_settings()
        for pid in settings['routes']['tts']:
            choice = settings['agents'][pid]
            if not choice['enabled'] or 'tts' not in choice['capabilities']:
                continue
            current = self.store.voice_service() if pid == 'bailian' else self.store.api_profile(pid)
            check = current['verification'] if pid == 'bailian' else current['verification'].get('speech', {})
            if current['key_readable'] and check.get('status') == 'supported':
                sources.append([pid, current['revision']])
        return sources

    def decorate(self, profile, envelope, aid):
        native = (self.owner.bridge.compatibility.sender.capability(aid).get('send_voice', False)
                  if self.owner.bridge.compatibility.enabled else self.provider is not None)
        sources = self.sources() if native and self.provider and envelope.get('reply_allowed') else []
        catalog = envelope.setdefault('reply_media', {})
        catalog.setdefault('capabilities', {})['voice'] = bool(sources)
        catalog['voice'] = dict(max_duration_ms=60000, ai_generated=True, sources=sources) if sources else None
        if sources and sources[0][0] == 'bailian':
            catalog['voice'].update(service_id='bailian', service_revision=sources[0][1])

    def tick(self):
        for row in self.store.voice_preparation_rows():
            self.start_run(row['account_id'], row['conversation_id'], row['run_id'])

    def synthesize(self, source, card, texts, deadline):
        pid, revision = source
        if source not in self.sources():
            raise ConversationError('voice_service_changed', '服务已变更。', 409)
        if pid == 'bailian':
            profile, secret = self.store.voice_service_credentials(revision)
            binding = service_for_card(card) or dict(voice='longhuhu_v3', instructions='')
            voice, instructions = binding['voice'], binding['instructions']
        else:
            profile, secret = self.store.speech_credentials(pid, revision)
            voice, instructions = voice_for_card(card, profile), instructions_for_card(card, profile)
        chunks = []
        for text in texts:
            audio = self.provider.synthesize(profile, secret_protection.reveal(secret), text, voice,
                                             instructions=instructions, deadline=deadline)
            if source not in self.sources():
                raise ConversationError('voice_service_changed', '服务已变更。', 409)
            chunks.append(dict(text=text, audio=audio))
        return chunks

    def prepare(self, aid, cid, rid, result, duration):
        parts = parse_reply(result['reply'])
        if not any(p['kind'] == 'voice' for p in parts): return False
        if self.store.begin_voice_preparation(aid,cid,rid,result,parts,duration):
            self.start_run(aid,cid,rid)
        return True

    def start_run(self, aid, cid, rid):
        return self.submit('run:'+rid, lambda: self.perform(aid,cid,rid))

    def perform(self, aid, cid, rid):
        try:
            self.owner.bridge.compatibility.guard(aid)
            if not self.store.resume_voice_preparation(aid,cid,rid): return
            run, snapshot = self.store.voice_request_snapshot(aid,cid,rid)
            value = self.store.voice_preparation(rid)
            envelope = snapshot['envelope']
            allowed = envelope.get('reply_media', {}).get('capabilities', {}).get('voice') and self.provider is not None
            sources = (envelope.get('reply_media', {}).get('voice') or {}).get('sources', []) if allowed else []
            deadline = time.monotonic()+90
            for index, part in enumerate(value['parts']):
                if part['kind'] != 'voice' or str(index) in value['prepared']: continue
                if not self.store.voice_preparation_valid(aid,cid,rid): return
                chunks, fallback = [], 'voice_unavailable'
                for source in sources:
                    if not self.store.voice_preparation_valid(aid,cid,rid): return
                    try:
                        texts = split_voice_text(part['text'])
                        if len(texts) > 16:
                            raise ConversationError('voice_reply_limit', '语音段数超过上限。', 422)
                        chunks = self.synthesize(source, envelope['character_card'], texts, deadline)
                        fallback = None
                        break
                    except ConversationError as exc:
                        fallback = exc.code
                    except Exception:
                        fallback = 'voice_generation_failed'
                if not self.store.record_voice_part(aid,cid,rid,index,chunks,fallback): return
            self.store.finish_ai_run(aid,cid,rid,result=value['result'],model_duration_ms=value['model_duration_ms'])
        except ConversationError as exc:
            if exc.code == 'compatibility_paused': return
            exc.retryable = False
            self.store.finish_ai_run(aid,cid,rid,error=exc)
        except Exception:
            error = ConversationError('voice_preparation_failed', '语音准备中断，任务已保留，请检查后重试。', 503)
            error.retryable = False
            self.store.finish_ai_run(aid,cid,rid,error=error)
        finally:
            try: self.store.log_application(rid, self.store.ai_run(aid,cid,rid))
            except ConversationError: pass  # Account/run may be deleted while synthesis is in flight.

    def preview(self, pid, revision, voice, instructions='', text=''):
        if self.provider is None:
            raise ConversationError('voice_unavailable', '语音服务尚未启用。', 409)
        profile, secret = self.store.speech_credentials(pid, revision)
        def work():
            sample = text.strip() or '你好，这是一条人工智能合成的音色试听。'
            audio = self.provider.synthesize(profile, secret_protection.reveal(secret), sample, voice, instructions=instructions)
            self.store.speech_credentials(pid, revision)  # Discard stale previews.
            return dict(mime_type='audio/wav', data_base64=base64.b64encode(audio['wav']).decode('ascii'), duration_ms=audio['duration_ms'])
        future = self.submit('preview:'+pid, work)
        if future is None: raise ConversationError('voice_busy', '语音服务正在处理其他任务，请稍后试听。', 409)
        return future.result()

    def configure_service(self, revision, workspace_id, key=None, *, policy=None):
        if self.provider is None:
            raise ConversationError('voice_unavailable', '语音服务尚未启用。', 409)
        if self.store.voice_service()['revision'] != revision:
            from .role_storage import conflict
            conflict()
        if not key or not key.strip():
            _, protected = self.store.voice_service_credentials(revision)
            key = secret_protection.reveal(protected)
        else:
            key = key.strip()
            protected = secret_protection.protect(key)
        def work():
            result = self.test(service_profile(workspace_id), key)
            if result.get('status') != 'supported':
                raise ConversationError('voice_service_test_failed', '百炼语音测试未通过，配置未保存。请检查工作空间和密钥。', 422)
            if policy is not None:
                return self.store.agent_settings(policy, (revision, workspace_id, protected, result))
            return self.store.save_voice_service(revision, workspace_id, protected, result)
        future = self.submit('service:bailian', work)
        if future is None: raise ConversationError('voice_busy', '语音服务正在处理其他任务，请稍后重试。', 409)
        return future.result()

    def preview_service(self, revision, voice, instructions='', text=''):
        if self.provider is None:
            raise ConversationError('voice_unavailable', '语音服务尚未启用。', 409)
        profile, secret = self.store.voice_service_credentials(revision)
        def work():
            audio = self.provider.synthesize(profile, secret_protection.reveal(secret),
                text.strip() or '你好，这是一条人工智能合成的音色试听。', voice, instructions=instructions)
            self.store.voice_service_credentials(revision)
            return dict(mime_type='audio/wav', data_base64=base64.b64encode(audio['wav']).decode('ascii'), duration_ms=audio['duration_ms'])
        future = self.submit('service:bailian', work)
        if future is None: raise ConversationError('voice_busy', '语音服务正在处理其他任务，请稍后试听。', 409)
        return future.result()

    def close(self):
        with self.lock: self.closed = True
        self.executor.shutdown(wait=True)
