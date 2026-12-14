"""Telegram routing policy; existing receipt JSON stores topics without a migration."""
import json
import re
from fnmatch import fnmatchcase


def classify(kind, title='', text='', *, user_required=None):
    """Fallback for old outbox rows and generic user alerts."""
    if kind == 'reply': return 'reply'
    if kind == 'digest': return 's_tier_digest'
    if kind == 'delivery': return 'delivery_summary'
    if kind == 'ops': return 'reply_reminder' if title == '待你回复' else 'ops'
    if kind == 'daily':
        if '每日投递' in title: return 'delivery_summary'
        if '告警' not in title: return 'daily_other'
    codes = user_required if user_required is not None else (
        'login_required','login_paused','risk_control','risk_control_paused','unexpected_redirect','account_type')
    tokens = re.findall(r'[a-z0-9_]+', title+' '+text)
    if any(fnmatchcase(token, code) for code in codes for token in tokens):
        return 'user_action'
    if any(word in title+' '+text for word in ('短信','扫码','验证码')):
        return 'user_action'
    return 'alert'


def entry_topic(entry):
    return json.loads(entry.get('receipt') or '{}').get('topic') or classify(
        entry['kind'], entry['title'], entry['body'])


def allowed(settings, channel, topic):
    return channel.type != 'telegram' or topic in settings.telegram_topics


def suppress(store, entry, settings, channel, *, topic=None):
    """Terminal local receipt, not a failed or retryable transport attempt."""
    if allowed(settings, channel, topic or entry_topic(entry)): return False
    store.connection.execute("UPDATE notifications SET status='sent',error='telegram_topic_suppressed',next_retry_at=NULL WHERE id=? AND status<>'sent'", (entry['id'],))
    return True
