"""Shared one-shot model dispatch; domain prompts and retry policy stay with callers."""
from http.client import HTTPConnection, HTTPSConnection
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from job_agent.config.llm import provider_settings, resolve_model
from job_agent.service import llm_usage


def resolve_key(settings):
    if settings.key_source=='env':
        value=os.environ.get(settings.api_key_env)
        if not isinstance(value,str) or not value.strip():
            raise ValueError('Scoring credential unavailable: environment variable '
                             f'{settings.api_key_env} is unset or empty')
        return value.strip()
    path=Path(settings.vault_path).expanduser()
    if not path.is_file():
        raise ValueError(f'Scoring credential unavailable: vault file {path} does not exist')
    try:
        vault=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,UnicodeError,json.JSONDecodeError):
        # Parser text can quote the file. Keep the secret out of the error.
        raise ValueError(f'Scoring credential unavailable: vault file {path} is not valid JSON') from None
    locator=f'{settings.vault_group}/{settings.vault_service}/{settings.vault_key}'
    try:
        value=vault[settings.vault_group][settings.vault_service][settings.vault_key]
    except (KeyError,TypeError):
        raise ValueError(f'Scoring credential unavailable: vault entry {locator} was not found in {path}') from None
    if isinstance(value,dict): value=value.get('value')
    if not isinstance(value,str) or not value.strip():
        raise ValueError(f'Scoring credential unavailable: vault entry {locator} is empty')
    return value.strip()


class ProviderRejected(Exception):
    """Known HTTP rejection, with no provider body or credential in the error."""


def request_completion(payload,settings,key, *, connection_factory=None):
    payload = {k: v for k, v in payload.items() if k != 'service_tier' or v is not None}
    parsed=urlsplit(settings.base_url)
    factory = connection_factory or (HTTPConnection if parsed.scheme == 'http' else HTTPSConnection)
    port = parsed.port or (80 if parsed.scheme == 'http' else 443)
    connection = factory(parsed.hostname, port, timeout=settings.connect_timeout_seconds)
    try:
        connection.connect()
        connection.sock.settimeout(settings.timeout_seconds)
        connection.request('POST',parsed.path.rstrip('/')+'/chat/completions',
            body=json.dumps(payload,ensure_ascii=False).encode(),
            headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
        response=connection.getresponse()
        headers={k.lower():v for k,v in response.getheaders() if k.lower().startswith('x-ratelimit-')}
        if response.status!=200:
            raise ProviderRejected('HTTP_'+str(response.status))
        raw=response.read(1024*1024+1)
        if len(raw)>1024*1024: raise ValueError('Provider response too large')
        return json.loads(raw),headers
    finally:
        connection.close()


class ProviderUnknown(Exception):
    """Sanitized transport failure; a request may have reached the provider."""

    def __init__(self, failure_kind='unavailable'):
        self.failure_kind = failure_kind
        super().__init__('provider_outcome_unknown')


class ModelRequest:
    """One persisted request identity, usable by production or a synthetic transport.

    reserve() commits the budget claim; complete() atomically consumes its dispatch
    right before network I/O. Reconstructing an identity never grants a second send.
    Callers retain their domain claim and decide whether a *new* request is allowed.
    """

    def __init__(self, config, purpose, run_id, *, transport=None, key=None,
                 call_id=None, credential_resolver=None, unknown_status='provider_error'):
        if purpose not in llm_usage.PURPOSES:
            raise ValueError('invalid_model_purpose')
        self.config = config.model_copy(deep=True)
        self.purpose = purpose
        # The existing ledger requires TEXT NOT NULL. Keep absent identities
        # consistent for reservation and reconstruction without changing schema.
        self.run_id = '' if run_id is None else run_id
        self.model = resolve_model(self.config, purpose)
        self.settings = provider_settings(self.config, purpose)
        self.transport = transport or request_completion
        self.key = key
        self.credential_resolver = credential_resolver or resolve_key
        self.call_id = call_id
        self.unknown_status = unknown_status
        self.usage = None

    def reserve(self, *, historical_calls=0):
        if self.call_id:
            return self.call_id, ''
        self.call_id, reason = llm_usage.reserve(
            self.config, self.purpose, self.run_id, historical_calls=historical_calls)
        return self.call_id, reason

    def complete(self, payload):
        if not self.call_id:
            raise ValueError('model_request_not_reserved')
        if not llm_usage.claim_dispatch(self.call_id, self.purpose, self.run_id, self.model.model):
            raise ValueError('model_request_already_dispatched')
        try:
            key = self.key if self.key is not None else self.credential_resolver(self.settings)
            response, headers = self.transport(payload, self.settings, key)
        except BaseException as exc:
            status = 'provider_error' if isinstance(exc, ProviderRejected) else self.unknown_status
            self.usage = llm_usage.finish(self.call_id, None, self.model, status)
            if isinstance(exc, ProviderRejected):
                # Do not trust exception text supplied by a custom transport.
                import re
                code = str(exc) if re.fullmatch(r'HTTP_\d{3}', str(exc)) else 'HTTP_rejected'
                raise ProviderRejected(code) from None
            if isinstance(exc, Exception):
                kind = type(exc).__name__ if isinstance(exc, (TimeoutError, ConnectionError, OSError)) else 'unavailable'
                raise ProviderUnknown(kind) from None
            raise
        self.usage = llm_usage.finish(self.call_id,
            response.get('usage') if isinstance(response, dict) else None, self.model)
        return response, headers
