"""Reversible group encoding for the outgoing Vidu text dialog only."""
from backend.app.ai_provider import encode


def _table(items):
    if not isinstance(items, list) or len(items) < 2 or not isinstance(items[0], dict):
        return items
    keys = list(items[0])
    if not all(isinstance(row, dict) and list(row) == keys for row in items):
        return items
    table = dict(columns=keys, rows=[list(row.values()) for row in items])
    return table if len(encode(table).encode()) < len(encode(items).encode()) else items


def _messages(items):
    plain = _table(items)
    if len(items) < 2 or not all(isinstance(m.get('sender'), dict) for m in items):
        return plain
    # Use the entire serialized object, including key order and JSON types.
    # Two identical nicknames are not necessarily the same sender.
    refs, senders, rows = {}, {}, []
    for message in items:
        sender = message['sender']
        key = encode(sender)
        if key not in refs:
            ref = refs[key] = f's{len(refs) + 1}'
            senders[ref] = sender
        rows.append(dict(message, sender=refs[key]))
    if len(senders) == len(items):
        return plain
    table = _table(rows)
    if isinstance(table, list):
        table = dict(rows=table)
    packed = dict(senders=senders, **table)
    return packed if len(encode(packed).encode()) < len(encode(plain).encode()) else plain


def _expand(items):
    if not isinstance(items, dict):
        return items
    rows = items['rows']
    if 'columns' in items:
        rows = [dict(zip(items['columns'], row, strict=True)) for row in rows]
    if 'senders' in items:
        rows = [dict(row, sender=items['senders'][row['sender']]) for row in rows]
    return rows


def _map_lists(doc, transform, messages):
    result = doc.copy()
    result['messages'] = messages(doc['messages'])
    if 'deliveries' in doc:
        result['deliveries'] = transform(doc['deliveries'])
    if 'reply_media' in doc:
        media = result['reply_media'] = doc['reply_media'].copy()
        for field in ('stickers', 'images'):
            if field in media:
                media[field] = transform(media[field])
    return result


def restore(packed):
    doc = _map_lists(packed, _expand, _expand)
    if 'trigger_messages' in doc:
        messages = {m['message_id']: m for m in doc['messages']}
        doc['trigger_messages'] = [messages[t] if isinstance(t, str) else t
                                   for t in doc['trigger_messages']]
    return doc


def compact(doc):
    if not doc.get('memory_max_chars'):
        return doc
    try:
        messages = {m['message_id']: m for m in doc['messages']}
        if len(messages) != len(doc['messages']) or not all(isinstance(k, str) for k in messages):
            return doc
        result = _map_lists(doc, _table, _messages)
        if 'trigger_messages' in doc:
            result['trigger_messages'] = [
                m['message_id'] if encode(messages.get(m['message_id'])) == encode(m) else m
                for m in doc['trigger_messages']]
        original = encode(doc)
        packed = encode(result)
        if len(packed.encode()) < len(original.encode()) and encode(restore(result)) == original:
            return result
    except (KeyError, TypeError, AttributeError, ValueError):
        pass
    return doc
