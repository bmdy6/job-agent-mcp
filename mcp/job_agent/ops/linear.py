"""Project local incident state onto managed comments in one existing Linear issue."""
from datetime import datetime, timezone
import hashlib
import logging

from job_agent.ops import incidents
from job_agent.ops.linear_mcp import Linear

log = logging.getLogger(__name__)
RETRY_SECONDS = 300
MAX_PER_TICK = 3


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


def sync(controller, at, *, client):
    options = controller.config.ops.linear
    if not options.enabled or controller.store.connection.in_transaction:
        return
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
        receipt = item['linear_sync'] = dict(receipt, target=target, status='pending', last_attempt=at)
        controller.persist()
        try:
            remote = client.find(target, marker, receipt.get('id'))
            if remote is None:
                if receipt.get('id') or receipt.get('create_inflight'):
                    raise RuntimeError('linear_comment_unconfirmed')
                # The MCP service allocates comment IDs. Write intent before the
                # only create call, then recover uncertainty by reading the marker.
                receipt['create_inflight'] = True
                controller.persist()
                receipt['id'] = client.create(target, body)
            else:
                receipt['id'] = remote['id']
                if remote['body'].strip() != body.strip():
                    client.update(remote['id'], body)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
            # Raw client errors may include account and request context.
            pending = receipt.get('create_inflight') and not receipt.get('id')
            receipt.update(status='create_unconfirmed' if pending else 'retry', retry_at=at + RETRY_SECONDS)
            log.warning('Linear incident comment could not be confirmed')
        else:
            receipt.update(status='synced', digest=digest)
            receipt.pop('retry_at', None)
            receipt.pop('create_inflight', None)
        controller.persist()
        if attempted >= MAX_PER_TICK:
            break
    if binding_changed:
        controller.persist()


def sync_best_effort(controller, at):
    # The projection must neither block dispatch nor replace a GitHub failure.
    client = Linear(controller.config.ops.linear.mcp_server)
    try:
        sync(controller, at, client=client)
    except Exception:
        log.warning('Linear incident sync could not finish')
    finally:
        try:
            client.close()
        except OSError:
            log.warning('Linear MCP client could not close cleanly')
