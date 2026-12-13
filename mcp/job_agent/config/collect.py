"""Collection settings, independent of delivery."""
from job_agent.config.rate import RatePolicy
from zoneinfo import ZoneInfo
from job_agent.domain.fit import FitPolicy
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from job_agent.platforms.spec import PLATFORMS, Platform


# Search identifiers are strings so leading zeroes survive YAML round trips.
# Existing entries match pages.CITY_CODES and the legacy example.
DEFAULT_CITY_CODES = {
    'boss': {
        '全国': '100010000', '上海': '101020100', '北京': '101010100',
        '深圳': '101280600', '广州': '101280100', '杭州': '101210100',
        '苏州': '101190400', '南京': '101190100', '无锡': '101190200',
        '合肥': '101220100', '成都': '101270100', '武汉': '101200100',
    },
    'zhilian': {
        '全国': '489', '上海': '538', '北京': '530', '深圳': '765',
        '广州': '763', '杭州': '653', '苏州': '639', '南京': '635',
        '无锡': '636', '合肥': '664', '成都': '801', '武汉': '736',
    },
    '51job': {
        '全国': '000000', '上海': '020000', '北京': '010000',
        '深圳': '040000', '广州': '030200', '杭州': '080200',
        '苏州': '070300', '南京': '070200', '无锡': '070400',
        '合肥': '150200', '成都': '090200', '武汉': '180200',
    },
    'liepin': {
        '全国': '410', '上海': '020', '北京': '010', '深圳': '050090',
        '广州': '050020', '杭州': '070020', '苏州': '060080',
        '南京': '060020', '无锡': '060100', '合肥': '080020',
        '成都': '280020', '武汉': '170020',
    },
}


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid')


class PlatformSettings(Model):
    keywords: list[str] | None = None

    @field_validator('keywords')
    @classmethod
    def nonempty_keywords(cls, values):
        if values is None:
            return None
        if any(not value.strip() for value in values):
            raise ValueError('blank keywords are forbidden')
        return list(dict.fromkeys(value.strip() for value in values))

    rate: RatePolicy = Field(default_factory=RatePolicy)
    enabled: bool = False
    daily_page_limit: int = Field(default=20, ge=0, strict=True)
    city_codes: dict[str, str] = Field(default_factory=dict)


class Filters(Model):
    fit: FitPolicy | None = None
    salary_min_k: int = Field(default=8, ge=0, strict=True)
    title_include: list[str] = Field(default_factory=list)
    title_exclude: list[str] = Field(default_factory=list)
    company_exclude: list[str] = Field(default_factory=list)
    blocked_companies: list[str] = Field(default_factory=list)


class CollectSettings(Model):
    keywords: list[str] = Field(default_factory=lambda: ['AI应用开发工程师', 'Agent开发工程师', '大模型应用开发工程师'])
    cities: list[str] = Field(default_factory=lambda: ['苏州', '上海', '杭州', '南京', '无锡', '合肥'])
    task_space_name: str = Field(default='job-agent 采集', min_length=1)
    timezone: str = 'Asia/Shanghai'
    interval_seconds: tuple[float, float] = (8, 15)
    platform_timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    operations_per_page: int = Field(default=2, ge=1, strict=True)
    details_per_page: int = Field(default=30, ge=0, strict=True)
    timeout_margin_seconds: float = Field(default=120, ge=0, allow_inf_nan=False)
    fetch_jd: bool = False
    refresh_daily: bool = False
    filters: Filters = Field(default_factory=Filters)
    platforms: dict[Platform, PlatformSettings] = Field(default_factory=lambda: {p: PlatformSettings(daily_page_limit=2,rate=RatePolicy(interval_seconds=(120,240),hourly_limit=2))
        if p in {'nowcoder','maimai'} else PlatformSettings() for p in PLATFORMS})

    @model_validator(mode='before')
    @classmethod
    def new_platform_defaults(cls,data):
        if not isinstance(data,dict):return data
        data=dict(data)
        platforms=dict(data.get('platforms',{}))
        for name in ('nowcoder','maimai'):
            value=platforms.get(name)
            if isinstance(value,dict):
                platforms[name]={'daily_page_limit':2,**value,
                    'rate':{'interval_seconds':(120,240),'hourly_limit':2,**(value['rate'].model_dump(exclude_unset=True) if isinstance(value.get('rate'),RatePolicy) else (value.get('rate') or {}))}}
                data['platforms']=platforms
        return data

    @model_validator(mode='before')
    @classmethod
    def migrate_rate(cls,data):
        if not isinstance(data,dict) or 'interval_seconds' not in data:
            return data
        data=dict(data)
        platforms=data.get('platforms',{p:{} for p in PLATFORMS})
        migrated={}
        for name,options in platforms.items():
            options=options.model_dump() if isinstance(options,PlatformSettings) else dict(options)
            rate=options.get('rate')
            values=rate.model_dump() if isinstance(rate,RatePolicy) else dict(rate or {})
            values.setdefault('interval_seconds',data['interval_seconds'])
            options['rate']=values
            migrated[name]=options
        data['platforms']=migrated
        return data

    @model_validator(mode='after')
    def city_defaults(self):
        self.platforms = {
            name: options.model_copy(update={
                'city_codes': {**DEFAULT_CITY_CODES.get(name, {}), **options.city_codes}})
            for name, options in self.platforms.items()
        }
        return self

    def timeout_seconds(self, platform):
        if self.platform_timeout_seconds is not None:
            return self.platform_timeout_seconds
        policy = self.rate_policy(platform)
        operations = self.platforms[platform].daily_page_limit * (self.operations_per_page + (self.details_per_page if self.fetch_jd else 0))
        average = sum(policy.interval_seconds) / 2
        rest = operations / (sum(policy.rest_every) / 2) * (sum(policy.rest_seconds) / 2)
        return max(1, operations * average + rest + self.timeout_margin_seconds)

    def budget_warnings(self):
        warnings = []
        for platform, options in self.platforms.items():
            if not options.enabled or self.platform_timeout_seconds is None:
                continue
            policy = self.rate_policy(platform)
            operations = self.operations_per_page + (self.details_per_page if self.fetch_jd else 0)
            average = sum(policy.interval_seconds) / 2
            required = operations * average + self.timeout_margin_seconds
            if self.platform_timeout_seconds < required:
                warnings.append(f'{platform}: budget={self.platform_timeout_seconds:g}s < one page with details ~{required:g}s; lists first, details use remaining budget')
        return warnings

    def rate_policy(self, platform):
        options=self.platforms[platform]
        values=options.rate.model_dump(exclude_unset=True) if options.rate else {}
        if values.get('daily_limit') is None:
            values['daily_limit']=options.daily_page_limit
        values.setdefault('timezone',self.timezone)
        return RatePolicy(**values)

    @field_validator('timezone')
    @classmethod
    def valid_zone(cls, value):
        ZoneInfo(value)
        return value

    @field_validator('interval_seconds')
    @classmethod
    def interval(cls, value):
        import math
        if not all(math.isfinite(v) for v in value) or not 8 <= value[0] <= value[1]:
            raise ValueError('interval_seconds must be ordered and at least 8 seconds')
        return value

    @field_validator('keywords', 'cities')
    @classmethod
    def nonempty(cls, values):
        if any(not v.strip() for v in values):
            raise ValueError('blank keywords/cities are forbidden')
        return list(dict.fromkeys(v.strip() for v in values))
