"""One-shot exact-build acceptance: read-only by default, four filehelper sends on request.

Run with the candidate package's interpreter in its interactive Windows session.
Reports and generated media belong outside the immutable package. No production
settings, archives, queues, acceptance records or compatibility holds are edited.
"""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4


def receipt_matches(message, kind, text, evidence, started):
    ref = message.get('_ref', {})
    server = ref.get('server_id', '')
    if (message.get('is_self') is not True or message.get('type') != kind or
            not str(server).isdigit() or int(server) <= 0):
        return False
    try:
        created = int(datetime.fromisoformat(message['sent_at']).timestamp())
    except (KeyError, TypeError, ValueError):
        return False
    if created < int(started):
        return False
    if kind == 'text':
        return message.get('content', {}).get('text') == text
    return (evidence.get('target') == 'filehelper' and
            evidence.get('message_type') == {'image': 3, 'sticker': 47, 'voice': 34}[kind] and
            ref.get('local_id') == evidence.get('local_id') and
            created == evidence.get('create_time') and
            evidence.get('timestamp_ms', 0)//1000 == created)


def save(path, report):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def fixtures(directory, marker):
    from PIL import Image, ImageDraw
    from backend.app.reply_media import validate_media
    from backend.app.voice_audio import encode_audio
    picture = Image.new('RGB', (320, 180), '#18785d')
    ImageDraw.Draw(picture).text((12, 70), marker, fill='white')
    stream = io.BytesIO(); picture.save(stream, format='PNG')
    png = validate_media(stream.getvalue())
    frames = [Image.new('RGB', (160, 100), color) for color in ('#18785d', '#ffd65c', '#3479aa')]
    stream = io.BytesIO()
    frames[0].save(stream, format='GIF', save_all=True, append_images=frames[1:], duration=300, loop=0)
    gif = validate_media(stream.getvalue(), 'sticker')
    wav = directory/'voice.wav'
    if wav.exists(): raise RuntimeError('Voice fixture already exists')
    command = ("Add-Type -AssemblyName System.Speech; "
               "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
               # Installed voices may default to 22050 Hz, outside the encoder contract.
               "$f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo "
               "-ArgumentList 24000,([System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen),"
               "([System.Speech.AudioFormat.AudioChannel]::Mono); "
               "try {$s.SetOutputToWaveFile($env:BRIDGE_TEST_VOICE_WAV,$f); "
               "$s.Speak('WeChat compatibility test.')} finally {$s.Dispose()}")
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                   env=dict(os.environ, BRIDGE_TEST_VOICE_WAV=str(wav)), check=True,
                   capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
    audio = encode_audio(wav.read_bytes())
    if audio['duration_ms'] > 10000: raise RuntimeError('Voice fixture exceeds ten seconds')
    voice = dict(data=audio['silk'], mime_type='audio/x-silk', sha256=audio['silk_sha256'], duration_ms=audio['duration_ms'])
    (directory/'image.png').write_bytes(png['data'])
    (directory/'animation.gif').write_bytes(gif['data'])
    return [('text', marker+' 微信精确构建验证', None), ('image', '', png), ('sticker', '', gif), ('voice', '', voice)]


def media_check(reader, message, kind, media):
    from backend.app.reply_media import validate_media
    if kind == 'voice':
        return dict(method='archive_duration', matches=message['content'].get('duration_ms') == media['duration_ms'],
                    playback='pending_human_confirmation')
    result = reader.image(dict(source_id='filehelper', reference=message['_ref']), time.monotonic()+90)
    if result.get('status') == 'available':
        actual = validate_media(base64.b64decode(result['data_base64'], validate=True), kind)
        return dict(method='original', matches=actual['sha256'] == media['sha256'], sha256=actual['sha256'],
                    frame_count=actual['frame_count'])
    if kind == 'sticker':
        from wechat_messages.stickers import sticker_reference
        ref = message['_ref']
        with reader.cache.database(ref['shard']) as db:
            row = db.execute('SELECT message_content,compress_content FROM '+reader.table('filehelper')+
                             ' WHERE local_id=? AND server_id=?', (ref['local_id'], int(ref['server_id']))).fetchone()
        digest = sticker_reference(dict(row)).get('md5') if row else None
        return dict(method='archive_md5_and_snapshot', matches=digest == hashlib.md5(media['data']).hexdigest(),
                    archive_md5=digest, sha256=media['sha256'], frame_count=media['frame_count'])
    return dict(method='original', matches=False, reason=result.get('reason'))


def run(args, report):
    from wechat_account_probe import discover_accounts
    from wechat_account_probe.models import Instance
    from wechat_account_probe.observation import Observation
    from wechat_conversations.reader import SessionReader
    from wechat_messages.reader import MessageReader
    from wechat_sender.worker import modules
    from wechat_sender.media_files import stage, release
    from wechat_compatibility import profile_for_hash
    from backend.app.delivery import NativeTransport
    from scripts.verify_media_send_live import DesktopObservation
    import ctypes as c
    from ctypes import wintypes as w
    profile = profile_for_hash(args.expected_core)
    if not profile or not all(profile['capabilities'].values()): raise RuntimeError('Exact full-capability profile required')
    discovered = discover_accounts()
    accounts = [a for a in discovered['accounts'] if a.get('wxid') and len(a.get('instances', [])) == 1]
    if len(accounts) != 1 or len(discovered['client_instances']) != 1 or discovered['exit_code'] != 0:
        raise RuntimeError('A single fully identified current account is required')
    account = accounts[0]; instance = account['instances'][0]
    if instance['core_sha256'] != args.expected_core: raise RuntimeError('Loaded fingerprint changed')
    kernel = c.WinDLL('kernel32'); ours = w.DWORD(); theirs = w.DWORD()
    kernel.ProcessIdToSessionId(kernel.GetCurrentProcessId(), c.byref(ours))
    kernel.ProcessIdToSessionId(instance['pid'], c.byref(theirs))
    if ours.value != theirs.value: raise RuntimeError('Interactive WeChat session required')
    binding = dict(pid=instance['pid'], created=instance['created'], account=account['wxid'])
    transport = NativeTransport(); identity = transport.inspect(binding)
    if not identity.get('ready') or identity.get('core_sha256') != args.expected_core:
        raise RuntimeError('Native identity failed: '+str(identity.get('code')))
    report.update(identity=identity, account_hash=hashlib.sha256(account['wxid'].encode()).hexdigest(),
                  instance=instance, account_binding=True)
    session = SessionReader(Instance(**instance), account['wxid']); reader = MessageReader(session)
    try:
        conversations = session.read(time.monotonic()+180)
        if not any(i['source_id'] == 'filehelper' for i in conversations['items']):
            raise RuntimeError('Filehelper is absent from the bound account')
        baseline = reader.read(dict(source_id='filehelper', page_size=10), time.monotonic()+180)
        if baseline.get('retry_required'): raise RuntimeError('Message shards are incomplete')
        report['read_probe'] = dict(conversation_count=len(conversations['items']),
                                   conversation_issues=conversations['issues'], message_issues=baseline['issues'],
                                   shard_count=len(baseline['watermarks']))
        observer = DesktopObservation(instance['pid'])
        drafts = observer.database_drafts(instance, account['wxid'])
        report['drafts_before'] = drafts
        report['read_probe_passed'] = True
        save(args.report, report)
        if not args.send_filehelper: return
        parts = fixtures(args.report.parent, report['marker'])
        voice_stage = stage(uuid4().hex, parts[-1][2])
        report['voice_constructor_probe'] = dict(status='running')
        save(args.report, report)
        probe = transport.invoke(dict(binding, operation='send', target='filehelper', text='',
                                      kind='voice', voice_probe=True, **voice_stage))
        probe['module_unloaded'] = 'bridge_text.dll' not in modules(instance['pid'])
        report['voice_constructor_probe'] = probe
        save(args.report, report)
        if probe.get('resources_released'): release(voice_stage)
        if not all(probe.get(k) for k in ('voice_probe_valid', 'resources_released', 'module_unloaded')):
            raise RuntimeError('Voice constructor probe failed; no message was sent')
        for kind, text, media in parts:
            item = dict(kind=kind, status='sending', started=time.time())
            report['parts'].append(item)
            save(args.report, report)  # Durable before submission; never resume this report.
            job = dict(target='filehelper', text=text, kind=kind)
            if media: job['staged_media'] = stage(uuid4().hex, media)
            before = observer.snapshot()
            with Observation([instance['pid']]) as events:
                result = transport.send(binding, job)
            after = observer.snapshot()
            item.update(result=result, stable=before==after and bool(before['windows']), observation=events.result,
                        module_unloaded='bridge_text.dll' not in modules(instance['pid']))
            save(args.report, report)
            if result.get('status') not in ('sent', 'accepted'):
                item['status'] = 'failed' if result.get('status') == 'failed' else 'unknown'
                save(args.report, report)
                raise RuntimeError('Native send did not complete; subsequent sends stopped')
            matched = None; deadline = time.monotonic()+90
            while time.monotonic() < deadline:
                delta = reader.read(dict(source_id='filehelper', page_size=100, direction='newer',
                                         watermarks=baseline['watermarks']), time.monotonic()+90)
                matches = [m for m in delta['items'] if receipt_matches(m, kind, text, result.get('evidence', {}), item['started'])]
                if len(matches)>1: break
                if len(matches)==1 and not delta.get('retry_required'):
                    matched=matches[0]; break
                time.sleep(.5)
            if matched is None:
                item['status']='unknown'; save(args.report, report)
                raise RuntimeError('No unique archived receipt; subsequent sends stopped')
            item.update(status='sent', archive_ref=matched['_ref'], sort_key=matched['sort_key'])
            save(args.report, report)
            if media:
                item['media_readback']=media_check(reader, matched, kind, media)
                if result.get('resources_released'): release(job['staged_media'])
            save(args.report, report)
            print(json.dumps(dict(kind=kind, status=item['status'], media=item.get('media_readback'))), flush=True)
            if (not item['stable'] or not item['module_unloaded'] or not events.result.get('available') or
                    events.result.get('wechat_foreground_events') or events.result.get('wechat_focus_events') or
                    (media and not item['media_readback']['matches'])):
                raise RuntimeError('Readback or noninterference check failed; subsequent sends stopped')
        report['drafts_after']=observer.database_drafts(instance, account['wxid'])
        report['drafts_unchanged']=drafts==report['drafts_after']
        keys=[p['sort_key'] for p in report['parts']]
        report['transport_passed']=len(keys)==4 and keys==sorted(keys) and report['drafts_unchanged']
        report['playback']='pending_human_confirmation'
    finally:
        reader.close(); session.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--expected-core', required=True)
    parser.add_argument('--send-filehelper', action='store_true')
    args=parser.parse_args()
    args.package=args.package.resolve(); args.report=args.report.resolve()
    if os.name!='nt': parser.error('Windows x64 is required')
    args.report.parent.mkdir(parents=True, exist_ok=True)
    report=dict(marker='BRIDGE_TEST_'+uuid4().hex[:12], created=datetime.now(timezone.utc).isoformat(),
                expected_core=args.expected_core, parts=[], read_probe_passed=False, transport_passed=False)
    with args.report.open('x',encoding='utf-8') as stream: json.dump(report,stream)
    os.environ['BRIDGE_DATA_DIR']=str(args.report.parent/'isolated-data')
    sys.path.insert(0,str(args.package))
    try:
        run(args,report)
    except Exception as exc:
        report['error']=type(exc).__name__+': '+str(exc)
    save(args.report,report)
    print(json.dumps({k:report.get(k) for k in ('read_probe_passed','transport_passed','playback','error')}),flush=True)
    return 0 if (report['transport_passed'] if args.send_filehelper else report['read_probe_passed']) and not report.get('error') else 1


if __name__=='__main__': raise SystemExit(main())
