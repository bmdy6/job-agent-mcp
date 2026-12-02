from dataclasses import dataclass
from enum import Enum

from job_agent.platforms.spec import Platform, PLATFORMS


class Status(str, Enum):
    PENDING = 'pending'
    SENT = 'sent'
    FAILED = 'failed'
    UNVERIFIED = 'unverified'
    SKIPPED = 'skipped'


class Reason(str, Enum):
    @classmethod
    def _missing_(cls, value):
        # Forward-compatible opaque code: preserve identity, never map to retryable precheck.
        if isinstance(value, str):
            member = str.__new__(cls, value)
            member._name_ = None
            member._value_ = value
            return member
        return None

    FOLLOWUP_INELIGIBLE = 'followup_ineligible'
    PLATFORM_BUSY = 'platform_busy'
    NONE = ''  # No failure/defer reason.
    DISABLED = 'disabled'  # Platform disabled; keep pending.
    DAILY_LIMIT = 'daily_limit'  # Daily attempt budget exhausted; keep pending.
    TITLE_EXCLUDED = 'title_excluded'  # Configured title policy; no effect attempted.
    COOLDOWN = 'cooldown'
    JOB_UNAVAILABLE = 'job_unavailable'
    JOB_CLOSED = 'job_closed'
    FRESHNESS_UNKNOWN = 'freshness_unknown'

    HOURLY_LIMIT = 'hourly_limit'
    OUTSIDE_HOURS = 'outside_hours'
    ACCOUNT_TYPE = 'account_type'
    SESSION_UNKNOWN = 'session_unknown'
    EGO_CLI_UNAVAILABLE = 'ego_cli_unavailable'
    EGO_CONNECTION_ERROR = 'ego_connection_error'
    EGO_STARTUP_FAILED = 'ego_startup_failed'
    BROWSER_ERROR = 'browser_error'
    PAGE_TIMEOUT = 'page_timeout'
    ALREADY_APPLIED = 'already_applied'  # Site positively identified an earlier application.
    LOGIN_REQUIRED = 'login_required'  # Preflight could not confirm login.
    RISK_CONTROL = 'risk_control'
    TASK_SPACE = 'task_space'  # Named task space could not be obtained/verified.
    ATTACHMENT = 'attachment'  # Exact unique attachment name could not be verified before sending.
    PRECHECK_ERROR = 'precheck_error'  # Exception before any possible sending action.
    NOT_IMPLEMENTED = 'not_implemented'  # Adapter awaits P0 evidence.
    RESUME_FLOW_UNVERIFIED = 'resume_flow_unverified'  # No validated formal resume workflow.
    RESUME_ATTACHMENT_REQUIRED = 'resume_attachment_required'  # Exact configured attachment is required.
    INTERRUPTED = 'interrupted'  # Persisted before first effect; process may have died during effect.
    RECEIPT_UNKNOWN = 'receipt_unknown'  # No positive final receipt; do not retry.
    APPLICATION_ATTACHMENT_UNKNOWN = 'application_confirmed_attachment_unknown'  # Application proven; file remains unknown.
    APPLICATION_CONFIRMED = 'application_confirmed_greeting_unknown'  # Original application proven; full greeting not yet verified.
    EFFECT_ERROR = 'effect_error'  # Exception after the effect boundary; outcome uncertain.
    NOT_STARTED = 'not_started'  # Adapter refused before any click; nothing was sent.
    AGENCY_IDENTITY_UNVERIFIED = 'agency_identity_unverified'


@dataclass(frozen=True)
class Job:
    platform: Platform
    job_id: str
    url: str

    def __post_init__(self):
        if self.platform not in PLATFORMS or not self.job_id.strip() or not self.url.strip():
            raise ValueError('Job requires a supported platform, stable site job_id and URL')


@dataclass(frozen=True)
class Record:
    job: Job
    status: Status = Status.PENDING
    reason: Reason = Reason.NONE
    attempted_at: float | None = None
    error_detail: str = ''
