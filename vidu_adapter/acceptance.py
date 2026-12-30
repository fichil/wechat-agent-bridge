"""Explicit, paid, synthetic acceptance. Never opens the production message store."""
import base64
from datetime import datetime, timezone
import io
import secrets
import time
from uuid import uuid4

from PIL import Image, ImageDraw

from backend.app.ai_execution_models import DEFAULT_INSTRUCTIONS
from backend.app.ai_models import ProfileFields
from backend.app.ai_provider import Provider
from backend.app.reply_media import parse_reply
from backend.app.role_evolution import merge_role_patch
from .adapter import PROFILE
from .wire import check


def exercise(key, record, instructions=DEFAULT_INSTRUCTIONS):
    profile = ProfileFields(**PROFILE).model_dump()
    provider = Provider()
    verification = provider.test(profile, key, instructions)
    check(verification['status'] == 'passed', 'test_text')
    check(verification['vision'] == 'supported', 'test_image')
    record('native', verification['latency_ms'])
    conversation(provider, key, record, instructions, verification['output_mode'])
    provider.close()
    return verification


def conversation(provider, key, record, instructions=DEFAULT_INSTRUCTIONS, mode='schema'):
    profile = ProfileFields(**PROFILE).model_dump()
    card = dict(spec='chara_card_v2', spec_version='2.0', data=dict(
        name='小鲸鱼', description='合成助手', personality='友好', scenario='', first_mes='',
        mes_example='', creator_notes='', system_prompt='', post_history_instructions='',
        alternate_greetings=[], tags=[], creator='', character_version='1', extensions={}))
    memory = '尚未记录代号。'
    first, old, new = map(str, secrets.SystemRandom().sample(range(1000, 9999), 3))
    color, fill = secrets.choice([('蓝', 'blue'), ('绿', '#00ba10')])
    picture = Image.new('RGB', (480, 480), 'white')
    ImageDraw.Draw(picture).ellipse((60, 60, 420, 420), fill=fill)
    buf = io.BytesIO()
    picture.save(buf, 'JPEG', quality=94)
    media = dict(mime_type='image/jpeg', data_base64=base64.b64encode(buf.getvalue()).decode())

    def turn(name, prompt, markers, image=None, silent=False, edit=False, sticker=False, group=False):
        nonlocal card, memory
        start = time.monotonic()
        message = dict(message_id=uuid4().hex, sent_at='2026-01-01T08:00:00Z' if silent else
                       datetime.now(timezone.utc).isoformat(), sender={'nickname': '合成访客'}, is_self=False,
                       type='image' if image else 'text', content=dict(text=prompt))
        trigger = dict(message, content=dict(text=prompt))
        if image:
            message['content']['image'] = image
        doc = dict(request_id=uuid4().hex, instructions=instructions,
                   character_card=card, memory=memory, memory_max_chars=4000, messages=[message],
                   deliveries=[], context_only_ids=[], role_card_edit_allowed=edit,
                   reply_allowed=not silent, reply_required=not silent and not group,
                   trigger_reason='group_threshold' if group else 'mention',
                   reply_target_ids=[] if silent or group else [message['message_id']],
                   trigger_messages=[] if silent or group else [trigger],
                   reply_media=dict(capabilities=dict(image=False, voice=not silent, sticker=sticker),
                                    images=[], stickers=[dict(asset_id='wave', name='挥手', description='打招呼')]
                                    if sticker else []))
        if not group:
            doc['processing_type'] = 'memory_backfill' if silent else 'realtime_reply'
        else:
            doc['messages'] = [dict(message, message_id=uuid4().hex, content=dict(text=f'第{i}组准备完毕。'))
                               for i in range(1, 20)] + [message]
        result = provider.generate(profile, key, doc, mode)
        check(all(m in result['memory'] for m in markers), name + '_memory')
        check(not silent or not result['reply'], name + '_silent')
        card, changed = merge_role_patch(card, result['role_card_update'], edit)
        check(not edit or (changed == ['personality'] and '简洁' in card['data']['personality']), name + '_patch')
        memory = result['memory']
        parts = parse_reply(result['reply'])
        if sticker:
            check(len(parts) == 2 and parts[0]['kind'] == 'text' and new in parts[0]['text']
                  and parts[1] == dict(kind='sticker', reference='wave'), name + '_order')
        if image or name == 'recall':
            check(color in result['reply'] and '圆' in result['reply'], name + '_vision')
        if name in ('text', 'recall'):
            check(first in result['reply'], name + '_marker')
        record(name, round((time.monotonic()-start)*1000))

    turn('text', f'请记住主代号{first}，用文字回复代号。今后性格改为简洁，请更新角色卡的 personality。', [first], edit=True)
    turn('history', f'历史记录：另一个代号是{old}，保留主代号。', [first, old], silent=True)
    turn('media', f'请记住新代号{new}，保留之前的代号，先用文字回复新代号，再单独发候选的挥手表情。',
         [first, old, new], sticker=True)
    turn('image', '请用中文直接说出图中颜色和形状，并记住这个图案。保留所有代号。', [first, old, new], image=media)
    turn('recall', '请用文字说出上张图的颜色、形状和最早给你的主代号。', [first])
    # Similar in size to a large role card and a 20-message group batch, entirely synthetic.
    card['data']['scenario'] = ''.join(f'第{i}号展馆分为海洋、森林和星空展区，访客可以自由参观。\n' for i in range(500))
    memory += ''.join(f'第{i}小组已在前台登记了下周的参观时间。\n' for i in range(130))
    turn('group', '今天参观结束，下一站准备去灯塔。', ['灯塔'], group=True)
