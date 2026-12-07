"""Identity cooldown configuration."""
import re
from pydantic import BaseModel, ConfigDict, Field, field_validator

class CooldownSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    days: int = Field(default=30, ge=1, le=3650, strict=True)
    company_days: int = Field(default=30, ge=0, le=3650, strict=True)
    block_replied_company_days: int = Field(default=30, ge=0, le=3650, strict=True)
    company_patterns: list[str] = Field(default_factory=lambda: [
        r'[（(][^()（）]*[)）]',
        r'(?:股份有限责任公司|股份有限公司|有限责任公司|有限公司|股份公司)$',
        r'(?:软件技术|信息技术|网络科技|科技|技术|软件)$'])
    title_patterns: list[str] = Field(default_factory=lambda: [
        r'急招|诚聘|高薪|招聘', r'\d+(?:\.\d+)?\s*[-~—至]\s*\d+(?:\.\d+)?\s*[kK千万](?:[/·].*)?'])

    @field_validator('company_patterns','title_patterns')
    @classmethod
    def regexes(cls, values):
        for value in values:
            re.compile(value)
        return values
