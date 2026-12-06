"""Named model settings and legacy resolution. Prices are always user supplied."""
from typing import TYPE_CHECKING, Literal

from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, field_validator

if TYPE_CHECKING:
    from job_agent.config.scoring import ScoringSettings


def secure_model_url(value):
    u = urlsplit(value)
    secure = u.scheme == 'https' or (
        u.scheme == 'http' and u.hostname in {'127.0.0.1', 'localhost', '::1'})
    if (not secure or not u.hostname or u.username is not None or u.password is not None
            or u.query or u.fragment):
        raise ValueError('Model base_url must use HTTPS or loopback HTTP without credentials/query/fragment')
    return value.rstrip('/')


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Pricing(StrictModel):
    input_per_million: float = Field(ge=0, allow_inf_nan=False)
    cached_input_per_million: float = Field(ge=0, allow_inf_nan=False)
    output_per_million: float = Field(ge=0, allow_inf_nan=False)
    currency: str = Field(min_length=1, max_length=12, pattern=r'^[A-Za-z]+$')


class ModelSettings(StrictModel):
    base_url: str = 'https://api.openai.com/v1'
    model: str = Field(default='gpt-6.1-sol', min_length=1, max_length=160)
    service_tier: Literal['priority','auto','default','flex'] | None = 'priority'
    pricing: Pricing | None = None
    key_source: Literal["vault", "env"] | None = None
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    vault_path: str | None = None
    vault_group: str | None = None
    vault_service: str | None = None
    vault_key: str | None = None
    require_ratelimit_header: bool | None = None

    @field_validator('pricing', mode='before')
    @classmethod
    def empty_pricing(cls, value):
        return None if value == {} else value

    @field_validator('base_url')
    @classmethod
    def secure_url(cls, value):
        return secure_model_url(value)


class Budget(StrictModel):
    daily_cost: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    daily_calls: int | None = Field(default=None, ge=0, strict=True)
    currency: str | None = Field(default=None, min_length=1, max_length=12, pattern=r'^[A-Za-z]+$')


class PurposeSettings(Budget):
    fallback_model_refs: list[str] = Field(default_factory=list)
    model_ref: str | None = Field(default=None, min_length=1, max_length=80)


class LLMSettings(StrictModel):
    models: dict[str, ModelSettings] = Field(default_factory=dict)
    budget: Budget = Field(default_factory=Budget)
    scoring: PurposeSettings = Field(default_factory=PurposeSettings)
    greetings: PurposeSettings = Field(default_factory=PurposeSettings)
    draft_reply: PurposeSettings = Field(default_factory=PurposeSettings)
    reply_classification: PurposeSettings = Field(default_factory=PurposeSettings)


class ProfileSettings(StrictModel):
    name: str = Field(default='候选人', min_length=1, max_length=40)
    role: str = Field(default='做软件开发的', min_length=1, max_length=80)
    availability: str = Field(default='', max_length=80)
    graduation: str = Field(default='', max_length=80)

    @field_validator('name','role','availability','graduation')
    @classmethod
    def single_line(cls, value):
        if '\n' in value or '\r' in value or (value and not value.strip()):
            raise ValueError('Profile values must be single-line text')
        return value


class PromptSettings(StrictModel):
    followup: str = ''
    draft_reply: str = ''
    scoring: str = ''
    greeting: str = ''
    reply_classification: str = ''
    fallback: str = ''


class DeploySettings(StrictModel):
    label_prefix: str = Field(default='com.job-agent', pattern=r'^[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*$')


def resolve_model(config, purpose):
    policy=getattr(config.llm,purpose)
    legacy=config.greetings.generate if purpose=='greetings' else config.scoring
    ref=policy.model_ref or getattr(legacy,'model_ref',None)
    if ref:
        model = config.llm.models[ref]
        return model if 'service_tier' in model.model_fields_set else model.model_copy(update={'service_tier': None})
    if purpose=='draft_reply' and config.notify.ai.model:
        return ModelSettings(model=config.notify.ai.model,base_url=config.notify.ai.base_url)
    # Configurations relying on the built-in model retain historical defaults.
    # With an explicitly chosen model, removing service_tier omits the API option.
    explicit = 'model' in legacy.model_fields_set
    tier = legacy.service_tier if not explicit or 'service_tier' in legacy.model_fields_set else None
    return ModelSettings(model=legacy.model, service_tier=tier, base_url=config.scoring.base_url)


def provider_settings_for_model(config, model) -> 'ScoringSettings':
    updates = {name: getattr(model, name) for name in ('base_url', 'model', 'service_tier')}
    for name in ('key_source', 'api_key_env', 'vault_path', 'vault_group',
                 'vault_service', 'vault_key', 'require_ratelimit_header'):
        value = getattr(model, name)
        if value is not None:
            updates[name] = value
    return config.scoring.model_copy(update=updates)


def resolve_model_chain(config, purpose) -> list[ModelSettings]:
    primary = resolve_model(config, purpose)
    policy = getattr(config.llm, purpose)
    legacy = config.greetings.generate if purpose == 'greetings' else config.scoring
    primary_ref = policy.model_ref or getattr(legacy, 'model_ref', None)
    seen = {primary_ref} if primary_ref else set()
    models = [primary]
    for ref in policy.fallback_model_refs:
        if ref in seen:
            continue
        seen.add(ref)
        model = config.llm.models[ref]
        if 'service_tier' not in model.model_fields_set:
            model = model.model_copy(update={'service_tier': None})
        models.append(model)
    return models


def provider_settings_chain(config, purpose) -> list[tuple[ModelSettings, 'ScoringSettings']]:
    return [(model, provider_settings_for_model(config, model))
            for model in resolve_model_chain(config, purpose)]


def provider_settings(config, purpose):
    return provider_settings_for_model(config, resolve_model(config, purpose))
