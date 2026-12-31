"""Vidu S3 session lifecycle. No conversation data is persisted here."""
import json
import re
import time
from uuid import uuid4

import httpx

from backend.app.ai_provider import encode
from backend.app.role_evolution import unique_object

HOST = 'api.vidu.cn'


class ProbeError(Exception):
    """Only local, non-sensitive diagnostic codes belong here."""


def check(condition, code):
    if not condition:
        raise ProbeError(code)


def remaining(deadline):
    seconds = deadline - time.monotonic()
    check(seconds > 0, 'deadline')
    return seconds


def transcript(payload):
    # The official demo handles several message shapes. Only type 10 is a candidate.
    for name in ('text_msg', 'text', 'assistant_text', 'audio_text', 'transcription', 'tts_text'):
        part = payload.get(name)
        if isinstance(part, dict):
            content = part.get('content', part.get('text'))
            if isinstance(content, str):
                return content, part.get('is_final') is True or payload.get('is_final') is True
    for name in ('content', 'text'):
        if isinstance(payload.get(name), str):
            return payload[name], payload.get('is_final') is True
    raise ProbeError('unrecognized_transcript_shape')


def exchange(ws, live_id, conn_id, rtc, join, deadline, report, vision, on_ready):
    seq = 0

    def send(kind, payload):
        nonlocal seq
        seq += 1
        ws.send(encode(dict(type=kind, live_id=live_id, conn_id=conn_id, seq_id=seq, payload=payload)))

    def receive(timeout):
        frame = json.loads(ws.recv(timeout=timeout), object_pairs_hook=unique_object)
        check(frame.get('live_id', live_id) == live_id and frame.get('conn_id', conn_id) == conn_id,
              'wrong_session')
        kind = frame['type']
        check(type(kind) is int, 'unexpected_signal')
        counts = report['signals']
        counts[str(kind)] = counts.get(str(kind), 0) + 1
        check(kind != 6, 'force_hangup')
        check(kind != 103, 'signal_error')
        return kind, frame

    start = time.monotonic()
    try:
        send(1, {'conn_init': {'version': 1}})
        if not vision:
            join(rtc, deadline)
            report['rtc_joined'] = True
        while True:
            kind, frame = receive(remaining(deadline))
            if kind != 2:
                continue
            ack = frame['payload']['conn_init_ack']
            if ack.get('success') is True:
                report['initialized'] = True
                break
            check(ack.get('success') is False and ack.get('error_code') == 'NOT_READY', 'init_failed')
            time.sleep(min(1, remaining(deadline)))
            remaining(deadline)
            send(1, {'conn_init': {'version': 1}})

        # Video rendering needs conn_init_ack before joining the media room.
        ask = None
        if vision:
            ask = join(rtc, deadline)
            report['rtc_joined'] = True
        return on_ready(send, receive, ask, start, deadline)
    finally:
        # Even if init succeeded remotely but the ack was lost, attempt to hang up.
        try:
            send(5, {})
            report['hangup_sent'] = True
        except Exception:
            report['hangup_sent'] = False


def confirm_ended(client, live_id, report, verify_by=None):
    for delay in (0, 1, 2, 3):
        if verify_by is not None and time.monotonic() + delay >= verify_by:
            break
        time.sleep(delay)
        try:
            timeout = 4 if verify_by is None else min(4, (verify_by - time.monotonic()) / 2)
            if timeout <= 0:
                break
            response = client.get('/live/v1/lives/' + live_id, timeout=timeout)
            if response.status_code != 200:
                continue
            live = response.json()['live']
            if str(live.get('id', live_id)) != live_id or live.get('status') != 'ended':
                continue
            report['ended'] = True
            for field in ('credits_cost', 'billed_seconds'):
                if type(live.get(field)) in (int, float):
                    report[field] = live[field]
            return
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
            continue


def session(client, key, body, join, report, deadline, dialog, connect, *, verify_by=None):
    start = time.monotonic()
    report.update(call_mode=body['call_mode'], voice_model=body['voice_model']['provider'])
    response = client.post('/live/s_avatar/realtime', json=body)
    report['create_http'] = response.status_code
    check(response.status_code == 200, f'create_http_{response.status_code}')
    data = response.json()
    live = data['live']
    live_id = live.get('id')
    check(isinstance(live_id, str) and re.fullmatch(r'[\w-]{1,128}', live_id, re.ASCII), 'invalid_live_id')
    report.update(ended=False, signals={}, turns=[], hangup_sent=False)
    conn_id = uuid4().hex
    uri = f'wss://{HOST}/live/ws/live/connect?live_id={live_id}&conn_id={conn_id}'
    try:
        check(live.get('model') == 'vidu-s3' and live.get('status') == 'waiting'
              and live.get('call_mode') == body['call_mode'] and data.get('client_secret')
              and data.get('rtc'), 'unexpected_session')
        with connect(uri, additional_headers={'Authorization': 'Token ' + key}, proxy=None,
                     open_timeout=min(8, remaining(deadline)), close_timeout=1, max_size=256*1024) as ws:
            result = dialog(ws, live_id, conn_id, data['rtc'], join, deadline, report)
    finally:
        report['elapsed_seconds'] = round(time.monotonic() - start, 2)
        confirm_ended(client, live_id, report, verify_by)
        if not report['ended']:
            report['unconfirmed_live_id'] = live_id
    check(report['ended'], 'end_unconfirmed')
    check(report['hangup_sent'], 'hangup_unconfirmed')
    return result
