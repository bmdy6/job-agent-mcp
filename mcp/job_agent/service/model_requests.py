"""Shared one-shot model dispatch; domain prompts and retry policy stay with callers."""
from http.client import HTTPConnection, HTTPSConnection
import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from job_agent.config.llm import provider_settings, provider_settings_chain, provider_settings_for_model, resolve_model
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


def dispatch_with_fallback(config, purpose, payload, *, transport=None,
                           credential_resolver=None, primary_key=None,
                           primary_model=None, primary_settings=None):
    """Try each configured provider once; log only trusted error categories."""
    transport = transport or request_completion
    credential_resolver = credential_resolver or resolve_key
    chain = provider_settings_chain(config, purpose)
    if primary_model is not None or primary_settings is not None:
        model = primary_model if primary_model is not None else chain[0][0]
        settings = primary_settings if primary_settings is not None else provider_settings_for_model(config, model)
        chain[0] = (model, settings)
    for idx, (model, settings) in enumerate(chain):
        attempt_payload = dict(payload, model=model.model)
        if model.service_tier is None:
            attempt_payload.pop('service_tier', None)
        else:
            attempt_payload['service_tier'] = model.service_tier
        try:
            # Only credential ValueErrors trigger fallback, not invalid responses.
            try:
                key = primary_key if idx == 0 and primary_key is not None else credential_resolver(settings)
            except ValueError:
                if idx + 1 == len(chain):
                    raise
                failure = 'credential_unavailable'
            else:
                response, headers = transport(attempt_payload, settings, key)
                return response, headers, model
        except (ProviderRejected, TimeoutError, ConnectionError, OSError) as exc:
            if idx + 1 == len(chain):
                raise
            failure = (str(exc) if isinstance(exc, ProviderRejected) and
                       re.fullmatch(r'HTTP_\d{3}', str(exc)) else
                       'provider_rejected' if isinstance(exc, ProviderRejected) else 'transport_unavailable')
        logging.getLogger(__name__).warning(
            'LLM fallback purpose=%s failed_model=%s next_model=%s failure=%s',
            purpose, model.model, chain[idx + 1][0].model, failure)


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
            response, headers, used_model = dispatch_with_fallback(
                self.config, self.purpose, payload, transport=self.transport,
                credential_resolver=self.credential_resolver, primary_key=self.key,
                primary_model=self.model, primary_settings=self.settings)
        except BaseException as exc:
            status = 'provider_error' if isinstance(exc, ProviderRejected) else self.unknown_status
            self.usage = llm_usage.finish(self.call_id, None, self.model, status)
            if isinstance(exc, ProviderRejected):
                # Do not trust exception text supplied by a custom transport.
                code = str(exc) if re.fullmatch(r'HTTP_\d{3}', str(exc)) else 'HTTP_rejected'
                raise ProviderRejected(code) from None
            if isinstance(exc, Exception):
                kind = type(exc).__name__ if isinstance(exc, (TimeoutError, ConnectionError, OSError)) else 'unavailable'
                raise ProviderUnknown(kind) from None
            raise
        self.model = self.served_model = used_model
        self.settings = provider_settings_for_model(self.config, used_model)
        self.usage = llm_usage.finish(self.call_id,
            response.get('usage') if isinstance(response, dict) else None, self.model)
        return response, headers
