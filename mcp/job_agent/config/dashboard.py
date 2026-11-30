"""Optional, explicitly configured private dashboard publication."""
import re
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class PublishSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool = Field(default=False, strict=True)
    host: str = ''
    path: str = ''
    timeout_seconds: int = Field(default=30, ge=1, le=120, strict=True)

    @field_validator('host')
    @classmethod
    def validate_host(cls, value):
        if value and not re.fullmatch(r'(?:[A-Za-z_][A-Za-z0-9_-]{0,63}@)?[A-Za-z0-9][A-Za-z0-9.-]{0,252}', value):
            raise ValueError('Dashboard host must be a hostname or user@hostname')
        return value

    @field_validator('path')
    @classmethod
    def validate_path(cls, value):
        if value and (not re.fullmatch(r'/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9_-][A-Za-z0-9._-]*\.html', value)
                      or any(p in {'.', '..'} for p in value.split('/')) or len(value) > 1024):
            raise ValueError('Dashboard path must be an absolute normalized HTML path')
        return value

    @model_validator(mode='after')
    def destination(self):
        if self.enabled and not (self.host and self.path):
            raise ValueError('Dashboard publication requires host and path')
        return self


class DashboardSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    publish: PublishSettings = Field(default_factory=PublishSettings)
