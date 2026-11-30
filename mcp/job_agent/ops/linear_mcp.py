"""Call the configured Codex MCP client directly, without opening a model turn."""
import json
import os
import queue
import subprocess
import tempfile
import threading
import time
from uuid import UUID


CLIENT_ENV = (
    'HOME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL', 'LC_CTYPE', 'CODEX_HOME',
    'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
    'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy',
    'SSL_CERT_FILE', 'SSL_CERT_DIR',
)


def uuid_value(value):
    try:
        return str(UUID(value))
    except (AttributeError, TypeError, ValueError):
        return None


class CodexMCP:
    def __init__(self, server):
        self.server = server
        self.process = None
        self.thread_id = None
        self.messages = queue.Queue()
        self.request_id = 0

    def close(self):
        if self.process is None:
            return
        process, self.process = self.process, None
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        finally:
            process.stdin.close()
            process.stdout.close()

    def _read(self, stream):
        try:
            for line in stream:
                try:
                    self.messages.put(json.loads(line))
                except ValueError:
                    continue
        except (OSError, ValueError):
            pass
        finally:
            self.messages.put(None)

    def _send(self, message):
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + '\n')
        self.process.stdin.flush()

    def _rpc(self, method, params):
        self.request_id += 1
        request_id = self.request_id
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('codex_mcp_timeout')
        self._send({'id': request_id, 'method': method, 'params': params})
        while remaining > 0:
            try:
                response = self.messages.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError('codex_mcp_timeout') from None
            if response is None:
                raise RuntimeError('codex_mcp_disconnected')
            if isinstance(response, dict):
                if response.get('id') == request_id and 'method' not in response:
                    if not isinstance(response.get('result'), dict):
                        raise RuntimeError('codex_mcp_request_failed')
                    return response['result']
                if 'id' in response and 'method' in response:
                    self._send({'id': response['id'], 'error': {'code': -32601, 'message': 'Callback unavailable'}})
            remaining = self.deadline - time.monotonic()
        raise TimeoutError('codex_mcp_timeout')

    def _start(self):
        cwd = tempfile.gettempdir()
        self.deadline = time.monotonic() + 45
        self.process = subprocess.Popen(
            ['codex', 'app-server', '--listen', 'stdio://'], cwd=cwd,
            env={name: os.environ[name] for name in CLIENT_ENV if name in os.environ},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', bufsize=1,
        )
        threading.Thread(target=self._read, args=(self.process.stdout,), daemon=True).start()
        self._rpc('initialize', {'clientInfo': {'name': 'job-agent-ops', 'version': '1'},
                                 'capabilities': {'experimentalApi': True}})
        self._send({'method': 'initialized'})
        thread = self._rpc('thread/start', {'ephemeral': True, 'sandbox': 'read-only',
                                            'approvalPolicy': 'never', 'cwd': cwd})
        self.thread_id = thread['thread']['id']

    def tool(self, name, arguments):
        if self.process is None:
            self._start()
        if not self.thread_id:
            raise RuntimeError('codex_mcp_thread_unavailable')
        result = self._rpc('mcpServer/tool/call', {'threadId': self.thread_id, 'server': self.server,
                                                   'tool': name, 'arguments': arguments})
        if result.get('isError'):
            raise RuntimeError('linear_mcp_tool_failed')
        value = result.get('structuredContent')
        if value is None:
            contents = [part['text'] for part in result.get('content', []) if part.get('type') == 'text']
            if len(contents) != 1:
                raise RuntimeError('linear_mcp_response_invalid')
            value = json.loads(contents[0])
        if not isinstance(value, dict):
            raise RuntimeError('linear_mcp_response_invalid')
        return value


class Linear:
    def __init__(self, server, *, bridge=None):
        self.bridge = bridge or CodexMCP(server)
        self.comments = None
        self.actor = None

    def close(self):
        self.bridge.close()

    def _list(self, target):
        issue = self.bridge.tool('get_issue', {'id': target, 'fields': ['id', 'uuid']})
        # The official tool returns a readable ID and a separate uuid. Some
        # clients expose the UUID itself as id.
        if uuid_value(issue.get('uuid') or issue.get('id')) != target:
            raise RuntimeError('linear_target_unverified')
        comments = []
        cursors = set()
        args = {'issueId': target, 'limit': 100}
        for _ in range(10):
            page = self.bridge.tool('list_comments', args)
            if not isinstance(page.get('comments'), list) or type(page.get('hasNextPage')) is not bool:
                raise RuntimeError('linear_list_incomplete')
            comments.extend(page['comments'])
            if not page['hasNextPage']:
                return comments
            cursor = page.get('cursor')
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise RuntimeError('linear_list_incomplete')
            cursors.add(cursor)
            args = {**args, 'cursor': cursor}
        raise RuntimeError('linear_list_incomplete')

    def find(self, target, marker, known_id):
        if self.comments is None:
            self.comments = self._list(target)
        matches = [comment for comment in self.comments
                   if not comment.get('parentId') and not comment.get('quotedText')
                   and str(comment.get('body', '')).split('\n', 1)[0].strip() == marker]
        if len(matches) > 1:
            raise RuntimeError('linear_duplicate_marker')
        if not matches:
            return None
        comment = matches[0]
        ident = uuid_value(comment.get('id'))
        if not ident or (known_id and ident != known_id):
            raise RuntimeError('linear_comment_unverified')
        if not known_id:
            if self.actor is None:
                self.actor = uuid_value(self.bridge.tool('get_user', {'query': 'me'}).get('id'))
            actors = [uuid_value((comment.get(name) or {}).get('id')) for name in ('author', 'onBehalfOf')]
            if not self.actor or self.actor not in actors:
                raise RuntimeError('linear_comment_author_unverified')
        return {'id': ident, 'body': comment['body']}

    def create(self, target, body):
        result = self.bridge.tool('save_comment', {'issueId': target, 'body': body})
        ident = uuid_value(result.get('id'))
        if not ident:
            raise RuntimeError('linear_comment_unconfirmed')
        return ident

    def update(self, ident, body):
        result = self.bridge.tool('save_comment', {'id': ident, 'body': body})
        if uuid_value(result.get('id')) != ident:
            raise RuntimeError('linear_comment_unconfirmed')
