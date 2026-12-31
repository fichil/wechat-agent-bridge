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


def _expand(items):
    if isinstance(items, dict):
        return [dict(zip(items['columns'], row, strict=True)) for row in items['rows']]
    return items


def _map_lists(doc, transform):
    result = doc.copy()
    for field in ('messages', 'deliveries'):
        if field in doc:
            result[field] = transform(doc[field])
    if 'reply_media' in doc:
        media = result['reply_media'] = doc['reply_media'].copy()
        for field in ('stickers', 'images'):
            if field in media:
                media[field] = transform(media[field])
    return result


def restore(packed):
    doc = _map_lists(packed, _expand)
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
        result = _map_lists(doc, _table)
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
