"""Project local incident state onto managed comments in one existing Linear issue."""
from datetime import datetime, timezone
import hashlib
import logging
import os
import stat
from uuid import UUID

import httpx

from job_agent.ops import incidents

log = logging.getLogger(__name__)
ENDPOINT = 'https://api.linear.app/graphql'
RETRY_SECONDS = 300
MAX_PER_TICK = 3


class Linear:
    def __init__(self, key, *, post=httpx.post):
        self.key = key
        self.post = post

    def request(self, query, variables):
        response = self.post(ENDPOINT, headers={'Authorization': self.key},
                             json={'query': query, 'variables': variables},
                             timeout=8, follow_redirects=False)
        response.raise_for_status()
        payload = response.json()
        if payload.get('errors') or not isinstance(payload.get('data'), dict):
            raise RuntimeError('linear_graphql')
        return payload['data']

    def find(self, target, ident):
        data = self.request(
            'query($target: String!, $id: ID!) { issue(id: $target) { id '
            'comments(filter: {id: {eq: $id}}, first: 2, includeArchived: true) '
            '{ nodes { id body archivedAt } } } }', {'target': target, 'id': ident})
        issue = data.get('issue') or {}
        if issue.get('id') != target:
            raise RuntimeError('linear_target_not_verified')
        nodes = issue['comments']['nodes']
        if not isinstance(nodes, list) or len(nodes) > 1 or (nodes and nodes[0]['id'] != ident):
            raise RuntimeError('linear_comment_not_verified')
        return nodes[0] if nodes else None

    def create(self, target, ident, body):
        self.mutate('commentCreate', ident,
                    'mutation($input: CommentCreateInput!) { commentCreate(input: $input) '
                    '{ success comment { id } } }',
                    {'input': {'issueId': target, 'id': ident, 'body': body, 'doNotSubscribeToIssue': True}})

    def update(self, ident, body):
        self.mutate('commentUpdate', ident,
                    'mutation($id: String!, $input: CommentUpdateInput!) '
                    '{ commentUpdate(id: $id, input: $input) { success comment { id } } }',
                    {'id': ident, 'input': {'body': body}})

    def mutate(self, operation, ident, query, variables):
        outcome = self.request(query, variables).get(operation) or {}
        if outcome.get('success') is not True or (outcome.get('comment') or {}).get('id') != ident:
            raise RuntimeError('linear_mutation_unconfirmed')


def comment_id(target, fingerprint):
    digest = hashlib.sha256(f'job-agent-ops-comment:{target}:{fingerprint}'.encode()).digest()
    return str(UUID(bytes=digest[:16], version=4))


def read_key(home):
    """Read a local launchd credential without putting it in the worker environment."""
    try:
        fd = os.open(home / 'ops' / 'linear.key', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return ''
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Linear key file must be a private regular file owned by the current user')
        key = stream.read(1025).decode('ascii').strip()
        if not key or len(key) > 1024 or any(not 33 <= ord(char) <= 126 for char in key):
            raise ValueError('Invalid Linear key file')
        return key


def comment_body(row, item, repository):
    lines = [
        f'故障指纹 `{row["fingerprint"]}`', '',
        f'- 平台 `{row["platform"]}`',
        f'- 原因码 `{row["reason_code"]}`',
        f'- 负责人 `{row["owner"]}`',
        f'- 状态 `{row["status"]}`',
        f'- 发生次数 {row["count"]}',
    ]
    if repository and item.get('issue_repository', '').casefold() == repository.casefold() and not item.get('issue_binding_error'):
        issue = row.get('issue')
        if type(issue) is int and issue > 0:
            lines.append(f'- [GitHub Issue #{issue}](https://github.com/{repository}/issues/{issue})')
    pr = row.get('pr')
    if (repository and type(pr) is int and pr > 0
            and item.get('pr_identity') == {'repository': repository, 'number': pr}):
        lines.append(f'- [GitHub PR #{pr}](https://github.com/{repository}/pull/{pr})')
    for field, label in (('deployed_at', '部署完成'), ('verify_at', '计划复核'), ('verified_at', '最近验证')):
        timestamp = item.get(field)
        if type(timestamp) in (int, float) and 0 < timestamp < 253402300800:
            lines.append(f'- {label} {datetime.fromtimestamp(timestamp, timezone.utc):%Y-%m-%d %H:%M UTC}')
    return '\n'.join(lines) + '\n'


def sync(controller, at, *, client=None):
    options = controller.config.ops.linear
    if not options.enabled or controller.store.connection.in_transaction:
        return
    if client is None:
        try:
            key = read_key(controller.home)
        except (OSError, ValueError):
            log.warning('Linear incident sync skipped because its key file could not be read safely')
            return
        if not key:
            log.warning('Linear incident sync skipped because its key file is missing')
            return
        client = Linear(key)
    target = options.issue_id.lower()
    attempted = 0
    binding_changed = False
    items = controller.data['items']
    rows = sorted(incidents.rows(controller.data), key=lambda row: items[row['fingerprint']]
                  .get('linear_sync', {}).get('last_attempt', 0))
    for row in rows:
        fingerprint = row['fingerprint']
        item = items[fingerprint]
        receipt = item.get('linear_sync', {})
        if row['status'] in incidents.TERMINAL and not receipt:
            continue
        if receipt.get('target', target) != target:
            # Only the configured issue authorizes writes. Keep the old receipt
            # so restoring its target resumes the same comment.
            if receipt.get('status') != 'target_mismatch':
                receipt['status'] = 'target_mismatch'
                binding_changed = True
            continue
        if receipt.get('retry_at', 0) > at:
            continue
        body = comment_body(row, item, controller.config.ops.repository)
        marker = body.splitlines()[0]
        digest = hashlib.sha256(body.strip().encode()).hexdigest()
        if receipt.get('status') == 'synced' and receipt.get('digest') == digest:
            continue
        attempted += 1
        ident = comment_id(target, fingerprint)
        receipt = item['linear_sync'] = dict(receipt, target=target, id=ident, status='pending', last_attempt=at)
        controller.persist()
        try:
            remote = client.find(target, ident)
            if remote is None:
                if receipt.get('digest'):
                    raise RuntimeError('linear_comment_missing')
                client.create(target, ident, body)
            elif remote.get('archivedAt') or not remote['body'].startswith(marker):
                raise RuntimeError('linear_comment_not_managed')
            elif remote['body'].strip() != body.strip():
                client.update(ident, body)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
            # A later tick first reads the remote record and uses the same UUID.
            # Raw API errors may contain credential or account context.
            receipt.update(status='retry', retry_at=at + RETRY_SECONDS)
            log.warning('Linear incident comment could not be confirmed')
        else:
            receipt.update(status='synced', digest=digest)
            receipt.pop('retry_at', None)
        controller.persist()
        if attempted >= MAX_PER_TICK:
            break
    if binding_changed:
        controller.persist()


def sync_best_effort(controller, at):
    # The projection must neither block dispatch nor replace a GitHub failure.
    try:
        sync(controller, at)
    except Exception:
        log.warning('Linear incident sync could not finish')
