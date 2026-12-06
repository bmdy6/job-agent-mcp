"""Frozen reply fragments; manifests prove persistence, never provider delivery."""
import hashlib
import json
import re
from datetime import datetime, timezone

from job_agent import notify


class GroupError(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def payloads(body, title, text_prefix, url, encoding):
    unit = 1 if encoding == 'utf-8' else 2
    overhead = title[:100] + '\n\n' + text_prefix + ('\n\n' + url if url else '')
    overhead += '\n\n运行编号：' + '0' * 8
    budget = 4096 - len(overhead.encode(encoding)) // unit
    limit = 1400 if encoding == 'utf-16-le' else budget
    sizes = [len(c.encode(encoding)) // unit for c in body]
    if budget <= 0 or any(size > min(limit, budget) for size in sizes):
        return None
    chunks, chunk, units = [], [], 0
    for char, size in zip(body, sizes):
        if units + size > limit:
            chunks.append(''.join(chunk))
            chunk, units = [], 0
        chunk.append(char)
        units += size
    chunks.append(''.join(chunk))
    if any(len(c.encode(encoding)) // unit > budget for c in chunks):
        return None
    return [(title, text_prefix + c, url) for c in chunks]


def manifest(parts):
    raw = json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode()
    return {'version': 1, 'count': len(parts), 'sha256': hashlib.sha256(raw).hexdigest()}


def _aware_instant(value):
    # Normalize Z explicitly for Python 3.10; never use the machine's timezone.
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError('Unknown timezone')
    return stamp.astimezone(timezone.utc)


def _legacy_parts(store, indexed, reply, is_status):
    template = next(iter(indexed.values()))
    title, url = template['title'], template['url']
    if is_status:
        body = '原站没有正文；首次抓取可能是已有状态。'
        if not template['body'].endswith(body):
            raise GroupError('legacy_group_unverified')
        text_prefix = template['body'][:-len(body)]
        bodies = [body]
        known_complete = {body}
    else:
        head, marker, _ = template['body'].partition('HR 回复：\n')
        if not marker:
            raise GroupError('legacy_group_unverified')
        text_prefix = head + marker
        bodies = [reply['body']]
        known_complete = set()
        # This immutable cache is the only draft evidence consulted. Never call
        # suggest/model: a new draft cannot prove a historical notification.
        row = store.connection.execute('SELECT summary,occurred_at FROM events WHERE source_key=?',
                                       ('reply-draft:' + str(reply['id']),)).fetchone()
        if row:
            try:
                earliest = min(_aware_instant(entry['created_at']) for entry in indexed.values())
                if _aware_instant(row[1]) > earliest:
                    raise ValueError('Cache postdates the frozen group')
                draft = json.loads(row[0])
                if isinstance(draft, dict) and isinstance(draft.get('text'), str) and draft['text']:
                    full_draft_body = reply['body'] + '\n\n建议回复（未发送）：\n' + draft['text']
                    bodies.append(full_draft_body)
                    known_complete.add(full_draft_body)
            except (ValueError, TypeError, AttributeError, OverflowError):
                # Unreliable provenance cannot supply a missing historical tail.
                # The raw reply can still prove a unique candidate independently.
                pass
    candidates = {}
    # Pre-manifest versions used fixed Telegram chunks or byte-budgeted WeCom
    # chunks. Infer from frozen bytes, never from a possibly changed config.
    for body in bodies:
        for encoding in ('utf-16-le', 'utf-8'):
            parts = payloads(body, title, text_prefix, url, encoding)
            if parts is not None and all(index < len(parts) and
                    parts[index] == (entry['title'], entry['body'], entry['url'])
                    for index, entry in indexed.items()):
                # A raw-only prefix does not prove the absence of a draft tail.
                # Appended drafts start with a newline: only a frozen final part
                # that would change on appending it proves the historical ending.
                extended = payloads(body + '\n', title, text_prefix, url, encoding)
                ending = (len(parts) - 1 in indexed and extended is not None
                          and extended[len(parts) - 1] != parts[-1])
                proven = body in known_complete or ending
                sequence = tuple(parts)
                # Equal payloads can arise from a full UTF-16 boundary and a
                # short UTF-8 part. Keep uncertainty from *every* matching rule.
                candidates[sequence] = candidates.get(sequence, True) and proven
    if len(candidates) != 1 or not all(candidates.values()):
        raise GroupError('legacy_group_unverified')
    return list(next(iter(candidates)))


def _transport_fits(transport, parts):
    from job_agent.notify import strip_fences
    run_suffix = '\n\n运行编号：' + '0' * 8
    for title, body, url in parts:
        if transport == 'telegram':
            encoding, limit = 'utf-16-le', 8192
        elif transport == 'wecom':
            encoding, limit, body = 'utf-8', 4096, strip_fences(body)
        elif transport == 'serverchan':
            encoding, limit, title = 'utf-8', 30000, ''
        else:
            if len(body + run_suffix) > 20000:
                return False
            continue
        content = title[:100] + '\n\n' + body
        content += ('\n\n' + url if url else '') + run_suffix
        if len(content.encode(encoding)) > limit:
            return False
    return True


def _destination(channel, resolve_secret):
    if channel.type == 'telegram' and not channel.chat_id.strip():
        raise GroupError('invalid_config')
    try:
        return notify.channel_identity(channel, resolve_secret=resolve_secret)
    except notify.SendError as error:
        raise GroupError(error.code) from None
    except OSError:
        raise GroupError('invalid_config') from None


def prepare_group(store, entries, *, prefix, suffix, name, channel, resolve_secret,
                  title, text_prefix, body, url, reply, is_status, burst_members=()):
    transport = 'telegram' if channel.type == 'telegram' else channel.format
    indexed = {}
    for entry in entries:
        index = entry['dedupe_key'][len(prefix):-len(suffix)]
        try:
            if not index.isascii() or not index.isdecimal() or str(int(index)) != index:
                raise ValueError()
            indexed[int(index)] = entry
        except ValueError:
            raise GroupError('group_manifest_invalid') from None
    if entries:
        try:
            receipts = {index: json.loads(entry['receipt']) for index, entry in indexed.items()}
            if any(not isinstance(receipt, dict) for receipt in receipts.values()):
                raise ValueError()
            marked = [index for index, receipt in receipts.items() if 'reply_group' in receipt]
            if marked:
                if marked != [0]:
                    raise ValueError()
                actual = receipts[0]['reply_group']
                parts = [(indexed[i]['title'], indexed[i]['body'], indexed[i]['url'])
                         for i in range(len(indexed))]
                if (not isinstance(actual, dict) or type(actual.get('version')) is not int
                        or type(actual.get('count')) is not int or actual != manifest(parts)):
                    raise ValueError()
                pending = [parts[i] for i in range(len(parts)) if indexed[i]['status'] != 'sent']
                if not _transport_fits(transport, pending):
                    raise GroupError('group_transport_incompatible')
                original = receipts[0].get('reply_destination')
                bound = isinstance(original, str) and re.fullmatch(r'[0-9a-f]{64}', original)
                if pending:
                    if not bound:
                        raise GroupError('group_destination_unverified')
                    if original != _destination(channel, resolve_secret):
                        raise GroupError('group_destination_changed')
                elif not bound and not _transport_fits('wecom', parts):
                    # A persistence-only manifest can come from a legacy reconciliation.
                    raise GroupError('legacy_group_unverified')
                if receipts[0].get('reply_group_error'):
                    store.notification_receipt(indexed[0]['id'], {'reply_group_error': None})
                return [indexed[i] for i in range(len(indexed))]
            if any(r.get('reply_group_error') == 'group_manifest_invalid' for r in receipts.values()):
                raise ValueError()
        except GroupError:
            raise
        except (ValueError, KeyError, TypeError):
            raise GroupError('group_manifest_invalid') from None
        parts = _legacy_parts(store, indexed, reply, is_status)
        if len(parts) != len(indexed) or any(entry['status'] != 'sent' for entry in entries):
            # The old format recorded no destination. Even a proven historical
            # body cannot authorize sending it to today's same-named channel.
            raise GroupError('group_destination_unverified')
        # Legacy receipts have no adapter identity. A later channel switch cannot
        # rule out truncation by the original WeCom adapter.
        if not _transport_fits('wecom', parts):
            raise GroupError('legacy_group_unverified')
        store.notification_receipt(indexed[0]['id'], {'reply_group': manifest(parts), 'reply_group_error': None})
        return [indexed[i] for i in range(len(parts))]

    encoding = 'utf-8' if transport == 'wecom' else 'utf-16-le'
    parts = payloads(body, title, text_prefix, url, encoding)
    if parts is None:
        raise GroupError('fragment_budget_exceeded')
    if not _transport_fits(transport, parts):
        raise GroupError('group_transport_incompatible')
    destination = _destination(channel, resolve_secret)
    with store.transaction():
        for index, (part_title, part_body, part_url) in enumerate(parts):
            ident = store.enqueue_notification(prefix + str(index) + suffix, name,
                part_title, part_body, part_url, kind='reply')
            indexed[index] = {'id': ident, 'title': part_title, 'body': part_body,
                              'url': part_url, 'status': 'pending'}
        store.notification_receipt(indexed[0]['id'], {'reply_group': manifest(parts),
            'reply_destination': destination, 'reply_group_error': None,
            **({'reply_burst': list(burst_members)} if burst_members else {})})
    return [indexed[i] for i in range(len(parts))]
