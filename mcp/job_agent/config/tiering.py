"""Opt-in deterministic tiering and private, approval-only tailoring policy."""
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, model_validator

Weight = Annotated[float, Field(ge=0, le=1000, allow_inf_nan=False, strict=True)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class SalarySweetSpot(StrictModel):
    min_k: Weight = 8.0
    max_k: Weight = 15.0
    bonus: Weight = 20.0

    @model_validator(mode='after')
    def ordered(self):
        if self.min_k > self.max_k:
            raise ValueError('salary_sweet_spot.min_k must not exceed max_k')
        return self


class ManualApplicationSettings(StrictModel):
    enabled: bool = Field(default=False, strict=True)
    cities: list[Annotated[str, Field(pattern=r'\S')]] = Field(
        default_factory=lambda: ['苏州', '昆山', '太仓', '常熟', '张家港'], min_length=1)
    min_tier_score: Weight = 90.0


class TieringSettings(StrictModel):
    manual_application: ManualApplicationSettings = Field(default_factory=ManualApplicationSettings)
    enabled: bool = Field(default=False, strict=True)
    s_tier_min_score: Weight = 80.0
    city_bonuses: dict[str, Weight] = Field(default_factory=dict)
    salary_sweet_spot: SalarySweetSpot = Field(default_factory=SalarySweetSpot)
    foreign_companies: list[str] = Field(default_factory=list)
    foreign_company_bonus: Weight = 25.0
    weekend_bonus: Weight = 10.0
    hr_activity_bonuses: dict[str, Weight] = Field(default_factory=dict)


class TruthSources(StrictModel):
    master_resume_path: str = ''
    resume_template_html: str = ''
    knowledge_profile_paths: list[str] = Field(default_factory=list)
    greeting_facts_path: str = ''


class TailorSettings(StrictModel):
    enabled: bool = Field(default=False, strict=True)
    truth_sources: TruthSources = Field(default_factory=TruthSources)
    max_revisions: int = Field(default=2, ge=0, le=10, strict=True)
    require_human_approval: bool = Field(default=True, strict=True)
    trigger_on_resume_request: bool = Field(default=True, strict=True)
    output_dir: str = '$JOB_AGENT_HOME/tailored'
