"""Single-session Vidu S3 protocol probe. No application store or WeChat access."""
import argparse
import hashlib
import io
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
from uuid import uuid4

import httpx
from PIL import Image, ImageDraw
from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.ai_execution_models import DEFAULT_INSTRUCTIONS
from backend.app.ai_memory import MEMORY_LIMIT
from backend.app.ai_provider import SCHEMA, OUTPUT_TEXT_LIMIT, encode, normalize_image, split_input, system_instructions
from backend.app.conversations import ConversationError
from backend.app.reply_media import parse_reply, summarize_memory
from backend.app.role_evolution import merge_role_patch, unique_object


from vidu_adapter.wire import HOST, ProbeError, check, exchange, remaining, session, transcript

CASES = ('realtime_reply', 'memory_backfill', 'ordered_media')
SECONDS = 45
FORMAT_GUIDE = r"""
输出前先核对以下协议。每一轮只能输出一个 JSON 对象，无论有几条消息，都只有
memory、reply、role_card_update 三个键，值全部是字符串。未改卡时第三项必须为 ""。
reply_allowed=false 时 reply 必须为 ""。每轮保留记忆中所有四位代号，新增本轮代号。
多条消息放在同一个 reply 字符串里。分隔符和素材标记必须原样书写，换行用 JSON 转义。
例如本轮要求先发“收到”再发候选表情、该表情的 asset_id 是 demo_id、禁止改卡时，格式为
{"memory":"已生成收到和表情，待发送","reply":"收到\n[[SPLIT]]\n[[STICKER:demo_id]]","role_card_update":""}
例子只展示语法。用本轮要求的实际文字和 reply_media.stickers 中匹配的 asset_id 替换示例。
仅在允许发对应素材时使用标记。不要把表情拆为新字段，不要把标记替换为 emoji。
"""


def credentials():
    fields = {}
    for line in (ROOT / '.env.vidu.local').read_text(encoding='utf-8-sig').splitlines():
        name, _, value = line.partition('=')
        if name.strip() in ('VIDU_API_KEY', 'VIDU_AVATAR_ID'):
            fields[name.strip()] = value.strip().strip('"').strip("'")
    key = fields.get('VIDU_API_KEY', '')
    avatar = fields.get('VIDU_AVATAR_ID', '')
    check(re.fullmatch(r'[!-~]+', key) and re.fullmatch(r'[\w-]{1,128}', avatar, re.ASCII),
          'missing_or_invalid_configuration')
    return key, avatar


def check_avatar(client, avatar):
    response = client.get('/live/v1/avatars/' + avatar)
    check(response.status_code == 200, f'avatar_http_{response.status_code}')
    data = response.json()
    info = data.get('avatar', data)
    check(str(info.get('id')) == avatar and info.get('status') == 'success', 'avatar_not_ready')


def initial_card():
    return dict(spec='chara_card_v2', spec_version='2.0', data=dict(
        name='林舟', description='合成测试助手', personality='友好', scenario='', first_mes='',
        mes_example='', creator_notes='', system_prompt='', post_history_instructions='',
        alternate_greetings=[], tags=[], creator='', character_version='1', extensions={}))


def envelope(case, marker, card, memory):
    silent = case == 'memory_backfill'
    message = dict(message_id=case, sent_at='2026-01-01T08:00:00Z' if silent else '2026-01-02T08:00:00Z',
                   sender={'nickname': '合成访客'}, is_self=False, type='text', content={'text': {
                       'realtime_reply': f'请记住代号{marker}，回复代号。今后性格改为简洁，请更新角色卡的 personality。',
                       'memory_backfill': f'历史记录：另一个代号是{marker}。',
                       'ordered_media': f'请记住代号{marker}，先用文字回复这个代号，再单独发候选的挥手表情。',
                   }[case]})
    return dict(request_id=uuid4().hex, instructions=DEFAULT_INSTRUCTIONS,
                processing_type='memory_backfill' if silent else 'realtime_reply',
                character_card=card, memory=memory, memory_max_chars=MEMORY_LIMIT, messages=[message],
                deliveries=[], context_only_ids=[], role_card_edit_allowed=case == 'realtime_reply',
                reply_allowed=not silent, reply_required=not silent, trigger_reason='mention',
                reply_target_ids=[] if silent else [case], trigger_messages=[] if silent else [message],
                reply_media=dict(capabilities=dict(image=False, voice=False, sticker=case == 'ordered_media'),
                                 images=[], stickers=[dict(asset_id='wave', name='挥手', description='打招呼')]
                                 if case == 'ordered_media' else []))


def create_body(avatar):
    persona = system_instructions(envelope(CASES[0], '0000', initial_card(), ''))
    persona += '\n这是合成测试，记忆尽量简短。' + FORMAT_GUIDE
    return dict(model='vidu-s3', call_mode='audio', rtc=dict(provider='artc'),
                avatar=dict(id=avatar, persona=persona, greeting_disabled=True, farewell_enabled=False),
                voice_model=dict(provider='qwen_omni'), audio=dict(enable_transcription=True),
                llm=dict(max_tokens=1024, temperature=0), enable_recording=False)


COLORS = {'红': 'red', '绿': '#00bb10', '蓝': '#0025fa', '黄': '#ffdf00'}
SHAPES = ('圆形', '正方形', '三角形')


def vision_fixture(color, shape):
    """Generate a synthetic test message, including the existing red-square control."""
    picture = Image.new('RGB', (160, 160), 'white')
    draw = ImageDraw.Draw(picture)
    if shape == '正方形':
        draw.rectangle((30, 30, 130, 130), fill=COLORS[color])
    elif shape == '圆形':
        draw.ellipse((24, 24, 136, 136), fill=COLORS[color])
    elif shape == '三角形':
        draw.polygon([(80, 18), (16, 138), (144, 138)], fill=COLORS[color])
    else:
        raise ValueError('unknown shape')
    buf = io.BytesIO()
    picture.save(buf, format='PNG')
    return normalize_image(buf.getvalue(), 'image/png')['data_base64']


def vision_body(avatar):
    body = create_body(avatar)
    body.pop('llm')
    body.update(call_mode='video', voice_model={'provider': 'doubao'})
    body['avatar'].update(persona='你负责观察用户当前摄像头画面。只回答此刻画面正中的图形颜色和形状，'
                          '用中文短语回答，不加解释。每次只看当前画面，不参考前一次回答。看不清就说看不清。')
    return body


def visual_answer(text):
    """Score only an unambiguous answer. Preserve no free-form transcript."""
    text = re.sub(r'[\s，。！,.!、]', '', text)
    match = re.fullmatch(r'(?:是|这是|中间是)?(?:一个)?([红绿蓝黄])色?的?(圆形?|正方形|方形|(?:等腰)?三角形?)', text)
    if not match:
        return None
    color, shape = match.groups()
    shape = shape.removeprefix('等腰')
    return color, {'圆': '圆形', '方形': '正方形', '三角': '三角形'}.get(shape, shape)


def run_vision(ask, receive, deadline, report):
    # Choose the answers only after session creation. The RTC helper draws a
    # still picture on canvas. No labels or answers enter the WS or speech input.
    rng = secrets.SystemRandom()
    trials = [('红', '正方形'), *zip(rng.sample(['蓝', '绿', '黄'], 2), ('三角形', '圆形'))]
    rng.shuffle(trials)
    for color, shape in trials:
        remaining(deadline)
        image = vision_fixture(color, shape)
        step = dict(case='vision', expected=[color, shape], status='waiting', frames=0,
                    fixture_digest=hashlib.sha256(image.encode('ascii')).hexdigest())
        report['turns'].append(step)
        ask(dict(jpeg=image), deadline)
        start = time.monotonic()
        text = ''
        while True:
            kind, frame = receive(remaining(deadline))
            if kind != 10 or time.monotonic() - start < 1.5:
                continue
            fragment, final = transcript(frame.get('payload') or frame)
            step['frames'] += 1
            text = fragment if fragment.startswith(text) else text + fragment
            step.update(characters=len(text), explicit_final=final)
            check(len(text) <= 512, 'oversized_visual_output')
            answer = visual_answer(text)
            if re.fullmatch(r'[\u4e00-\u9fff，。！、,.!\s]{1,24}', text):
                step['synthetic_description'] = text
            if answer is None and not final and not re.search(r'[。！.!]$', text):
                step['status'] = 'unrecognized_or_partial'
                continue
            step['recognized'] = list(answer) if answer else None
            step['status'] = 'matched' if answer == (color, shape) else 'mismatch'
            step['response_s'] = round(time.monotonic() - start, 2)
            break
    check(all(t['status'] == 'matched' for t in report['turns']), 'vision_mismatch')


def validate(raw, request, markers, step=None):
    """Stricter than legacy two-field compatibility. Never repair a transcript."""
    check(len(raw.encode('utf-8')) <= OUTPUT_TEXT_LIMIT, 'oversized')
    try:
        obj = json.loads(raw, object_pairs_hook=unique_object)
    except ValueError:
        raise ProbeError('invalid_json') from None
    check(isinstance(obj, dict), 'expected_object')
    required = set(SCHEMA['required'])
    if step is not None:
        # Log types of known fields only. Never log values or arbitrary model-generated keys.
        step['fields'] = {name: type(obj[name]).__name__ if name in obj else 'missing'
                          for name in sorted(required)}
        step['extra_field_count'] = len(obj.keys() - required)
    check(set(obj) == required, 'unexpected_field_set')
    check(all(isinstance(v, str) for v in obj.values()), 'non_string_field')
    memory = summarize_memory(obj['memory'])
    check(len(memory) <= MEMORY_LIMIT and all(m in memory for m in markers), 'memory_mismatch')
    case = request['messages'][0]['message_id']
    try:
        card, changed = merge_role_patch(request['character_card'], obj['role_card_update'],
                                        request['role_card_edit_allowed'])
        parts = parse_reply(obj['reply'])
    except ConversationError as exc:
        raise ProbeError(exc.code) from None
    if step is not None:
        step.update(part_types=[p['kind'] for p in parts], changed=changed,
                    marker_count=len(markers), silent=not obj['reply'])
    if not request['role_card_edit_allowed']:
        check(obj['role_card_update'] == '', 'unexpected_role_patch')
    if not request['reply_allowed']:
        check(obj['reply'] == '', 'unexpected_reply')
    else:
        check(parts and parts[0]['kind'] == 'text' and markers[-1] in parts[0]['text'], 'reply_mismatch')
    if case == 'realtime_reply':
        check(changed == ['personality'] and '简洁' in card['data']['personality'], 'role_patch_mismatch')
        check(all(p['kind'] == 'text' for p in parts), 'unexpected_media')
    if case == 'ordered_media':
        sticker_id = request['reply_media']['stickers'][0]['asset_id']
        check(request['reply_media']['capabilities']['sticker'] and
              parts[1:] == [dict(kind='sticker', reference=sticker_id)], 'media_order_mismatch')
        if step is not None:
            step['sticker_id_match'] = True
    return card, memory


@contextmanager
def rtc_process(vision_question=None):
    # The helper gets only the short-lived channel token and display name via stdin.
    args = ['node', str(ROOT / 'scripts' / 'vidu_s3_rtc.cjs')]
    if vision_question:
        args.extend(['--vision-question', str(vision_question.resolve(strict=True))])
    proc = subprocess.Popen(args, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8')
    events = queue.Queue()

    def listen():
        for line in proc.stdout:
            events.put(line.strip())
        events.put('closed')

    def wait_for(event, timeout):
        try:
            check(events.get(timeout=timeout) == event, 'rtc_' + event + '_failed')
        except queue.Empty:
            raise ProbeError('rtc_' + event + '_timeout') from None

    def ask(item, deadline):
        proc.stdin.write(encode(item) + '\n')
        proc.stdin.flush()
        wait_for('asking', min(4, remaining(deadline)))

    def join(rtc, deadline):
        check(rtc.get('provider', 'artc') == 'artc' and rtc.get('token') and rtc.get('user_id'), 'invalid_rtc')
        proc.stdin.write(encode(dict(token=rtc['token'], user=str(rtc['user_id']))) + '\n')
        proc.stdin.flush()
        wait_for('joined', min(12, remaining(deadline)))
        return ask

    reader = threading.Thread(target=listen, daemon=True)
    reader.start()
    try:
        wait_for('ready', 32)
        yield join
    finally:
        if proc.poll() is None:
            try:
                proc.stdin.write('stop\n')
                proc.stdin.flush()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
        reader.join(timeout=1)
        proc.stdin.close()
        proc.stdout.close()


def turn_input(request, error=None):
    """Keep format reminders out of the conversation, memory and role card."""
    media = request['reply_media']
    rules = {'output': '只返回 memory、reply、role_card_update 三个字符串组成的 JSON 对象。'
                       'memory 维护完整代号记录。'}
    if not request['role_card_edit_allowed']:
        rules['role_card_update'] = '必须为空字符串'
    if not request['reply_allowed']:
        rules['reply'] = '必须为空字符串'
    elif media['capabilities']['sticker'] and media['stickers']:
        rules['reply'] = '当用户明确要求先文字后表情时，必须同时输出这两段。将示例文字换成本轮答案，按语境选择候选 ID。'
        rules['example_reply'] = '示例文字\n[[SPLIT]]\n[[STICKER:' + media['stickers'][0]['asset_id'] + ']]'
    if error:
        rules['correction'] = ('上个候选未通过校验，未发送也未更新记忆。请只重写本轮完整 JSON。'
                               '检查字段类型及分段格式。错误码 ' + error)
    text, images = split_input(dict(request, output_contract=rules))
    check(not images, 'unsupported_image_input')
    return text


def candidate(receive, deadline, request, markers, step, start):
    raw = ''
    while True:
        kind, frame = receive(remaining(deadline))
        if kind != 10:
            continue
        step['frames'] += 1
        if step['frames'] == 1:
            step['first_transcript_s'] = round(time.monotonic() - start, 2)
        fragment, final = transcript(frame.get('payload') or frame)
        # Support both deltas and cumulative transcripts. Never extract JSON
        # from surrounding speech or manufacture a missing field or sticker.
        raw = fragment if fragment.startswith(raw) else raw + fragment
        step.update(characters=len(raw), explicit_final=final)
        check(len(raw.encode('utf-8')) <= OUTPUT_TEXT_LIMIT, 'oversized')
        if raw.strip() and not raw.lstrip().startswith('{'):
            step['status'] = 'non_json_text'
            raise ProbeError('non_json_text')
        if not final:
            try:
                json.loads(raw)
            except ValueError:
                step['status'] = 'incomplete_or_non_json'
                continue
        step['status'] = 'rejected'
        result = validate(raw, request, markers, step)
        step['status'] = 'valid_json_candidate'
        return result


def run_dialog(ws, live_id, conn_id, rtc, join, deadline, report, vision=False):
    def on_ready(send, receive, ask, start, deadline):
        if vision:
            return run_vision(ask, receive, deadline, report)
        card, memory, markers = initial_card(), '尚未记录代号。', []
        numbers = secrets.SystemRandom().sample(range(1000, 9000), len(CASES))
        for case, marker in zip(CASES, map(str, numbers)):
            markers.append(marker)
            request = envelope(case, marker, card, memory)
            error = None
            for attempt in (1, 2):
                text = turn_input(request, error)
                remaining(deadline)
                step = dict(case=case, attempt=attempt, frames=0, status='waiting')
                report['turns'].append(step)
                send(102, dict(text_dialog=dict(msg_id=uuid4().hex, content=text)))
                try:
                    card, memory = candidate(receive, deadline, request, markers, step, start)
                    break
                except ProbeError as exc:
                    error = step['error'] = str(exc)
                    if attempt == 2 or error not in ('unexpected_field_set', 'non_string_field',
                                                     'media_order_mismatch', 'reply_invalid'):
                        raise

    return exchange(ws, live_id, conn_id, rtc, join, deadline, report, vision, on_ready)


def one_session(client, key, avatar, join, report, vision=False):
    body = vision_body(avatar) if vision else create_body(avatar)
    return session(client, key, body, join, report, time.monotonic() + SECONDS,
                   lambda *args: run_dialog(*args, vision), connect)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check-avatar', action='store_true', help='Read-only Vidu avatar check.')
    mode.add_argument('--run', action='store_true', help='Create ONE paid domestic S3 session.')
    parser.add_argument('--report', type=Path, help='New JSON receipt, required for --run.')
    parser.add_argument('--vision-question', type=Path,
                        help='Instead test random images via S3 video and the pinned Vidu voice question.')
    args = parser.parse_args()
    if args.run and (not args.report or args.report.suffix.lower() != '.json'):
        parser.error('--run requires --report with a new .json path')
    vision = args.vision_question is not None
    report = dict(started_at=datetime.now(timezone.utc).isoformat(), avatar_ready=False,
                  probe='vision_v2' if vision else 'dialog_v3',
                  create_attempted=False, status='preflight')
    receipt = None
    try:
        key, avatar = credentials()
        with httpx.Client(base_url='https://' + HOST, headers={'Authorization': 'Token ' + key},
                          timeout=10, trust_env=False, follow_redirects=False) as client:
            check_avatar(client, avatar)
            report.update(avatar_ready=True, status='avatar_ready')
            if args.run:
                with rtc_process(args.vision_question) as join:
                    # Exclusive, durable reservation before the only billable POST.
                    receipt = args.report.open('x', encoding='utf-8')
                    report.update(status='reserved_do_not_repeat', create_attempted=True)
                    json.dump(report, receipt)
                    receipt.flush()
                    os.fsync(receipt.fileno())
                    one_session(client, key, avatar, join, report, vision)
                    report['status'] = 'three_images_matched' if vision else 'three_synthetic_candidates_only'
    except (Exception, KeyboardInterrupt) as exc:
        report['status'] = 'not_verified'
        report['reason'] = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
    finally:
        if receipt is not None:
            with receipt:
                receipt.seek(0)
                json.dump(report, receipt, indent=2)
                receipt.truncate()
    print(json.dumps({k: v for k, v in report.items() if k != 'unconfirmed_live_id'}, indent=2))
    return int(report['status'] == 'not_verified')


if __name__ == '__main__':
    sys.exit(main())
