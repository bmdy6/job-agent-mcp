"""Deterministic ops policy; reason taxonomy belongs to configuration, not handlers."""
from typing import Literal
import shutil
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Rules(Strict):
    zero_success_after: str = Field(default='21:30', pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')
    reason_daily_count: int = Field(default=3, ge=1, le=10000)
    heartbeat_stale_minutes: int = Field(default=15, ge=1)
    daily_stale_minutes: int = Field(default=120, ge=1)
    monitor_failures: int = Field(default=3, ge=1)
    disk_free_mb: int = Field(default=1024, ge=0)
    zero_success_workdays: int = Field(default=2, ge=1, le=30)
    expected: list[str] = Field(default_factory=lambda: [
        'job_closed','job_unavailable','cooldown','daily_limit','hourly_limit',
        'outside_hours','disabled','already_applied','followup_ineligible','platform_busy',
        'not_due','already_running','budget_exhausted','collection_timeout','not_started','freshness_unknown'])
    actionable: list[str] = Field(default_factory=lambda: [
        'receipt_unknown','page_structure','unexpected_error','summary_unconfirmed',
        'contacts_unconfirmed','precheck_error','effect_error','interrupted',
        'task_space','not_implemented','session_unknown','attachment',
        'resume_flow_unverified','resume_attachment_required','browser_*','page_timeout',
        'connection_timeout','connection_error','ego_startup_failed','space_unavailable','summary_*','contacts_*'])
    # Human account actions must never become automated browser/risk bypass repairs.
    user_required: list[str] = Field(default_factory=lambda: ['login_required','login_paused','risk_control','risk_control_paused','unexpected_redirect','account_type'])

    @model_validator(mode='after')
    def disjoint(self):
        if (set(self.expected)&set(self.actionable) or set(self.user_required)&set(self.actionable)
                or set(self.expected)&set(self.user_required)):
            raise ValueError('Reason classes must be disjoint')
        return self


class ModelInvocation(Strict):
    model: str = ''
    model_arg: list[str] | str = Field(default_factory=lambda: ['-m', '{model}'])

    @model_validator(mode='after')
    def validate_model_arg(self):
        import re
        if isinstance(self.model_arg, str):
            if not re.fullmatch(r'env:[A-Za-z_][A-Za-z0-9_]*', self.model_arg):
                raise ValueError('model_arg must be an argv template or env:VARIABLE')
        elif (not self.model_arg or not any('{model}' in a for a in self.model_arg)
              or any(not a or '\x00' in a for a in self.model_arg)):
            raise ValueError('model_arg argv must include {model}')
        return self


class Fixer(ModelInvocation):
    command: list[str] = Field(default_factory=lambda: ['codex','exec','--full-auto'], min_length=1)
    max_concurrent: int = Field(default=1, ge=1, le=5)
    max_daily: int = Field(default=3, ge=1, le=20)
    max_failed_repairs: int = Field(default=2, ge=1, le=2)
    timeout_minutes: int = Field(default=120, ge=1, le=1440)


class DeepFixer(Fixer):
    command: list[str] = Field(default_factory=lambda: ['codex', 'exec', '--full-auto', '-c', 'model_reasoning_effort="xhigh"'], min_length=1)
    max_concurrent: int = Field(default=1, ge=1, le=1)
    max_daily: int = Field(default=1, ge=1, le=1)
    max_failed_repairs: int = Field(default=2, ge=2, le=2)


class Gate(Strict):
    mode: Literal['local', 'github'] = 'local'
    timeout_minutes: int = Field(default=30, ge=1, le=120)


class Reviewer(ModelInvocation):
    name: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
    lane: Literal['general', 'security', 'cross'] = 'general'
    command: list[str] = Field(default_factory=lambda: [shutil.which('codex') or 'codex', 'exec', '--skip-git-repo-check', '--sandbox', 'read-only'], min_length=1)
    prompt_mode: Literal['arg', 'dir_arg'] = 'arg'
    timeout_minutes: int = Field(default=15, ge=1, le=120)
    required: bool = True
    enabled: bool = True


def default_reviewers():
    return [Reviewer(name='general'), Reviewer(name='security', lane='security'),
            Reviewer(name='cross', lane='cross', enabled=False)]


class LinearSync(Strict):
    enabled: bool = Field(default=False, strict=True)
    issue_id: str = Field(default='', pattern=r'^(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})?$')
    mcp_server: str = Field(default='linear-personal', pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')

    @model_validator(mode='after')
    def require_issue(self):
        if self.enabled and not self.issue_id:
            raise ValueError('Linear sync requires the UUID of an existing issue')
        return self


class OpsSettings(Strict):
    enabled: bool = False
    replies: bool = False
    deploy: bool = False
    auto_fix: bool = False
    auto_merge: bool = False
    repository: str = Field(default='', pattern=r'^(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?$')
    repo_path: str = ''
    check_times: list[str] = Field(default_factory=lambda: ['13:00','21:30'])
    reply_times: list[str] = Field(default_factory=lambda: ['09:00','18:00'])
    poll_seconds: int = Field(default=300, ge=60, le=1800)
    max_changed_lines: int = Field(default=300, ge=1, le=5000)
    verify_after_seconds: int = Field(default=600, ge=600, le=86400)
    required_checks: list[str] = Field(default_factory=lambda: ['CI gate'])
    review_bot: str = 'github-actions[bot]'
    protected_paths: list[str] = Field(default_factory=lambda: [
        'scripts/deploy.py','scripts/ci-checks.py','scripts/ci-package-smoke.py','.github/','**/migrations/**','mcp/job_agent/store/',
        'mcp/job_agent/config/','mcp/job_agent/ops/','scripts/*ops*',
        'mcp/job_agent/engine/','mcp/job_agent/browser/', 'mcp/job_agent/platforms/',
        'mcp/job_agent/approvals.py','mcp/job_agent/service/safety.py',
        'mcp/job_agent/notify.py','mcp/job_agent/service/settings*',
        'mcp/job_agent/service/deliver.py','mcp/job_agent/service/automation.py',
        'mcp/job_agent/service/followup.py','mcp/job_agent/service/scoring.py',
        'mcp/job_agent/service/llm_usage.py',
        'skills/','**/*security*','**/*risk*','**/*credential*'])
    disabled_reasons: dict[str,str] = Field(default_factory=lambda: {
        'liepin':'11-26 验证不通过：学生版岗位页',
        'maimai':'网页端没有投递入口，仅采集'})
    gate: Gate = Field(default_factory=Gate)
    review_login: str = ''
    reviewers: list[Reviewer] = Field(default_factory=default_reviewers)
    rules: Rules = Field(default_factory=Rules)
    linear: LinearSync = Field(default_factory=LinearSync)
    fixer: Fixer = Field(default_factory=Fixer)
    deep_fixer: DeepFixer = Field(default_factory=DeepFixer)

    @model_validator(mode='before')
    @classmethod
    def migrate_reviewers(cls, value):
        if not isinstance(value, dict):
            return value
        data = dict(value)
        legacy = data.pop('reviewer', None)
        cross = data.pop('cross_reviewer', None)
        if legacy is not None:
            legacy = dict(legacy)
            data.setdefault('review_login', legacy.pop('login', ''))
        # Explicit new-format lists take precedence, including an empty list.
        if 'reviewers' not in data and (legacy is not None or cross is not None):
            entries = [r.model_dump() for r in default_reviewers()]
            if legacy is not None:
                for entry in entries[:2]:
                    entry.update(legacy)
            if cross is not None:
                cross = dict(cross)
                if cross.get('enabled') and (not cross.get('command') or not cross.get('model', '').strip()):
                    raise ValueError('Legacy cross reviewer requires command and model')
                entries[2].update(cross, model_arg='env:AGY_ASK_MODEL', prompt_mode='dir_arg')
                # A disabled legacy reviewer may have an empty command.
                if not entries[2]['command']:
                    entries[2]['command'] = ['agy-ask']
            data['reviewers'] = entries
        return data

    @model_validator(mode='after')
    def validate_policy(self):
        import re
        if len({r.name for r in self.reviewers}) != len(self.reviewers):
            raise ValueError('Reviewer names must be unique')
        for value in self.check_times+self.reply_times:
            if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',value):
                raise ValueError('Ops times must be HH:MM')
        if (self.auto_fix or self.auto_merge) and (not self.repository or not self.repo_path):
            raise ValueError('Automation requires explicit repository and repo_path')
        if self.gate.mode=='github' and not self.required_checks:
            raise ValueError('At least one required CI check is mandatory')
        return self


def reason_class(rules, code):
    from fnmatch import fnmatchcase
    for group in ('user_required','expected','actionable'):
        if any(fnmatchcase(code,p) for p in getattr(rules,group)):
            return group
    return 'unknown'
